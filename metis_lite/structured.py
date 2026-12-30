"""Select reported SEC financial statement figures and comparable fiscal periods."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast

from . import figures, storage
from . import xbrl_facts as xbrl
from .figures import METRICS, SCALES, FiledFigure, Row
from .filing_inputs import cache_path, dated_sources, include_filed_statements
from .filing_types import FilingSource, row_authority
from .reference_data import REPORT_LABELS, bank_method
from .sec import COMPANY_FACTS, FORM_10K, SecClient, _read_index, _write_index
from .text import parse_number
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


METHOD = "3"  # raise it when saved rows would be read by other rules than today's
ROW_KIND = {"fiscal_year": "fiscal_year", "balance_sheet_date": "instant"}


def _issuer_filed(row: Row) -> bool:
    """Whether a row carries a filing accession and a numeric SEC issuer identifier."""
    return bool(row.get("accession") and row.get("issuer", "").isdecimal())


class _Rows:
    """Look-ups over the saved rows."""

    def __init__(self, data: Row) -> None:
        self.by: dict[tuple[str, str, str], list[Row]] = {}
        self.extensions = list(
            dict.fromkeys(r["tag"] for r in data["rows"] if xbrl.CHANGE_EXTENSION.fullmatch(r["tag"]))
        )
        for r in [*data["rows"], *data.get("scorecard_revisions", [])]:
            self.by.setdefault((r["tag"], r["kind"], r["end"]), []).append(r)
        for rows in self.by.values():
            rows.sort(key=lambda r: r["days"])

    def all(self, metric: str, period_type: str, end: str) -> list[Row]:
        """Every row that could hold this figure, whatever the tag or (for part of a year) the length."""
        kind = ROW_KIND.get(period_type, "part_year")
        tags = TAGS.get(metric, [])
        if metric == "operating_capital_change":
            tags = tags + self.extensions
        if metric == "long_term_debt" and (tags[0], kind, end) in self.by:
            tags = tags[:1]  # The combined line includes leases and cannot corroborate debt alone.
        return [r for tag in tags for r in self.by.get((tag, kind, end), [])]

    def changes(self, metric: str, cash: Row) -> list[Row]:
        """Collect nonzero changes, or the costs printed above them, from the same operating cash flow column."""
        inline, above = "cash_flow" in cash, metric == "operating_capital_cost"
        keys = ("accession", "start", "unit") + (("cash_flow", "column") if inline else ())
        return [
            r for r in self.all(metric, cash["kind"], cash["end"])
            if r["val"] and all(r.get(k) == cash.get(k) for k in keys)
            and (bool(r.get("cash_label")) != above and cash.get("column") if inline
                 else not above and r["tag"] not in self.extensions)
        ]  # fmt: skip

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


_Block = list[tuple[str, list[float]]]
_SUBTOTAL = re.compile(r"total adjustments|net cash .*\b(continuing|discontinued) (operations|operating activities)")


def _amounts(line: list[str], width: int) -> list[float] | None:
    cells = [0.0 if cell in {"—", "–", "-"} else parse_number(cell) for cell in line[1:]]
    labelled = bool(cells) and len(cells) == (width or len(cells)) and parse_number(line[0]) is None
    return [cell for cell in cells if cell is not None] if labelled and None not in cells else None


def operating_capital_blocks(content: str) -> list[_Block]:
    """Return the labelled amount rows printed under each "Change(s) in ..." heading of a filed statement."""
    # Some filings put a zero-width space in every spacer cell, including the heading.
    lines = [[cell for cell in line.strip().split(" | ") if cell != "\u200b"] for line in content.splitlines()]
    lines = [row for row in lines if any(row)]
    blocks: list[_Block] = []
    for index, line in enumerate(lines):
        if len(line) == 1 and re.search(r"\bchanges? in\b", line[0], re.I):
            rows: _Block = []
            for later in lines[index + 1 : index + 40]:
                if (cells := _amounts(later, len(rows[0][1]) if rows else 0)) is None:
                    break
                rows.append((later[0].casefold(), cells))
            blocks.append(rows)
    return blocks


def _changes(rows: _Block, cash: float, labels: list[tuple[str, int]] | None = None) -> list[int]:
    """Return one column's changes, in filed units, above the row that prints the filed operating cash flow."""
    for position, (label, totals) in enumerate(rows):
        if "cash" not in label or "discontinued" in label or not ("operat" in label or label == "cash from activities"):
            continue
        terms = rows[:position]
        while terms and _SUBTOTAL.fullmatch(terms[-1][0]):
            terms.pop()
        for column, total in enumerate(totals):
            if total and (scale := next((n for n in SCALES.values() if cash / n == total), None)):
                printed = [(name, round(cells[column] * scale)) for name, cells in terms if cells[column]]
                if Counter(labels or []) <= Counter(printed):
                    return sorted(value for _, value in printed)
    return []


def _printed_direction(row: Row, blocks: list[_Block], cash: float) -> int:
    """Read the cash effect of a company's own line from the sign its statement prints, or 0 when that is unclear."""
    printed = [sign for sign in (1, -1)
               if any(_changes(block, cash, [(row["cash_label"], round(sign * row["val"]))]) for block in blocks)]  # fmt: skip
    return printed[0] if len(printed) == 1 else 0


# A lease payment printed above the changes: only amount rows stand between it and their heading, unlike in a note.
_PAID_ABOVE = re.compile(r"^[^|\n]*\blease payments?\b[^|\n]*\|.*\n(?:[^|\n]*\|.*\n|[^\w|\n]*\n)*"
                         r"[^|\n]*\bchanges? in\b[^|\n]*$", re.I | re.M)  # fmt: skip
RESIDUAL_SHARE = 0.25  # an "Other" line larger than this share of the tagged changes is not a residual


def _operating_capital_rows(run_dir: Path, rows: _Rows, periods: list[tuple[str, str]]) -> list[tuple[str, str, Row]]:
    """Select a period's tagged operating-capital changes when they are every such line of its filed statement."""
    texts: dict[str, str] = {}
    for source in _read_index(run_dir):
        path, accession = run_dir / source["id"], source.get("form") in ("10-K", "10-Q") and source.get("accession")
        if accession and not source.get("rival") and path.is_file():
            texts[accession] = texts.get(accession, "") + path.read_text("utf-8") + "\n"
    selected: list[tuple[str, str, Row]] = []
    metric = "operating_capital_change"
    for kind, end in periods:
        cash = rows.one(TAGS["operating_cash_flow"], kind, end)
        if not cash or cash["unit"] != "USD" or rows.all("working_capital_investment", kind, end):
            continue
        group = rows.changes(metric, cash)
        if not group:
            continue
        blocks = operating_capital_blocks(text := texts.get(cash["accession"], ""))
        group = [{**f, "direction": _printed_direction(f, blocks, cash["val"]) if f["tag"] in rows.extensions
                  else xbrl.capital_direction(f["tag"])} for f in group]  # fmt: skip
        effects = [round(f["direction"] * f["val"]) for f in group]
        labels = [(f["cash_label"], v) for f, v in zip(group, effects, strict=True) if f.get("cash_label")]
        if not any(sorted(effects) == _changes(block, cash["val"], labels) for block in blocks):
            other = rows.changes("operating_capital_residual", cash)
            if len(other) != 1 or other[0].get("cash_label", "other") not in {"other", "other, net"}:
                continue
            extra = round(xbrl.capital_direction(other[0]["tag"]) * other[0]["val"])
            if abs(extra) > RESIDUAL_SHARE * sum(map(abs, effects)):
                continue
            labels.append((other[0].get("cash_label", "other"), extra))
            if not any(sorted([*effects, extra]) == _changes(block, cash["val"], labels) for block in blocks):
                continue
            group += other
        if not _PAID_ABOVE.search(text):  # otherwise no change holds the payment
            group += rows.changes("operating_capital_cost", cash)
        selected.extend((metric, kind, {**f, "components": len(group)}) for f in group)
    return selected


def _wanted_periods(
    bank: bool, years: list[str], balance_dates: list[str], interim: str | None, prior: str | None
) -> list[tuple[str, str, str]]:
    """Collect metrics in statement order, with a shared schedule for company and peer reports."""
    flows = xbrl.FLOW_PERIODS
    extra = flows["bank_extra"] if bank else []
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
    wanted.extend((m, balance, end) for end in balance_dates for m in headline)
    wanted.extend((m, balance, end) for m in xbrl.BALANCE_METRICS["common"] for end in balance_dates)
    return wanted


def _select_rows(
    rows: _Rows, wanted: list[tuple[str, str, str]], fiscal_years: list[str], interim: str | None, prior: str | None
) -> list[tuple[str, str, Row]]:
    selected = []
    year_tag: dict[str, str] = {}
    for metric, period_type, end in dict.fromkeys(wanted):
        tags = [*TAGS[metric], *([xbrl.DERIVED] if metric == "operating_income" else [])]
        if metric == "preferred_equity":
            tags.append("NoPreferredSharesOutstanding")
        if metric == "depreciation_amortization":
            tags.append(xbrl.DA_SUM)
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
    return [
        (metric, "balance_sheet_date", r)
        for metric in sorted(figures.BRIDGE_METRICS | {"total_assets"})
        for end in sorted(
            set(balance_dates)
            | (cover_dates if metric == "common_shares_outstanding" else set())
            | (set(years) if metric in ("total_equity", "preferred_equity") else set())
        )
        for r in rows.all(metric, "balance_sheet_date", end)
        if _issuer_filed(r)
    ]


def _revenue_comparatives(rows: _Rows, years: list[str]) -> list[tuple[str, str, Row]]:
    revenue_comparatives: list[tuple[str, str, Row]] = []
    revenue_tags = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax")
    for end in years:
        filed = rows.all("revenue", "fiscal_year", end)
        consolidated = [
            r for r in filed if r["tag"] in revenue_tags and not r.get("dimensions") and not r.get("security_class")
        ]
        amounts = {(r["val"], r["start"], r["unit"]) for r in consolidated}
        if {r["tag"] for r in consolidated} != set(revenue_tags) or len(amounts) != 1:
            continue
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
    optional = ("decimals", "share_classes", "common_listings", "consolidated_treasury", "components", "direction")
    cast(Row, it).update({key: row[key] for key in optional if row.get(key)})
    named = next((name for name, tags in xbrl.OPERATING_CAPITAL.items() if row["tag"] in tags), metric)
    what = METRICS[named] + (f", worked out by code as {row['formula']} (the income statement prints no "
                              "operating income line)," if row["tag"] == xbrl.DERIVED else "")  # fmt: skip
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
    cash_flows = [(kind, end) for metric, kind, end in wanted if metric == "operating_cash_flow"]
    working_capital = [] if bank else _operating_capital_rows(run_dir, rows, cash_flows)
    comparatives = [
        (metric, kind, prior)
        for metric, kind, row in selected
        for prior in rows.by[row["tag"], row["kind"], row["end"]]
        if prior.get("accession") and xbrl.fact_scope(prior) == xbrl.fact_scope(row) and prior is not row
    ]
    for metric, period_type, row in [*selected, *bridge_rows, *comparatives, *revenue_comparatives, *working_capital]:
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
