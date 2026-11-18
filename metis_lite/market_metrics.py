"""Market multiples and the cost of capital."""

from __future__ import annotations

import datetime as dt
from typing import Any

from .assumptions import BANK_ASSUMPTIONS, DCF_ASSUMPTIONS
from .figures import SHARE_PERIOD, Calc, _latest, _series, cash_total, debt_total, latest_shares, preferred_at

EQUITY_RISK_PREMIUM = 5.0  # percent: a stated convention, inside the 4% to 6% range in common use
BETA_WEIGHT = 0.67  # the measured beta is moved a third of the way to 1, the usual adjustment
BETA_BOUNDS = (0.4, 2.0)
DEBT_SPREAD = 1.5  # points over the risk-free rate, used when no interest expense figure is found
STATUTORY_TAX = 21.0  # percent: the US federal rate, used when no effective tax rate can be worked out

PRICE_ID = "close_price"


def long_date(day: str) -> str:
    """'2026-11-17' as 'November 17, 2026', the way the report writes a date."""
    try:
        d = dt.date.fromisoformat(day[:10])
    except ValueError:
        return day
    return f"{d:%B} {d.day}, {d.year}"


def price_calc(price: dict[str, Any] | None, who: str = "", prefix: str = "") -> Calc | None:
    """The latest closing share price as an item the report can cite. It is market data, not a calculation and
    not from a filing; it has no inputs."""
    if not price or not price.get("price"):
        return None
    return Calc(prefix + PRICE_ID, f"Closing share price{' of ' + who if who else ''} on {long_date(price['date'])}",
                float(price["price"]), "usd_per_share",
                f"market data from {price.get('source', 'the price source')}; not from a filing", [])  # fmt: skip


def market_calcs(figs: list[dict[str, Any]], calcs: list[Calc], price: dict[str, Any] | None, bank: bool) -> list[Calc]:
    """What the latest closing price means against the company's own reported figures: market value, enterprise
    value and the usual multiples. Arithmetic only; no view on whether the price is high or low."""
    px = price_calc(price)
    shares = latest_shares(figs)
    if px is None or price is None:
        return []
    out, date, pid = [px], long_date(price["date"]), "calc:" + PRICE_ID
    by_id = {c.id: c for c in calcs}
    eps = _series(figs, "diluted_eps", "fiscal_year")
    if eps and eps[max(eps)]["value"] > 0:
        e = eps[max(eps)]

        out.append(Calc("price_to_earnings", f"Price to earnings: the {date} close over diluted earnings per share "
                        f"for the year to {e['period_end']}", px.value / e["value"], "multiple",
                        "closing share price / diluted earnings per share", [pid, e["id"]]))  # fmt: skip
    recent = by_id.get("ttm_diluted_eps")
    if recent and recent.value > 0:
        out.append(Calc("price_to_earnings_ttm", f"Price to earnings: the {date} close over diluted earnings per "
                        f"share for the {recent.label.split(', ', 1)[1]}", px.value / recent.value, "multiple",
                        "closing share price / diluted earnings per share for the latest twelve months",
                        [pid, "calc:" + recent.id]))  # fmt: skip
    if not shares:
        return out
    cap = Calc("market_value", f"Market value of the shares at the {date} close", px.value * shares["value"], "usd",
               f"closing share price x diluted shares ({SHARE_PERIOD[shares['period_type']]} {shares['period_end']})",
               [pid, shares["id"]])  # fmt: skip
    out.append(cap)
    cap_id = "calc:" + cap.id
    fcfs = sorted(c.id for c in calcs if c.id.startswith("free_cash_flow_"))
    if fcfs and not bank:
        f = by_id[fcfs[-1]]
        out.append(Calc("free_cash_flow_yield", f"Free cash flow yield: {f.label.lower()} over the market value at "
                        f"the {date} close", f.value / cap.value * 100, "percent",
                        "free cash flow / market value of the shares", ["calc:" + f.id, cap_id]))  # fmt: skip
    returned = sorted(c.id for c in calcs if c.id.startswith("cash_returned_"))
    if returned:
        f = by_id[returned[-1]]
        out.append(Calc("cash_return_yield", f"Cash return yield: {f.label.lower()} over the market value at the "
                        f"{date} close", f.value / cap.value * 100, "percent",
                        "(dividends paid + share repurchases) / market value of the shares", ["calc:" + f.id, cap_id]))  # fmt: skip
    equity = _latest(figs, "total_equity")
    if equity and equity["value"] > 0:
        pref = preferred_at(figs, equity["period_end"])
        common = equity["value"] - (abs(pref["value"]) if pref else 0)
        if common > 0:
            out.append(Calc("price_to_book", f"Price to book: market value at the {date} close over shareholders' "
                            f"equity at {equity['period_end']}", cap.value / common, "multiple",
                            "market value of the shares / shareholders' equity" + (" less preferred stock" if pref else ""),
                            [cap_id, equity["id"], *([pref["id"]] if pref else [])]))  # fmt: skip
    cash, debt = cash_total(figs), debt_total(figs)
    if bank or not cash or not debt or cash["period_end"] != debt["period_end"]:
        return out
    pref = preferred_at(figs, debt["period_end"])
    ev = Calc("enterprise_value", f"Enterprise value at the {date} close (balance sheet at {debt['period_end']})",
              cap.value + debt["value"] - cash["value"] + (abs(pref["value"]) if pref else 0), "usd",
              f"market value of the shares + ({debt['what']}) - ({cash['what']})" + (" + preferred stock" if pref else ""),
              [cap_id, *debt["ids"], *cash["ids"], *([pref["id"]] if pref else [])])  # fmt: skip
    out.append(ev)
    rev, op = _series(figs, "revenue", "fiscal_year"), _series(figs, "operating_income", "fiscal_year")
    if rev and rev[max(rev)]["value"] > 0:
        x = rev[max(rev)]
        out.append(Calc("ev_to_revenue", f"Enterprise value over revenue for the year to {x['period_end']}",
                        ev.value / x["value"], "multiple", "enterprise value / revenue", ["calc:" + ev.id, x["id"]]))  # fmt: skip
    if op and op[max(op)]["value"] > 0:
        x = op[max(op)]
        out.append(Calc("ev_to_operating_income", f"Enterprise value over operating income for the year to {x['period_end']}",
                        ev.value / x["value"], "multiple", "enterprise value / operating income", ["calc:" + ev.id, x["id"]]))  # fmt: skip
    years = sorted(c.id for c in calcs if c.id.startswith("ebitda_"))
    ebitda = by_id.get("ttm_ebitda") or (by_id[years[-1]] if years else None)
    if ebitda and ebitda.value > 0:
        period = ebitda.label.split(", ", 1)[1]
        out.append(Calc("ev_to_ebitda", f"Enterprise value over EBITDA for the {period}", ev.value / ebitda.value,
                        "multiple", "enterprise value / EBITDA", ["calc:" + ev.id, "calc:" + ebitda.id]))  # fmt: skip
    return out


def cost_of_capital(figs: list[dict[str, Any]], calcs: list[Calc], rates: dict[str, Any] | None,
                    beta: dict[str, Any] | None, bank: bool) -> list[Calc]:  # fmt: skip
    """The discount rate worked out from market data instead of chosen: a cost of equity from the risk-free
    rate, the share's own beta and a stated equity risk premium; then, for a company that is not a bank, a cost of
    capital that weights it with the after-tax cost of debt by market value. Empty when the risk-free rate, the
    beta or the market value is missing; the valuation then falls back on a stated convention."""
    by_id = {c.id: c for c in calcs}
    cap = by_id.get("market_value")
    if not rates or not rates.get("rate") or not beta or beta.get("raw") is None or not cap or cap.value <= 0:
        return []
    rf = Calc("risk_free_rate", f"Risk-free rate: the 10-year US Treasury yield on {long_date(rates['date'])}",
              float(rates["rate"]), "percent", f"market data from {rates.get('source', 'the rates source')}; not from "
              "a filing", [])  # fmt: skip
    raw = float(beta["raw"])
    adjusted = min(max(BETA_WEIGHT * raw + (1 - BETA_WEIGHT), BETA_BOUNDS[0]), BETA_BOUNDS[1])
    b = Calc("equity_beta", f"Equity beta: the share's weekly returns against the {beta.get('index', 'market index')} "
             f"using {beta['weeks']} adjacent-week returns through {long_date(beta['end'])}, adjusted", adjusted, "ratio",
             f"{BETA_WEIGHT:g} x the measured beta of {raw:.2f} + {1 - BETA_WEIGHT:.2f} x 1, kept between "
             f"{BETA_BOUNDS[0]:g} and {BETA_BOUNDS[1]:g}; prices from {beta.get('source', 'the price source')}", [])  # fmt: skip
    ke = Calc("cost_of_equity", "Cost of equity", rf.value + b.value * EQUITY_RISK_PREMIUM, "percent",
              f"risk-free rate + beta x an equity risk premium of {EQUITY_RISK_PREMIUM:g}% (the premium is a stated "
              "convention)", ["calc:risk_free_rate", "calc:equity_beta"])  # fmt: skip
    out = [rf, b, ke]
    if bank:
        return out
    debt = debt_total(figs)
    rates_by_year = sorted(c.id for c in calcs if c.id.startswith("tax_rate_"))
    tax = by_id[rates_by_year[-1]] if rates_by_year else None
    tax_rate = tax.value if tax and 0 <= tax.value <= 40 else STATUTORY_TAX
    tax_note = (f"the effective tax rate of {tax.display}" if tax and tax_rate == tax.value
                else f"a tax rate of {STATUTORY_TAX:g}% (the US federal rate; no usable effective rate was found)")  # fmt: skip
    tax_ids = ["calc:" + tax.id] if tax and tax_rate == tax.value else []
    if not debt or debt["value"] <= 0:
        out.append(Calc("cost_of_capital", "Cost of capital", ke.value, "percent",
                        "the cost of equity (no borrowings were found on the balance sheet)", ["calc:cost_of_equity"]))  # fmt: skip
        return out
    interest = _series(figs, "interest_expense", "fiscal_year")
    paid = interest[max(interest)] if interest else None
    own = abs(paid["value"]) / debt["value"] * 100 if paid else None
    if paid and own is not None and 1 <= own <= 15:
        kd = Calc("cost_of_debt", "Cost of debt before tax", own, "percent",
                  f"interest expense for the year to {paid['period_end']} / debt at {debt['period_end']}",
                  [paid["id"], *debt["ids"]])  # fmt: skip
    else:
        kd = Calc("cost_of_debt", "Cost of debt before tax", rf.value + DEBT_SPREAD, "percent",
                  f"risk-free rate + {DEBT_SPREAD:g} points (a stated convention: no usable interest expense figure "
                  "was found)", ["calc:risk_free_rate"])  # fmt: skip
    weight = cap.value / (cap.value + debt["value"])
    wacc = weight * ke.value + (1 - weight) * kd.value * (1 - tax_rate / 100)
    out += [kd, Calc("cost_of_capital", "Cost of capital (weighted average)", wacc, "percent",
                     f"cost of equity x {weight * 100:.0f}% + cost of debt x (1 - tax rate) x {(1 - weight) * 100:.0f}%, "
                     f"weighted by the market value of the shares and the debt at {debt['period_end']}, with {tax_note}",
                     ["calc:cost_of_equity", "calc:cost_of_debt", "calc:market_value", *debt["ids"], *tax_ids])]  # fmt: skip
    return out


def derived_rate(calcs: list[Calc], bank: bool) -> dict[str, Any] | None:
    """The discount-rate assumption taken from cost_of_capital(): one value for all three scenarios, with the
    calculations it rests on. None when it was not worked out or falls outside the model's bounds."""
    name, cid = ("cost_of_equity", "cost_of_equity") if bank else ("discount_rate", "cost_of_capital")
    k = next((c for c in calcs if c.id == cid), None)
    lo, hi = (BANK_ASSUMPTIONS if bank else DCF_ASSUMPTIONS)[name]
    if k is None or not lo <= round(k.value, 1) <= hi:
        return None
    value = round(k.value, 1)
    ids = ["calc:" + c.id for c in calcs if c.id in ("cost_of_capital", "cost_of_equity", "cost_of_debt",
                                                      "risk_free_rate", "equity_beta")]  # fmt: skip
    return {"name": name, "lower": value, "base": value, "upper": value, "evidence": ids, "derived": True,
            "reason": "Worked out by code from market data, not chosen: " + k.formula + ". The same rate is used in "
                      "all three scenarios; the sensitivity table shows the effect of a higher or lower rate."}  # fmt: skip


def rival_market_calcs(figs: list[dict[str, Any]], prices: dict[str, dict[str, Any]]) -> list[Calc]:
    """Each rival's price to earnings at its latest close, from its own verified earnings per share."""
    out: list[Calc] = []
    for t in sorted(prices):
        px = price_calc(prices[t], t, f"rival_{t}_")
        eps = _series([f for f in figs if f.get("company") == t], "diluted_eps", "fiscal_year")
        if px is None or not eps or eps[max(eps)]["value"] <= 0:
            continue
        e = eps[max(eps)]
        if e.get("currency", "USD") != "USD":
            continue
        out += [px, Calc(f"rival_{t}_price_to_earnings", f"{t} price to earnings: the {long_date(prices[t]['date'])} close over "
                         f"diluted earnings per share for the year to {e['period_end']}", px.value / e["value"],
                         "multiple", "closing share price / diluted earnings per share", ["calc:" + px.id, e["id"]])]  # fmt: skip
    return out
