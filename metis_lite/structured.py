"""Select reported SEC financial statement figures and comparable fiscal periods."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast

from . import figures, storage
from . import xbrl_facts as xbrl
from .figures import METRICS, FiledFigure, Row
from .filing_inputs import cache_path, dated_sources, include_filed_statements
from .filing_types import FilingSource, row_authority
from .reference_data import REPORT_LABELS, bank_method
from .sec import COMPANY_FACTS, FORM_10K, SecClient, _read_index, _write_index
from .xbrl_facts import SOURCE_ID, TAGS


def render(name: str, data: Row, as_of: str) -> str:
    """Render the dated company fact rows as a citable source for the named issuer."""
    head = [f"Financial data {name} filed with the SEC in structured form (XBRL company facts), read by code from "
            f"data.sec.gov on {as_of}.",
            "Each row is one value the company filed, under the SEC's own data tag, taken from the latest filing "
            f'that reports the period. Rows tagged "{xbrl.DERIVED}" are worked out by code from other rows.', xbrl.HEADER]  # fmt: skip
    if data.get("foreign_research"):
        head.insert(-1, "Foreign reporting research using foreign filings and the declared reporting currency.")
    lines = [r["line"] for r in data["rows"]]
    lines.extend(leaf["line"] for r in data["rows"] for leaf in r.get("derivation_rows", []))
    if data.get("scorecard_revisions"):
        lines += ["Earlier filing observations for comparison with the latest reported amounts."]
        lines += [r["line"] for r in data["scorecard_revisions"]]
    lines += [r["line"] for r in data.get("scorecard_disclosures", [])]
    return "\n".join(head + list(dict.fromkeys(lines))) + "\n"


def _filter_accessions(raw: Row, keep: Callable[[str], bool]) -> None:
    for taxonomy in raw.get("facts", {}).values():
        for fact in taxonomy.values():
            for unit, values in fact["units"].items():
                fact["units"][unit] = [r for r in values if keep(r.get("accn", ""))]


def download(
    cik: int,
    name: str,
    as_of: str,
    run_dir: Path,
    cache_dir: Path,
    log: Any = print,
    *,
    exclude: set[str] | None = None,
    sic: str = "",
) -> int:
    """Save the company's structured data as a text source and as rows for code. Returns the number of rows."""
    url = COMPANY_FACTS.format(cik)
    raw = SecClient(cache_dir, log=log).get_json(url)
    if exclude:
        blocked = {a.replace("-", "") for a in exclude}
        _filter_accessions(raw, lambda accession: accession.replace("-", "") not in blocked)

    if str(raw.get("cik", cik)).lstrip("0") != str(cik):
        raise ValueError("Company Facts issuer does not match the requested CIK")
    disclosed: list[Row] = []
    currency = include_filed_statements(raw, run_dir, cache_dir, cik, as_of, exclude, scorecard_rows=disclosed, sic=sic)
    data = xbrl.extract(raw, as_of, currency)
    data["scorecard_disclosures"] = disclosed
    index = [s for s in _read_index(run_dir) if s["id"] != SOURCE_ID]
    data["earnings_index"] = raw.get("earnings_index", [])
    data["operating_profit_printed"] = raw.get("operating_profit_printed")
    if not data["rows"]:
        _write_index(run_dir, index)
        (run_dir / xbrl.ROWS_FILE).unlink(missing_ok=True)
        (run_dir / SOURCE_ID).unlink(missing_ok=True)
        log("The SEC holds no structured financial data that code can use for this company.")
        return 0
    text = render(name, data, as_of)
    storage.write_evidence(run_dir / SOURCE_ID, text)
    storage.write(run_dir / xbrl.ROWS_FILE, data, indent=1)
    index.append({"id": SOURCE_ID, "kind": "sec", "chars": len(text), "form": "XBRL", "url": url, "structured": True,
                  "title": f"SEC structured data (XBRL company facts) for {name}, read by code on {as_of}"})  # fmt: skip
    _write_index(run_dir, index)
    log(f"Saved {len(data['rows'])} rows of the company's structured financial data.")
    return len(data["rows"])


METHOD = "10"  # raise it when filed rows or reader answers would be read by other rules than today's
ROW_KIND = {"fiscal_year": "fiscal_year", "balance_sheet_date": "instant"}


def _issuer_filed(row: Row) -> bool:
    """Whether a row carries a filing accession and a numeric SEC issuer identifier."""
    return bool(row.get("accession") and row.get("issuer", "").isdecimal())


class _Rows:
    """Look-ups over the saved rows."""

    def __init__(self, data: Row) -> None:
        self.by: dict[tuple[str, str, str], list[Row]] = {}
        for r in [*data["rows"], *data.get("scorecard_revisions", [])]:
            self.by.setdefault((r["tag"], r["kind"], r["end"]), []).append(r)
        for rows in self.by.values():
            rows.sort(key=lambda r: r["days"])

    def all(self, metric: str, period_type: str, end: str) -> list[Row]:
        """Every row that could hold this figure, whatever the tag or (for part of a year) the length."""
        kind = ROW_KIND.get(period_type, "part_year")
        tags = TAGS.get(metric, [])
        if metric == "long_term_debt" and (tags[0], kind, end) in self.by:
            tags = tags[:1]  # The combined line includes leases and cannot corroborate debt alone.
        return [r for tag in tags for r in self.by.get((tag, kind, end), [])]

    def one(self, tags: list[str], period_type: str, end: str, like: int = 0) -> Row | None:
        """Pick the first matching tag by period, using like for comparable year-to-date durations."""
        kind = ROW_KIND.get(period_type, "part_year")
        for tag in tags:
            rows = self.by.get((tag, kind, end), [])
            if period_type == "quarter":
                rows = [r for r in rows if 65 <= r["days"] <= 100]
                rows = [r for r in rows if r["days"] == rows[0]["days"]]
            elif like:
                rows = [r for r in rows if abs(r["days"] - like) <= 10]
            if rows:
                # Competing annual tax periods can change the accrual numerator at the same closing date.
                annual_tax = period_type == "fiscal_year" and tag in xbrl.ANNUAL_TAX_TAGS
                if annual_tax and len({r["start"] for r in rows}) > 1:
                    return None
                same_period = [r for r in rows if r["start"] == rows[-1]["start"]]
                # Different economic scopes can share a date and concept without being comparable.
                if len({xbrl.fact_scope(r) for r in same_period}) > 1 and len({r["val"] for r in same_period}) > 1:
                    return None
                last = max(same_period, key=lambda r: r.get("filed", ""))
                latest = [r for r in same_period if r.get("filed") == last.get("filed")]
                if any(r["val"] != last["val"] for r in latest):  # a rounded repeat, e.g. "$11.2 billion", agrees
                    last = min(latest, key=figures._precision)  # within its stated precision with the exact figure
                return last if all(abs(r["val"] - last["val"]) <= figures._precision(r) for r in latest) else None
        return None


def _wanted_periods(
    bank: bool, years: list[str], balance_dates: list[str], interim: str | None, prior: str | None
) -> list[tuple[str, str, str]]:
    """Collect metrics in statement order, with a shared schedule for company and peer reports."""
    flows = xbrl.FLOW_PERIODS
    extra = flows["bank_extra" if bank else "general_extra"]
    annual = (xbrl.FLOWS_BANK if bank else xbrl.FLOWS) + flows["additional_annual"] + extra
    wanted = [(m, "fiscal_year", end) for m in annual for end in years]
    if interim and prior:
        partial = flows["income"] + extra + flows["bank_part_year" if bank else "part_year"]
        wanted.extend((m, "year_to_date", end) for m in partial for end in (interim, prior))
    if interim:
        wanted.append(("diluted_shares", "quarter", interim))

    balance = "balance_sheet_date"
    dates = dict.fromkeys([*years, *balance_dates])
    wanted.extend((m, balance, end) for m in ("total_equity", "preferred_equity") for end in dates)
    if not bank:
        wanted.extend(("long_term_debt_total", balance, end) for end in balance_dates)
    headline = xbrl.BALANCE_METRICS["bank" if bank else "general"]
    wanted.extend((m, balance, end) for end in dates for m in headline)
    wanted.extend((m, balance, end) for m in xbrl.BALANCE_METRICS["common"] for end in balance_dates)
    return wanted


def _select_rows(
    rows: _Rows, wanted: list[tuple[str, str, str]], fiscal_years: list[str], interim: str | None, prior: str | None
) -> list[tuple[str, str, Row]]:
    selected = []
    year_tag: dict[str, str] = {}
    for metric, period_type, end in dict.fromkeys(wanted):
        tags = [*filter(None, [xbrl.WORKED_OUT.get(metric)]), *TAGS[metric]]
        if metric == "operating_income":  # a printed line comes before the one worked out from another year's filing
            tags = [*TAGS[metric], xbrl.DERIVED]
        if metric == "preferred_equity":
            tags.append("NoPreferredSharesOutstanding")
        like = 0
        if period_type == "year_to_date":
            # Both interim columns must use the fiscal year's tag to calculate a trailing amount.
            if metric not in year_tag:
                continue
            tags = [year_tag[metric]]
            if end == prior:
                if not (latest_part := rows.one(tags, period_type, interim or "")):
                    continue
                like = latest_part["days"]
        row = rows.one(tags, period_type, end, like)
        if row and row["tag"] == xbrl.WORKED_OUT.get(metric):  # a later filing can restate the period in one line
            printed = rows.one(TAGS[metric], period_type, end, like)
            row = printed if printed and printed.get("filed", "") > row.get("filed", "") else row
        if not row or row.get("share_components"):
            continue
        if period_type == "year_to_date" and not xbrl.fiscal_year_to_date(row["start"], end, fiscal_years):
            continue
        if metric in figures.BRIDGE_METRICS and _issuer_filed(row) and not row.get("derivation_rows"):
            continue
        selected.append((metric, period_type, row))
        if (period_type, end) == ("fiscal_year", fiscal_years[-1]):
            year_tag.setdefault(metric, row["tag"])
    return selected


def _credit_bridge_rows(rows: _Rows, balance_dates: list[str], years: list[str]) -> list[tuple[str, str, Row]]:
    cover_dates = {
        end for tag, kind, end in rows.by if tag == "dei:EntityCommonStockSharesOutstanding" and kind == "instant"
    }
    # An older year's cash or debt under another tag than the latest year's can include more, such as leases.
    changing = figures.CASH_METRICS | figures.DEBT_METRICS
    latest = {tag for tag, kind, end in rows.by if kind == "instant" and end == years[-1]}
    return [
        (metric, "balance_sheet_date", r)
        for metric in sorted(figures.BRIDGE_METRICS | {"total_assets"})
        for end in sorted({*balance_dates, *(cover_dates if metric == "common_shares_outstanding" else years)})
        for r in rows.all(metric, "balance_sheet_date", end)
        if _issuer_filed(r) and (end in balance_dates or metric not in changing or r["tag"] in latest)
    ]


def _revenue_comparatives(rows: _Rows, years: list[str]) -> list[tuple[str, str, Row]]:
    revenue_comparatives: list[tuple[str, str, Row]] = []
    us_tags = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax")
    foreign_tags = ("ifrs-full:Revenue", "ifrs-full:RevenueFromContractsWithCustomers")
    for end, revenue_tags in [(end, tags) for end in years for tags in (us_tags, foreign_tags)]:
        filed = [r for r in rows.all("revenue", "fiscal_year", end) if r["tag"] in revenue_tags]
        consolidated = [r for r in filed if not r.get("dimensions") and not r.get("security_class")]
        amounts = {(r["val"], r["start"], r["unit"]) for r in consolidated}
        if {r["tag"] for r in consolidated} == set(revenue_tags) and len(amounts) == 1:
            revenue_comparatives.extend(("revenue", "fiscal_year", r) for r in consolidated if _issuer_filed(r))
    return revenue_comparatives


def _filled_figure(
    metric: str, period_type: str, row: Row, currency: str, lines: set[str], source: str = SOURCE_ID
) -> FiledFigure:
    end = row["end"]
    number = abs(row["val"]) if metric in figures.MAGNITUDES else row["val"]
    it: FiledFigure = {"id": f"{xbrl.AGENT}.{metric}_{period_type}_{end}", "agent": xbrl.AGENT, "type": "figure", "question": "figures",
          "metric": metric, "period_type": period_type, "period_end": end, "value": row["value"],
          "scale": row["scale"], "source": source, "passage": row["line"], "context": xbrl.HEADER, "company": "",
          "period_start":row["start"],"unit":row["unit"],"definition":row["tag"],"issuer":row.get("issuer",""),
          "filing":row.get("accession") or row["line"],"sign_convention":"magnitude" if metric in figures.MAGNITUDES else "as filed",
          "currency":"" if row["unit"]=="shares" else currency,"number": float(number), "status": "kept", "source_kind": "sec", "checker": xbrl.CHECKER,
          "check_reason": "read by code from the data the company filed with the SEC",
          "structured": {"status": "filled", "tag": row["tag"]}}  # fmt: skip
    if row.get("row_id") and (_issuer_filed(row) or row.get("derivation_rows")):
        refs = [leaf["row_id"] for leaf in row.get("derivation_rows", [])]
        suffix = hashlib.sha256(repr((row["row_id"], row["line"], refs)).encode()).hexdigest()[:16]
        it["id"] += "_" + suffix
    derivation_rows = row.get("derivation_rows", [])
    worked_out = any(row.get(key) for key in ("derivation_rows", "formula", "share_components"))
    if not worked_out and (authority := row_authority(row, metric, source)):
        it["authority"] = authority
    inputs: list[Row] = []
    for leaf in derivation_rows:
        leaf_metric = next((m for m, tags in TAGS.items() if leaf["tag"] in tags), leaf["tag"])
        leaf_authority = row_authority(leaf, leaf_metric, source)
        if leaf_authority and leaf["line"] in lines:
            inputs.append({"id": leaf["row_id"], "authority": leaf_authority})
    if inputs and len(inputs) == len(derivation_rows):
        it["derivation"] = {"formula": row["formula"], "inputs": [leaf["id"] for leaf in inputs], "figures": inputs}
    optional = ("decimals", "share_classes", "common_listings", "consolidated_treasury")
    cast(Row, it).update({key: row[key] for key in optional if row.get(key)})
    what = METRICS.get(row["tag"], METRICS[metric]) + (
        f", worked out by code as {row['formula']}," if row["tag"] in xbrl.WORKED_OUT.values() else ""
    )
    if row["tag"] == xbrl.DERIVED:
        what = what[:-1] + " (the income statement prints no operating income line),"
    when = {"fiscal_year": "the fiscal year ended", "year_to_date": f"the period from {row['start']} to",
            "quarter": "the quarter (three months) ended", "balance_sheet_date": "the balance sheet date"}[period_type]  # fmt: skip
    unit = "per share" if row["unit"] == "USD/shares" else xbrl.unit_label(row["unit"], "units")
    it["text"] = (
        f"{what} for {when} {end} was {row['value']}"
        + ("" if row["scale"] == "units" else f" {row['scale'][:-1]}")
        + f" {unit}."
    )
    return it


def _peer_rows(run: Path, cache: Path, peer: Row, filing: FilingSource, bank: bool) -> tuple[list[Row], FilingSource]:
    """Select comparable annual facts from this accession using the subject's filing reader."""
    cik, sic = int(figures.cik(peer["cik"])), str(peer.get("sic", ""))
    raw = storage.read(cache_path(cache, COMPANY_FACTS.format(cik)))
    if not isinstance(raw.get("facts"), dict) or str(raw.get("cik", "")).lstrip("0") != str(cik):
        raw = {"cik": cik, "facts": {}}
    _filter_accessions(raw, lambda accession: accession == filing["accession"])
    currency = include_filed_statements(raw, run, cache, cik, filing["filed"], source=filing, sic=sic)
    data = xbrl.extract(raw, filing["filed"], currency)
    current = filing["period"]
    years = [end for end in data["fiscal_years"] if end <= current][-2:]
    parts = ["net_interest_income", "noninterest_income", "net_income"] if bank else ["operating_income"]
    wanted = [(metric, "fiscal_year", end) for end in years for metric in ("revenue", *parts)]
    wanted.extend((metric, "fiscal_year", current) for metric in ("net_income", "diluted_eps"))
    selected = _select_rows(_Rows(data), wanted, years, None, None) if current in years else []
    if bank and any(metric == "net_interest_income" for metric, _, _ in selected):
        selected = [row for row in selected if row[0] != "revenue"]  # a lender's revenue is built from its two parts
    source = f"sources/sec/peer-facts-{Path(filing['id']).stem.partition('_item-')[0]}.txt"
    passages = {r["line"] for _, _, r in selected}
    passages.update(leaf["line"] for _, _, r in selected for leaf in r.get("derivation_rows", []))
    text = "\n".join([xbrl.HEADER, *sorted(passages)]) + "\n"
    if selected:
        storage.write_evidence(run / source, text)
    read = []
    for metric, kind, row in selected:
        item = _filled_figure(metric, kind, row, data["currency"], passages, source)
        read.append({**item, "company": filing["rival"], "id": f"{filing['rival']}.{item['id']}"})
    return read, {
        **filing,
        "id": source,
        "chars": len(text),
        "cik": str(cik),
        "structured": True,
        "title": f"{filing['filer']} annual financial facts, filed {filing['filed']}",
    }


def peer_figures(run: Path, cache: Path, company: Row, rivals: Iterable[Row]) -> list[Row]:
    """Read only the annual filing saved for each verified named peer."""
    index = _read_index(run)
    original = [s for s in index if not (s.get("rival") and s.get("structured"))]
    updated = list(original)
    eligible = list(dated_sources(original, company.get("as_of") or "", company.get("excluded_accessions", ())))
    observations = []
    for rival in rivals:
        report = rival.get("report") or {}
        cik = figures.cik(report.get("cik"))
        if not cik or cik == figures.cik(company["cik"]):
            continue
        filings = {
            s["url"]: s
            for s in eligible
            if s.get("rival") == rival["ticker"] == report["ticker"]
            and s.get("form") in (*FORM_10K, "20-F", "40-F")
            and s["filed"] == report["filed"]
            and s.get("period") == report["period"]
            and s["accession"] == report.get("accession", s["accession"])
            and s["url"].startswith(f"https://www.sec.gov/Archives/edgar/data/{cik}/{s['accession'].replace('-', '')}/")
        }
        # A peer observation must originate in its independently identified annual accession and currency.
        if len(filings) == 1:
            rows, source = _peer_rows(run, cache, report, next(iter(filings.values())), bank_method(company))
            observations.extend(rows)
            if rows:
                updated.append(source)
    if updated != index:
        _write_index(run, updated)
    return observations


def apply(run_dir: Path, items: list[Row], bank: bool, *, historical_balances: bool = False) -> Row:
    """Append source-bound filed figures and return the number added and reconstructed operating periods."""
    path = run_dir / xbrl.ROWS_FILE
    if not path.exists() or not (run_dir / SOURCE_ID).exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = set((run_dir / SOURCE_ID).read_text(encoding="utf-8").splitlines())
    currency = data.get("currency", "USD")
    rows = _Rows(data)
    for item in items:
        if (
            item["type"] == "figure"
            and not item.get("company")
            and item.get("agent") not in (xbrl.AGENT, "filing")
            and not item.get("reader_verification")
        ):
            item["incompatible"] = REPORT_LABELS["primary_figure_source"]
    years = data["fiscal_years"][-5:]
    interim, prior = data.get("interim_end"), data.get("prior_interim_end")
    latest = interim or years[-1]
    balance_dates = (
        sorted({r["end"] for r in data["rows"] if r["kind"] == "instant"})
        if historical_balances
        else sorted({years[-1], latest})
    )
    wanted = _wanted_periods(bank, years, balance_dates, interim, prior)
    bridge_rows = _credit_bridge_rows(rows, balance_dates, years)
    selected = _select_rows(rows, wanted, data["fiscal_years"], interim, prior)
    revenue_comparatives = [] if bank else _revenue_comparatives(rows, years)
    ids = {it["id"] for it in items}
    filled = 0
    comparatives = [
        (metric, kind, prior)
        for metric, kind, row in selected
        for prior in rows.by[row["tag"], row["kind"], row["end"]]
        if prior.get("accession") and xbrl.fact_scope(prior) == xbrl.fact_scope(row) and prior is not row
    ]
    for metric, period_type, row in [*selected, *bridge_rows, *comparatives, *revenue_comparatives]:
        if row["line"] not in lines:
            continue
        it = _filled_figure(metric, period_type, row, currency, lines)
        if it["id"] not in ids:
            items.append(dict(it))
            ids.add(it["id"])
            filled += 1
    derived = sorted(it["period_end"] for it in items if it.get("agent") == xbrl.AGENT
                     and it.get("structured", {}).get("tag") == xbrl.DERIVED and it["period_type"] == "fiscal_year")  # fmt: skip
    return {"filled": filled, "derived_operating_income": derived}
