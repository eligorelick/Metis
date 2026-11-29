"""Select reported SEC financial statement figures and comparable fiscal periods."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast

from .figures import (
    BRIDGE_METRICS,
    MAGNITUDES,
    METRICS,
    SCALES,
    DerivationInput,
    FiledFigure,
)
from .filing_inputs import cache_path, include_filed_statements
from .filing_types import FilingSource, row_authority
from .sec import COMPANY_FACTS, FORM_10K, SecClient, _read_index, _write_index
from .text import parse_number
from .xbrl_facts import (
    AGENT,
    ANNUAL_TAX_TAGS,
    CHECKER,
    CONFIRM_ONLY,
    DERIVED,
    FLOWS,
    FLOWS_BANK,
    HEADER,
    OPERATING_CAPITAL_COMPONENTS,
    PART_YEAR,
    PART_YEAR_BANK,
    ROWS_FILE,
    SOURCE_ID,
    TAGS,
    UNIT_WORDS,
    extract,
    fact_scope,
)


def render(name: str, data: dict[str, Any], as_of: str) -> str:
    """Render the dated company fact rows as a citable source for the named issuer."""
    head = [f"Financial data {name} filed with the SEC in structured form (XBRL company facts), read by code from "
            f"data.sec.gov on {as_of}.",
            "Each row is one value the company filed, under the SEC's own data tag, taken from the latest filing "
            f'that reports the period. Rows tagged "{DERIVED}" are worked out by code from other rows.', HEADER]  # fmt: skip
    if data.get("foreign_research"):
        head.insert(-1, "Foreign reporting research using foreign filings and the declared reporting currency.")
    lines = [r["line"] for r in data["rows"]]
    lines += [leaf["line"] for r in data["rows"] if r.get("share_components") for leaf in r["derivation_rows"]]
    if data.get("scorecard_revisions"):
        lines += ["Earlier filing observations for comparison with the latest reported amounts."]
        lines += [r["line"] for r in data["scorecard_revisions"]]
    lines += [r["line"] for r in data.get("scorecard_disclosures", [])]
    return "\n".join(head + lines) + "\n"


def _filter_accessions(raw: dict[str, Any], keep: Callable[[str], bool]) -> None:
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
    cached_only: bool = False,
    exclude: set[str] | None = None,
) -> int:
    """Save the company's structured data as a text source and as rows for code. Returns the number of rows."""
    url = COMPANY_FACTS.format(cik)
    if cached_only:
        cached = cache_path(cache_dir, url)
        if not cached.exists():
            return 0
        raw = json.loads(cached.read_bytes())
    else:
        raw = SecClient(cache_dir, log=log).get_json(url)
    if exclude:
        _filter_accessions(raw, lambda accession: accession not in exclude)

    if str(raw.get("cik", cik)).lstrip("0") != str(cik):
        raise ValueError("Company Facts issuer does not match the requested CIK")
    disclosures: list[dict[str, Any]] = []
    currency = include_filed_statements(raw, run_dir, cache_dir, cik, as_of, exclude, scorecard_rows=disclosures)
    data = extract(raw, as_of, currency)
    data["scorecard_disclosures"] = disclosures
    index = [s for s in _read_index(run_dir) if s["id"] != SOURCE_ID]
    data["earnings_index"] = raw.get("earnings_index", [])
    if not data["rows"]:
        (run_dir / ROWS_FILE).unlink(missing_ok=True)
        (run_dir / SOURCE_ID).unlink(missing_ok=True)
        log("The SEC holds no structured financial data that code can use for this company.")
        return 0
    text = render(name, data, as_of)
    (run_dir / SOURCE_ID).parent.mkdir(parents=True, exist_ok=True)
    (run_dir / SOURCE_ID).write_text(text, encoding="utf-8")
    tmp = run_dir / (ROWS_FILE + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(run_dir / ROWS_FILE)
    index.append({"id": SOURCE_ID, "kind": "sec", "chars": len(text), "form": "XBRL", "url": url, "structured": True,
                  "title": f"SEC structured data (XBRL company facts) for {name}, read by code on {as_of}"})  # fmt: skip
    _write_index(run_dir, index)
    log(f"Saved {len(data['rows'])} rows of the company's structured financial data.")
    return len(data["rows"])


ROW_KIND = {"fiscal_year": "fiscal_year", "balance_sheet_date": "instant"}


class _Rows:
    """Look-ups over the saved rows."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.by: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for r in [*data["rows"], *data.get("scorecard_revisions", [])]:
            self.by.setdefault((r["tag"], r["kind"], r["end"]), []).append(r)
        for rows in self.by.values():
            rows.sort(key=lambda r: r["days"])

    def all(self, metric: str, period_type: str, end: str) -> list[dict[str, Any]]:
        """Every row that could hold this figure, whatever the tag or (for part of a year) the length."""
        kind = ROW_KIND.get(period_type, "part_year")
        return [r for tag in TAGS.get(metric, []) for r in self.by.get((tag, kind, end), [])]

    def one(self, tags: list[str], period_type: str, end: str, like: int = 0) -> dict[str, Any] | None:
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
                if period_type == "fiscal_year" and tag in ANNUAL_TAX_TAGS and len({r["start"] for r in rows}) != 1:
                    return None
                same_period = [r for r in rows if r["start"] == rows[-1]["start"]]
                # Different economic scopes can share a date and concept without being comparable.
                if len({fact_scope(r) for r in same_period}) > 1 and len({r["val"] for r in same_period}) > 1:
                    return None
                last = max(same_period, key=lambda r: r.get("filed", ""))
                return (
                    last
                    if all(r["val"] == last["val"] for r in same_period if r.get("filed") == last.get("filed"))
                    else None
                )
        return None


def operating_capital_columns(content: str) -> dict[str, tuple[float, ...]]:
    """Bind every operating-capital component to a complete, reconciled cash-flow column."""
    lines = [line.strip().split(" | ") for line in content.splitlines() if line.strip()]
    labels = [line[0].casefold() for line in lines]
    components = {label.casefold(): sign for _, label, sign in OPERATING_CAPITAL_COMPONENTS.values()}
    found: dict[str, set[tuple[float, ...]]] = {}
    for index, label in enumerate(labels):
        if label != "changes in operating assets and liabilities:":
            continue
        total = index + 1 + len(components)
        component_labels = labels[index + 1 : total]
        if len(component_labels) != len(components) or set(component_labels) != components.keys():
            continue
        if labels[total : total + 1] != ["net cash provided by operating activities"]:
            continue
        header = next(
            (
                i
                for i in range(index - 1, max(3, index - 25) - 1, -1)
                if labels[i] == "cash flows from operating activities"
            ),
            None,
        )
        if header is None or not (
            scale := re.fullmatch(r"\(amounts in (thousands|millions|billions)\)", labels[header - 3])
        ):
            continue
        try:
            ends = [dt.datetime.strptime(cell, "%B %d, %Y").date().isoformat() for cell in lines[header - 1]]
        except ValueError:
            continue
        if len(set(ends)) != len(ends) or ends != sorted(ends, reverse=True):
            continue
        if labels[header + 1 : header + 2] != ["net income"]:
            continue
        values = [
            [parse_number(cell) for cell in line[1:]]
            for line in lines[header + 1 : total + 1]
            if len(line) > 1 or not line[0].endswith(":")
        ]
        if any(len(row) != len(ends) or None in row for row in values):
            continue
        for end, column in zip(ends, zip(*values, strict=True), strict=True):
            numbers = [value for value in column if value is not None]
            if sum(numbers[:-1]) != numbers[-1]:
                continue
            amounts = dict(zip(component_labels, numbers[-len(components) - 1 : -1], strict=True))
            signed = tuple(amounts[name] * sign * SCALES[scale[1]] for name, sign in components.items())
            found.setdefault(end, set()).add(signed)
    return {end: next(iter(values)) for end, values in found.items() if len(values) == 1}


def _operating_capital_rows(run_dir: Path, rows: _Rows, years: list[str]) -> list[tuple[str, str, dict[str, Any]]]:
    statements = [
        (source["accession"], operating_capital_columns(path.read_text(encoding="utf-8")))
        for source in _read_index(run_dir)
        if source.get("form") == "10-K"
        and source.get("accession")
        and not source.get("rival")
        and (path := run_dir / source["id"]).is_file()
    ]
    selected: list[tuple[str, str, dict[str, Any]]] = []
    kind = "fiscal_year"
    for end in years:
        if rows.all("working_capital_investment", kind, end):
            continue
        candidates = [rows.all(metric, kind, end) for metric in OPERATING_CAPITAL_COMPONENTS]
        if any(
            not facts or len({(fact["start"], fact["unit"], fact["val"]) for fact in facts}) != 1
            for facts in candidates
        ):
            continue
        group = [facts[-1] for facts in candidates]
        if len({(fact["start"], fact["unit"]) for fact in group}) != 1 or group[0]["unit"] != "USD":
            continue
        filed_values = tuple(fact["val"] for fact in group)
        if any(
            statement.get(end) == filed_values
            and all(any(fact["accession"] == accession for fact in facts) for facts in candidates)
            for accession, statement in statements
        ):
            selected.extend(
                (metric, kind, fact) for metric, fact in zip(OPERATING_CAPITAL_COMPONENTS, group, strict=True)
            )
    return selected


def _wanted_periods(
    bank: bool,
    years: list[str],
    balance_dates: list[str],
    interim: str | None,
    prior: str | None,
) -> list[tuple[str, str, str]]:
    def periods(metrics: str, kind: str, ends: Iterable[str]) -> None:
        """Index source observations by their filing period."""
        wanted.extend((metric, kind, end) for metric in metrics.split() for end in ends)

    bank_flows = " revenue operating_cash_flow capital_expenditures" if bank else ""
    wanted = [(metric, "fiscal_year", end) for metric in (FLOWS_BANK if bank else FLOWS) for end in years]
    annual = "cash_taxes cash_taxes_paid working_capital_investment statement_cash_interest consolidated_profit common_income property_sale_gains property_impairment"
    periods(annual + bank_flows, "fiscal_year", years)
    if interim and prior:
        periods("consolidated_profit common_income" + bank_flows, "year_to_date", [interim, prior])
        periods(" ".join(PART_YEAR_BANK if bank else PART_YEAR), "year_to_date", [interim, prior])
    if interim:
        wanted.append(("diluted_shares", "quarter", interim))

    balance = "balance_sheet_date"
    periods("total_equity preferred_equity", balance, dict.fromkeys([*years, *balance_dates]))
    if not bank:
        periods("long_term_debt_total", balance, balance_dates)
    headline = (
        "total_deposits total_assets"
        if bank
        else "cash_and_equivalents short_term_investments long_term_debt current_debt"
    )
    for end in balance_dates:
        periods(headline, balance, [end])
    periods(
        "cash_investments_total finance_lease_total operating_lease_total finance_lease_current finance_lease_noncurrent "
        "operating_lease_current operating_lease_noncurrent minority_interest short_borrowings long_term_investments "
        "convertible_debt pension_claim redeemable_minority",
        balance,
        balance_dates,
    )
    return wanted


def _select_rows(
    rows: _Rows,
    wanted: list[tuple[str, str, str]],
    fiscal_years: list[str],
    interim: str | None,
    prior: str | None,
) -> list[tuple[str, str, dict[str, Any]]]:
    selected = []
    year_tag: dict[str, str] = {}
    for metric, period_type, end in dict.fromkeys(wanted):
        if metric in CONFIRM_ONLY:
            continue
        tags = [*TAGS[metric], *([DERIVED] if metric == "operating_income" else [])]
        if metric == "preferred_equity":
            tags.append("NoPreferredSharesOutstanding")
        like = 0
        if period_type == "year_to_date":
            # Part of a year is added to and taken from the fiscal year to make the latest twelve months, so it
            # must be the same line: only the tag behind the latest fiscal-year figure is used.
            if metric not in year_tag:
                continue
            tags = [year_tag[metric]]
        if period_type == "year_to_date" and end == prior:  # the same stretch of the year as the latest one
            latest_part = rows.one(tags, "year_to_date", interim or "")
            if not latest_part:
                continue
            like = latest_part["days"]
        row = rows.one(tags, period_type, end, like)
        if row and period_type == "year_to_date":
            # An interim flow must begin at the fiscal opening before it can be joined to annual data.
            prev = max((e for e in fiscal_years if e < end), default=None)
            if not prev or row["start"] != (dt.date.fromisoformat(prev) + dt.timedelta(days=1)).isoformat():
                continue
        if (
            row
            and not row.get("share_components")
            and (
                metric not in BRIDGE_METRICS
                or row.get("derivation_rows")
                or not row.get("accession")
                or not row.get("issuer", "").isdecimal()
            )
        ):
            selected.append((metric, period_type, row))
            if (period_type, end) == ("fiscal_year", fiscal_years[-1]):
                year_tag.setdefault(metric, row["tag"])
    return selected


def _credit_bridge_rows(
    rows: _Rows, balance_dates: list[str], years: list[str], bank: bool
) -> list[tuple[str, str, dict[str, Any]]]:
    cover_dates = {
        end for tag, kind, end in rows.by if tag == "dei:EntityCommonStockSharesOutstanding" and kind == "instant"
    }
    return [
        (metric, "balance_sheet_date", r)
        for metric in sorted(BRIDGE_METRICS | {"total_assets"})
        for end in sorted(
            set(balance_dates)
            | (cover_dates if metric == "common_shares_outstanding" else set())
            | (set(years) if bank and metric in ("total_equity", "preferred_equity") else set())
        )
        for r in rows.all(metric, "balance_sheet_date", end)
        if r.get("accession") and r.get("issuer", "").isdecimal()
    ]


def _revenue_comparatives(rows: _Rows, years: list[str]) -> list[tuple[str, str, dict[str, Any]]]:
    revenue_comparatives: list[tuple[str, str, dict[str, Any]]] = []
    revenue_tags = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax")
    for end in years:
        filed = rows.all("revenue", "fiscal_year", end)
        consolidated = [
            r for r in filed if r["tag"] in revenue_tags and not r.get("dimensions") and not r.get("security_class")
        ]
        if {r["tag"] for r in consolidated} != set(revenue_tags) or len(
            {(r["val"], r["start"], r["unit"]) for r in consolidated}
        ) != 1:
            continue
        revenue_comparatives.extend(
            ("revenue", "fiscal_year", r)
            for r in consolidated
            if r.get("accession") and r.get("issuer", "").isdecimal()
        )
    return revenue_comparatives


def _filled_figure(
    metric: str, period_type: str, row: dict[str, Any], currency: str, lines: set[str], source: str = SOURCE_ID
) -> FiledFigure:
    end = row["end"]
    number = abs(row["val"]) if metric in MAGNITUDES else row["val"]
    it: FiledFigure = {"id": f"{AGENT}.{metric}_{period_type}_{end}", "agent": AGENT, "type": "figure", "question": "figures",
          "metric": metric, "period_type": period_type, "period_end": end, "value": row["value"],
          "scale": row["scale"], "source": source, "passage": row["line"], "context": HEADER, "company": "",
          "period_start":row["start"],"unit":row["unit"],"definition":row["tag"],"issuer":row.get("issuer",""),
          "filing":row.get("accession") or row["line"],"sign_convention":"magnitude" if metric in MAGNITUDES else "as filed",
          "currency":"" if row["unit"]=="shares" else currency,"number": float(number), "status": "kept", "source_kind": "sec", "checker": CHECKER,
          "check_reason": "read by code from the data the company filed with the SEC",
          "structured": {"status": "filled", "tag": row["tag"]}}  # fmt: skip
    if row.get("row_id") and (row.get("accession") and row.get("issuer", "").isdecimal() or row.get("derivation_rows")):
        refs = [leaf["row_id"] for leaf in row.get("derivation_rows", [])]
        suffix = hashlib.sha256(repr((row["row_id"], row["line"], refs)).encode()).hexdigest()[:16]
        it["id"] += "_" + suffix
    authority = row_authority(row, metric, source)
    if (
        authority
        and not row.get("derived")
        and not row.get("share_components")
        and row["tag"] != "NoPreferredSharesOutstanding"
    ):
        it["authority"] = authority
    derivation_rows = row.get("derivation_rows", [])
    inputs: list[DerivationInput] = []
    for leaf in derivation_rows:
        leaf_metric = next((m for m, tags in TAGS.items() if leaf["tag"] in tags), leaf["tag"])
        leaf_authority = row_authority(leaf, leaf_metric, source)
        if leaf_authority and leaf["line"] in lines:
            inputs.append({"id": leaf["row_id"], "authority": leaf_authority})
    if inputs and len(inputs) == len(derivation_rows):
        it["derivation"] = {"formula": row["formula"], "inputs": [leaf["id"] for leaf in inputs], "figures": inputs}
    optional = (
        "decimals",
        "share_classes",
        "common_listings",
        "consolidated_treasury",
    )
    cast(dict[str, Any], it).update({key: row[key] for key in optional if row.get(key)})
    what = METRICS[metric] + (f", worked out by code as {row['derived']} (the income statement prints no "
                              "operating income line)," if row.get("derived") else "")  # fmt: skip
    when = {"fiscal_year": "the fiscal year ended", "year_to_date": f"the period from {row['start']} to",
            "quarter": "the quarter (three months) ended", "balance_sheet_date": "the balance sheet date"}[period_type]  # fmt: skip
    unit = (
        "per share"
        if row["unit"] == "USD/shares"
        else UNIT_WORDS.get(row["unit"], row["unit"].replace("/shares", " per share"))
    )
    it["text"] = (
        f"{what} for {when} {end} was {row['value']}"
        + ("" if row["scale"] == "units" else f" {row['scale'][:-1]}")
        + f" {unit}."
    )
    return it


def _peer_rows(
    run: Path, cache: Path, cik: int, filing: FilingSource, bank: bool
) -> tuple[list[dict[str, Any]], FilingSource]:
    """Select comparable annual facts from this accession using the subject's filing reader."""

    url = COMPANY_FACTS.format(cik)
    cached = cache_path(cache, url)
    raw: dict[str, Any] = {"cik": cik, "facts": {}}
    try:
        feed = json.loads(cached.read_bytes())
    except (FileNotFoundError, ValueError):
        feed = {}
    if (
        isinstance(feed, dict)
        and isinstance(feed.get("facts"), dict)
        and str(feed.get("cik", "")).lstrip("0") == str(cik)
    ):
        raw = feed
        _filter_accessions(raw, lambda accession: accession == filing["accession"])

    currency = include_filed_statements(raw, run, cache, cik, filing["filed"], source=filing)
    data = extract(raw, filing["filed"], currency)
    current = filing["period"]
    years = [end for end in data["fiscal_years"] if end <= current][-2:]
    metrics = ["net_interest_income", "noninterest_income", "net_income"] if bank else ["revenue", "operating_income"]
    wanted = [(metric, "fiscal_year", end) for end in years for metric in metrics]
    wanted.extend((metric, "fiscal_year", current) for metric in ("net_income", "diluted_eps"))
    selected = _select_rows(_Rows(data), wanted, years, None, None) if current in years else []
    source = f"sources/sec/peer-facts-{Path(filing['id']).stem}.txt"
    passages = {r["line"] for _, _, r in selected}
    passages.update(leaf["line"] for _, _, r in selected for leaf in r.get("derivation_rows", []))
    text = "\n".join([HEADER, *sorted(passages)]) + "\n"
    if selected:
        (run / source).write_text(text, encoding="utf8")
    figures = []
    for metric, kind, row in selected:
        item = _filled_figure(metric, kind, row, data["currency"], passages, source)
        item["company"] = filing["rival"]
        item["id"] = f"{filing['rival']}.{item['id']}"
        figures.append(dict(item))
    return figures, {
        **filing,
        "id": source,
        "chars": len(text),
        "cik": str(cik),
        "structured": True,
        "title": f"{filing['filer']} annual financial facts, filed {filing['filed']}",
    }


def peer_figures(run: Path, cache: Path, company: dict[str, Any], rivals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read only the annual filing saved for each verified named peer."""
    index = _read_index(run)
    original = [s for s in index if not (s.get("rival") and s.get("structured"))]
    updated = list(original)
    figures = []
    for rival in rivals:
        report = rival["report"]
        cik = int(report["cik"])
        filings = {
            s["url"]: s
            for s in original
            if s.get("rival") == rival["ticker"] == report["ticker"]
            and s.get("form") in (*FORM_10K, "20-F", "40-F")
            and s.get("filed") == report["filed"] <= company["as_of"]
            and s.get("period") == report["period"]
            and s.get("accession")
            and s["accession"] == report.get("accession", s["accession"])
            and s["accession"] not in company.get("excluded_accessions", [])
            and s["url"].startswith(f"https://www.sec.gov/Archives/edgar/data/{cik}/{s['accession'].replace('-', '')}/")
        }
        # A peer observation must originate in its independently identified annual accession and currency.
        if len(filings) == 1 and cik != company["cik"]:
            rows, source = _peer_rows(run, cache, cik, next(iter(filings.values())), company.get("playbook") == "banks")
            figures.extend(rows)
            if rows:
                updated.append(source)
    if updated != index:
        _write_index(run, updated)
    return figures


def apply(
    run_dir: Path, items: list[dict[str, Any]], bank: bool, *, historical_balances: bool = False
) -> dict[str, Any]:
    """Append source-bound filed figures and return the number added and reconstructed operating periods."""
    path = run_dir / ROWS_FILE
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
            and item.get("agent") not in (AGENT, "filing")
            and not item.get("reader_verification")
        ):
            item["incompatible"] = (
                "Primary-issuer figures require a filed observation or verified filing-reader answer."
            )
    years = data["fiscal_years"][-5:]
    interim, prior = data.get("interim_end"), data.get("prior_interim_end")
    latest = interim or years[-1]
    balance_dates = (
        sorted({r["end"] for r in data["rows"] if r["kind"] == "instant"})
        if historical_balances
        else sorted({years[-1], latest})
    )
    wanted = _wanted_periods(bank, years, balance_dates, interim, prior)
    bridge_rows = _credit_bridge_rows(rows, balance_dates, years, bank)
    selected = _select_rows(rows, wanted, data["fiscal_years"], interim, prior)
    revenue_comparatives = [] if bank else _revenue_comparatives(rows, years)
    ids = {it["id"] for it in items}
    filled = 0
    working_capital = [] if bank else _operating_capital_rows(run_dir, rows, years)
    comparatives = [
        (metric, kind, prior)
        for metric, kind, row in selected
        for prior in rows.by[row["tag"], row["kind"], row["end"]]
        if prior.get("accession") and fact_scope(prior) == fact_scope(row) and prior is not row
    ]
    for metric, period_type, row in [*selected, *bridge_rows, *comparatives, *revenue_comparatives, *working_capital]:
        if row["line"] not in lines:
            continue
        it = _filled_figure(metric, period_type, row, currency, lines)
        if it["id"] not in ids:
            items.append(dict(it))
            ids.add(it["id"])
            filled += 1
    derived = sorted(it["period_end"] for it in items if it.get("agent") == AGENT
                     and it.get("structured", {}).get("tag") == DERIVED and it["period_type"] == "fiscal_year")  # fmt: skip
    return {"filled": filled, "derived_operating_income": derived}
