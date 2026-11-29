"""Read and normalize dated observations from SEC company and inline XBRL facts."""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import math
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from functools import cache
from typing import Any

from . import share_reconciliation
from .figures import (
    MAGNITUDES,
    METRICS,
    cik,
    one_year_apart,
)

AGENT = "sec_data"  # the "agent" named on figures code read from the structured data
SOURCE_ID = "sources/sec/structured-data.txt"
ROWS_FILE = "structured.json"
CHECKER = "code, from the SEC's structured data"
HEADER = "Measure | SEC data tag | Period | Value | Unit | Filing"
DERIVED = "derived by code"

# For each metric, the SEC data tags that can hold it, most usual first. A figure is filled from the tag that
# already matched the agents' figures for that metric, so a filled series stays on the company's own line.
TAGS: dict[str, list[str]] = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "income_tax_expense": ["IncomeTaxExpenseBenefit"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "diluted_eps": ["EarningsPerShareDiluted"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    "depreciation_amortization": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                                  "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capital_expenditures": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "cash_and_equivalents": ["CashAndCashEquivalentsAtCarryingValue"],
    "short_term_investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                               "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "DebtSecuritiesCurrent"],
    "long_term_debt_total":["LongTermDebt"],
    "current_borrowings": ["DebtCurrent"],
    "common_shares_outstanding": ["CommonStockSharesOutstanding", "dei:EntityCommonStockSharesOutstanding"],
    "long_term_debt": ["LongTermDebtNoncurrent"],
    "current_debt": ["LongTermDebtCurrent"],
    "total_equity": ["StockholdersEquity"],
    "preferred_equity": ["PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount",
                         "PreferredStockValue", "PreferredStockValueOutstanding"],
    "cash_taxes": ["IncomeTaxesPaidNet"],
    "working_capital_investment": ["IncreaseDecreaseInOperatingCapital"],
    "common_income": ["NetIncomeLossAvailableToCommonStockholdersBasic"],
    "diluted_common_income": ["NetIncomeLossAvailableToCommonStockholdersDiluted"],
    "net_interest_income": ["InterestIncomeExpenseNet"],
    "noninterest_income": ["NoninterestIncome"],
    "noninterest_expense": ["NoninterestExpense"],
    "provision_for_credit_losses": ["ProvisionForLoanLeaseAndOtherLosses", "ProvisionForCreditLosses",
                                    "ProvisionForLoanAndLeaseLosses"],
    "total_loans": ["LoansAndLeasesReceivableNetOfDeferredIncome", "LoansAndLeasesReceivableGrossCarryingAmount",
                    "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss"],
    "total_deposits": ["Deposits"],
    "total_assets": ["Assets"],
    "interest_expense": ["InterestExpenseNonoperating", "InterestExpense", "InterestExpenseDebt"],
    "statement_cash_interest": ["InterestPaidNet"],
    "stock_based_compensation": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "dividends_paid": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"],
    "share_repurchases": ["PaymentsForRepurchaseOfCommonStock"],
    "common_stock_issuance": ["ProceedsFromIssuanceOfCommonStock"],
}  # fmt: skip
TAGS.update(
    {
        "consolidated_profit": ["ProfitLoss", "ifrs-full:ProfitLoss"],
        "cash_investments_total": ["CashCashEquivalentsAndShortTermInvestments"],
        "finance_lease_total": ["FinanceLeaseLiability"],
        "operating_lease_total": ["OperatingLeaseLiability"],
        "short_borrowings": ["ShortTermBorrowings"],
        "minority_interest": ["MinorityInterest", "NonredeemableNoncontrollingInterest"],
        "long_term_investments": ["LongTermInvestments", "EquityMethodInvestments"],
        "convertible_debt": ["ConvertibleDebt", "ConvertibleDebtCurrent", "ConvertibleDebtNoncurrent"],
        "pension_claim": ["DefinedBenefitPlanNoncurrentLiabilities"],
        "redeemable_minority": ["TemporaryEquityCarryingAmount"],
        "property_sale_gains": ["GainLossOnSaleOfProperties"],
        "property_impairment": ["ImpairmentOfRealEstate"],
    }
)
for _type in ("finance", "operating"):
    for _term in ("current", "noncurrent"):
        TAGS[f"{_type}_lease_{_term}"] = [f"{_type.title()}LeaseLiability{_term.title()}"]
TAGS["revenue"].insert(1, "RegulatedAndUnregulatedOperatingRevenue")
TAGS["total_assets"].append("ifrs-full:Assets")

# These are the signed taxonomy terms of a complete, independently checked cash-flow section.
OPERATING_CAPITAL_COMPONENTS = {
    "inventory_cash_flow_change": ("IncreaseDecreaseInInventories", "Merchandise inventories", -1),
    "payables_cash_flow_change": ("IncreaseDecreaseInAccountsPayable", "Accounts payable", 1),
    "other_operating_capital_change": (
        "IncreaseDecreaseInOtherOperatingCapitalNet", "Other operating assets and liabilities, net", -1
    ),
}  # fmt: skip
TAGS.update({metric: [tag] for metric, (tag, _, _) in OPERATING_CAPITAL_COMPONENTS.items()})
TAGS["cash_taxes_paid"] = ["IncomeTaxesPaid"]

IFRS_TAGS = {
    "revenue": ["Revenue", "RevenueFromContractsWithCustomers"],
    "net_income": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["ProfitLossFromOperatingActivities"],
    "pretax_income": ["ProfitLossBeforeTax"],
    "income_tax_expense": ["IncomeTaxExpenseContinuingOperations"],
    "diluted_eps": ["DilutedEarningsLossPerShare"],
    "diluted_shares": ["AdjustedWeightedAverageShares"],
    "operating_cash_flow": ["CashFlowsFromUsedInOperatingActivities"],
    "capital_expenditures": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    "cash_and_equivalents": ["CashAndCashEquivalents"],
    "total_equity": ["EquityAttributableToOwnersOfParent"],
    "depreciation_amortization": ["DepreciationAndAmortisationExpense"],
}
for _metric, _tags in IFRS_TAGS.items():
    TAGS[_metric].extend("ifrs-full:" + tag for tag in _tags)

ANNUAL_TAX_TAGS = {
    tag for metric in ("cash_taxes", "cash_taxes_paid", "pretax_income", "income_tax_expense") for tag in TAGS[metric]
}


US_STATEMENTS = {"10-K", "10-Q"}
FOREIGN_ANNUALS = {"20-F", "40-F"}
FOREIGN_STATEMENTS = FOREIGN_ANNUALS | {"6-K"}


def _annual_form(records: Iterable[Mapping[str, Any]]) -> str:
    dated = ((r.get("filed", ""), str(r.get("form", "")).removesuffix("/A")) for r in records)
    return max(((day, form) for day, form in dated if form in FOREIGN_ANNUALS | {"10-K"}), default=("", ""))[1]


def earnings_filing(source: Mapping[str, Any], cik: str) -> bool:
    """Bind Item 2.02 from the saved SEC index to the issuer and accession, including older index titles."""
    accession = source.get("accession", "")
    if source.get("form", "").removesuffix("/A") != "8-K" or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return False
    title = re.match(
        r"^(?:Current report \(8-K\)|Amended current report \(8-K/A\)) filed [\d-]+ \(items ([0-9., ]+)\)",
        source.get("title", ""),
        re.I,
    )
    items = source.get("items") or (title[1] if title else "")
    if not items:
        # Legacy frozen inventories retained the primary text but omitted the SEC items field.
        content = source.get("content", "")
        if re.search(r"^FORM 8-K(?:/A)?[ \t]*$", content[:2500], re.I | re.M) and re.search(
            r"^Item 2\.02[.| \t]*\s*Results of Operations and Financial Condition[. \t]*$", content, re.I | re.M
        ):
            items = "2.02"
    return "2.02" in re.split(r"[,\s]+", items) and bool(
        re.fullmatch(
            rf"https://www\.sec\.gov/Archives/edgar/data/0*{re.escape(cik.lstrip('0'))}/{accession.replace('-', '')}/[^/?#]+",
            source.get("url", ""),
            re.I,
        )
    )


def statement_policy(sources: Iterable[Mapping[str, Any]], cik: str) -> dict[str, Any]:
    """Derive the filing family and eligible earnings accessions from dated issuer metadata."""
    records = list(sources)
    annual = _annual_form(records)
    return {
        **({"foreign_research": annual in FOREIGN_ANNUALS} if annual else {}),
        "earnings_index": [s for s in records if not s.get("rival") and earnings_filing(s, cik)],
    }


def statement_source(policy: dict[str, Any], row: Mapping[str, Any]) -> bool:
    """Apply the filing family and indexed earnings-accession boundary to a dated fact or document."""
    form = row.get("form", "")
    if policy.get("foreign_research"):
        return form.removesuffix("/A") in FOREIGN_STATEMENTS
    if form.removesuffix("/A") != "8-K":
        return form.removesuffix("/A") in US_STATEMENTS
    accession = row.get("accn", row.get("accession"))
    return any(
        s["accession"] == accession and s["form"] == form and s["filed"] == row.get("filed")
        for s in policy.get("earnings_index", ())
    )


def filed_statement(
    authority: Mapping[str, Any],
    source: Mapping[str, Any],
    foreign: bool,
    index: Iterable[Mapping[str, Any]] | None = None,
) -> bool:
    """Rebind the form behind archived statement citations to the same source policy as extraction."""
    form = source.get("form", "")
    if authority.get("source") == SOURCE_ID:
        fields = authority.get("passage", "").split(" | ")
        form = fields[5].partition(" filed ")[0] if len(fields) == 6 else ""
    policy: dict[str, Any] = {"foreign_research": foreign}
    if form.removesuffix("/A") == "8-K" and not foreign:
        policy["earnings_index"] = [
            s for s in (index or [source]) if not s.get("rival") and earnings_filing(s, str(authority["cik"]))
        ]
    return statement_source(policy, {**authority, "form": form})


def _reporting_basis(raw: dict[str, Any], as_of: str) -> tuple[bool, str]:
    """Determine the reporting family and currency from dated annual statement anchors."""
    annual = [
        (r, u)
        for tag in [*TAGS["revenue"], *TAGS["net_interest_income"], *TAGS["net_income"]]
        for u, values in fact_units(raw, tag).items()
        if re.fullmatch("[A-Z]{3}", u)
        for r in values
        if dated_fact(r, as_of) and 350 <= period_days(r.get("start", ""), r["end"]) <= 380
    ]

    foreign = raw.get("foreign_research")
    if foreign is None:
        foreign = _annual_form(r for r, _ in annual) in FOREIGN_ANNUALS
    policy = {**raw, "foreign_research": foreign}
    observed = [(r["end"], u) for r, u in annual if statement_source(policy, r)]
    latest = max((end for end, _ in observed), default="")
    units = {u for end, u in observed if end == latest}
    return foreign, units.pop() if len(units) == 1 else ""


CONFIRM_ONLY = {"total_loans"}  # filers tag loans gross or net of allowances: confirmed, never filled
# Lines used only to work out operating income where the income statement prints none.
HELPERS = {
    "PreferredStockSharesOutstanding":"Preferred shares outstanding",
    "Liabilities": "Total liabilities",
    "AccountsPayableCurrent": "Trade accounts payable",
    "EmployeeRelatedLiabilitiesCurrent": "Current employee liabilities",
    "ContractWithCustomerLiabilityCurrent": "Current deferred customer revenue",
    "DeferredCompensationLiabilityClassifiedNoncurrent": "Noncurrent deferred compensation",
    "DeferredIncomeTaxLiabilitiesNet": "Net deferred tax liabilities",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": "Consolidated equity",
    "ifrs-full:Equity": "Consolidated equity",
    "ifrs-full:Liabilities": "Total liabilities",
    "OperatingExpenses": "Operating expenses",
    "SellingGeneralAndAdministrativeExpense": "Selling, general and administrative expense",
    "ResearchAndDevelopmentExpense": "Research and development expense",
    "NonoperatingIncomeExpense": "Non-operating income (expense)",
    "InterestIncomeExpenseNonoperatingNet": "Interest income (expense), net",
    "InvestmentIncomeInterest": "Interest income",
    "OtherNonoperatingIncomeExpense": "Other non-operating income (expense)",
}  # fmt: skip
YEARS_KEPT = 6
FLOWS = ["diluted_common_income", "revenue", "gross_profit", "operating_income", "pretax_income", "income_tax_expense", "net_income",
         "diluted_eps", "diluted_shares", "depreciation_amortization", "operating_cash_flow", "capital_expenditures",
         "interest_expense", "stock_based_compensation", "dividends_paid", "share_repurchases"]  # fmt: skip
FLOWS_BANK = ["common_income", "net_interest_income", "noninterest_income", "noninterest_expense", "provision_for_credit_losses",
              "pretax_income", "income_tax_expense", "net_income", "diluted_eps", "diluted_shares",
              "stock_based_compensation", "dividends_paid", "share_repurchases", "common_stock_issuance"]  # fmt: skip
PART_YEAR = ["interest_expense","pretax_income","income_tax_expense","revenue", "operating_income", "net_income", "diluted_eps", "depreciation_amortization",
             "operating_cash_flow", "capital_expenditures"]  # fmt: skip
PART_YEAR_BANK = ["net_interest_income", "noninterest_income", "net_income", "diluted_eps"]
UNIT_WORDS = {"USD": "US dollars", "USD/shares": "US dollars per share", "shares": "shares"}


def fact_units(raw: dict[str, Any], tag: str) -> dict[str, list[dict[str, Any]]]:
    """Read Company Facts units for a qualified or US GAAP tag."""
    ns, _, name = tag.rpartition(":")
    return raw.get("facts", {}).get(ns or "us-gaap", {}).get(name, {}).get("units", {})


def dated_fact(row: Mapping[str, Any], cutoff: str) -> bool:
    """Check that the issuer filed the observed period by the cutoff date."""
    return bool(row.get("end") and row["end"] <= row.get("filed", "") <= cutoff)


def period_days(start: str, end: str) -> int:
    """Elapsed days between filing dates. Instant observations have no start date."""
    return (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days if start else 0


def _kind(days: int) -> str:
    """A point in time, a fiscal year (52 or 53 weeks count), or part of a year (a quarter or a year to date)."""
    if days == 0:
        return "instant"
    return "fiscal_year" if 350 <= days <= 380 else "part_year" if days < 350 else ""


def fiscal_year_to_date(start: str, end: str, fiscal_ends: Iterable[str]) -> bool:
    """Require a filed fiscal close immediately before the interim start."""
    previous = max((day for day in fiscal_ends if day < end), default="")
    return bool(previous and start == (dt.date.fromisoformat(previous) + dt.timedelta(days=1)).isoformat()
                and 0 < period_days(start, end) < 349)  # fmt: skip


def value_text(val: float, unit: str) -> tuple[str, str]:
    """Return the filing-style printed value and scale for an amount and unit."""

    def signed(digits: str) -> str:
        """Add the original value sign to formatted digits."""
        return f"({digits})" if val < 0 else digits

    if not unit.endswith("/shares") and val == int(val):
        for scale, size in (("millions", 1_000_000), ("thousands", 1_000)):
            if val and int(val) % size == 0:
                return signed(f"{abs(int(val)) // size:,}"), scale
        return signed(f"{abs(int(val)):,}"), "units"
    digits = format(Decimal(str(abs(val))), ",f")
    return signed(digits.rstrip("0").rstrip(".") if "." in digits else digits), "units"


def _line(label: str, tag: str, row: dict[str, Any], filing: str) -> str:
    kind = row["kind"]
    period = (f"at {row['end']}" if kind == "instant" else f"fiscal year ended {row['end']} ({row['start']} to "
              f"{row['end']})" if kind == "fiscal_year" else f"{row['start']} to {row['end']}")  # fmt: skip
    unit = UNIT_WORDS.get(row["unit"], row["unit"].replace("/shares", " per share")) + (
        "" if row["scale"] == "units" else f", in {row['scale']}"
    )
    return " | ".join([label, tag, period, row["value"], unit, filing])


def fact_scope(row: dict[str, Any]) -> tuple[Any, ...]:
    """Identify a filed series before comparing dates or amounts."""
    return (
        row.get("issuer", ""),
        row.get("unit", ""),
        row.get("start", ""),
        row["end"],
        row.get("security_class", ""),
        tuple(sorted((row.get("dimensions") or {}).items())),
        tuple(sorted(row.get("share_classes", []))),
    )


def _tag_periods(data: dict[str, Any], tag: str, as_of: str, unit: str) -> Iterable[list[dict[str, Any]]]:
    """Group eligible vintages once, preferring a typed filing cell to its duplicate feed value."""
    candidates = [r for r in fact_units(data, tag).get(unit, []) if dated_fact(r, as_of) and statement_source(data, r)]
    inline_dates = {r["end"] for r in candidates if r.get("column")}
    periods: dict[tuple[Any, ...], dict[tuple[Any, ...], dict[str, Any]]] = {}
    for r in sorted(candidates, key=lambda r: bool(r.get("column"))):
        start, end, filed = r.get("start", ""), r.get("end", ""), r.get("filed", "")
        if not isinstance(r.get("val"), int | float) or not math.isfinite(r["val"]) or (start and start >= end):
            continue
        if (
            tag == "CommonStockSharesOutstanding"
            and end in inline_dates
            or tag == "dei:EntityCommonStockSharesOutstanding"
        ) and not r.get("column"):
            continue
        days = period_days(start, end)
        if kind := _kind(days):
            record = dict(r, tag=tag, start=start, days=days, kind=kind, unit=unit, accession=r.get("accn", ""))
            periods.setdefault(fact_scope(record), {})[filed, record["accession"], r["val"]] = record
    for records in periods.values():
        yield list(records.values())


def _share_derivation(row: dict[str, Any]) -> None:
    components = row.get("share_components")
    if not components:
        return
    leaves = []
    for fact in components:
        tag = fact["definition"]
        value, scale = value_text(fact["signed"], "shares")
        leaf = {
            **{key: row[key] for key in ("start", "end", "kind", "unit", "issuer", "accession", "filed")},
            "tag": tag,
            "val": fact["signed"],
            "value": value,
            "scale": scale,
            "row_id": row["row_id"] + "." + tag.split(":")[-1],
            "dimensions": fact["dimensions"],
            "column": fact["column"],
        }
        filing = f"{row['form']} filed {row['filed']} {row['accession']} ? context {fact['column']}"
        if fact["row_text"]:
            filing += " ? " + " ".join(fact["row_text"].split()).replace("|", "/")
        leaf["line"] = _line("Common share component", tag, leaf, filing)
        leaves.append(leaf)
    formula = share_reconciliation.SUBTRACTIONS[leaves[1]["tag"].split(":")[-1]]
    row["derivation_rows"] = leaves
    row["formula"] = formula
    row["line"] = _line(
        f"Common shares worked out as {formula}",
        "us-gaap:" + row["tag"],
        row,
        f"{row['form']} filed {row['filed']} {row['accession']}",
    )


def statement_unit(metric: str, currency: str) -> str:
    """Return the dimension used to read, request and validate a statement metric."""
    if metric in {"diluted_shares", "common_shares_outstanding", "preferred_shares"}:
        return "shares"
    if metric in {"reported_roe", "cet1_ratio", "cet1_minimum"}:
        return "percent"
    return f"{currency}/shares" if currency and metric == "diluted_eps" else currency


@cache
def statement_concepts() -> dict[str, tuple[str, str]]:
    """Tag to revision metric and printed label, in the order of the filed statement."""
    from .scorecard_inputs import BORROWING_TAGS, CAPEX_TAGS, CAPITAL_TAGS, CREDIT_TAGS, DECLARED_DIVIDEND_TAGS

    concepts: dict[str, tuple[str, str]] = {}
    for metric, tags in TAGS.items():
        for tag in tags:
            concepts.setdefault(tag, (metric, METRICS[metric]))
    for tag, (metric, label) in {
        **CAPITAL_TAGS,
        **CREDIT_TAGS,
        **DECLARED_DIVIDEND_TAGS,
        **BORROWING_TAGS,
        **CAPEX_TAGS,
    }.items():
        concepts[tag] = metric, concepts.get(tag, ("", label))[1]
    for tag, label in HELPERS.items():
        concepts[tag] = concepts.get(tag, ("", ""))[0], label
    return concepts


@cache
def paired_statement_tags() -> dict[str, tuple[str, ...]]:
    """Give the reader exact concepts for the same measure, with total lines first."""
    groups = {metric: tuple(tags) for metric, tags in TAGS.items()}
    groups.update(
        net_income=("NetIncomeLoss", "ifrs-full:ProfitLossAttributableToOwnersOfParent"),
        consolidated_profit=("ProfitLoss", "ifrs-full:ProfitLoss"),
        operating_expenses=("OperatingExpenses",),
        consolidated_equity=(
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "ifrs-full:Equity",
        ),
        total_liabilities=("Liabilities", "ifrs-full:Liabilities"),
        gross_loans=(
            "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss",
            "LoansAndLeasesReceivableGrossCarryingAmount",
        ),
        net_chargeoffs=("FinancingReceivableExcludingAccruedInterestAllowanceForCreditLossWriteoffAfterRecovery",),
        common_cash_dividends_declared=("DividendsCommonStockCash",),
    )
    return {
        metric: tuple(dict.fromkeys(tag if ":" in tag else f"us-gaap:{tag}" for tag in tags))
        for metric, tags in groups.items()
    }


def paired_votes(request: dict[str, Any], facts: Iterable[dict[str, Any]]) -> list[tuple[Decimal, Decimal]]:
    """Return comparable numeric tags from the selected filing, regardless of printed coordinates."""
    metric = request["metric"]
    tags = paired_statement_tags().get(metric, ())
    candidates: dict[str, set[tuple[Decimal, Decimal]]] = {}
    for row in facts:
        tag = row["tag"]
        if tag not in tags or row["dimensions"] or any(row[k] != request[k] for k in ("start", "end", "unit")):
            continue
        if cik(row["cik"]) != request["cik"]:
            continue
        value = Decimal(row["value"])
        # Inline decoding serializes the scaled number with the filing's original decimal places.
        step = Decimal(1).scaleb(int(value.as_tuple().exponent))
        if row["scale"] > 0:
            token = row["text"]
            decimals = len(token.rsplit(".", 1)[-1]) if "." in token else 0
            if "num-comma-decimal" in row.get("format", ""):
                decimals = len(token.rsplit(",", 1)[-1]) if "," in token else 0
            step = Decimal(1).scaleb(row["scale"] - decimals)
        if metric in MAGNITUDES or metric == "statement_cash_interest":
            value = abs(value)
        candidates.setdefault(tag, set()).add((value, step))
    return next((sorted(candidates[tag], key=lambda row: (row[1], row[0])) for tag in tags if tag in candidates), [])


def paired_snapshot_facts(snapshot: dict[str, Any], accession: str) -> Iterable[dict[str, Any]]:
    """Use the typed SEC snapshot when the selected document has no comparable inline fact."""
    canonical_accession = accession.replace("-", "")
    for row in [*snapshot.get("rows", []), *snapshot.get("scorecard_revisions", [])]:
        if row.get("accession", "").replace("-", "") != canonical_accession or row.get("security_class"):
            continue
        tag = row["tag"]
        if ":" not in tag:
            tag = f"us-gaap:{tag}"
        if tag == f"us-gaap:{DERIVED}" or "val" not in row:
            continue
        yield {
            "tag": tag,
            "cik": row.get("issuer", ""),
            "start": row.get("start") or "",
            "end": row["end"],
            "unit": row["unit"],
            "value": str(row["val"]),
            "scale": row.get("exponent", 0),
            "text": row.get("printed", ""),
            "dimensions": row.get("dimensions", {}),
        }


def _fact_rows(data: dict[str, Any], as_of: str, currency: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    revisions: list[dict[str, Any]] = []
    for tag, (metric, _) in statement_concepts().items():
        unit = "shares" if tag == "PreferredStockSharesOutstanding" else statement_unit(metric, currency)
        for peers in _tag_periods(data, tag, as_of, unit):
            peers = [r for r in peers if r["accession"]] or peers
            latest = max(r["filed"] for r in peers)
            rows.extend(r for r in peers if r["filed"] == latest)
            if metric and len({r["val"] for r in peers}) > 1:
                revisions.extend(
                    dict(r, scorecard_revision_metric=metric) for r in peers if r["filed"] < latest and r["accession"]
                )
    # Depreciation alone is not depreciation and amortization when amortization is filed separately.
    amortized = {(r.get("start"), r["end"]) for r in fact_units(data, "AmortizationOfIntangibleAssets").get(currency, [])
                 if r.get("val") and dated_fact(r, as_of)}  # fmt: skip
    return [r for r in rows if r["tag"] != "Depreciation" or (r["start"], r["end"]) not in amortized], revisions


def _identify_rows(data: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    for r in rows:
        r["issuer"] = str(data.get("cik", data.get("entityName", "")))
        identity = (
            r["issuer"],
            r["tag"],
            r["start"],
            r["end"],
            r["accession"],
            r.get("security_class"),
            r["unit"],
            r["val"],
        )
        r["row_id"] = "sec_data.fact_" + hashlib.sha256(repr(identity).encode()).hexdigest()[:20]
        r["value"], r["scale"] = value_text(r["val"], r["unit"])
        r["line"] = _line(
            statement_concepts()[r["tag"]][1],
            r["tag"] if ":" in r["tag"] else "us-gaap:" + r["tag"],
            r,
            f"{r['form']} filed {r['filed']}"
            + (f" {r['accession']}" if r["accession"] else "")
            + (f" ? context {r['column']}" if r.get("column") else "")
            + (f" ? class {r['security_class']}" if r.get("security_class") else "")
            + (f" (printed scale: {r['scale_evidence']})" if r.get("scale_evidence") else "")
            + (" (same-period scale needs review)" if r.get("scale_vintage_review") else "")
            + (" (Item 2.02)" if r["form"].removesuffix("/A") == "8-K" else ""),
        )
        _share_derivation(r)


def _append_zero_preferred_equity(rows: list[dict[str, Any]], currency: str) -> None:
    for r in list(rows):
        if (
            r["tag"] == "PreferredStockSharesOutstanding"
            and r["unit"] == "shares"
            and r["val"] == 0
            and r["kind"] == "instant"
        ):
            zero = {
                **r,
                "tag": "NoPreferredSharesOutstanding",
                "unit": currency,
                "derivation_rows": [r],
                "formula": "zero outstanding preferred shares imply zero preferred equity",
            }
            zero["line"] = _line(
                "Preferred equity (zero preferred shares outstanding)",
                zero["tag"],
                zero,
                f"{r['form']} filed {r['filed']}; from zero shares under us-gaap:{r['tag']}",
            )
            rows.append(zero)


def extract(data: dict[str, Any], as_of: str, currency: str = "") -> dict[str, Any]:
    """Return dated reporting rows and scorecard revisions from company facts available by as_of."""
    foreign, unit = _reporting_basis(data, as_of)
    data = {**data, "foreign_research": foreign}
    currency = currency or unit
    rows, revisions = _fact_rows(data, as_of, currency)
    anchors = [t for m in ("net_income", "revenue", "net_interest_income") for t in TAGS[m]]
    fy_ends = sorted(
        {
            r["end"]
            for r in rows
            if r["kind"] == "fiscal_year"
            and r["tag"] in anchors
            and r["form"].removesuffix("/A") in {"10-K", *FOREIGN_ANNUALS, "8-K"}
        }
    )[-YEARS_KEPT:]
    if not fy_ends:
        return {"rows": [], "fiscal_years": [], "interim_end": None, "prior_interim_end": None}
    floor = (dt.date.fromisoformat(fy_ends[-1]) - dt.timedelta(days=400)).isoformat()
    rows = [r for r in rows if r["end"] > floor or (r["end"] in fy_ends and r["kind"] != "part_year")]
    retained = {(r["tag"], fact_scope(r)) for r in rows}
    revisions = [r for r in revisions if (r["tag"], fact_scope(r)) in retained]
    _identify_rows(data, [*rows, *revisions])
    _append_zero_preferred_equity(rows, currency)
    rows += _operating_income(rows)
    part = sorted(
        {r["end"] for r in rows if r["kind"] == "part_year" and r["tag"] in anchors and r["end"] > fy_ends[-1]}
    )
    interim = part[-1] if part else None
    prior = next((r["end"] for r in rows if interim and r["kind"] == "part_year" and r["tag"] in anchors
                  and r["end"] < fy_ends[-1] and one_year_apart(r["end"], interim)), None)  # fmt: skip
    order = {tag: i for i, tag in enumerate(statement_concepts())}
    rows.sort(key=lambda r: (order.get(r["tag"], len(order)), r["end"], r["days"]))
    return {
        "rows": rows,
        "scorecard_revisions": revisions,
        "currency": currency,
        "foreign_research": data["foreign_research"],
        "fiscal_years": fy_ends,
        "interim_end": interim,
        "prior_interim_end": prior,
    }


def _operating_income(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where no operating income is filed, take gross profit less operating expenses, kept only when it reconciles
    to pretax income through the filed non-operating lines, which makes it the statement's own figure."""
    by: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for r in rows:
        if r["kind"] != "instant":
            by.setdefault((r["start"], r["end"]), {})[r["tag"]] = r
    out = []
    for period in by.values():
        gross = period.get("GrossProfit")
        pretax = next((period[t] for t in TAGS["pretax_income"] if t in period), None)
        if not gross or not pretax or "OperatingIncomeLoss" in period:
            continue
        if "OperatingExpenses" not in period:
            continue
        costs = [period["OperatingExpenses"]]
        words = "operating expenses"
        value = gross["val"] - sum(c["val"] for c in costs)
        unit = 1_000_000 if int(gross["val"]) % 1_000_000 == 0 else 1_000 if int(gross["val"]) % 1_000 == 0 else 1
        tolerance = max(0.001 * abs(pretax["val"]), 2 * unit)
        scope = ("issuer", "unit", "accession")
        period = {tag: r for tag, r in period.items() if all(r.get(k) == gross.get(k) for k in scope)}
        if not all(r["tag"] in period for r in [pretax, *costs]) or not any(
            abs(value + below - pretax["val"]) <= tolerance for below in _below_operating(period)
        ):
            continue
        row = {"tag": DERIVED, "start": gross["start"], "end": gross["end"], "days": gross["days"], "kind": gross["kind"],
               "issuer":gross.get("issuer",""),"accession":gross.get("accession",""), "val": value, "unit": gross["unit"], "form": "", "filed": "", "derived": f"gross profit less {words}"}  # fmt: skip
        row["derivation_rows"] = [gross, *costs] if "row_id" in gross else []
        if "row_id" in gross:
            row["row_id"] = gross["row_id"]
        row["formula"] = f"gross profit less {words}"
        row["value"], row["scale"] = value_text(value, gross["unit"])
        row["line"] = _line(f"Operating income, worked out as gross profit less {words}", DERIVED, row,
                            "from the rows of this table; it reconciles to income before income taxes")  # fmt: skip
        out.append(row)
    return out


def _below_operating(period: dict[str, dict[str, Any]]) -> list[float]:
    """Return the only sums allowed between operating and pretax income: the filed total, or net interest plus the
    other non-operating line, with either sign. So few candidates make a match within rounding meaningful."""

    def signed(tag: str) -> list[float]:
        """Return both sign conventions for the cited reconciling amount."""
        row = period.get(tag)
        return [row["val"], -row["val"]] if row else []

    sums = signed("NonoperatingIncomeExpense")
    others = signed("OtherNonoperatingIncomeExpense") or [0.0]
    interest = signed("InterestIncomeExpenseNonoperatingNet")
    if not interest:
        income = period.get("InvestmentIncomeInterest", {}).get("val", 0.0)
        expense = period.get("InterestExpenseNonoperating") or period.get("InterestExpense", {})
        interest = [income - expense.get("val", 0.0)]
    return sums + [i + o for i, o in itertools.product(interest, others)]
