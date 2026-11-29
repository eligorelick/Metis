"""Market multiples and the cost of capital."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import asdict, dataclass
from typing import Any

from .figures import Calc, _series, rounded, trailing
from .input_confidence import standard_balance
from .market import BETA_VERSION, beta_window_slope
from .scorecard_inputs import finite_number as _number

EQUITY_RISK_PREMIUM = 5.0  # percent: a stated convention, inside the 4% to 6% range in common use
BETA_WEIGHT = 0.67  # the measured beta is moved a third of the way to 1, the usual adjustment
BETA_BOUNDS = (0.4, 2.0)
STATUTORY_TAX = 21.0  # percent: the US federal rate, used when no effective tax rate can be worked out


@dataclass
class _EstimatedCapitalCost(Calc):
    estimate: str = ""
    uncertainty: float = 0.0


def long_date(day: str) -> str:
    """Format an ISO date for a report, or return the original value when parsing fails."""
    try:
        d = dt.date.fromisoformat(day[:10])
    except ValueError:
        return day
    return f"{d:%B} {d.day}, {d.year}"


def price_calc(price: dict[str, Any]) -> Calc:
    """Cite the verified as-traded close for the model's common-share denominator."""
    return Calc("fiscal_close_price", f"Closing share price on {long_date(price['date'])}", float(price["price"]),
                "usd_per_share", f"market data from {price.get('source', 'the price source')}; not from a filing", [])  # fmt: skip


def _borrowing_rate(figs: list[dict[str, Any]], anchor: str) -> _EstimatedCapitalCost | None:
    observations: list[dict[str, Any]] = []
    for metric in ("interest_expense", "statement_interest"):
        if (ttm := trailing(figs, metric)) and ttm["period_end"] == anchor:
            observations.append({**ttm, "window": "trailing twelve months"})
        annuals = _series(figs, metric, "fiscal_year")
        end = max((day for day in annuals if day <= anchor), default="")
        if end and (dt.date.fromisoformat(anchor) - dt.date.fromisoformat(end)).days < 350:
            annual = annuals[end]
            observations.append({**annual, "window": "fiscal year", "ids": [annual["id"]]})
    for paid in sorted(observations, key=lambda row: row["period_end"], reverse=True):
        end = paid["period_end"]
        closing = standard_balance(figs, "debt", end)
        if closing and closing["value"] > 0 and (rate := paid["value"] / closing["value"] * 100) > 0:
            estimated = end != anchor or paid["window"] != "fiscal year"
            return _EstimatedCapitalCost(
                "cost_of_debt", "Cost of debt before tax", rate, "percent",
                f"interest expense for the {paid['window']} to {end} / closing borrowings at {end}",
                [*paid["ids"], *closing["ids"]],
                estimate=(f"The cost of capital for {anchor} uses interest expense for the {paid['window']} "
                          f"ended {end} and closing borrowings at {end}.") if estimated else "",
            )  # fmt: skip
    return None


def cost_of_capital(figs: list[dict[str, Any]], tax: Calc | None, equity: float, rates: dict[str, Any],
                    beta: dict[str, Any], bank: bool, *, model_date: str = "") -> list[Calc]:  # fmt: skip
    """Build model-date equity and debt costs on the valuation's common-share basis."""
    if not _number(equity) or equity <= 0:
        return []
    rf = Calc("risk_free_rate", f"Risk-free rate: the 10-year US Treasury yield on {long_date(rates['date'])}",
              float(rates["rate"]), "percent", f"market data from {rates.get('source', 'the rates source')}; not from "
              "a filing", ["market:model_treasury"])  # fmt: skip
    raw = float(beta["raw"])
    current = beta.get("estimator_version") == BETA_VERSION
    shrunk = BETA_WEIGHT * raw + (0.33 if current else 1 - BETA_WEIGHT)
    adjusted = min(max(shrunk, BETA_BOUNDS[0]), BETA_BOUNDS[1])
    b = Calc("equity_beta", f"Equity beta: the share's weekly returns against the {beta.get('index', 'market index')} "
             f"using {beta['weeks']} adjacent-week returns through {long_date(beta['end'])}, adjusted", adjusted, "ratio",
             f"{BETA_WEIGHT:g} x the measured beta of {rounded(raw, 2, grouping=False)} + {1 - BETA_WEIGHT:.2f} x 1, kept between "
             f"{BETA_BOUNDS[0]:g} and {BETA_BOUNDS[1]:g}; prices from {beta.get('source', 'the price source')}", ["market:model_beta"])  # fmt: skip
    if current:
        bound = f", bound at {adjusted:g}" if adjusted != shrunk else ""
        b.label = (
            f"Equity beta, {beta['observations'][0]['start_date']} to {beta['end']} ({beta['weeks']} pairs). "
            f"Raw slope {rounded(raw, 2, grouping=False)}, adjusted beta {rounded(shrunk, 2, grouping=False)}{bound}."
        )
        b.formula = f"0.67 × raw slope + 0.33, bounded between 0.4 and 2.0. {beta['source']} split-only returns vs SPY."
    ke = Calc("cost_of_equity", "Cost of equity", rf.value + b.value * EQUITY_RISK_PREMIUM, "percent",
              f"risk-free rate + beta x an equity risk premium of {EQUITY_RISK_PREMIUM:g}% (the premium is a stated "
              "convention)", ["calc:risk_free_rate", "calc:equity_beta"])  # fmt: skip
    out = [rf, b, ke]
    if bank:
        return out
    anchor = model_date or max((f["period_end"] for f in figs), default="")
    debt = standard_balance(figs, "debt", anchor)
    tax_rate = tax.value if tax and 0 <= tax.value <= 40 else STATUTORY_TAX
    tax_note = (f"the effective tax rate of {tax.display}" if tax and tax_rate == tax.value
                else f"a tax rate of {STATUTORY_TAX:g}% (the US federal rate; no usable effective rate was found)")  # fmt: skip
    tax_ids = ["calc:" + tax.id] if tax and tax_rate == tax.value else []
    if not debt:
        return out
    if debt["value"] == 0:
        return [*out, Calc("cost_of_capital", "Cost of capital", ke.value, "percent",
                           f"the cost of equity because borrowings at {anchor} are zero and require no interest expense", ["calc:cost_of_equity", *debt["ids"]])]  # fmt: skip
    # Without comparable interest expense, test every cost of debt from the risk-free rate to the cost of equity.
    kd = _borrowing_rate(figs, anchor) or _EstimatedCapitalCost(
        "cost_of_debt",
        "Cost of debt before tax",
        ke.value,
        "percent",
        "the cost of equity, the top of the plausible range, because no comparable interest expense was filed",
        ["calc:cost_of_equity"],
        estimate=f"No comparable interest expense was filed for {anchor}, so the cost of debt is set at the cost of "
        "equity, and every cost of debt from the risk-free rate to the cost of equity was tested.",
        uncertainty=ke.value - rf.value,
    )
    weight = equity / (equity + debt["value"])
    wacc = weight * ke.value + (1 - weight) * kd.value * (1 - tax_rate / 100)
    return [*out, kd, _EstimatedCapitalCost("cost_of_capital", "Cost of capital (weighted average)", wacc, "percent",
                     f"cost of equity x {rounded(weight * 100, 0)}% + cost of debt x (1 - tax rate) x {rounded((1 - weight) * 100, 0)}%, "
                     f"weighted by market common equity and carrying borrowings (a market-debt proxy) at {debt['period_end']}, "
                     f"with {tax_note}",
                     ["calc:cost_of_equity", "calc:cost_of_debt", "calc:model_market_equity", *debt["ids"], *tax_ids],
                     estimate=kd.estimate, uncertainty=(1 - weight) * (1 - tax_rate / 100) * (kd.uncertainty or 1))]  # fmt: skip


def derived_rate(calcs: list[Calc], bank: bool) -> dict[str, Any] | None:
    """Return a bounded three-case rate assumption from financing costs, or None if unavailable."""
    name, cid = ("cost_of_equity", "cost_of_equity") if bank else ("discount_rate", "cost_of_capital")
    k = next((c for c in calcs if c.id == cid), None)
    lo, hi = (5, 20) if bank else (4, 20)
    if k is None or not lo <= round(k.value, 1) <= hi:
        return None
    value = round(k.value, 1)
    ids = ["calc:" + c.id for c in calcs]
    result = {"name": name, "lower": value, "base": value, "upper": value, "evidence": ids, "derived": True,
            "reason": "Worked out by code from market data, not chosen: " + k.formula + ". The same rate is used in "
                      "all three scenarios; the sensitivity table shows the effect of a higher or lower rate."}  # fmt: skip
    if isinstance(k, _EstimatedCapitalCost) and k.estimate:
        result.update(estimate=k.estimate, uncertainty=k.uncertainty)
    return result


def _dated_number(row: dict[str, Any], field: str, date: str, anchor: str) -> bool:
    day = row.get(date)
    source = row.get("source")
    if not (_number(row.get(field)) and isinstance(day, str) and isinstance(source, str) and source.strip()):
        return False
    try:
        return dt.date.fromisoformat(day).isoformat() == day <= anchor
    except ValueError:
        return False


def _usable_beta(beta: dict[str, Any], anchor: str) -> bool:
    if not _dated_number(beta, "raw", "end", anchor) or beta.get("index") != "SPY":
        return False
    slope = beta_window_slope(beta, anchor)
    return slope is not None and math.isclose(slope, beta["raw"], rel_tol=1e-8, abs_tol=1e-10)


def model_capital(
    figs: list[dict[str, Any]],
    hist: list[Calc],
    valuation: dict[str, Any],
    price: dict[str, Any],
    rates: dict[str, Any],
    beta: dict[str, Any],
    bank: bool,
) -> dict[str, Any]:
    """Calculate a capital cost using the exact share denominator of the valuation."""
    date = valuation["valuation_date"]
    price = price.get("model_quote", price)
    record: dict[str, Any] = dict(status="unavailable", model_date=date, treasury=rates, beta=beta, quote=price)
    failures = [row["error"] for row in (rates, beta, price) if row.get("error")]
    if failures:
        return {**record, "reason": " ".join(failures)}
    if not _dated_number(rates, "rate", "date", date) or not _usable_beta(beta, date):
        return {**record, "reason": "Dated Treasury or SPY beta evidence is incomplete."}
    shares = valuation["shares"]
    cap = Calc(
        "model_market_equity",
        f"Market equity at the {long_date(price['date'])} close",
        price["price"] * shares["value"],
        "usd",
        f"USD as-traded close x common shares at {shares['period_end']}"
        + (f" in Class {shares['share_class']} equivalents" if shares.get("share_class") else ""),
        ["calc:fiscal_close_price", *shares["inputs"]],
    )
    known = [f for f in figs if f["period_end"] <= date]
    tax = max(
        (c for c in hist if c.id.startswith("tax_rate_") and c.id <= "tax_rate_" + date),
        key=lambda c: c.id,
        default=None,
    )
    capital = cost_of_capital(known, tax, cap.value, rates, beta, bank, model_date=date)
    rate = derived_rate(capital, bank)
    if not rate:
        reason = (
            "A comparable recent interest expense and carrying borrowing balance are required to derive the cost of capital."
            if not bank and not any(row.id == "cost_of_capital" for row in capital)
            else "The derived discount rate falls outside the valuation model's supported range."
        )
        return {**record, "reason": reason}
    rate["model_date"] = date
    record["confidence"] = "Estimated" if rate.get("estimate") else "Standard"
    return {**record, "status": "derived", "rate": rate, "calculations": [asdict(row) for row in [cap, *capital]]}


def market_authorities(valuation: dict[str, Any], company: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build input authorities for the separately validated model-date market observations."""
    record = valuation.get("market_rate", {})
    if record.get("status") != "derived" or record.get("model_date") != valuation.get("valuation_date"):
        return {}
    return {
        f"market:model_{key}": {
            "cik": company["cik"],
            "end": row[field],
            "start": "",
            "currency": currency,
            "period_type": "balance_sheet_date",
        }
        for key, field, currency in (("treasury", "date", ""), ("beta", "end", ""), ("quote", "date", "USD"))
        if (row := record.get(key))
    }
