"""Scenario assumptions and valuation models."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import asdict
from typing import Any

from .assumptions import (
    BANK_ASSUMPTIONS,
    DCF_ASSUMPTIONS,
    SCENARIOS,
    STEADY,
    YEARS,
    check_assumptions,
)
from .figures import SHARE_PERIOD, Calc, _latest, _series, cash_total, debt_total, latest_shares, preferred_at, trailing
from .market_metrics import long_date, price_calc


def dcf(rev0: float, margin0: float, a: dict[str, float]) -> dict[str, float]:
    """Ten years of cash flow to the firm, then a growing perpetuity. Percent inputs.

    Revenue grows at the assumed rate for five years, then the rate fades in equal steps to the long-run rate by
    year ten. The operating margin moves in equal steps from today's level to the assumed level over the first
    five years. Reinvestment is the assumed share of after-tax operating profit for five years; after that it is
    growth divided by the return on new capital implied by the operating assumptions."""
    flows = annual_flows(rev0, margin0, a)
    r, gt = a["discount_rate"] / 100, a["terminal_growth"] / 100
    if r <= gt:
        raise ValueError("discount rate must exceed terminal growth")
    pv = sum(row["fcff"] / (1 + r) ** t for t, row in enumerate(flows[:YEARS], 1))
    pv_tv = flows[YEARS]["fcff"] / (r - gt) / (1 + r) ** YEARS
    rev, first = flows[YEARS - 1]["revenue"], flows[0]["fcff"]
    return {"revenue_final": rev, "pv_cash_flows": pv, "pv_terminal": pv_tv, "enterprise_value": pv + pv_tv,
            "fcf_year1": first}  # fmt: skip


def annual_flows(
    revenue: float, margin0: float, a: dict[str, float], first_fraction: float = 1.0
) -> list[dict[str, float]]:
    """The same annual forecast drives enterprise value and the fiscal-period record."""
    growth, terminal = a["revenue_growth"] / 100, a["terminal_growth"] / 100
    reinvest = a["reinvestment_rate"] / 100
    if growth > 0:
        inferred = growth / reinvest if reinvest > 0 else float("inf")
    else:
        inferred = a.get("recovery_roc", a["discount_rate"] / 100)
    roc = a.get("fixed_roc") or inferred
    rows = []
    for year in range(YEARS + 1):
        t = year + first_fraction
        g = growth + (terminal - growth) * min(1, max(0, (t - STEADY) / (YEARS - STEADY)))
        share = reinvest if t <= STEADY else g / roc
        if "fixed_roc" in a:
            share = g / roc
        margin = margin0 + (a["operating_margin"] / 100 - margin0) * min(1, t / STEADY)
        revenue *= (1 + g) ** (first_fraction if year == 0 else 1)
        rows.append(
            {
                "revenue": revenue,
                "operating_margin": margin * 100,
                "fcff": revenue * margin * (1 - a["tax_rate"] / 100) * (1 - share),
            }
        )
    return rows


def solve(f: Any, lo: float, hi: float) -> float | None:
    """The x between lo and hi where a rising function f crosses zero, or None when it does not cross there."""
    try:
        a, b = f(lo), f(hi)
    except (ValueError, ZeroDivisionError):
        return None
    if a > 0 or b < 0:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if f(mid) < 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def bank_value(equity: float, a: dict[str, float]) -> float:
    """Equity value from excess returns: book equity x (ROE - g) / (cost of equity - g)."""
    roe, coe, g = a["return_on_equity"] / 100, a["cost_of_equity"] / 100, a["long_term_growth"] / 100
    if coe <= g:
        raise ValueError("cost of equity must exceed growth")
    return equity * (roe * (1 + g / 2) - g) / (coe - g)


def model_start(figs: list[dict[str, Any]], by_id: dict[str, Calc], balance_date: str) -> dict[str, Any] | None:
    """Use one reported fiscal year and its closing balance sheet."""
    last = _series(figs, "revenue", "fiscal_year").get(balance_date)
    if not last:
        rev = by_id.get("ttm_revenue")
        ttm = trailing(figs, "revenue")
        if not rev or not ttm or ttm["period_end"] != balance_date:
            return None
        margin = by_id.get("ttm_operating_margin")
        return {
            "revenue": rev.value,
            "margin": margin,
            "period": f"the trailing twelve months to {balance_date}",
            "inputs": ["calc:ttm_revenue", *(["calc:ttm_operating_margin"] if margin else [])],
        }
    margin = by_id.get(f"operating_margin_{last['period_end']}")
    return {"revenue": last["value"], "margin": margin, "period": f"the fiscal year to {last['period_end']}",
            "inputs": list(dict.fromkeys([last["id"], *(margin.inputs if margin else [])])),
            "fcf": f"free_cash_flow_{last['period_end']}"}  # fmt: skip


def sensitivity(value: Any, vals: dict[str, float], rate: str, growth: str, shares: float) -> dict[str, Any]:
    """The base-scenario model value per share at a discount rate up to one point higher or lower and a long-run
    growth rate up to half a point higher or lower, every other base assumption unchanged. A cell is None where
    the rate does not exceed the growth."""
    rates = [round(vals[rate] + d, 2) for d in (-1.0, -0.5, 0.0, 0.5, 1.0)]
    growths = [round(vals[growth] + d, 2) for d in (-0.5, 0.0, 0.5)]
    rows: list[list[float | None]] = []
    for r in rates:
        row: list[float | None] = []
        for g in growths:
            try:
                row.append(value({**vals, rate: r, growth: g})[0] / shares)
            except ValueError:
                row.append(None)
        rows.append(row)
    return {"rate": rate, "growth": growth, "rates": rates, "growths": growths, "per_share": rows}


def fiscal_anchor(figs: list[dict[str, Any]], bank: bool) -> str:
    dates = _series(figs, "net_income" if bank else "revenue", "fiscal_year")
    if bank and not dates:
        dates = _series(figs, "diluted_shares", "fiscal_year")
    return max(dates, default="")


def measurement_date(figs: list[dict[str, Any]], bank: bool, reported_quarter: str = "") -> str:
    annual = fiscal_anchor(figs, bank)
    interim = max((f["period_end"] for f in figs if f["period_type"] in ("balance_sheet_date", "quarter")), default="")
    latest = max(annual, interim, reported_quarter)
    if latest == annual:
        return annual
    at = [f for f in figs if f["period_end"] == latest]
    if not latest_shares(at):
        return annual
    if bank:
        return latest if _latest(at, "total_equity") and preferred_at(at, latest) else annual
    revenue = trailing(figs, "revenue")
    return latest if revenue and revenue["period_end"] == latest and cash_total(at) and debt_total(at) else annual


def unsupported_drivers(assumptions: dict[str, Any]) -> list[str]:
    drivers = (
        "revenue_growth",
        "operating_margin",
        "reinvestment_rate",
        "terminal_growth",
        "return_on_equity",
        "long_term_growth",
    )
    return [name.replace("_", " ") for name in drivers if assumptions.get(name, {}).get("plain")]


def valuation(
    figs: list[dict[str, Any]],
    calcs: list[Calc],
    assumptions: list[dict[str, Any]],
    bank: bool,
    price: dict[str, Any] | None = None,
    *,
    preserve_scenarios: bool = False,
    reported_quarter: str = "",
) -> dict[str, Any]:
    """Three scenarios of model value per share. Judgment: the assumptions are choices."""
    found, problems = check_assumptions(assumptions, bank)
    if preserve_scenarios and not problems:
        # Archived valuations already name each scenario. Retain even rate spreads that today's model holds fixed.
        found = {a["name"]: dict(a) for a in assumptions if a["name"] in found}
        for name, a in found.items():
            lo, hi = (BANK_ASSUMPTIONS if bank else DCF_ASSUMPTIONS)[name]
            if any(not lo <= a[s] <= hi for s in SCENARIOS):
                problems.append(f"{name} saved assumption outside {lo} to {hi}")
    result: dict[str, Any] = {"method": "excess returns on equity" if bank else "discounted cash flow to the firm",
                              "horizon": "a perpetual excess-return formula on book equity" if bank
                              else f"{YEARS} forecast years (growth as assumed for {STEADY}, then fading to the "
                              "long-run rate), then a growing perpetuity",
                              "assumptions": found, "problems": problems, "scenarios": {}, "calcs": []}  # fmt: skip
    anchor = fiscal_anchor(figs, bank)
    result["fiscal_anchor"] = anchor
    anchor = measurement_date(figs, bank, reported_quarter)
    result["measurement_date"] = anchor
    if reported_quarter > anchor:
        result["start_note"] = (
            f"The quarter ended {reported_quarter} is newer. Its verified figures do not provide all the "
            f"matching inputs for this model. The valuation uses the fiscal year ended {anchor}."
        )
    metric = "net_income" if bank else "revenue"
    fy = _series(figs, metric, "fiscal_year").get(result["fiscal_anchor"])
    trail = trailing(figs, metric)
    result["starting_figures"] = {
        "measure": "Net income" if bank else "Revenue",
        "fiscal_end": result["fiscal_anchor"],
        "fiscal": fy["value"] if fy else None,
        "trailing_end": trail["period_end"] if trail else "",
        "trailing": trail["value"] if trail else None,
    }
    at = [f for f in figs if f["period_end"] == anchor]
    shares = latest_shares([f for f in figs if f["period_end"] <= anchor])
    if not shares:
        problems.append("no verified diluted share count above zero")
    if problems:
        return result
    assert shares is not None
    result["shares"] = {k: shares[k] for k in ("id", "value", "period_type", "period_end")}
    by_id = {c.id: c for c in calcs}
    start: dict[str, Any] | None = None
    if bank:
        eq = _latest(at, "total_equity")
        if not eq:
            problems.append("no verified shareholders' equity")
            return result
        pref = preferred_at(figs, eq["period_end"])  # the return on common equity applies to common equity
        if not pref:
            problems.append("not comparable: preferred equity at the common equity measurement date is unverified")
            return result
        common = eq["value"] - abs(pref["value"])
        result["equity_base"] = f"shareholders' equity at {anchor} less verified preferred stock"
        inputs = [eq["id"], pref["id"], shares["id"]]

        def value(vals: dict[str, float]) -> tuple[float, dict[str, float]]:
            return bank_value(common, vals), {"common_equity": common}

    else:
        cash, debt = cash_total(at), debt_total(at)
        start = model_start(figs, by_id, debt["period_end"] if debt else "")
        if not start:
            problems.append("no verified revenue")
            return result
        if not cash or not debt:
            problems.append("cash or debt is missing for the valuation")
            return result
        margin = start["margin"]
        if not margin:  # some income statements print no operating income line
            result["margin_note"] = (f"No operating income line was found for {start['period']}, so the "
                                     "operating margin is held at the assumed level from the first year.")  # fmt: skip
        if cash["period_end"] != debt["period_end"]:
            problems.append("cash and debt are not for the same balance sheet date")
            return result
        pref = preferred_at(figs, debt["period_end"])  # preferred holders come before common holders
        bridge = cash["value"] - debt["value"] - (abs(pref["value"]) if pref else 0)
        result["equity_base"] = (f"value of operations + ({cash['what']}) - ({debt['what']})"
                                 + (" - preferred stock" if pref else "") + f", at {debt['period_end']}")  # fmt: skip
        result["base_period"] = start["period"]
        inputs = [*start["inputs"], *cash["ids"], *debt["ids"], *([pref["id"]] if pref else []), shares["id"]]
        revenue = float(start["revenue"])
        result["forecast_inputs"] = {"revenue": revenue, "margin": margin.value / 100 if margin else None}

        # A contraction with positive investment cannot identify the return on new capital once growth resumes.
        # Use the company's base return when available, so a downside case cannot gain an arbitrary higher return.
        base_growth = found["revenue_growth"]["base"]
        base_investment = found["reinvestment_rate"]["base"]
        recovery = (
            base_growth / base_investment
            if base_growth > 0 and base_investment > 0
            else found["discount_rate"]["base"] / 100
        )
        result["forecast_inputs"]["recovery_roc"] = recovery
        if min(found["revenue_growth"][s] for s in SCENARIOS) <= 0:
            source = (
                "company's base growth and reinvestment"
                if base_growth > 0 and base_investment > 0
                else "discount-rate convention"
            )
            result["recovery_note"] = (
                f"For a scenario with flat or falling initial revenue, the return used as growth recovers is {100 * recovery:.2f}% ({source})."
            )

        def value(vals: dict[str, float]) -> tuple[float, dict[str, float]]:
            detail = dcf(
                revenue,
                margin.value / 100 if margin else vals["operating_margin"] / 100,
                {**vals, "recovery_roc": recovery},
            )
            return detail["enterprise_value"] + bridge, detail

    calcs_out: list[Calc] = []
    scenarios: dict[str, dict[str, float]] = {}  # published only when all three succeed and are in order
    started = f", starting from {start['period']}" if start else ""
    range_label = "Illustrative model value per share" if unsupported_drivers(found) else "Model value per share"
    for s in SCENARIOS:
        vals = {n: float(a[s]) for n, a in found.items()}
        try:
            equity, detail = value(vals)
        except ValueError as exc:
            problems.append(f"{s}: {exc}")
            return result
        per_share = equity / shares["value"]
        scenarios[s] = {**detail, "equity_value": equity, "per_share": per_share}
        calcs_out.append(Calc(f"value_per_share_{s}", f"{range_label}, {s} scenario (judgment)", per_share,
                              "usd_per_share", f"{result['method']} with the {s} assumptions ("
                              + ", ".join(f"{n.replace('_', ' ')} {v:g}%" for n, v in vals.items())
                              + f"){started}, on {result['equity_base']}, divided by {shares['value'] / 1e6:,.1f} "
                              f"million diluted shares ({SHARE_PERIOD[shares['period_type']]} {shares['period_end']})",
                              inputs))  # fmt: skip
    values = [scenarios[s]["per_share"] for s in SCENARIOS]
    if not values[0] <= values[1] <= values[2]:
        problems.append("the scenario values are not in order (lower, base, upper)")
        return result
    result["scenarios"] = scenarios
    base_vals = {n: float(a["base"]) for n, a in found.items()}
    rate, growth = ("cost_of_equity", "long_term_growth") if bank else ("discount_rate", "terminal_growth")
    result["sensitivity"] = sensitivity(value, base_vals, rate, growth, shares["value"])
    cross = _cross_checks(by_id, base_vals, scenarios["base"], shares, price, result, start, value)
    for row in cross:
        if row.id.startswith("implied_"):
            row.inputs = list(dict.fromkeys([*row.inputs, *inputs]))
        elif start and row.id == "model_fcf_first_year":
            row.inputs = start["inputs"]
    calcs_out += cross
    result["calcs"] = [asdict(c) for c in calcs_out]
    return result


def _cross_checks(by_id: dict[str, Calc], vals: dict[str, float], base: dict[str, float], shares: dict[str, Any],
                  price: dict[str, Any] | None, result: dict[str, Any], start: dict[str, Any] | None,
                  value: Any) -> list[Calc]:  # fmt: skip
    """Two checks on the base scenario, shown beside it: its first-year free cash flow against the latest reported
    one, and the growth (or, for a bank, the return on equity) that would make the model value equal the fiscal
    closing price with every other base assumption unchanged. Arithmetic on judgment; not a forecast."""
    out: list[Calc] = []
    anchor = result["measurement_date"]
    earliest = (dt.date.fromisoformat(anchor) - dt.timedelta(days=6)).isoformat()
    quote = None
    if price and price.get("as_of", price.get("date")) == anchor and earliest <= price.get("date", "") <= anchor:
        quote = price_calc(price, prefix="fiscal_")
    px, on = 0.0, ""
    if quote and math.isfinite(quote.value) and quote.value > 0 and price:
        out.append(quote)
        px, on = quote.value, long_date(price["date"])
    else:
        detail = price.get("error") if price else None
        result["implied_note"] = (
            f"Price-implied {'return on equity' if start is None else 'growth'} is unavailable at the balance sheet date {anchor}. "
            + (str(detail).capitalize() + "." if detail else "A closing price for that date could not be verified.")
        )
    if start is None:  # a bank
        common = base["common_equity"]
        if px and common > 0:
            coe, g = vals["cost_of_equity"], vals["long_term_growth"]
            roe = (g + px * shares["value"] / common * (coe - g)) / (1 + g / 200)
            out.append(Calc("implied_return_on_equity", "Return on equity at which the model value equals the "
                            f"{on} closing price, other base assumptions unchanged (judgment)", roe,
                            "percent", "[growth + (market value / common equity) x (cost of equity - growth)] / (1 + growth / 2)",
                            ["calc:fiscal_close_price", shares["id"]]))  # fmt: skip
        return out
    first = start["inputs"][0]  # the revenue the model starts from
    out.append(Calc("model_fcf_first_year", "Free cash flow to the firm in the first forecast year, base scenario "
                    "(model, judgment)", base["fcf_year1"], "usd",
                    "revenue x (1 + growth) x operating margin x (1 - tax rate) x (1 - reinvestment rate), with the "
                    f"base assumptions, starting from {start['period']}", [first]))  # fmt: skip
    fcf = next((by_id[k] for k in sorted(by_id, reverse=True) if k.startswith("fcff_")), None)
    if fcf:
        result["fcf_check"] = {"model": "calc:model_fcf_first_year", "reported": "calc:" + fcf.id}
    else:
        result["fcf_note"] = (
            "Not comparable: no historical cash flow to all investors with verified interest and tax inputs."
        )
    if px and (vals["reinvestment_rate"] <= 0 or vals["revenue_growth"] <= 0):
        result["implied_note"] = (
            "No positive finite base-case return on new capital can be inferred from base growth and reinvestment. Price-implied growth is unavailable."
        )
        return out
    if px:
        roc = vals["revenue_growth"] / vals["reinvestment_rate"]
        result["implied_roc_percent"] = roc * 100

        def gap(growth: float) -> float:
            return float(value({**vals, "fixed_roc": roc, "revenue_growth": growth})[0]) / shares["value"] - px

        growth_lo, growth_hi = DCF_ASSUMPTIONS["revenue_growth"]
        invest_lo, invest_hi = DCF_ASSUMPTIONS["reinvestment_rate"]
        lo, hi = max(float(growth_lo), roc * invest_lo), min(float(growth_hi), roc * invest_hi)
        if not invest_lo <= vals["terminal_growth"] / roc <= invest_hi:
            result["implied_note"] = (
                f"At the base return on new capital of {roc * 100:.2f}%, terminal growth requires reinvestment outside the model range of {invest_lo}% to {invest_hi}%."
            )
            return out
        # A fixed return can make value fall as growth rises. Search for crossings in both directions.
        roots: list[float] = []
        for i in range(180):
            left, right = lo + (hi - lo) * i / 180, lo + (hi - lo) * (i + 1) / 180
            if gap(left) * gap(right) <= 0:
                root = solve(gap if gap(left) <= 0 else lambda g: -gap(g), left, right)
                if root is not None and not any(abs(root - r) < 1e-6 for r in roots):
                    roots.append(root)
        implied = roots[0] if len(roots) == 1 else None
        note = ""
        if not roots:
            note = f"No solution over {lo:g}% to {hi:g}% growth within the model's {invest_lo}% to {invest_hi}% reinvestment range."
        elif len(roots) > 1:
            note = "Multiple growth rates match the price: " + ", ".join(f"{root:.2f}%" for root in roots) + "."
        result["implied_note"] = f"Return on new capital held at {roc * 100:.2f}% in every forecast year. " + note
        if implied is not None:
            out.append(Calc("implied_revenue_growth", "Revenue growth for the next five years at which the model "
                            f"value equals the {on} closing price, at a fixed {roc*100:.2f}% return on new capital "
                            "(judgment)", implied, "percent",
                            "the growth rate that makes the base-scenario model value per share equal the closing "
                            "share price", ["calc:fiscal_close_price", first, shares["id"]]))  # fmt: skip
    return out
