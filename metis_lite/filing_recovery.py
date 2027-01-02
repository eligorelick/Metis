"""Dated evidence from cached filings for reports and the accuracy run."""

from __future__ import annotations

import hashlib
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import date, timedelta
from itertools import chain
from pathlib import Path
from typing import Any

from . import cash_flow, filing_inputs, meaning, scorecard_inputs, sec, share_reconciliation, xbrl_facts
from .figures import METRICS, SCALES, Row
from .filing_types import FILING_CONCEPTS, DatedFact, FilingSource, filed_figure, row_authority
from .meaning import InlineFiling
from .meaning import cell_text as _text
from .reference_data import FILING_REFERENCE, bank_method
from .same_date_claims import _claim, _row_text

TABLE_PREFIX = "sources/sec/dated-table-"
REPORT_BASES: dict[str, str] = FILING_REFERENCE["report_bases"]


SOURCE_FIELDS = ("url", "accession", "filed")
LINEAGE_FIELDS = ("definition", "column", "signed", *SOURCE_FIELDS, "period_start", "period_end", "issuer", "unit", "row", "exponent")  # fmt: skip
# Qualifiers carried from a primary statement cell onto its published figure.
PRIMARY_FIELDS = [*FILING_CONCEPTS["primary_fields"], "is_inflow"]
COMMON_INCOME = "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic"
COMMON_INCOME_LABEL = "net income available to common stockholders"
TAGGED_INCOME = {
    ("us-gaap:InterestIncomeExpenseNet", "net interest income"): "net_interest_income",
    (COMMON_INCOME, COMMON_INCOME_LABEL): "common_income",
}
ANNUAL_CAPTIONS = {metric: (pattern, scale) for metric, (pattern, scale) in FILING_REFERENCE["annual_captions"].items()}


def _provenance(source: Mapping[str, Any]) -> dict[str, Any]:
    return {key: source[key] for key in SOURCE_FIELDS}


def _measure(rows: list[dict[str, Any]], metric: str, definition: str, *, period_type: str = "") -> dict[str, Any]:
    leaf = rows[0]
    currency = leaf["unit"].split("/")[0] if leaf["unit"] != "shares" else ""
    lineage = [{key: row[key] for key in LINEAGE_FIELDS} for row in rows]
    ids = ["filing:" + hashlib.sha256(repr(r).encode()).hexdigest()[:20] for r in lineage]
    return dict(
        id=ids[0], metric=metric, issuer=leaf["issuer"].lstrip("0"), definition=definition,
        period_start=leaf["period_start"], period_end=leaf["period_end"],
        period_type=period_type or ("fiscal_year" if leaf["period_start"] else "balance_sheet_date"),
        value=sum(r["signed"] for r in rows), unit=leaf["unit"], currency=currency, inputs=ids, lineage=lineage,
    )  # fmt: skip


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
    headings = ([c for c in line if c and ending not in c.lower()] for line in lines[:4])
    years = next((row for row in headings if row and all(re.fullmatch(r"(?:19|20)\d\d", c) for c in row)), [])
    if not years or int(years[0]) != period_end.year:
        return []
    out = []
    for line in lines:
        metric = next((m for m, (pattern, _) in ANNUAL_CAPTIONS.items() if re.fullmatch(pattern, line[0].lower())), "")
        if not metric:
            continue
        unit = ANNUAL_CAPTIONS[metric][1]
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
# Some companies file all capital spending under a tag for one kind of purchase. Its printed line then names it all.
_ALL_SPENDING = r"capital (?:expenditures|spending)(?: \((?:including\b.*|\d+\)))?:?$"
_PART_OF_SPENDING = (
    r"(?:capital \w+ expenditures|(?!total\b).*\bspending):?$"  # counts only beside another spending line
)
# A company's own tag for its spending line.
_OWN_SPENDING = re.compile(r"(?!us-gaap:)\S*:PaymentsTo(?:AcquirePropertyPlantAndEquipment|.* .*capital expenditures)")
SPENDING_LINES = {
    "PaymentsToAcquireOtherProductiveAssets": _ALL_SPENDING,
    **dict.fromkeys(("PaymentsForCapitalImprovements", "PaymentsToAcquireMachineryAndEquipment"),
                    _ALL_SPENDING + r"|(?!improvements\b).*\bproperty\b.*\bequipment\b"),
}  # fmt: skip
PRIMARY_TAGS = {
    **dict.fromkeys(xbrl_facts.TAGS["revenue"], "revenue"),
    **dict.fromkeys((*scorecard_inputs.CAPEX_TAGS, INVESTING_SPEND), "capital_expenditures"),
    **{tag: metric for metric in ("dividends_paid", "share_repurchases") for tag in xbrl_facts.TAGS[metric]},
    **FILING_CONCEPTS["primary_tags"],
}


_EXCISE_TAG = re.compile(FILING_CONCEPTS["patterns"]["excise_tag"], re.I)
_EXCISE_ROW = re.compile(r"^(?:less[: ]+)?(?:sales and )?excise (?:tax\w*|dut\w*)\b", re.I)
_AFTER_SALES = set(FILING_REFERENCE["tags_after_sales"])


def _net_sales(
    table: list[ET.Element], groups: list[list[dict[str, Any]]], captions: list[str]
) -> dict[tuple[int, str], dict[str, Any]]:
    """Qualify the revenue cells around an excise deduction, reconciling each dated statement column."""

    def key(f: dict[str, Any]) -> tuple[str, ...]:
        """Identify the comparable context of a signed fact."""
        return f["column"], f["issuer"], f["unit"], f["period_start"], f["period_end"]

    revenue = {i: [r for r in group if PRIMARY_TAGS.get(r["definition"].split(":")[-1]) == "revenue"]
               for i, group in enumerate(groups)}  # fmt: skip
    stop = next((i for i, (caption, group) in enumerate(zip(captions, groups, strict=True))
                 if caption.rstrip(":") in {"operating expenses", "costs and expenses"}
                 or any(r["definition"].split(":")[-1] in _AFTER_SALES for r in group)), len(table))  # fmt: skip
    positions = [i for i in range(stop) if revenue[i]]
    found: dict[tuple[int, str], dict[str, Any]] = {}
    unproven: dict[tuple[int, str], dict[str, Any]] = {}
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
                rounding = sum(map(share_reconciliation.rounding, (sales, excise, row)))
                if math.isclose(
                    sales["signed"] - abs(excise["signed"]), row["signed"], abs_tol=rounding, rel_tol=1e-12
                ):
                    found[after, row["column"]] = dict(
                        gross_sales=sales["signed"], gross_sales_basis=sales["definition"],
                        excise_reconciliation=" / ".join(_text(table[p]) for p in (before, i, after)),
                    )  # fmt: skip
                    resolved.add(context)
        unproven.update({(p, r["column"]): {"unreconciled_excise": True} for p, rows in ((before, gross), (after, net))
                         for r in rows if key(r) not in resolved})  # fmt: skip
    return found | unproven


_EPS_CLASS = re.compile(FILING_CONCEPTS["patterns"]["eps_class"], re.I)


def _class_eps(
    document: meaning.InlineFiling,
    src: FilingSource,
    currency: str,
    listings: list[share_reconciliation.CommonListing],
    fiscal_ends: Iterable[str],
) -> Iterable[dict[str, Any]]:
    facts = meaning.fact_index(r for r in document.dated_facts(src["period"], currency + "/shares")
                              if r["definition"] == "us-gaap:EarningsPerShareDiluted" and _period(r, fiscal_ends))  # fmt: skip
    axis = share_reconciliation.CLASS_AXIS
    named = {r.get("class_member"): r["security_class"] for r in listings}
    provenance = _provenance(src)

    def eps(fact: dict[str, Any], row: str, **qualifiers: Any) -> dict[str, Any]:
        """Measure one diluted EPS fact from its printed row, followed by its class qualifiers."""
        leaf = {**fact, **provenance, "row": row}
        observation = _measure([leaf], "diluted_eps", fact["definition"], period_type=_period(fact, fiscal_ends))
        return dict(observation, **qualifiers, common_listings=listings, decimals=fact.get("decimals"))

    for fact in facts.values():
        dimensions = fact["dimensions"]
        if set(dimensions) == {axis}:
            member = dimensions[axis]
            security_class = named.get(member) or share_reconciliation.class_name(member)
            yield eps(fact, fact["row_text"] or fact["printed"], dimensions=dimensions, security_class=security_class)
    for table in meaning.table_rows(document.root):
        for tr in table:
            label = _EPS_CLASS.search(_text(tr[0])) if len(tr) else None
            if not label or tr.findall(".//{*}table"):
                continue
            security_class = (label[2] or label[3] or label[4]).upper()
            for fact in meaning.row_facts(tr, facts):
                if not fact["dimensions"]:
                    yield eps(fact, _text(tr), security_class=security_class, eps_equivalent=bool(label[1]))


def primary_observations(
    document: meaning.InlineFiling,
    src: FilingSource,
    text: str,
    currency: str,
    *,
    fiscal_ends: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Recover the cover, annual statement cells and interim investing lines from the original filing."""
    cik = str(src.get("cik") or document.facts[0]["issuer"] if document.facts else "")
    provenance = _provenance(src)
    out = []
    form = src["form"].removesuffix("/A")
    listings = share_reconciliation.common_listings(document.root)
    shares = filing_inputs._share_contexts(document.facts, text, src["period"], listings, cover_only=True)
    for r in shares:
        if r["definition"] == filing_inputs.COVER_SHARES and r["period_end"] <= src["filed"]:
            cover = _measure([{**r, **provenance, "row": r["row_text"] or r["printed"], "issuer": cik}],
                             "common_shares_outstanding", r["definition"])  # fmt: skip
            out.append({**cover, **{k: r[k] for k in ("dimensions", "security_class", "share_classes", "consolidated_treasury")},
                        "common_listings": listings})  # fmt: skip
    out.extend(_class_eps(document, src, currency, listings, fiscal_ends))
    annual = form == "10-K"
    if form not in ("10-K", "10-Q"):
        return out
    minimum, maximum = (349, 377) if annual else (1, 348)
    facts = meaning.fact_index(
        r for r in document.dated_facts(src["period"], currency)
        if not r["dimensions"] and r["period_start"]
        and minimum <= xbrl_facts.period_days(r["period_start"], r["period_end"]) <= maximum
    )  # fmt: skip
    for table in meaning.table_rows(document.root):
        names = (n.get("name", "") for row in table for n in row.iterfind(".//{*}nonFraction"))
        tags = {name.split(":")[-1].removesuffix("ContinuingOperations") for name in names}
        recast = "IncomeLossFromDiscontinuedOperationsNetOfTax" in tags
        cash = {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInInvestingActivities"} <= tags
        income = not tags.isdisjoint(FILING_CONCEPTS["per_share_tags"]) and not cash
        excise_statement = income or {"GrossProfit", "OperatingIncomeLoss"} <= tags
        if not (cash or excise_statement or "PaymentsToAcquireProductiveAssets" in tags):
            continue
        captions = [_text(tr[0]).casefold() if len(tr) else "" for tr in table]
        groups = [list(meaning.row_facts(row, facts)) for row in table]
        net_sales = _net_sales(table, groups, captions) if excise_statement else {}
        positions = {(r["definition"].removesuffix("ContinuingOperations"), r["column"]): i
                     for i, group in enumerate(groups) for r in group}  # fmt: skip
        for i, (tr, caption, group) in enumerate(zip(table, captions, groups, strict=True)):
            for r in group:
                basis = r["definition"]
                tag = basis.split(":")[-1]
                metric = PRIMARY_TAGS.get(tag)
                excise = net_sales.get((i, r["column"]), {}) if metric == "revenue" else {}
                start = positions.get(("us-gaap:NetCashProvidedByUsedInOperatingActivities", r["column"]))
                stop = positions.get(("us-gaap:NetCashProvidedByUsedInInvestingActivities", r["column"]))
                investing = start is not None and stop is not None and i < stop and (start < i or stop < start)
                if not cash and basis == "us-gaap:PaymentsToAcquireProductiveAssets":
                    investing = caption.rstrip(":") == "total capital expenditures"
                elif tag in SPENDING_LINES:
                    others = tags & (SPENDING_LINES.keys() | scorecard_inputs.CAPEX_TAGS.keys()) - {tag}
                    named = re.match(SPENDING_LINES[tag], caption) or others and re.match(_PART_OF_SPENDING, caption)
                    if basis != "us-gaap:" + tag or not named:
                        continue
                elif investing and metric is None and _OWN_SPENDING.match(f"{basis} {caption}"):
                    basis, metric = INVESTING_SPEND, "capital_expenditures"
                yearly = income and recast and metric == "operating_income"
                yearly |= cash and metric in ("operating_cash_flow", "dividends_paid", "share_repurchases")
                printed = income and metric == "revenue" or investing and metric == "capital_expenditures"
                wanted = excise or printed or annual and yearly
                if metric and wanted and (period := _period(r, fiscal_ends)):
                    scope = "continuing operations" if recast and (income or excise) else "consolidated"
                    observation = _measure([{**r, **provenance, "row": _text(tr)}], metric, basis, period_type=period)
                    if metric == "capital_expenditures" and cash_flow.is_inflow(table, facts, (start, i, stop), r):
                        observation["is_inflow"] = True
                    out.append(dict(observation, scope=scope, decimals=r["decimals"], **excise))
    return out


def save_report_rows(
    annual: list[dict[str, Any]], source: FilingSource, run: Path, items: list[dict[str, Any]], *, primary: bool = False
) -> None:
    """Save typed filing cells and their source receipt for publication."""
    prefix = "sources/sec/primary-table-" if primary else TABLE_PREFIX
    excerpt: FilingSource = {**source, "id": prefix + source["accession"] + ".txt", "filing_table": True,
                            "structured": True, "title": f"Form {source['form']} filed {source['filed']}, financial statement and reconciliation rows"}  # fmt: skip
    years = sorted({f["period_end"] for f in annual})[-3:]
    recovered: dict[str, Row] = {}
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
        claim: Row = dict(filed_figure(a, ("sec_data.primary_" if primary else "sec_data.table_") + f["id"].split(":")[1], f["period_type"], printed,
                     f"Column {column}. {context}", "code, from the filed table",
                     "Matched the filing row to its dated column and reporting unit",
                     f"{label} at {row['end']} was {printed} {scale} {f['currency']}."))  # fmt: skip
        if primary:
            claim.update({k: f[k] for k in PRIMARY_FIELDS if k in f})
            if basis == INVESTING_SPEND:
                claim["spending_tag"] = leaf["definition"]
            if f["metric"] == "diluted_eps":
                claim["filing_period"] = source["period"]
        recovered[claim["id"]] = claim
    if recovered:
        filing_inputs.save_excerpt(run, excerpt, "\n".join(lines) + "\n")
        items[:] = [*recovered.values(), *(r for r in items if r["id"] not in recovered)]


_GROSS_INTEREST = {"us-gaap:InterestExpense", "us-gaap:InterestExpenseNonoperating"}


def _interest_from_net(filing: InlineFiling, facts: dict[meaning.FactKey, Any]) -> list[DatedFact]:
    net_tag, income_tag = "us-gaap:InterestIncomeExpenseNonoperatingNet", "us-gaap:InvestmentIncomeInterest"
    incomes = {
        (f["period_start"], f["period_end"], f["column"]): (f["signed"], _text(node))
        for node in filing.root.iter() if node.tag.endswith(("}p", "}div", "}tr", "p", "div", "tr"))
        and re.match(r"Included in Interest .*?\bnet was interest income\b", _text(node), re.I)
        for f in meaning.row_facts(node, facts) if f["definition"] == income_tag and not f["dimensions"]
    }  # fmt: skip
    return [
        DatedFact(income - f["signed"], "InvestmentIncomeInterest less InterestIncomeExpenseNonoperatingNet",
                  f["period_end"], f["column"], f"{note} / Net interest income: {f['signed']:g}", start=f["period_start"])
        for f in facts.values() if f["definition"] == net_tag and not f["dimensions"]
        and (pair := incomes.get((f["period_start"], f["period_end"], f["column"])))
        and (income := pair[0]) > f["signed"] and (note := pair[1])
    ]  # fmt: skip


def reported_interest(filing: InlineFiling, source: FilingSource, cik: int, currency: str) -> list[Row]:
    """Use the one consolidated expense that the income statement prints for a period, or work it out from net interest."""
    facts = meaning.fact_index(f for f in filing.dated_facts(source["period"], currency) if f["period_start"])
    gross: dict[tuple[str, str], list[DatedFact]] = defaultdict(list)
    for table in meaning.table_rows(filing.root):
        names = {n.get("name") for row in table for n in row.iterfind(".//{*}nonFraction")}
        income_statement = "us-gaap:IncomeTaxExpenseBenefit" in names and names & {
            "us-gaap:NetIncomeLoss",
            "us-gaap:ProfitLoss",
        }
        for row in filter(len, table):
            if not income_statement or _text(row[0]).casefold() != "interest expense":
                continue
            for f in meaning.row_facts(row, facts):
                name, start, end = f["definition"], f["period_start"], f["period_end"]
                if name in _GROSS_INTEREST and not f["dimensions"]:
                    fact = DatedFact(
                        abs(f["signed"]), name.split(":")[-1], end, f["column"], _row_text(row), start=start
                    )
                    gross[start, end].append(fact)
    candidates = {
        period: claim
        for period, parts in gross.items()
        if len({f.value for f in parts}) == 1
        and (claim := _claim(parts[:1], "statement_interest", source, cik, currency))
    }
    for fact in _interest_from_net(filing, facts):
        if claim := _claim([fact], "statement_interest", source, cik, currency):
            candidates.setdefault((fact.start, fact.date), claim)
    return [
        candidates[min(p for p in candidates if p[1] == end)] for end in dict.fromkeys(day for _, day in candidates)
    ]


def consolidated_pretax(document: InlineFiling, source: FilingSource, cik: int, currency: str) -> Iterator[Row]:
    """Add the filed income tax to consolidated net income when one filing gives both for the same year."""
    tags = (
        "us-gaap:ProfitLoss",
        "us-gaap:IncomeTaxExpenseBenefitContinuingOperationsDiscontinuedOperationsExtraordinaryItems",
    )
    periods: dict[tuple[str, str], dict[str, dict[float, DatedFact]]] = defaultdict(lambda: defaultdict(dict))
    for f in document.dated_facts(source["period"], currency):
        start, end, tag = f["period_start"], f["period_end"], f["definition"]
        if tag not in tags or f["dimensions"] or not 349 <= xbrl_facts.period_days(start, end) <= 379:
            continue
        citation = f["row_text"] or f["printed"]
        periods[start, end][tag][f["signed"]] = DatedFact(f["signed"], tag, end, f["column"], citation, start=start)
    for rows in periods.values():
        parts = [next(iter(rows[tag].values())) for tag in tags if len(rows[tag]) == 1]
        if len(parts) == len(tags) and (claim := _claim(parts, "statement_consolidated_pretax", source, cik, currency)):
            yield claim


def apply_report(run: Path, cache: Path, company: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Bind the latest annual reconciliation and its comparative columns to report evidence."""
    if bank_method(company):
        metrics = {"net_interest_income", "managed_net_interest_income"}
    elif str(company.get("sic")) == "6798":
        metrics = {"common_income", "ffo", "normalized_ffo"}
    else:
        return
    excluded = company.get("excluded_accessions", [])
    for source in filing_inputs.primary_sources(run, company["as_of"], excluded, ("10-K", "10-K/A"))[-1:]:
        facts = extract(run, cache, company["cik"], company.get("reporting_currency", ""), annual_sources=[source])
        save_report_rows(
            [f for f in facts if f["metric"] in metrics and f["period_type"] == "fiscal_year"], source, run, items
        )
