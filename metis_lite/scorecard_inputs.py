"""Filed measurement inputs and period selection for the scorecard and scenario drivers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any, TypeGuard

from .figures import MAGNITUDES, FigureAuthority, filed_authority
from .filing_types import row_authority
from .scorecard_evidence import own_sources
from .xbrl_facts import fact_scope

# Scope-specific concepts. Generic provisions and gross charge-offs are different measures.
CREDIT_TAGS = {
    "FinancingReceivableExcludingAccruedInterestAllowanceForCreditLossWriteoffAfterRecovery": (
        "net_chargeoffs",
        "Net charge-offs on loans excluding accrued interest",
    ),
    "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss": (
        "gross_loans",
        "Loans excluding accrued interest before credit allowance",
    ),
    "FinancingReceivableAllowanceForCreditLossExcludingAccruedInterest": (
        "loan_allowance",
        "Loan allowance excluding accrued interest",
    ),
}
DECLARED_DIVIDEND_TAGS = {
    "DividendsCommonStockCash": ("common_cash_dividends_declared", "Common cash dividends declared"),
}
REVENUE_TAGS = {
    "Revenues": ("revenue", "Reported revenue"),
    "RevenueFromContractWithCustomerExcludingAssessedTax": ("revenue", "Revenue from contracts with customers"),
    "ifrs-full:Revenue": ("revenue", "Reported revenue"),
    "ifrs-full:RevenueFromContractsWithCustomers": ("revenue", "Revenue from contracts with customers"),
}
REVENUE_TOTALS = ("Revenues", "RegulatedAndUnregulatedOperatingRevenue", "Revenue", "SalesRevenueNet")
CAPEX_COMPONENTS = (
    ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireOtherPropertyPlantAndEquipment"),
    ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",),
    (
        "PaymentsToAcquireOilAndGasPropertyAndEquipment",
        "PaymentsToAcquireOilAndGasProperty",
        "PaymentsToExploreAndDevelopOilAndGasProperties",
    ),  # fmt: skip
    ("PaymentsToDevelopSoftware", "PaymentsToAcquireSoftware", "PaymentsForCapitalizedSoftware"),
    ("PaymentsToAcquireIntangibleAssets",),
    ("PaymentsToAcquireEquipmentOnLease", "PaymentsToAcquireEquipmentLeasedToOthers"),
)
CAPEX_TAGS = {
    tag: ("capital_expenditures", "Capital spending")
    for tag in ("PaymentsToAcquireProductiveAssets", *(tag for group in CAPEX_COMPONENTS for tag in group))
}
BORROWING_TAGS = {
    "LongTermDebtAndCapitalLeaseObligations": ("long_term_debt", "Noncurrent debt and finance leases"),
    "LongTermDebtAndCapitalLeaseObligationsCurrent": ("current_debt", "Current debt and finance leases"),
    "LineOfCredit": ("line_of_credit", "Drawn line of credit"),
    "LinesOfCreditCurrent": ("line_of_credit", "Current drawn lines of credit"),
    "LinesOfCreditNoncurrent": ("noncurrent_line_of_credit", "Noncurrent drawn lines of credit"),
    "CommercialPaper": ("commercial_paper", "Commercial paper"),
    "NotesPayable": ("notes_payable", "Notes payable"),
    "NotesPayableCurrent": ("notes_payable", "Current notes payable"),
    "ShortTermBankLoansAndNotesPayable": ("short_borrowings", "Short-term bank loans and notes payable"),
}
CAPITAL_TAGS = {
    "Assets": ("total_assets", "Total assets"),
    "ifrs-full:Assets": ("total_assets", "Total assets"),
    "Liabilities": ("total_liabilities", "Total liabilities"),
    "ifrs-full:Liabilities": ("total_liabilities", "Total liabilities"),
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": (
        "consolidated_equity",
        "Consolidated equity including noncontrolling interests",
    ),
    "ifrs-full:Equity": ("consolidated_equity", "Consolidated equity"),
    "CashAndCashEquivalentsAtCarryingValue": ("cash_and_equivalents", "Cash and cash equivalents"),
    "ifrs-full:CashAndCashEquivalents": ("cash_and_equivalents", "Cash and cash equivalents"),
    "LongTermDebt": ("long_term_debt_total", "Long-term debt including current maturities"),
    "LongTermDebtNoncurrent": ("long_term_debt", "Noncurrent long-term debt"),
    "LongTermDebtCurrent": ("current_debt", "Current maturities of long-term debt"),
    "ShortTermBorrowings": ("short_borrowings", "Short-term borrowings"),
    "DebtCurrent": ("current_borrowings", "Current borrowings"),
}
EXTRA_TAGS = {
    **REVENUE_TAGS,
    **CREDIT_TAGS,
    **DECLARED_DIVIDEND_TAGS,
    **CAPITAL_TAGS,
    "CommonStockSharesOutstanding": ("common_shares_outstanding", "Common shares outstanding"),
    "PreferredStockSharesOutstanding": ("preferred_shares", "Preferred shares outstanding"),
    "PreferredStockValue": ("preferred_equity", "Preferred equity"),
    "PreferredStockValueOutstanding": ("preferred_equity", "Preferred equity outstanding"),
    "PaymentsOfDividendsCommonStock": ("dividends_paid", "Cash dividends paid on common stock"),
}
SCORECARD_TAGS = EXTRA_TAGS | BORROWING_TAGS | CAPEX_TAGS
SCORECARD_TAGS.update(dict.fromkeys(REVENUE_TOTALS, ("revenue", "Reported revenue")))
SCORECARD_TAGS["WeightedAverageNumberOfDilutedSharesOutstanding"] = ("diluted_shares", "Diluted shares")


SOURCE = "sources/sec/structured-data.txt"
Row = dict[str, Any]
PeriodMetrics = dict[str, dict[str, list[Row]]]
FULL_FISCAL_YEAR_DAYS = range(350, 379)


def finite_number(value: Any) -> TypeGuard[int | float]:
    """Require a finite numeric measurement, excluding Boolean flags."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def period_days(start: str, end: str) -> int:
    """Return the inclusive number of days between two ISO dates."""
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def period_metrics(rows: list[Row], kind: str = "fiscal_year") -> PeriodMetrics:
    """Group candidates of one period type by end and metric, preserving filing order and alternatives."""
    periods: PeriodMetrics = {}
    for row in rows:
        if row["period_type"] == kind:
            periods.setdefault(row["period_end"], {}).setdefault(row["metric"], []).append(row)
    return periods


def consolidated(row: dict[str, Any]) -> bool:
    """Exclude dimensioned and security-class observations from company totals."""
    authority = row.get("authority") or {}
    return not authority.get("dimensions") and not authority.get("security_class")


def filing_form(row: Row, sources: dict[str, Any]) -> str:
    """Read the statement form from its saved source or structured citation."""
    a = row.get("authority") or {}
    citation = a.get("passage", "").rsplit(" | ", 1)[-1].split(" filed ", 1)
    form = a.get("form") or (
        citation[0] if len(citation) == 2 else sources.get(a.get("source", ""), {}).get("form", "")
    )
    return form.removesuffix("/A")


def perimeter(row: Row) -> str:
    """Identify a documented accounting perimeter, including reader scope."""
    a = row.get("authority") or {}
    question = (row.get("reader_evidence") or {}).get("question") or {}
    return row.get("scope") or a.get("scope") or question.get("scope") or "consolidated"


def saved_inputs(run_dir: Path, sources: dict[str, Any]) -> list[dict[str, Any]]:
    """Load archived operational input rows whose source records are present."""
    lines = set(sources.get(SOURCE, {}).get("content", "").splitlines())
    path = run_dir / "structured.json"
    if not lines or not path.is_file():
        return []
    data = json.loads(path.read_bytes())
    rows = [*data["rows"], *data.get("scorecard_revisions", []), *data.get("scorecard_disclosures", [])]
    return [
        r
        for r in typed_rows(rows, lines)
        if r["period_type"] != "fiscal_year" or r["period_end"] in data["fiscal_years"]
    ]


def _filed_measure(figure_id: str, authority: FigureAuthority, kind: str, approach: str) -> Row:
    metric, value = authority["metric"], authority["value"]
    return dict(
        id=figure_id,
        authority=authority,
        metric=metric,
        value=abs(value) if metric in MAGNITUDES else value,
        period_end=authority["end"],
        period_start=authority["start"],
        period_type=kind,
        unit=authority["unit"],
        currency=authority["currency"],
        regulatory_approach=approach,
    )


def typed_rows(rows: list[dict[str, Any]], lines: set[str]) -> list[dict[str, Any]]:
    """Filter disclosure rows to supported metrics and exact saved source passages."""
    revisions = {
        (r["tag"], fact_scope(r)): r["scorecard_revision_metric"]
        for r in rows
        if r.get("scorecard_revision_metric") and r["line"] in lines
    }
    out = []
    for row in rows:
        tag = row["tag"]
        metric = (
            row.get("scorecard_revision_metric")
            or revisions.get((tag, fact_scope(row)))
            or SCORECARD_TAGS.get(tag, ("", ""))[0]
        )
        if row.get("share_components") or not metric or row["line"] not in lines:
            continue
        authority = row_authority(row, metric, SOURCE)
        if authority is None:
            continue
        kind = row["kind"] if row["start"] else "balance_sheet_date"
        measure = _filed_measure(row["row_id"], authority, kind, row.get("regulatory_approach", ""))
        measure.update(
            issuer=authority["cik"],
            definition=tag,
            decimals=row.get("decimals"),
            share_classes=row.get("share_classes", []),
        )
        out.append(measure)
    return out


# The stated requirement must already include buffers. A reported regulatory minimum alone
# and a ratio from an unnamed regulatory approach do not authorize a buffer calculation.
CET1_LABELS = {
    "cet1_ratio": (r"\b(?:CET1|common equity tier 1) (?:capital )?ratio\b", r"\bbinding\b"),
    "cet1_minimum": (
        r"\b(?:CET1|common equity tier 1)\b.{0,100}\b(?:minimum|required|requirement)\b",
        r"\binclud(?:es|ing)\b.{0,55}\bbuffers?\b",
    ),
    "cet1_stressed_ratio": (
        r"\bstressed (?:CET1|common equity tier 1) (?:capital )?ratio\b",
        r"\b(?:unrealized|unrecognized)\b",
    ),
}


def regulatory_inputs(
    company: dict[str, Any],
    sources: dict[str, Any],
    claims: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Derive regulatory capital rows from archived bank disclosures and checked claims."""
    out = []
    filed = own_sources(company, sources)
    for claim in claims:
        metric = claim.get("question", "").removeprefix("scorecard.feature.")
        if metric not in CET1_LABELS or claim.get("status") != "kept" or claim.get("incompatible"):
            continue
        source_id = claim.get("source", "")
        source = filed.get(source_id)
        passage = " ".join(claim.get("passage", "").split())
        if not source or not source.get("period") or not passage:
            continue
        if passage not in " ".join(source.get("content", "").split()):
            continue
        approach = re.findall(r"\b(standardized|advanced) approach\b", passage, re.I)
        amounts = re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%", passage)
        if len(set(a.lower() for a in approach)) != 1 or len(amounts) != 1:
            continue
        if not all(re.search(pattern, passage, re.I) for pattern in CET1_LABELS[metric]):
            continue
        value = float(amounts[0])
        end = source["period"]
        try:
            period = date.fromisoformat(end)
        except ValueError:
            continue
        spelled_date = f"{period:%B} {period.day}, {period.year}"
        if end not in passage and spelled_date.casefold() not in passage.casefold():
            continue
        basis = f"filing:reported {metric} under {approach[0].lower()} approach"
        authority = filed_authority(
            cik=str(company["cik"]),
            metric=metric,
            basis=basis,
            start="",
            end=end,
            filed=source["filed"],
            accession=source["accession"],
            unit="percent",
            scale="units",
            value=value,
            source=source_id,
            passage=claim["passage"],
        )
        if authority and 0 <= value <= 100:
            immutable = hashlib.sha256(repr(authority).encode()).hexdigest()[:20]
            out.append(
                _filed_measure("scorecard.cet1_" + immutable, authority, "balance_sheet_date", approach[0].lower())
            )
    return out
