"""Dated evidence from cached filings for reports and the accuracy run."""

from __future__ import annotations

import hashlib
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, timedelta
from itertools import chain
from pathlib import Path
from typing import Any

from . import filing_inputs, meaning, scorecard_inputs, sec, share_reconciliation, xbrl_facts
from .figures import METRICS, SCALES
from .filing_inputs import cell_text as _text
from .filing_types import FilingSource, filed_figure, row_authority
from .research import bank_method

TABLE_PREFIX = "sources/sec/dated-table-"
REPORT_BASES = {
    "capital_expenditures": "Purchases of property and equipment in investing cash flows",
    "net_interest_income": "us-gaap:InterestIncomeExpenseNet",
    "managed_net_interest_income": "Net interest income, managed basis",
    "common_income": "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic",
    "ffo": "FFO available to common stockholders",
    "normalized_ffo": "Normalized FFO available to common stockholders",
}


SOURCE_FIELDS = ("url", "accession", "filed")
LINEAGE_FIELDS = ("definition", "column", "signed", *SOURCE_FIELDS, "period_start", "period_end", "issuer", "unit", "row", "exponent")  # fmt: skip
COMMON_INCOME = "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic"
COMMON_INCOME_LABEL = "net income available to common stockholders"
TAGGED_INCOME = {
    ("us-gaap:InterestIncomeExpenseNet", "net interest income"): "net_interest_income",
    (COMMON_INCOME, COMMON_INCOME_LABEL): "common_income",
}
ANNUAL_CAPTIONS = {
    "managed_net_interest_income": (r"net interest income\W+managed basis", "millions"),
    "ffo": (r"ffo available to common stockholders", "thousands"),
    "normalized_ffo": (r"normalized ffo available to common stockholders", "thousands"),
}


def _provenance(source: Mapping[str, Any]) -> dict[str, Any]:
    return {key: source[key] for key in SOURCE_FIELDS}


def _measure(rows: list[dict[str, Any]], metric: str, definition: str, *, period_type: str = "") -> dict[str, Any]:
    leaf = rows[0]
    currency = leaf["unit"].split("/")[0] if leaf["unit"] != "shares" else ""
    lineage = [{key: row[key] for key in LINEAGE_FIELDS} for row in rows]
    ids = ["filing:" + hashlib.sha256(repr(r).encode()).hexdigest()[:20] for r in lineage]
    return dict(
        id=ids[0],
        metric=metric,
        issuer=leaf["issuer"].lstrip("0"),
        unit=leaf["unit"],
        currency=currency,
        period_start=leaf["period_start"],
        period_end=leaf["period_end"],
        definition=definition,
        value=sum(r["signed"] for r in rows),
        inputs=ids,
        lineage=lineage,
        period_type=period_type or ("fiscal_year" if leaf["period_start"] else "balance_sheet_date"),
    )


def _period(row: dict[str, Any], fiscal_ends: Iterable[str]) -> str:
    start, end = row["period_start"], row["period_end"]
    days = xbrl_facts.period_days(start, end)
    if 349 <= days <= 380:
        return "fiscal_year"
    if xbrl_facts.fiscal_year_to_date(start, end, fiscal_ends):
        return "year_to_date"
    return "quarter" if 70 <= days <= 105 else ""


def _annual_table(
    lines: list[list[str]], anchors: dict[str, int], source: FilingSource, currency: str, cik: int
) -> list[dict[str, Any]]:
    try:
        period_end = date.fromisoformat(source.get("period", ""))
    except ValueError:
        return []
    header = " ".join(" ".join(line) for line in lines[:4]).lower()
    ending = f"ended {period_end:%B} {period_end.day}".lower()
    if not re.search(rf"\byears? {ending}\b", header):
        return []
    years = []
    for line in lines[:4]:
        if years := meaning.annual_years([c for c in line if c and ending not in c.lower()]):
            break
    if not years or int(years[0]) != period_end.year:
        return []
    out = []
    for line in lines:
        match = next(
            (
                (metric, unit)
                for metric, (pattern, unit) in ANNUAL_CAPTIONS.items()
                if re.fullmatch(pattern, line[0].lower())
            ),
            None,
        )
        if not match:
            continue
        metric, unit = match
        exponent = {"millions": 6, "thousands": 3}[unit] if f"in {unit}" in header else None
        if exponent is None and metric == "managed_net_interest_income":
            continue
        amounts = [c for c in line[1:] if re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", c)]
        if len(amounts) != len(years):
            continue
        for i, (year, amount) in enumerate(zip(years, amounts, strict=True)):
            try:
                end = period_end.replace(year=int(year)).isoformat()
                start = (period_end.replace(year=int(year) - 1) + timedelta(days=1)).isoformat()
            except ValueError:
                continue
            local_exponent = anchors.get(end) if exponent is None else exponent
            if local_exponent is None:
                continue
            row = dict(
                issuer=str(cik),
                unit=currency,
                definition=line[0],
                column=f"{end}, column {i + 1}",
                signed=int(amount.replace(",", "")) * 10**local_exponent,
                period_start=start,
                period_end=end,
                exponent=local_exponent,
                row=" ".join(line),
                **_provenance(source),
            )
            out.append(_measure([row], metric, line[0]))
    return out


def _recover_table(
    table: list[ET.Element],
    by_row: list[list[dict[str, Any]]],
    common_income: list[dict[str, Any]],
    src: FilingSource,
    currency: str,
    cik: int,
    fiscal_ends: Iterable[str],
) -> list[dict[str, Any]]:
    # A reconciliation without tagged starting values can still share the scale of the GAAP line
    # if the displayed starting amount agrees with the tagged amount in each dated column.
    cells = [[_text(cell) for cell in row] for row in table]
    lines = [line for line in cells if line]
    starting_row = next((line[1:] for line in lines if (COMMON_INCOME, line[0].lower()) in TAGGED_INCOME), [])
    printed = {c.replace(",", "").strip("$ ") for c in starting_row}
    local = (r for group in by_row for r in group if r["definition"] == COMMON_INCOME and r["unit"] == currency)
    matching = (r for r in common_income if r["printed"].replace(",", "") in printed)
    anchors = {r["period_end"]: r["exponent"] for r in chain(local, matching)}
    got = _annual_table(lines, anchors, src, currency, cik)
    for line, group in zip(cells, by_row, strict=True):
        label = line[0].lower() if line else ""
        for fact in group:
            basis = fact["definition"]
            if (metric := TAGGED_INCOME.get((basis, label))) and (period := _period(fact, fiscal_ends)):
                got.append(_measure([fact], metric, basis, period_type=period))
    return got


def extract(
    run: Path,
    cache: Path,
    cik: int,
    currency: str,
    *,
    annual_sources: Sequence[FilingSource] | None = None,
    extra_observations: Callable[[list[ET.Element], list[list[dict[str, Any]]]], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Return dated statement observations from cached SEC filings for this issuer and currency."""
    if not currency:
        return []
    output: dict[tuple[str, str, str], dict[str, Any]] = {}
    index = sec._read_index(run)
    indexed = index if annual_sources is None else annual_sources
    sources = {s["url"]: s for s in indexed if s.get("accession") and not s.get("rival") and not s.get("filing_table")}
    fiscal_ends = {s["period"] for s in chain(index, sources.values()) if not s.get("rival")
                   and s.get("period") and s.get("form", "").removesuffix("/A") == "10-K"}  # fmt: skip
    for src, filing in filing_inputs.cached_filings(
        run, cache, cik, sorted(sources.values(), key=lambda s: s["filed"])
    ):
        for row in primary_observations(filing, src, "", currency, capex_only=True):
            output[row["definition"], row["period_start"], row["period_end"]] = row
        rows = meaning.fact_index(
            r
            for r in filing.dated_facts(src["period"], currency, currency + "/shares", "shares")
            if not r["dimensions"]
        )
        common_income = [r for r in rows.values() if r["definition"] == COMMON_INCOME and r["unit"] == currency]
        provenance = _provenance(src)
        for table in meaning.table_rows(filing.root):
            by_row = [[{**r, "row": _text(tr), **provenance} for r in meaning.row_facts(tr, rows)] for tr in table]
            got = _recover_table(table, by_row, common_income, src, currency, cik, fiscal_ends)
            if extra_observations:
                got.extend(extra_observations(table, by_row))
            for r in got:
                output[r["metric"], r["period_start"], r["period_end"]] = r
    return list(output.values())


INVESTING_SPEND = "capital spending in filed investing activities"
PRIMARY_TAGS = {
    **dict.fromkeys(xbrl_facts.TAGS["revenue"], "revenue"),
    **dict.fromkeys((*scorecard_inputs.CAPEX_TAGS, "PaymentsToAcquirePropertyAndEquipment"), "capital_expenditures"),
    "OperatingIncomeLoss": "operating_income",
    "EarningsPerShareDiluted": "diluted_eps",
    "NetCashProvidedByUsedInOperatingActivities": "operating_cash_flow",
    "dei:EntityCommonStockSharesOutstanding": "common_shares_outstanding",
    INVESTING_SPEND: "capital_expenditures",
}


_EXCISE_TAG = re.compile(
    r"^(?!.*(?:exclud|except|otherthan).*excise).*(?:excise.*(?:tax|dut)|(?:tax|dut).*excise)", re.I
)
_EXCISE_ROW = re.compile(r"^(?:less[: ]+)?(?:sales and )?excise (?:tax\w*|dut\w*)\b", re.I)
_AFTER_SALES = {
    "CostOfRevenue",
    "CostOfGoodsAndServicesSold",
    "CostOfGoodsSold",
    "OperatingExpenses",
    "GrossProfit",
    "OperatingIncomeLoss",
}


def _net_sales(
    table: list[ET.Element], groups: list[list[dict[str, Any]]], captions: list[str]
) -> tuple[dict[tuple[int, str], tuple[dict[str, Any], str]], set[tuple[int, str]]]:
    """Reconcile tagged revenue surrounding an excise deduction in the same dated statement column."""

    def key(f: dict[str, Any]) -> tuple[str, ...]:
        """Identify the comparable context of a signed fact."""
        return f["column"], f["issuer"], f["unit"], f["period_start"], f["period_end"]

    revenue = {i: [r for r in group if PRIMARY_TAGS.get(r["definition"].split(":")[-1]) == "revenue"]
               for i, group in enumerate(groups)}  # fmt: skip
    stop = next((i for i, (caption, group) in enumerate(zip(captions, groups, strict=True))
                 if caption.rstrip(":") in {"operating expenses", "costs and expenses"}
                 or any(r["definition"].split(":")[-1] in _AFTER_SALES for r in group)), len(table))  # fmt: skip
    positions = [i for i in range(stop) if revenue[i]]
    found = {}
    unproven: set[tuple[int, str]] = set()
    for i, (tr, caption) in enumerate(zip(table[:stop], captions[:stop], strict=True)):
        named = bool(_EXCISE_ROW.search(caption))
        if not named and not any(_EXCISE_TAG.search(n.get("name", "").split(":")[-1])
                                 for n in tr.iterfind(".//{*}nonFraction")):  # fmt: skip
            continue
        before = max((p for p in positions if p < i), default=-1)
        after = next((p for p in positions if p > i), -1)
        if before < 0:
            continue
        gross, net = revenue[before], revenue.get(after, [])
        taxes = [r for r in groups[i] if named or _EXCISE_TAG.search(r["definition"].split(":")[-1])]
        by_key = [{key(r): r for r in rows} for rows in (gross, taxes, net)]
        resolved = set()
        if all(len(rows) == len(index) for rows, index in zip((gross, taxes, net), by_key, strict=True)):
            for row in net:
                context = key(row)
                sales, excise = (index.get(context) for index in by_key[:2])
                if not sales or not excise or not 0 <= row["signed"] <= sales["signed"]:
                    continue
                rounding = sum(map(share_reconciliation._rounding, (sales, excise, row)))
                if math.isclose(
                    sales["signed"] - abs(excise["signed"]), row["signed"], abs_tol=rounding, rel_tol=1e-12
                ):
                    found[after, row["column"]] = sales, " / ".join(_text(table[p]) for p in (before, i, after))
                    resolved.add(context)
        unproven.update((p, r["column"]) for p, rows in ((before, gross), (after, net))
                        for r in rows if key(r) not in resolved)  # fmt: skip
    return found, unproven


_EPS_CLASS = re.compile(
    r"\b(?:per (equivalent )?class ([A-Z]) (?:common )?shares?|per share of class ([A-Z]) common stock)\b"
    r"|^class ([A-Z])(?: common (?:stock|shares?))?$",
    re.I,
)


def _class_eps(
    document: meaning.InlineFiling,
    src: FilingSource,
    currency: str,
    listings: list[share_reconciliation.CommonListing],
    fiscal_ends: Iterable[str],
) -> Iterable[dict[str, Any]]:
    facts = meaning.fact_index(r for r in document.dated_facts(src["period"], currency + "/shares")
                              if r["definition"] == "us-gaap:EarningsPerShareDiluted"
                              and r["unit"] == currency + "/shares" and _period(r, fiscal_ends))  # fmt: skip
    axis = share_reconciliation.CLASS_AXIS
    named = {r.get("class_member"): r["security_class"] for r in listings}
    provenance = _provenance(src)
    for fact in facts.values():
        dimensions = fact["dimensions"]
        if set(dimensions) == {axis}:
            member = dimensions[axis]
            yield dict(
                _measure(
                    [{**fact, **provenance, "row": fact["row_text"] or fact["printed"]}],
                    "diluted_eps",
                    fact["definition"],
                    period_type=_period(fact, fiscal_ends),
                ),
                dimensions=dimensions,
                security_class=named.get(member) or share_reconciliation.class_name(member),
                decimals=fact.get("decimals"),
            )
    for table in meaning.table_rows(document.root):
        for tr in table:
            if tr.findall(".//{*}table"):
                continue
            caption = _text(tr[0]) if len(tr) else ""
            if not (label := _EPS_CLASS.search(caption)):
                continue
            for fact in meaning.row_facts(tr, facts):
                if fact["dimensions"]:
                    continue
                yield dict(
                    _measure(
                        [{**fact, **provenance, "row": _text(tr)}],
                        "diluted_eps",
                        fact["definition"],
                        period_type=_period(fact, fiscal_ends),
                    ),  # fmt: skip
                    security_class=(label[2] or label[3] or label[4]).upper(),
                    eps_equivalent=bool(label[1]),
                    decimals=fact.get("decimals"),
                )


def primary_observations(
    document: meaning.InlineFiling,
    src: FilingSource,
    text: str,
    currency: str,
    *,
    fiscal_ends: Iterable[str] = (),
    capex_only: bool = False,
) -> list[dict[str, Any]]:
    """Recover the cover and primary annual statement cells from the cutoff-eligible original filing."""
    cik = str(src.get("cik") or document.facts[0]["issuer"] if document.facts else "")
    provenance = _provenance(src)
    out = []
    form = src["form"].removesuffix("/A")
    if not capex_only:
        listings = share_reconciliation.common_listings(document.root)
        shares = filing_inputs._share_contexts(document.facts, text, src["period"], listings, cover_only=True)
        for r in shares:
            if r["definition"] == filing_inputs.COVER_SHARES and r["period_end"] <= src["filed"]:
                cover = _measure([{**r, **provenance, "row": r["row_text"] or r["printed"], "issuer": cik}],
                                 "common_shares_outstanding", r["definition"])  # fmt: skip
                out.append({**cover, **{k: r[k] for k in ("dimensions", "security_class", "share_classes", "consolidated_treasury")},
                            "common_listings": listings})  # fmt: skip
        out.extend(_class_eps(document, src, currency, listings, fiscal_ends))
    if form not in {"10-K", "10-Q"}:
        return out
    annual = form == "10-K"
    if capex_only and not annual:
        return out
    minimum, maximum = (349, 377) if annual else (1, 348)
    facts = meaning.fact_index(
        r for r in document.dated_facts(src["period"], currency)
        if not r["dimensions"] and r["period_start"]
        and minimum <= xbrl_facts.period_days(r["period_start"], r["period_end"]) <= maximum
    )  # fmt: skip
    for table in meaning.table_rows(document.root):
        tags = {n.get("name", "").split(":")[-1] for row in table for n in row.iterfind(".//{*}nonFraction")}
        recast = "IncomeLossFromDiscontinuedOperationsNetOfTax" in tags
        cash = {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInInvestingActivities"} <= tags
        if capex_only and not cash:
            continue
        income = bool({"EarningsPerShareBasic", "EarningsPerShareDiluted"} & tags) and not cash
        excise_statement = not capex_only and (income or {"GrossProfit", "OperatingIncomeLoss"} <= tags)
        if not (annual or excise_statement):
            continue
        captions = [_text(tr[0]).casefold() if len(tr) else "" for tr in table]
        groups = [list(meaning.row_facts(row, facts)) for row in table]
        adjusted, unproven = _net_sales(table, groups, captions) if excise_statement else ({}, set())

        positions = {
            tag: next((i for i, group in enumerate(groups) if any(r["definition"].endswith(":" + tag) for r in group)), len(groups))
            for tag in ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInInvestingActivities")
        }  # fmt: skip
        stop = positions["NetCashProvidedByUsedInInvestingActivities"]
        start = positions["NetCashProvidedByUsedInOperatingActivities"] + 1
        if start > stop:
            start = 0
        for i, (tr, group) in enumerate(zip(table, groups, strict=True)):
            investing = cash and start <= i < stop
            caption = captions[i]
            for r in group:
                basis = r["definition"]
                tag = basis.split(":")[-1]
                metric = PRIMARY_TAGS.get(tag)
                key = i, r["column"]
                if metric == "revenue" and (key in adjusted or key in unproven):
                    period = "fiscal_year" if annual else _period(r, fiscal_ends)
                    if period:
                        observation = _measure(
                            [{**r, **provenance, "row": _text(tr)}], "revenue", basis, period_type=period
                        )
                        observation["scope"] = "continuing operations" if recast else "consolidated"
                        if key in unproven:
                            observation["unreconciled_excise"] = True
                        else:
                            gross, passage = adjusted[key]
                            observation.update(gross_sales=gross["signed"], gross_sales_basis=gross["definition"],
                                               excise_reconciliation=passage)  # fmt: skip
                        out.append(observation)
                    continue
                if not annual:
                    continue
                if investing and metric is None and tag.startswith("PaymentsTo") and "capital expenditures" in caption:
                    basis, metric = INVESTING_SPEND, "capital_expenditures"
                if investing and metric == "capital_expenditures" or not capex_only and (income and (metric == "revenue" or recast and metric == "operating_income") or cash and metric == "operating_cash_flow"):  # fmt: skip
                    observation = _measure(
                        [{**r, **provenance, "row": _text(tr)}], metric, basis, period_type="fiscal_year"
                    )
                    out.append(
                        dict(observation, scope="continuing operations" if income and recast else "consolidated")
                    )
    return out


def save_report_rows(
    annual: list[dict[str, Any]], source: FilingSource, run: Path, items: list[dict[str, Any]], *, primary: bool = False
) -> None:
    """Save typed filing cells and their source receipt for publication."""
    prefix = "sources/sec/primary-table-" if primary else TABLE_PREFIX
    excerpt: FilingSource = {**source, "id": prefix + source["accession"] + ".txt", "filing_table": True,
                            "structured": True, "title": f"Form {source['form']} filed {source['filed']}, financial statement and reconciliation rows"}  # fmt: skip
    years = sorted({f["period_end"] for f in annual})[-3:]
    recovered = []
    lines: list[str] = []
    for f in annual:
        if not primary and f["period_end"] not in years:
            continue
        leaf = f["lineage"][0]
        basis = f["definition"] if primary or f["metric"] == "capital_expenditures" else REPORT_BASES[f["metric"]]
        label = METRICS[f["metric"]]
        if primary and f["metric"] == "diluted_eps":
            label += f" (Class {f['security_class']})"
        factor = 10 ** leaf["exponent"]
        scale = next((k for k, size in SCALES.items() if size == factor), "")
        if not scale:
            continue
        printed, _ = xbrl_facts.value_text(f["value"] / factor, f["unit"] + "/shares")
        column = leaf["column"]
        row = dict(kind=xbrl_facts._kind(xbrl_facts.period_days(f["period_start"], f["period_end"])), start=f["period_start"], end=f["period_end"],
                   value=printed, unit=f["unit"], scale=scale, dimensions=f.get("dimensions"), security_class=f.get("security_class"),
                   issuer=f["issuer"], val=f["value"], column=column, **_provenance(source))  # fmt: skip
        filing = f"{source['form']} filed {source['filed']} {source['accession']} | Column {column}"
        passage = row["line"] = xbrl_facts._line(label, basis, row, filing)
        if not (a := row_authority(row, f["metric"], excerpt["id"], basis=basis)):
            continue
        context = "Filing row: " + f.get("excise_reconciliation", leaf["row"])
        lines.extend((passage, context))
        claim = dict(filed_figure(a, ("sec_data.primary_" if primary else "sec_data.table_") + f["id"].split(":")[1], f["period_type"], printed,
                     f"Column {column}. {context}", "code, from the filed table",
                     "Matched the filing row to its dated column and reporting unit",
                     f"{label} at {row['end']} was {printed} {scale} {f['currency']}."))  # fmt: skip
        if primary:
            claim.update(
                {
                    k: f[k]
                    for k in (
                        "scope",
                        "share_classes",
                        "common_listings",
                        "gross_sales",
                        "gross_sales_basis",
                        "unreconciled_excise",
                        "decimals",
                        "eps_equivalent",
                        "consolidated_treasury",
                    )
                    if k in f
                }
            )
            if f["metric"] == "diluted_eps":
                claim["filing_period"] = source["period"]
        recovered.append(claim)
    if recovered:
        filing_inputs.save_excerpt(run, excerpt, "\n".join(lines) + "\n")
        by_id = {r["id"]: r for r in recovered}
        items[:] = [*by_id.values(), *(r for r in items if r["id"] not in by_id)]


def apply_report(run: Path, cache: Path, company: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Bind the latest annual reconciliation and its comparative columns to report evidence."""
    if bank_method(company):
        metrics = {"net_interest_income", "managed_net_interest_income"}
    elif str(company.get("sic")) == "6798":
        metrics = {"common_income", "ffo", "normalized_ffo"}
    else:
        return
    sources = filing_inputs.primary_sources(
        run, company["as_of"], company.get("excluded_accessions", []), ("10-K", "10-K/A")
    )[::-1]
    for source in sources[:1]:
        facts = extract(run, cache, company["cik"], company.get("reporting_currency", ""), annual_sources=[source])
        save_report_rows(
            [f for f in facts if f["metric"] in metrics and f["period_type"] == "fiscal_year"], source, run, items
        )
