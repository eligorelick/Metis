"""Market multiples and the cost of capital."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import asdict, dataclass
from itertools import accumulate
from typing import Any

from .figures import Calc, _series, rounded, trailing
from .input_confidence import standard_balance
from .market import BETA_VERSION, beta_window_slope
from .scorecard_inputs import finite_number as _number
from .share_reconciliation import listed_classes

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


def price_gap(close: float, cases: dict[str, float | None]) -> str:
    """Describe the distance to the closest available scenario using unrounded values."""
    gap, name = min(((close - v, k) for k, v in cases.items() if v is not None), key=lambda pair: abs(pair[0]))
    size = "less than $0.01" if round(abs(gap), 10) < 0.01 else "$" + rounded(abs(gap), 2)
    relation = f"{size} {'above' if gap > 0 else 'below'}" if gap else "at"
    return f"The close is {relation} the {name.lower()} value."


def price_calc(price: dict[str, Any]) -> Calc:
    """Cite the verified as-traded close for the model's common-share denominator."""
    return Calc("fiscal_close_price", f"Closing share price on {long_date(price['date'])}", float(price["price"]),
                "usd_per_share", f"market data from {price.get('source', 'the price source')}; not from a filing", [])  # fmt: skip


def _measure(latest: dict[str, Any], key: str, name: str, value: float, unit: str, formula: str, *inputs: str,
             url: str = "", **leaf: Any) -> dict[str, Any]:  # fmt: skip
    """One dated price measure; one with its own source address also carries that source as a market leaf."""
    row = asdict(Calc(key, name, value, unit, formula, list(inputs)))
    if url:
        source = dict(t="calc", display=leaf.get("end"), formula=latest["source"], url=url, inputs=[], start="",
                      currency="USD", period_type="balance_sheet_date", **leaf)  # fmt: skip
        row["market"] = {inputs[0]: source}
    return row


def price_calcs(snap: dict[str, Any], price: dict[str, Any], val: dict[str, Any], figs: list[dict[str, Any]],
                company: dict[str, Any], rivals: list[dict[str, Any]]) -> list[dict[str, Any]]:  # fmt: skip
    """Describe the saved closes and each company's P/E as dated calculations; missing data leaves out one measure."""
    saved = [] if price.get("history_error") else snap.get("history") or []
    rows = [r for r in saved if r.get("basis") == "split_adjusted_close" and _number(r.get("price"))]
    if not rows:
        return []
    end, close = rows[-1]["date"], rows[-1]["price"]
    a_year_before = f"{int(end[:4]) - 1}{end[4:]}"
    year = rows[max((i for i, r in enumerate(rows) if r["date"] <= a_year_before), default=len(rows)) :]
    shares = val.get("shares") or {}
    traded = [r["traded_value"] for r in rows[-50:] if "traded_value" in r]

    month_ends = list({r["date"][:7]: [r["date"], r["price"]] for r in year}.values())
    latest = _measure(rows[-1], "price_close", f"Latest close on {long_date(end)}", close, "usd_per_share",
                      "daily close, split-adjusted", "market:history", url=rows[-1]["source_url"],
                      label=f"{len(rows)} daily closes from {rows[0]['date']}", cik=str(company["cik"]), end=end,
                      omitted=[], points=month_ends)  # fmt: skip
    out = [latest]
    omitted = ["Less than a year of closes was saved, so the 52-week measures and averages are left out."]
    if year:
        measures, omitted = _year_measures(rows, year, snap, company)
        out += measures

    if price.get("date") == end and shares.get("value"):
        out.append(_measure(rows[-1], "price_market_value", f"Market value at the {long_date(end)} close",
                            price["price"] * shares["value"], "usd", f"close x common shares outstanding at "
                            f"{shares['period_end']}", "market:history", *shares["inputs"]))  # fmt: skip
    else:
        omitted.append(price.get("error") or "No filed share count matches the latest close.")

    if len(traded) == 50:
        out.append(_measure(rows[-1], "price_traded_value", f"Average daily traded value over the 50 sessions to "
                            f"{long_date(end)}", sum(traded) / 50, "usd", "mean of close x shares traded in each "
                            "session", "market:history"))  # fmt: skip
    else:
        omitted.append("Daily volume was not saved, so the average traded value is left out.")

    for rival in [{"ticker": company["ticker"]}, *rivals]:
        if multiple := _price_to_earnings(rival, rows, snap, figs, company):
            out.append(multiple)
    latest["market"]["market:history"]["omitted"] = omitted  # why each measure left out is missing, in order
    return out


def _year_measures(rows: list[dict[str, Any]], year: list[dict[str, Any]], snap: dict[str, Any],
                   company: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:  # fmt: skip
    """Return the measures that need a year of closes, and why any of them is left out."""
    start, end, close = year[0]["date"], rows[-1]["date"], rows[-1]["price"]
    out, omitted = [], []
    high = max(year, key=lambda r: r["price"])
    low = min(year, key=lambda r: r["price"])
    out.append(_measure(rows[-1], "price_high", f"52-week closing high, on {long_date(high['date'])}", high["price"],
                        "usd_per_share", f"highest close from {start} to {end}", "market:history"))  # fmt: skip
    out.append(_measure(rows[-1], "price_low", f"52-week closing low, on {long_date(low['date'])}", low["price"],
                        "usd_per_share", f"lowest close from {start} to {end}", "market:history"))  # fmt: skip
    out.append(_measure(rows[-1], "price_below_high", "Latest close below the 52-week closing high",
                        100 * (1 - close / high["price"]), "percent",
                        f"100 x (1 - close on {end} / high on {high['date']})", "market:history"))  # fmt: skip

    for n in (50, 200):
        if len(rows) >= n:
            out.append(_measure(rows[-1], f"price_average_{n}", f"Average close over the {n} sessions to "
                                f"{long_date(end)}", sum(r["price"] for r in rows[-n:]) / n, "usd_per_share",
                                f"mean of the closes from {rows[-n]['date']} to {end}", "market:history"))  # fmt: skip

    out.append(_measure(rows[-1], "price_return", f"Price return from {long_date(start)} to {long_date(end)}",
                        100 * (close / year[0]["price"] - 1), "percent",
                        "100 x (close / close a year earlier - 1); split-adjusted, dividends excluded",
                        "market:history"))  # fmt: skip

    spy = (snap.get("comparisons") or {}).get("SPY") or {}
    spy_closes = spy.get("closes") or {}
    if {start, end} <= spy_closes.keys():
        out.append(_measure(rows[-1], "price_spy_return", f"S&P 500 proxy (SPY) price return from {long_date(start)} "
                            f"to {long_date(end)}", 100 * (spy_closes[end] / spy_closes[start] - 1), "percent",
                            "100 x (SPY close / SPY close a year earlier - 1); split-adjusted, dividends excluded",
                            "market:spy", url=spy["source_url"], label="SPY daily closes", cik=str(company["cik"]),
                            end=end))  # fmt: skip
    else:
        omitted.append(spy.get("error") or "SPY closes on the same dates were not saved, so the market comparison "
                       "is left out.")  # fmt: skip

    # The largest fall from an earlier closing high: the trough and the highest close before it.
    peaks = accumulate((r["price"] for r in year), max)
    fall, trough = max((1 - year[i]["price"] / peak, i) for i, peak in enumerate(peaks))
    peak = max(year[: trough + 1], key=lambda r: r["price"])["date"]
    out.append(_measure(rows[-1], "price_drawdown", f"Largest fall from an earlier closing high, {long_date(peak)} "
                        f"to {long_date(year[trough]['date'])}", 100 * fall, "percent",
                        f"100 x (1 - close / highest earlier close), largest from {start} to {end}",
                        "market:history"))  # fmt: skip

    if paid := [d for d in snap.get("dividends", []) if start < d["date"] <= end]:
        total = sum(d["amount"] for d in paid)
        out.append(_measure(rows[-1], "price_dividend_yield", f"Dividend yield, twelve months to {long_date(end)}",
                            100 * total / close, "percent", f"100 x the ${total:g} a share with ex-dates from "
                            f"{paid[0]['date']} to {paid[-1]['date']} / latest close", "market:history"))  # fmt: skip
    else:
        omitted.append("No dividend went ex in the twelve months." if "dividends" in snap
                       else "Dividends were not saved with these prices.")  # fmt: skip
    return out, omitted


def _price_to_earnings(rival: dict[str, Any], rows: list[dict[str, Any]], snap: dict[str, Any],
                       figs: list[dict[str, Any]], company: dict[str, Any]) -> dict[str, Any] | None:  # fmt: skip
    """Return the company's or a rival's P/E, or None (a dash) for a missing price or EPS, a loss or a later split."""
    ticker = rival["ticker"]
    mine = ticker == company["ticker"]
    record: dict[str, Any] = (snap.get("comparisons") or {}).get(ticker) or {}
    if mine:
        splits = [s["effective_at"][:10] for s in snap.get("splits", [])]
        record = {"closes": {r["date"]: r["price"] for r in rows}, "splits": splits}
    annual = [f for f in figs if f["period_type"] == "fiscal_year" and f["company"] == ("" if mine else ticker)]
    year_end = (rival.get("report") or {}).get("period") or max((f["period_end"] for f in annual), default="")
    closes = record.get("closes")
    if not closes or not min(closes) <= year_end <= max(closes) or any(day > year_end for day in record["splits"]):
        return None
    eps = [f for f in annual if f["metric"] == "diluted_eps" and f["period_end"] == year_end]
    if any((f.get("authority") or {}).get("security_class") for f in eps):
        listings = [entry for f in eps for entry in f.get("common_listings", [])]
        classes = listed_classes(ticker.upper().replace(".", "-"), listings)
        if len(classes) != 1:
            return None
        eps = [f for f in eps if (f.get("authority") or {}).get("security_class") in classes]
    if any(f.get("confidence_blocker") or f.get("unit") != "USD/shares" for f in eps):
        return None
    if len({f["value"] for f in eps}) != 1 or eps[0]["value"] <= 0:
        return None
    latest = max(eps, key=lambda f: not f["id"].startswith("reader"))
    on = max(closes)
    return _measure(rows[-1], "price_to_earnings" if mine else f"rival_{ticker}_price_to_earnings",
                    f"{ticker} P/E: close on {long_date(on)} / diluted EPS for the fiscal year ended "
                    f"{long_date(year_end)}", closes[on] / latest["value"], "multiple",
                    "close / diluted earnings per share", "market:history" if mine else "market:peer_" + ticker,
                    latest["id"], url="" if mine else record["source_url"], label=f"{ticker} daily closes",
                    cik=str((rival.get("report") or {}).get("cik")), end=on)  # fmt: skip


def _borrowing_rate(figs: list[dict[str, Any]], anchor: str, floor: float) -> _EstimatedCapitalCost | None:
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
            notes = [f"The cost of capital for {anchor} uses interest expense for the {paid['window']} ended {end} "
                     f"and closing borrowings at {end}."] if end != anchor or paid["window"] != "fiscal year" else []  # fmt: skip
            if rate < floor:  # Older fixed coupons, or borrowings that rose in the year, sit below what new debt costs.
                notes.append(f"Interest over closing borrowings gives {rate:.2f}%, below the risk-free rate of "
                             f"{floor:.2f}%, so every cost of debt from it to the risk-free rate was tested.")  # fmt: skip
            return _EstimatedCapitalCost("cost_of_debt", "Cost of debt before tax", rate, "percent",
                f"interest expense for the {paid['window']} to {end} / closing borrowings at {end}",
                [*paid["ids"], *closing["ids"]], estimate=" ".join(notes), uncertainty=max(floor - rate, 1.0) if notes else 0.0)  # fmt: skip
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
        b.display = rounded(adjusted, 2, grouping=False)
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
    kd = _borrowing_rate(figs, anchor, rf.value) or _EstimatedCapitalCost(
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
    # Both weights at one precision, enough to show the smaller one, so that they add to 100%.
    places = len(rounded(min(weight, 1 - weight) * 100, 1, grouping=False).partition(".")[2])
    shown = round(weight * 100, places)
    return [*out, kd, _EstimatedCapitalCost("cost_of_capital", "Cost of capital (weighted average)", wacc, "percent",
                     f"cost of equity x {shown:.{places}f}% + cost of debt x (1 - tax rate) x {100 - shown:.{places}f}%, "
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
    if failures := [row["error"] for row in (rates, beta, price) if row.get("error")]:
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
    taxes = [c for c in hist if c.id.startswith("tax_rate_") and c.id <= "tax_rate_" + date]
    tax = max(taxes, key=lambda c: c.id, default=None)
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
        f"market:model_{key}": dict(
            cik=company["cik"], end=row[field], start="", currency=currency, period_type="balance_sheet_date"
        )
        for key, field, currency in (("treasury", "date", ""), ("beta", "end", ""), ("quote", "date", "USD"))
        if (row := record.get(key))
    }
