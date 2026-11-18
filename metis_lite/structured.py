"""The financial data a company files with the SEC in structured form (XBRL "company facts"), read by code.

It is used three ways: to confirm the figures the research agents quoted from the filings, to fill in figures
they did not return, and to supply the periods a trailing-twelve-month measure needs. Code saves the rows it
may use as a text source in the run folder, so every such figure still rests on an exact line of a saved source.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from .calc import MAGNITUDES, METRICS, SCALES, figure_value, one_year_apart
from .sec import SecClient, _read_index, _write_index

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
                               "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "long_term_debt_total":["LongTermDebt"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "current_debt": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent", "DebtCurrent"],
    "total_equity": ["StockholdersEquity"],
    "preferred_equity": ["PreferredStockValue"],
    "common_income": ["NetIncomeLossAvailableToCommonStockholdersBasic"],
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
    "stock_based_compensation": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "dividends_paid": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
    "share_repurchases": ["PaymentsForRepurchaseOfCommonStock"],
}  # fmt: skip
TAGS.update(
    {
        "consolidated_profit": ["ProfitLoss", "ifrs-full:ProfitLoss"],
        "cash_investments_total": ["CashCashEquivalentsAndShortTermInvestments"],
        "finance_lease_total": ["FinanceLeaseLiability"],
        "operating_lease_total": ["OperatingLeaseLiability"],
        "short_borrowings": ["ShortTermBorrowings"],
        "minority_interest": ["MinorityInterest"],
        "long_term_investments": ["LongTermInvestments"],
        "property_sale_gains": ["GainLossOnSaleOfProperties"],
        "property_impairment": ["ImpairmentOfRealEstate"],
    }
)
for _type in ("finance", "operating"):
    for _term in ("current", "noncurrent"):
        TAGS[f"{_type}_lease_{_term}"] = [f"{_type.title()}LeaseLiability{_term.title()}"]
TAGS["revenue"].insert(1, "RegulatedAndUnregulatedOperatingRevenue")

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


def reporting_currency(raw: dict[str, Any], as_of: str) -> str:
    # Use units of the most recent filed annual revenue. Translated comparatives never decide between two currencies.
    facts = raw.get("facts", {})
    observed = [
        (r["end"], u)
        for tag in TAGS["revenue"]
        for ns, _, name in [tag.rpartition(":")]
        for u, values in facts.get(ns or "us-gaap", {}).get(name, {}).get("units", {}).items()
        if re.fullmatch("[A-Z]{3}", u)
        for r in values
        if r.get("filed", "") <= as_of and 350 <= _days(r) <= 380
    ]
    if not observed:
        return "" if "ifrs-full" in facts else "USD"
    latest = max(end for end, _ in observed)
    units = {u for end, u in observed if end == latest}
    return units.pop() if len(units) == 1 else ""


CONFIRM_ONLY = {"total_loans"}  # filers tag loans gross or net of allowances: confirmed, never filled
# Lines used only to work out operating income where the income statement prints none.
HELPERS = {
    "PreferredStockSharesOutstanding":"Preferred shares outstanding",
    "OperatingExpenses": "Operating expenses",
    "SellingGeneralAndAdministrativeExpense": "Selling, general and administrative expense",
    "ResearchAndDevelopmentExpense": "Research and development expense",
    "NonoperatingIncomeExpense": "Non-operating income (expense)",
    "InterestIncomeExpenseNonoperatingNet": "Interest income (expense), net",
    "InvestmentIncomeInterest": "Interest income",
    "OtherNonoperatingIncomeExpense": "Other non-operating income (expense)",
}  # fmt: skip
YEARS_KEPT = 6
FLOWS = ["revenue", "gross_profit", "operating_income", "pretax_income", "income_tax_expense", "net_income",
         "diluted_eps", "diluted_shares", "depreciation_amortization", "operating_cash_flow", "capital_expenditures",
         "interest_expense", "stock_based_compensation", "dividends_paid", "share_repurchases"]  # fmt: skip
FLOWS_BANK = ["common_income", "net_interest_income", "noninterest_income", "noninterest_expense", "provision_for_credit_losses",
              "pretax_income", "income_tax_expense", "net_income", "diluted_eps", "diluted_shares",
              "stock_based_compensation", "dividends_paid", "share_repurchases"]  # fmt: skip
PART_YEAR = ["interest_expense","pretax_income","income_tax_expense","revenue", "operating_income", "net_income", "diluted_eps", "depreciation_amortization",
             "operating_cash_flow", "capital_expenditures"]  # fmt: skip
PART_YEAR_BANK = ["net_interest_income", "noninterest_income", "net_income", "diluted_eps"]
UNIT_WORDS = {"USD": "US dollars", "USD/shares": "US dollars per share", "shares": "shares"}


def _days(row: dict[str, Any]) -> int:
    return (dt.date.fromisoformat(row["end"]) - dt.date.fromisoformat(row["start"])).days if row.get("start") else 0


def _kind(days: int) -> str:
    """A point in time, a fiscal year (52 or 53 weeks count), or part of a year (a quarter or a year to date)."""
    if days == 0:
        return "instant"
    return "fiscal_year" if 350 <= days <= 380 else "part_year" if days < 350 else ""


def value_text(val: float, unit: str) -> tuple[str, str]:
    """A value written the way a filing's table writes it, and the scale that goes with it: 24510000000 US
    dollars as ('24,510', 'millions'); brackets for a negative number."""

    def signed(digits: str) -> str:
        return f"({digits})" if val < 0 else digits

    if not unit.endswith("/shares") and val == int(val):
        for scale, size in (("millions", 1_000_000), ("thousands", 1_000)):
            if val and int(val) % size == 0:
                return signed(f"{abs(int(val)) // size:,}"), scale
        return signed(f"{abs(int(val)):,}"), "units"
    return signed(f"{abs(val):,.4f}".rstrip("0").rstrip(".")), "units"


def _line(label: str, tag: str, row: dict[str, Any], filing: str) -> str:
    kind = row["kind"]
    period = (f"at {row['end']}" if kind == "instant" else f"fiscal year ended {row['end']} ({row['start']} to "
              f"{row['end']})" if kind == "fiscal_year" else f"{row['start']} to {row['end']}")  # fmt: skip
    unit = UNIT_WORDS.get(row["unit"], row["unit"].replace("/shares", " per share")) + (
        "" if row["scale"] == "units" else f", in {row['scale']}"
    )
    return " | ".join([label, tag, period, row["value"], unit, filing])


def _tag_rows(data: dict[str, Any], tag: str, as_of: str, currency: str = "USD") -> list[dict[str, Any]]:
    """One tag's values in its main unit, each period once (from the latest filing on or before as_of)."""
    ns, _, name = tag.rpartition(":")
    units = data.get("facts", {}).get(ns or "us-gaap", {}).get(name, {}).get("units", {})
    unit = next((u for u in (currency, currency + "/shares", "shares") if u in units), None)
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r in units.get(unit, []) if unit else []:
        if not isinstance(r.get("val"), int | float) or not r.get("end") or str(r.get("filed", "")) > as_of:
            continue
        key = (r.get("start", ""), r["end"])
        if key not in latest or r.get("filed", "") > latest[key].get("filed", ""):
            latest[key] = r
    out = []
    for (start, end), r in latest.items():
        days = _days({"start": start, "end": end})
        if _kind(days):
            out.append({"tag": tag, "start": start, "end": end, "days": days, "kind": _kind(days), "val": r["val"],
                        "unit": unit, "accession": r.get("accn",""), "form": r.get("form", ""), "filed": r.get("filed", "")})  # fmt: skip
    return out


def extract(data: dict[str, Any], as_of: str, currency: str = "") -> dict[str, Any]:
    """The rows code may use: the last six fiscal years, the part-year periods and balance sheet dates since
    about a year before the latest fiscal year end, and operating income where code can work it out."""
    label: dict[str, str] = {}
    for metric, tags in TAGS.items():
        for tag in tags:
            label.setdefault(tag, METRICS[metric])
    label.update(HELPERS)
    currency = currency or reporting_currency(data, as_of)
    rows = [r for tag in label for r in _tag_rows(data, tag, as_of, currency)]
    anchors = [t for m in ("net_income", "revenue", "net_interest_income") for t in TAGS[m]]
    fy_ends = sorted(
        {
            r["end"]
            for r in rows
            if r["kind"] == "fiscal_year" and r["tag"] in anchors and r.get("form") not in ("10-Q", "6-K", "8-K")
        }
    )[-YEARS_KEPT:]
    if not fy_ends:
        return {"rows": [], "fiscal_years": [], "interim_end": None, "prior_interim_end": None}
    floor = (dt.date.fromisoformat(fy_ends[-1]) - dt.timedelta(days=400)).isoformat()
    rows = [r for r in rows if r["end"] > floor or (r["end"] in fy_ends and r["kind"] != "part_year")]
    for r in rows:
        r["issuer"] = str(data.get("cik", data.get("entityName", "")))
        r["value"], r["scale"] = value_text(r["val"], r["unit"])
        r["line"] = _line(
            label[r["tag"]],
            r["tag"] if ":" in r["tag"] else "us-gaap:" + r["tag"],
            r,
            f"{r['form']} filed {r['filed']}",
        )
    for r in list(rows):
        if (
            r["tag"] == "PreferredStockSharesOutstanding"
            and r["unit"] == "shares"
            and r["val"] == 0
            and r["kind"] == "instant"
        ):
            zero = {**r, "tag": "NoPreferredSharesOutstanding", "unit": currency}
            zero["line"] = _line(
                "Preferred equity (zero preferred shares outstanding)",
                zero["tag"],
                zero,
                f"{r['form']} filed {r['filed']}; from zero shares under us-gaap:{r['tag']}",
            )
            rows.append(zero)
    rows += _operating_income(rows)
    part = sorted(
        {r["end"] for r in rows if r["kind"] == "part_year" and r["tag"] in anchors and r["end"] > fy_ends[-1]}
    )
    interim = part[-1] if part else None
    prior = next((r["end"] for r in rows if interim and r["kind"] == "part_year" and r["tag"] in anchors
                  and r["end"] < fy_ends[-1] and one_year_apart(r["end"], interim)), None)  # fmt: skip
    order = {tag: i for i, tag in enumerate(label)}
    rows.sort(key=lambda r: (order.get(r["tag"], len(order)), r["end"], r["days"]))
    return {
        "rows": rows,
        "currency": currency,
        "fiscal_years": fy_ends,
        "interim_end": interim,
        "prior_interim_end": prior,
    }


def _operating_income(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Operating income for the periods where the company files none: gross profit less operating expenses, kept
    only when it reconciles to income before income taxes through the non-operating lines the company files. The
    reconciliation is what makes it the statement's own operating profit and not a guess."""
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
        if "OperatingExpenses" in period:
            costs, words = [period["OperatingExpenses"]], "operating expenses"
        elif "SellingGeneralAndAdministrativeExpense" in period:
            costs, words = (
                [period["SellingGeneralAndAdministrativeExpense"]],
                "selling, general and administrative expense",
            )
            if "ResearchAndDevelopmentExpense" in period:
                costs.append(period["ResearchAndDevelopmentExpense"])
                words += " and research and development expense"
        else:
            continue
        value = gross["val"] - sum(c["val"] for c in costs)
        unit = 1_000_000 if int(gross["val"]) % 1_000_000 == 0 else 1_000 if int(gross["val"]) % 1_000 == 0 else 1
        tolerance = max(0.001 * abs(pretax["val"]), 2 * unit)
        if not any(abs(value + below - pretax["val"]) <= tolerance for below in _below_operating(period)):
            continue
        row = {"tag": DERIVED, "start": gross["start"], "end": gross["end"], "days": gross["days"], "kind": gross["kind"],
               "issuer":gross.get("issuer",""),"accession":gross.get("accession",""), "val": value, "unit": gross["unit"], "form": "", "filed": "", "derived": f"gross profit less {words}"}  # fmt: skip
        row["value"], row["scale"] = value_text(value, gross["unit"])
        row["line"] = _line(f"Operating income, worked out as gross profit less {words}", DERIVED, row,
                            "from the rows of this table; it reconciles to income before income taxes")  # fmt: skip
        out.append(row)
    return out


def _below_operating(period: dict[str, dict[str, Any]]) -> list[float]:
    """The few ways the filed non-operating lines can add up to what stands between operating income and income
    before taxes: the filed total; or net interest (one net line, or interest income less interest expense) with
    the other non-operating line. A filer may sign a net line either way, so both signs are tried; nothing else
    is. With so few candidates, a match within rounding is the statement's own arithmetic, not a coincidence."""
    sums: list[float] = []
    total = period.get("NonoperatingIncomeExpense")
    if total:
        sums += [total["val"], -total["val"]]
    other = period.get("OtherNonoperatingIncomeExpense")
    others = [other["val"], -other["val"]] if other else [0.0]
    net = period.get("InterestIncomeExpenseNonoperatingNet")
    if net:
        interest = [net["val"], -net["val"]]
    else:
        income = period.get("InvestmentIncomeInterest")
        expense = period.get("InterestExpenseNonoperating") or period.get("InterestExpense")
        interest = [(income["val"] if income else 0.0) - (expense["val"] if expense else 0.0)]
    return sums + [i + o for i, o in itertools.product(interest, others)]


def render(name: str, data: dict[str, Any], as_of: str) -> str:
    head = [f"Financial data {name} filed with the SEC in structured form (XBRL company facts), read by code from "
            f"data.sec.gov on {as_of}.",
            "Each row is one value the company filed, under the SEC's own data tag, taken from the latest filing "
            f'that reports the period. Rows tagged "{DERIVED}" are worked out by code from other rows.', HEADER]  # fmt: skip
    return "\n".join(head + [r["line"] for r in data["rows"]]) + "\n"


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
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
    if cached_only:
        cached = cache_dir / hashlib.sha256(url.encode()).hexdigest()[:32]
        if not cached.exists():
            return 0
        raw = json.loads(cached.read_bytes())
    else:
        raw = SecClient(cache_dir, log=log).get_json(url)
    if exclude:
        for taxonomy in raw.get("facts", {}).values():
            for fact in taxonomy.values():
                for unit, values in fact["units"].items():
                    fact["units"][unit] = [r for r in values if r.get("accn") not in exclude]
    from .filing_inputs import include_filed_statements

    currency = include_filed_statements(raw, run_dir, cache_dir, cik, as_of)
    data = extract(raw, as_of, currency)
    if not data["rows"]:
        log("The SEC holds no structured financial data that code can use for this company.")
        return 0
    text = render(name, data, as_of)
    (run_dir / SOURCE_ID).parent.mkdir(parents=True, exist_ok=True)
    (run_dir / SOURCE_ID).write_text(text, encoding="utf-8")
    tmp = run_dir / (ROWS_FILE + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(run_dir / ROWS_FILE)
    index = [s for s in _read_index(run_dir) if s["id"] != SOURCE_ID]
    index.append({"id": SOURCE_ID, "kind": "sec", "chars": len(text), "form": "XBRL", "url": url, "structured": True,
                  "title": f"SEC structured data (XBRL company facts) for {name}, read by code on {as_of}"})  # fmt: skip
    _write_index(run_dir, index)
    log(f"Saved {len(data['rows'])} rows of the company's structured financial data.")
    return len(data["rows"])


def _same(a: float, b: float) -> bool:
    return abs(abs(a) - abs(b)) <= 0.005 * max(abs(a), abs(b))


class _Rows:
    """Look-ups over the saved rows."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.by: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for r in data["rows"]:
            self.by.setdefault((r["tag"], r["kind"], r["end"]), []).append(r)
        for rows in self.by.values():
            rows.sort(key=lambda r: r["days"])

    def all(self, metric: str, period_type: str, end: str) -> list[dict[str, Any]]:
        """Every row that could hold this figure, whatever the tag or (for part of a year) the length."""
        kind = {"fiscal_year": "fiscal_year", "balance_sheet_date": "instant"}.get(period_type, "part_year")
        return [r for tag in TAGS.get(metric, []) for r in self.by.get((tag, kind, end), [])]

    def one(self, tags: list[str], period_type: str, end: str, like: int = 0) -> dict[str, Any] | None:
        """The row to fill a figure from: the first tag that has the period. A year to date is the longest
        part-year period ending then (or, with `like`, the one of about that many days); a quarter the shortest."""
        kind = {"fiscal_year": "fiscal_year", "balance_sheet_date": "instant"}.get(period_type, "part_year")
        for tag in tags:
            rows = self.by.get((tag, kind, end), [])
            if period_type == "quarter":
                rows = [r for r in rows if r["days"] <= 100][:1]
            elif like:
                rows = [r for r in rows if abs(r["days"] - like) <= 10]
            if rows:
                return rows[-1]
        return None


def apply(run_dir: Path, items: list[dict[str, Any]], bank: bool) -> dict[str, Any]:
    """Set the agents' kept figures against the structured data and add the figures they did not return.

    Each of the company's own kept figures is marked confirmed (the same value stands in the structured data for
    that period), or differing, or not found there. Figures still missing are then added from the structured
    data, each resting on its line of the saved source. Returns counts and notes for the report; {} when the
    run has no structured data."""
    path = run_dir / ROWS_FILE
    if not path.exists() or not (run_dir / SOURCE_ID).exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = set((run_dir / SOURCE_ID).read_text(encoding="utf-8").splitlines())
    currency = data.get("currency", "USD")
    rows = _Rows(data)
    own = [it for it in items if it["type"] == "figure" and not it.get("company") and it.get("agent") != AGENT]
    kept = [it for it in own if it["status"] == "kept" and it.get("metric") in TAGS]
    years = data["fiscal_years"][-5:]
    interim, prior = data.get("interim_end"), data.get("prior_interim_end")
    latest = interim or years[-1]
    matched: dict[str, Counter[str]] = {}
    year_tag: dict[str, str] = {}  # the tag behind each metric's latest fiscal-year figure
    differs: list[str] = []
    counts: Counter[str] = Counter()
    for it in kept:
        metric, kind, end = it["metric"], it["period_type"], it["period_end"]
        found = rows.all(metric, kind, end)
        explicit = it.get("period_start")
        if kind == "year_to_date":
            prev = max((e for e in data["fiscal_years"] if e < end), default=None)
            fiscal_start = (dt.date.fromisoformat(prev) + dt.timedelta(days=1)).isoformat() if prev else None
            explicit = fiscal_start if explicit in (None, fiscal_start) else None
        elif explicit is None:
            starts = {r["start"] for r in found if kind != "quarter" or 65 <= r["days"] <= 100}
            explicit = starts.pop() if len(starts) == 1 else None
        expected = (
            "shares" if metric == "diluted_shares" else currency + "/shares" if metric == "diluted_eps" else currency
        )
        eligible = [
            r
            for r in found
            if r["start"] == explicit
            and (kind != "quarter" or 65 <= r["days"] <= 100)
            and it.get("currency", "") in ("", r["unit"].split("/")[0])
            and r["unit"] == it.get("unit", expected)
            and (
                not it.get("issuer") or str(r.get("issuer", it["issuer"])).lstrip("0") == str(it["issuer"]).lstrip("0")
            )
            and (not it.get("definition") or it["definition"].split(":")[-1] == r["tag"])
        ]
        n = figure_value(it["value"], it["scale"])
        raw = it["value"].strip().replace(",", "").replace("$", "").replace(" ", "").strip("()-%")
        quoted = (
            Decimal(raw) * Decimal(str(SCALES[it["scale"]])).copy_abs() * (1 if n >= 0 else -1)
            if n is not None and it["scale"] in SCALES
            else None
        )
        exact = next((r for r in eligible if Decimal(str(r["val"])) == quoted), None)
        opposite = next((r for r in eligible if Decimal(str(r["val"])) == -quoted), None) if quoted else None
        near = next((r for r in eligible if n and n * r["val"] > 0 and _same(r["val"], n)), None)
        hit = exact or opposite or near
        if hit:
            category = "exact" if exact else "opposite_sign" if opposite else "within_tolerance"
            counts[category] += 1
            it["structured"] = {"status": "confirmed" if exact else category, "tag": hit["tag"]}
            if not exact:
                it["incompatible"] = category.replace("_", " ") + " against the filed value"
            else:
                it.pop("incompatible", None)
            it.update(
                period_start=hit["start"],
                unit=hit["unit"],
                currency="" if expected == "shares" else currency,
                issuer=it.get("issuer") or hit.get("issuer", ""),
                definition=hit["tag"],
                filing=it.get("filing") or hit.get("accession") or hit["line"],
                sign_convention="as printed",
            )
            matched.setdefault(it["metric"], Counter())[hit["tag"]] += 1
            if (it["period_type"], it["period_end"]) == ("fiscal_year", years[-1]):
                year_tag.setdefault(it["metric"], hit["tag"])
        elif found:
            it["incompatible"] = "period, definition or signed amount differs from structured data"
            it["structured"] = {"status": "differs", "tag": found[0]["tag"]}
            differs.append(f"{METRICS[it['metric']]} for the period to {it['period_end']}: the research agent quoted "
                           f"{it['value']} ({it['scale']}) from the filing, and the SEC's structured data holds "
                           f"{found[0]['value']} ({found[0]['scale']}) under the tag {found[0]['tag']}. Not comparable for calculation.")  # fmt: skip
        else:
            it["structured"] = {"status": "not found"}
    have = {
        (it["metric"], it["period_type"], it["period_end"])
        for it in own
        if it["status"] == "kept" and not it.get("incompatible")
    }
    wanted = [(m, "fiscal_year", e) for m in (FLOWS_BANK if bank else FLOWS) for e in years]
    annual_extra = ["consolidated_profit", "common_income", "property_sale_gains", "property_impairment"]
    if bank:
        annual_extra += ["revenue", "operating_cash_flow", "capital_expenditures"]
    wanted += [(m, "fiscal_year", e) for m in annual_extra for e in years]
    if interim and prior:
        wanted += [
            (m, "year_to_date", e)
            for m in [
                "consolidated_profit",
                "common_income",
                *(["revenue", "operating_cash_flow", "capital_expenditures"] if bank else []),
            ]
            for e in (interim, prior)
        ]
        wanted += [(m, "year_to_date", e) for m in (PART_YEAR_BANK if bank else PART_YEAR) for e in (interim, prior)]
    if interim:
        wanted.append(("diluted_shares", "quarter", interim))
    wanted += [("total_equity", "balance_sheet_date", e) for e in [*years, latest]]
    wanted += [("preferred_equity", "balance_sheet_date", e) for e in [*years, latest]]
    if not bank:
        wanted += [("long_term_debt_total", "balance_sheet_date", e) for e in (years[-1], latest)]
    pairs = [("total_deposits",), ("total_assets",)] if bank else [
        ("cash_and_equivalents", "short_term_investments"), ("long_term_debt", "current_debt")]  # fmt: skip
    for date in {years[-1], latest}:
        for pair in pairs:
            theirs = [
                it
                for it in own
                if it["status"] == "kept"
                and it.get("metric") in pair
                and (it["period_type"], it["period_end"]) == ("balance_sheet_date", date)
            ]
            if all(it.get("structured", {}).get("status") == "confirmed" for it in theirs):
                wanted += [(m, "balance_sheet_date", date) for m in pair]
    balance_metrics = [
        "cash_investments_total",
        "finance_lease_total",
        "operating_lease_total",
        "finance_lease_current",
        "finance_lease_noncurrent",
        "operating_lease_current",
        "operating_lease_noncurrent",
        "minority_interest",
        "short_borrowings",
        "long_term_investments",
    ]
    wanted += [(m, "balance_sheet_date", e) for m in balance_metrics for e in {years[-1], latest}]
    ids = {it["id"] for it in items}
    filled = 0
    for metric, period_type, end in dict.fromkeys(wanted):
        if (metric, period_type, end) in have or metric in CONFIRM_ONLY:
            continue
        first = [t for t, _ in matched.get(metric, Counter()).most_common()]
        tags = first + [t for t in TAGS[metric] if t not in first] + ([DERIVED] if metric == "operating_income" else [])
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
            prev = max((e for e in data["fiscal_years"] if e < end), default=None)
            if not prev or row["start"] != (dt.date.fromisoformat(prev) + dt.timedelta(days=1)).isoformat():
                continue
        if not row or row["line"] not in lines:
            continue
        number = abs(row["val"]) if metric in MAGNITUDES else row["val"]
        it = {"id": f"{AGENT}.{metric}_{period_type}_{end}", "agent": AGENT, "type": "figure", "question": "figures",
              "metric": metric, "period_type": period_type, "period_end": end, "value": row["value"],
              "scale": row["scale"], "source": SOURCE_ID, "passage": row["line"], "context": HEADER, "company": "",
              "period_start":row["start"],"unit":row["unit"],"definition":row["tag"],"issuer":row.get("issuer",""),
              "filing":row.get("accession") or row["line"],"sign_convention":"magnitude" if metric in MAGNITUDES else "as filed",
              "currency":"" if row["unit"]=="shares" else currency,"number": float(number), "status": "kept", "source_kind": "sec", "checker": CHECKER,
              "check_reason": "read by code from the data the company filed with the SEC",
              "structured": {"status": "filled", "tag": row["tag"]}}  # fmt: skip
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
        if (period_type, end) == ("fiscal_year", years[-1]):
            year_tag.setdefault(metric, row["tag"])
        if it["id"] not in ids:
            items.append(it)
            ids.add(it["id"])
            filled += 1
    derived = sorted(it["period_end"] for it in items if it.get("agent") == AGENT
                     and it.get("structured", {}).get("tag") == DERIVED and it["period_type"] == "fiscal_year")  # fmt: skip
    return {"checked": len(kept), "confirmed": counts["exact"], **{k:counts[k] for k in ("exact","opposite_sign","within_tolerance")}, "filled": filled, "differs": differs,
            "derived_operating_income": derived}  # fmt: skip
