"""Financial figures, units, periods and balance sheet totals."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Any

from .text import parse_number

SCALES = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
GENERAL_METRICS = {
    "revenue": "Revenue", "gross_profit": "Gross profit", "operating_income": "Operating income",
    "net_income": "Net income", "diluted_eps": "Diluted earnings per share",
    "pretax_income": "Income before income taxes", "income_tax_expense": "Provision for income taxes",
    "depreciation_amortization": "Depreciation and amortization",
    "operating_cash_flow": "Cash from operations", "capital_expenditures": "Capital spending",
    "cash_and_equivalents": "Cash and cash equivalents", "short_term_investments": "Short-term investments",
    "long_term_debt": "Long-term debt", "current_debt": "Current portion of debt",
    "total_equity": "Shareholders' equity", "preferred_equity": "Preferred stock",
    "diluted_shares": "Diluted shares (used for earnings per share)",
}  # fmt: skip
BANK_METRICS = {
    "net_interest_income": "Net interest income", "noninterest_income": "Noninterest income",
    "noninterest_expense": "Noninterest expense", "provision_for_credit_losses": "Provision for credit losses",
    "total_loans": "Total loans", "total_deposits": "Total deposits", "total_assets": "Total assets",
}  # fmt: skip
AGENT_METRICS = {**GENERAL_METRICS, **BANK_METRICS}  # quoted from the filings by the research agents
EXTRA_METRICS = {  # read by code from the SEC's structured data only
    "interest_expense": "Interest expense", "stock_based_compensation": "Stock-based compensation",
    "dividends_paid": "Dividends paid", "share_repurchases": "Share repurchases",
}  # fmt: skip
METRICS = {
    **AGENT_METRICS,
    **EXTRA_METRICS,
    "consolidated_profit": "Consolidated profit including noncontrolling interests",
    "cash_investments_total": "Filed cash and short-term investments",
    "finance_lease_total": "Finance lease liabilities",
    "operating_lease_total": "Operating lease liabilities",
    "finance_lease_current": "Current finance lease liabilities",
    "finance_lease_noncurrent": "Noncurrent finance lease liabilities",
    "operating_lease_current": "Current operating lease liabilities",
    "operating_lease_noncurrent": "Noncurrent operating lease liabilities",
    "short_borrowings": "Short-term borrowings",
    "minority_interest": "Noncontrolling interest",
    "long_term_investments": "Filed long-term investments",
    "property_sale_gains": "Gains on sale of properties",
    "property_impairment": "Real estate impairment",
    "long_term_debt_total": "Long-term debt including current maturities",
    "common_income": "Net income available to common shareholders",
    "reported_roe": "Reported return on average common equity",
}
# Lines that are amounts paid or charged whatever sign the statement prints them with.
MAGNITUDES = {"capital_expenditures", "depreciation_amortization", *EXTRA_METRICS}


@dataclass
class Calc:
    id: str
    label: str
    value: float
    unit: str  # percent, usd, usd_per_share, ratio
    formula: str
    inputs: list[str] = field(default_factory=list)
    display: str = ""

    def __post_init__(self) -> None:
        if not self.display:
            self.display = fmt(self.value, self.unit)


def fmt(value: float, unit: str) -> str:
    if unit == "percent":
        return f"{value:.1f}%"
    if unit == "usd_per_share":
        return f"${value:,.2f}"
    if unit == "ratio":
        return f"{value:.2f}"
    if unit == "multiple":
        return f"{value:.1f}x"
    if unit.endswith("/shares"):
        return f"{unit.split('/')[0]} {value:,.2f}"
    if len(unit) == 3 and unit.isupper() and unit != "USD":
        return fmt(value, "usd").replace("$", unit + " ")
    a = abs(value)
    sign = "-" if value < 0 else ""
    if a >= 1e9:
        return f"{sign}${a / 1e9:,.2f} billion"
    if a >= 1e6:
        return f"{sign}${a / 1e6:,.1f} million"
    return f"{sign}${a:,.0f}"


def figure_value(value_text: str, scale: str) -> float | None:
    v = parse_number(value_text)
    if v is None or scale not in SCALES:
        return None
    amount = v * SCALES[scale]
    return amount if math.isfinite(amount) else None


def _series(figs: list[dict[str, Any]], metric: str, ptype: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in figs:
        if f["metric"] == metric and f["period_type"] == ptype and f["period_end"] not in out:
            out[f["period_end"]] = f
    return out


def _latest(figs: list[dict[str, Any]], metric: str) -> dict[str, Any] | None:
    cands = [f for f in figs if f["metric"] == metric and f["period_type"] in ("balance_sheet_date", "fiscal_year")]
    cands.sort(key=lambda f: (f["period_end"], f["period_type"] == "balance_sheet_date"), reverse=True)
    return cands[0] if cands else None


PERIOD_RANK = {"quarter": 3, "year_to_date": 2, "fiscal_year": 1}
SHARE_PERIOD = {"quarter": "used for earnings per share, quarter ended", "year_to_date":
                "used for earnings per share, year to date ended", "fiscal_year": "used for earnings per share, year ended"}  # fmt: skip


def latest_shares(figs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The most recent diluted share count: the latest period end, and for one date the quarter first."""
    cands = [f for f in figs if f["metric"] == "diluted_shares" and f["period_type"] in PERIOD_RANK and f["value"] > 0]
    return max(cands, key=lambda f: (f["period_end"], PERIOD_RANK[f["period_type"]]), default=None)


def preferred_at(figs: list[dict[str, Any]], date: str) -> dict[str, Any] | None:
    return next((f for f in figs if f["metric"] == "preferred_equity" and f["period_end"] == date
                 and f["period_type"] == "balance_sheet_date"), None)  # fmt: skip


def one_year_apart(a: str, b: str) -> bool:
    """True when two period-end dates (YYYY-MM-DD) are about one year apart, as fiscal years are."""
    try:
        days = abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except ValueError:
        return False
    return 350 <= days <= 380


def _total(figs: list[dict[str, Any]], main: str, extra: str) -> dict[str, Any] | None:
    """The latest value of a main line plus the other line for the same date; says when that line is missing."""
    a = _latest(figs, main) or _latest(figs, extra)
    if not a:
        return None
    other = main if a["metric"] == extra else extra
    b = next((f for f in figs if f["metric"] == other and f["period_end"] == a["period_end"]
              and f["period_type"] in ("balance_sheet_date", "fiscal_year")), None)  # fmt: skip
    parts = [a] + ([b] if b else [])
    what = " + ".join(METRICS[p["metric"]].lower() for p in parts)
    if not b:
        what += f" (no {METRICS[other].lower()} line was found for this date)"
    return {"ids": [p["id"] for p in parts], "value": sum(p["value"] for p in parts), "period_end": a["period_end"],
            "what": what}  # fmt: skip


def cash_total(figs: list[dict[str, Any]]) -> dict[str, Any] | None:
    parts = _total(figs, "cash_and_equivalents", "short_term_investments")
    filed = _latest(figs, "cash_investments_total")
    if filed and (not parts or filed["period_end"] >= parts["period_end"]):
        return {
            "ids": [filed["id"]],
            "value": filed["value"],
            "period_end": filed["period_end"],
            "what": "filed cash and short-term investments",
        }
    return parts


def debt_total(figs: list[dict[str, Any]]) -> dict[str, Any] | None:
    parts = _total(figs, "long_term_debt", "current_debt")
    total = _latest(figs, "long_term_debt_total")
    if total and (not parts or total["period_end"] >= parts["period_end"]):
        return {
            "ids": [total["id"]],
            "value": total["value"],
            "period_end": total["period_end"],
            "what": "filed long-term debt including current maturities",
        }
    return parts


def tax_signs(figs: list[dict[str, Any]]) -> dict[str, float]:
    """Income tax expense with the sign that fits the statement it comes from, by figure id, for the figures whose
    sign must change. Many income statements print every expense in brackets, so a tax charge quoted as printed
    reads as a benefit. The test is the statement's own arithmetic: income before taxes less the tax expense is
    net income. A figure is left as printed when that arithmetic cannot tell (no net income for the period, or
    neither sign comes close)."""
    first: dict[tuple[str, str, str], dict[str, Any]] = {}
    for f in figs:
        first.setdefault((f["metric"], f["period_type"], f["period_end"]), f)
    out: dict[str, float] = {}
    for f in figs:
        if f["metric"] != "income_tax_expense" or not f["value"]:
            continue
        pre = first.get(("pretax_income", f["period_type"], f["period_end"]))
        ni = first.get(("net_income", f["period_type"], f["period_end"]))
        if not pre or not ni:
            continue
        size = abs(f["value"])
        expense, benefit = abs(pre["value"] - size - ni["value"]), abs(pre["value"] + size - ni["value"])
        if expense == benefit or min(expense, benefit) > max(1e-9, 1e-12 * abs(pre["value"])):
            continue
        value = size if expense < benefit else -size
        if value != f["value"]:
            out[f["id"]] = value
    return out


def trailing(figs: list[dict[str, Any]], metric: str) -> dict[str, Any] | None:
    """The latest twelve months of a flow: the latest fiscal year, plus the year to date since then, less the
    same period a year earlier. None when the filings hold no year-to-date period after the latest fiscal year,
    or no matching period a year earlier."""
    fy, ytd = _series(figs, metric, "fiscal_year"), _series(figs, metric, "year_to_date")
    if not fy:
        return None
    last = fy[max(fy)]
    cur_end = max((e for e in ytd if e > last["period_end"]), default=None)
    if cur_end is None:
        return None
    prev_end = next((e for e in ytd if e < last["period_end"] and one_year_apart(e, cur_end)), None)
    if prev_end is None:
        return None
    parts = [last, ytd[cur_end], ytd[prev_end]]
    if any("period_start" in p for p in parts) and (
        not all(p.get("period_start") for p in parts)
        or ytd[prev_end]["period_start"] != last["period_start"]
        or ytd[cur_end]["period_start"]
        != (dt.date.fromisoformat(last["period_end"]) + dt.timedelta(days=1)).isoformat()
        or any(
            len({str(p.get(k, "")).split(":")[-1].lstrip("0") for p in parts}) != 1
            for k in ("issuer", "unit", "definition")
        )
    ):
        return None
    a, b, c = (abs(p["value"]) if metric in MAGNITUDES else p["value"] for p in parts)
    return {"value": a + b - c, "period_end": cur_end, "ids": [p["id"] for p in parts]}


TRAILING_FORMULA = "latest fiscal year + year to date since then - the same period a year earlier"
