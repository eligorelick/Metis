"""Market multiples and the cost of capital."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from itertools import accumulate
from operator import itemgetter
from typing import Any

from .figures import Calc, Row, _series, rounded, trailing
from .financial_history import BRIDGE_BALANCES
from .input_confidence import standard_balance
from .market import CLOSE_TOLERANCE_DAYS, annual_window, beta_window_slope, report_day
from .reference_data import REPORT_LABELS
from .scorecard_inputs import finite_number as _number
from .scorecard_inputs import iso_day
from .share_reconciliation import listed_classes
from .treasury import MAX_AGE as YIELD_MAX_AGE

EQUITY_RISK_PREMIUM = 5.0  # percent: a stated convention, inside the 4% to 6% range in common use
BETA_WEIGHT = 0.67  # the measured beta is moved a third of the way to 1, the usual adjustment
BETA_BOUNDS = (0.4, 2.0)
INTEREST_COVER = 3  # a stated convention: below this many times, operating profit covers interest only thinly
BORROWING = REPORT_LABELS["borrowing_cost"]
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


def share_caption(shares: Mapping[str, Any], *, common: str = "common shares outstanding at") -> str:
    """Identify the date or duration of the denominator and the listed share class."""
    basis = "diluted weighted-average common shares for the period ended" if shares.get("diluted") else common
    equivalents = f" in Class {shares['share_class']} equivalents" if shares.get("share_class") else ""
    return f"{basis} {shares['period_end']}{equivalents}"


def price_calc(price: Row) -> Calc:
    """Cite the verified as-traded close for the model's common-share denominator."""
    return Calc("fiscal_close_price", f"Closing share price on {long_date(price['date'])}", float(price["price"]),
                "usd_per_share", f"market data from {price.get('source', 'the price source')}; not from a filing", [])  # fmt: skip


def _measure(key: str, value: float, *inputs: str, source: str = "market:history", **fields: Any) -> Row:
    """Render the formula and label for a measured result, keeping its exact input IDs."""
    spec = REPORT_LABELS["price_measures"][key]
    name = f"price_{key}" + (f"_{fields['sessions']}" if key == "average" else "")
    label, formula = (spec[k].format(**fields) for k in ("label", "formula"))
    return asdict(Calc(name, label, value, spec["unit"], formula, [source, *inputs]))


def _cite(row: Row, latest: Row, end: str, url: str, cik: Any, label: str, **details: Any) -> None:
    source = dict(t="calc", display=end, formula=latest["source"], url=url, inputs=[], start="", currency="USD")
    source.update(period_type="balance_sheet_date", label=label, cik=str(cik), end=end, **details)
    row["market"] = {row["inputs"][0]: source}


def _positive(value: Any) -> bool:
    return _number(value) and value > 0


def price_calcs(snap: Row, price: Row, val: Row, figs: list[Row], company: Row, rivals: list[Row]) -> list[Row]:
    """Describe the saved closes and each company's P/E, isolating gaps in optional market data."""
    saved = [] if price.get("history_error") else snap.get("history") or []
    rows = [r for r in saved if r.get("basis") == "split_adjusted_close" and _positive(r.get("price"))]
    if not rows:
        return []
    latest = rows[-1]
    end, date = latest["date"], long_date(latest["date"])
    comparisons = snap.get("comparisons")
    if not isinstance(comparisons, dict):
        comparisons = {}
    snap = dict(snap, comparisons={k: v for k, v in comparisons.items() if isinstance(v, dict)})
    dates = [iso_day(r["date"]) for r in rows]
    window = annual_window(dates, report_day(company, end))
    year = rows[window[0] :] if window else []
    points = list({r["date"][:7]: [r["date"], r["price"]] for r in year}.values())
    omitted: list[str] = []
    label = f"{len(rows)} daily closes from {rows[0]['date']}"
    out = [_measure("close", latest["price"], date=date)]
    _cite(out[0], latest, end, latest["source_url"], company["cik"], label, omitted=omitted, points=points)
    if window:
        out.extend(_year_measures(rows, year, snap, company, window[1], omitted))
    else:
        omitted.append(REPORT_LABELS["short_price_history"])
    shares = val.get("shares") or {}
    if price.get("date") == end and _positive(shares.get("value")) and _positive(price.get("price")):
        label = "Estimated market value" if shares.get("diluted") else "Market value"
        value = price["price"] * shares["value"]
        caption = share_caption(shares)
        out.append(_measure("market_value", value, *shares["inputs"], date=date, label=label, shares=caption))
    else:
        omitted.append(price.get("error") or "No filed share count matches the latest close.")
    traded = [r["traded_value"] for r in rows[-50:] if _positive(r.get("traded_value"))]
    if len(traded) == 50:
        out.append(_measure("traded_value", sum(traded) / 50, date=date))
    else:
        omitted.append("Daily volume was not saved, so the average traded value is left out.")
    for issuer in [company, *rivals]:
        if multiple := _price_to_earnings(issuer, rows, snap, figs, company):
            out.append(multiple)
    return out


def _year_measures(
    rows: list[Row], year: list[Row], snap: Row, company: Row, anniversary: dt.date, omitted: list[str]
) -> list[Row]:
    latest = rows[-1]
    start, end, close = year[0]["date"], latest["date"], latest["price"]
    boundary = (dt.date.fromisoformat(end) - dt.timedelta(weeks=52)).isoformat()
    weeks = [r for r in year if r["date"] >= boundary]
    out = []
    high, low = (select(weeks, key=itemgetter("price")) for select in (max, min))
    for kind, point, select in (("high", high, max), ("low", low, min)):
        # Retain an older, longer proof only if the exact session is still the 52-week extreme.
        prior = snap.get("schema_version") == 1 and select(year, key=itemgetter("price")) == point
        first = start if prior else weeks[0]["date"]
        out.append(_measure(kind, point["price"], date=long_date(point["date"]), start=first, end=end))
    out.append(_measure("below_high", 100 * (1 - close / high["price"]), end=end, peak=high["date"]))
    opening, date = long_date(start), long_date(end)
    for n in (50, 200):
        if len(rows) >= n:
            mean = sum(r["price"] for r in rows[-n:]) / n
            out.append(_measure("average", mean, sessions=n, date=date, start=rows[-n]["date"], end=end))
    out.append(_measure("return", 100 * (close / year[0]["price"] - 1), opening=opening, date=date))
    spy = snap["comparisons"].get("SPY", {})
    prices = spy.get("closes")
    if spy.get("source_url") and isinstance(prices, dict) and all(_positive(prices.get(d)) for d in (start, end)):
        change = 100 * (prices[end] / prices[start] - 1)
        comparison = _measure("spy_return", change, source="market:spy", opening=opening, date=date)
        _cite(comparison, latest, end, spy["source_url"], company["cik"], "SPY daily closes")
        out.append(comparison)
    else:
        omitted.append(spy.get("error") or REPORT_LABELS["missing_spy_closes"])
    peaks = accumulate((r["price"] for r in year), max)
    fall, trough = max((1 - year[i]["price"] / peak, i) for i, peak in enumerate(peaks))
    peak_date = long_date(max(year[: trough + 1], key=itemgetter("price"))["date"])
    low_date = long_date(year[trough]["date"])
    out.append(_measure("drawdown", 100 * fall, start=start, end=end, peak=peak_date, trough=low_date))
    try:
        paid = [d for d in snap["dividends"] if anniversary < iso_day(d["date"]) <= iso_day(end)]
    except (KeyError, TypeError, ValueError):
        paid = None
    if paid and all(_positive(d.get("amount")) for d in paid):
        total = sum(d["amount"] for d in paid)
        first, last = paid[0]["date"], paid[-1]["date"]
        out.append(_measure("dividend_yield", 100 * total / close, date=date, total=total, first=first, last=last))
    elif paid != []:
        omitted.append("Dividends were not saved with these prices.")
    else:
        omitted.append("No dividend went ex in the twelve months.")
    return out


def _price_to_earnings(issuer: Row, rows: list[Row], snap: Row, figs: list[Row], company: Row) -> Row | None:
    ticker = issuer["ticker"]
    mine = ticker == company["ticker"]
    if (issuer if mine else issuer.get("report") or {}).get("depositary"):
        return None  # the price is for one depositary share, the earnings for one ordinary share
    record = snap if mine else snap["comparisons"].get(ticker, {})
    annual = [f for f in figs if f["period_type"] == "fiscal_year" and f["company"] == ("" if mine else ticker)]
    fiscal = (issuer.get("report") or {}).get("period") or max((f["period_end"] for f in annual), default="")
    try:
        cutoff = report_day(company, rows[-1]["date"])
        closes = {r["date"]: r["price"] for r in rows} if mine else record["closes"]
        splits = [s["effective_at"][:10] for s in snap["splits"]] if mine else record["splits"]
        on = max(day for day in closes if day <= cutoff.isoformat())
        if not min(closes) <= fiscal <= on or any(iso_day(day) > iso_day(fiscal) for day in splits):
            return None
        if not _positive(closes[on]) or (cutoff - iso_day(on)).days > CLOSE_TOLERANCE_DAYS:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    eps = [f for f in annual if f["metric"] == "diluted_eps" and f["period_end"] == fiscal]
    if any((f.get("authority") or {}).get("security_class") for f in eps):
        listings = [entry for f in eps for entry in f.get("common_listings", [])]
        classes = listed_classes(ticker.upper().replace(".", "-"), listings)
        if len(classes) != 1:
            return None
        eps = [f for f in eps if (f.get("authority") or {}).get("security_class") in classes]
    if any(f.get("confidence_blocker") or f.get("unit") != "USD/shares" for f in eps):
        return None
    if len({f["value"] for f in eps}) != 1 or not _positive(eps[0]["value"]):
        return None
    latest = max(eps, key=lambda f: not f["id"].startswith("reader"))
    source = "market:history" if mine else "market:peer_" + ticker
    value = closes[on] / latest["value"]
    dates = dict(date=long_date(on), fiscal=long_date(fiscal))
    result = _measure("to_earnings", value, latest["id"], source=source, ticker=ticker, **dates)
    if not mine:
        if not record.get("source_url"):
            return None
        result["id"] = f"rival_{ticker}_price_to_earnings"
        cik = (issuer.get("report") or {}).get("cik")
        _cite(result, rows[-1], on, record["source_url"], cik, f"{ticker} daily closes")
    return result


def _filed_interest(figs: list[Row], anchor: str) -> list[Row]:
    """List the filed interest of recent periods, newest first, with cash paid after every filed expense."""
    paid: list[Row] = []
    for metric in ("interest_expense", "statement_interest", "statement_cash_interest"):
        if (ttm := trailing(figs, metric)) and ttm["period_end"] == anchor:
            paid.append({**ttm, "metric": metric, "window": "trailing twelve months"})
        annuals = _series(figs, metric, "fiscal_year")
        end = max((day for day in annuals if day <= anchor), default="")
        if end and (iso_day(anchor) - iso_day(end)).days < 350:
            paid.append({**annuals[end], "window": "fiscal year", "ids": [annuals[end]["id"]]})
    return sorted(paid, key=lambda row: (row["metric"] != "statement_cash_interest", row["period_end"]), reverse=True)


def _borrowing_rate(figs: list[Row], anchor: str, floor: float, ceiling: float) -> _EstimatedCapitalCost:
    """Price debt at filed interest over the average filed borrowings, and never below the Treasury yield."""
    name = "cost_of_debt", "Cost of debt before tax"
    for paid in _filed_interest(figs, anchor):
        end, window = paid["period_end"], paid["window"]
        dates = {f["period_end"] for f in figs if 0 <= (iso_day(end) - iso_day(f["period_end"])).days <= 380}
        owed = [balance for day in sorted(dates) if (balance := standard_balance(figs, "debt", day))]
        average = sum(balance["value"] for balance in owed) / max(len(owed), 1)
        if average <= 0 or (rate := paid["value"] / average * 100) <= 0:
            continue
        ids = [*paid["ids"], *(i for balance in owed for i in balance["inputs"])]
        kind = "cash interest paid" if paid["metric"] == "statement_cash_interest" else "interest expense"
        formula = (f"{kind} for the {window} to {end} / average filed borrowings at "
                   f"{', '.join(balance['period_end'] for balance in owed)}")  # fmt: skip
        if rate >= floor:
            return _EstimatedCapitalCost(*name, rate, "percent", formula, ids)
        # Older fixed coupons sit below what new debt costs, and thin cover makes new debt dearer still.
        annual = _series(figs, "operating_income", "fiscal_year").get(end)
        profit = annual if window == "fiscal year" else trailing(figs, "operating_income")
        covered = profit and profit["period_end"] == end and profit["value"] >= INTEREST_COVER * paid["value"]
        top = floor + 1 if covered else ceiling
        return _EstimatedCapitalCost(*name, floor, "percent", BORROWING["floor"].format(formula, rate),
            ["calc:risk_free_rate", *ids], uncertainty=top - floor,
            estimate=BORROWING["covered" if covered else "thin"].format(rate, floor, top, INTEREST_COVER))  # fmt: skip
    return _EstimatedCapitalCost(*name, ceiling, "percent", BORROWING["unfiled"], ["calc:cost_of_equity"],
        estimate=BORROWING["unfiled_note"].format(anchor), uncertainty=floor - ceiling)  # fmt: skip


def cost_of_capital(figs: list[Row], tax: Calc | None, equity: float, rates: Row, beta: Row, bank: bool, *,
                    model_date: str = "", bridge: Row | None = None) -> list[Calc]:  # fmt: skip
    """Build model-date costs of equity and debt, and of the business without the cash the valuation adds separately."""
    if not _number(equity) or equity <= 0:
        return []
    rf = Calc("risk_free_rate", f"Risk-free rate: the 10-year US Treasury yield on {long_date(rates['date'])}",
              float(rates["rate"]), "percent", f"market data from {rates.get('source', 'the rates source')}; not from "
              "a filing", ["market:model_treasury"])  # fmt: skip
    shrunk = BETA_WEIGHT * beta["raw"] + 0.33
    adjusted = min(max(shrunk, BETA_BOUNDS[0]), BETA_BOUNDS[1])
    bound = f", bound at {adjusted:g}" if adjusted != shrunk else ""
    b = Calc("equity_beta", f"Equity beta, {beta['observations'][0]['start_date']} to {beta['end']} ({beta['weeks']} pairs). "
             f"Raw slope {rounded(beta['raw'], 2, grouping=False)}, adjusted beta {rounded(shrunk, 2, grouping=False)}{bound}.",
             adjusted, "ratio", f"0.67 × raw slope + 0.33, bounded between 0.4 and 2.0. {beta['source']} split-only returns vs SPY.",
             ["market:model_beta"], display=rounded(adjusted, 2, grouping=False))  # fmt: skip
    ke = Calc("cost_of_equity", "Cost of equity", rf.value + b.value * EQUITY_RISK_PREMIUM, "percent",
              f"risk-free rate + beta x an equity risk premium of {EQUITY_RISK_PREMIUM:g}% (the premium is a stated "
              "convention)", ["calc:risk_free_rate", "calc:equity_beta"])  # fmt: skip
    out = [rf, b, ke]
    anchor = model_date or max((f["period_end"] for f in figs), default="")
    assets = [label for _, label, sign in BRIDGE_BALANCES if sign > 0]
    liquid = [c for c in (bridge or {}).get("components", []) if c["name"] in assets and c["value"]]
    cash = sum(c["value"] for c in liquid)
    if bank or not (debt := standard_balance(figs, "debt", anchor)) or equity + debt["value"] <= cash:
        return out
    business = equity + debt["value"] - cash
    owed, held = debt["value"] / business, cash / business
    # One precision for every weight, enough to show the smallest one, so that they add to 100%.
    places = max(len(rounded(weight * 100, 1, grouping=False).partition(".")[2]) for weight in (owed, held))
    less, plus = (round(weight * 100, places) for weight in (held, owed))
    formula = f"cost of equity x {100 + less - plus:.{places}f}%"
    minus = f" - Treasury yield x {less:.{places}f}%" if cash else ""
    inputs = [
        "calc:cost_of_equity",
        "calc:model_market_equity",
        *debt["ids"],
        *(i for c in liquid for i in c["inputs"]),
    ]
    inputs += ["calc:risk_free_rate"] * bool(cash)
    value = (equity * ke.value - cash * rf.value) / business
    note = BORROWING["mostly_cash"] if cash > (equity + debt["value"]) / 2 else ""
    uncertainty = 0.0
    if debt["value"]:
        tax_rate = tax.value if tax and 0 <= tax.value <= 40 else STATUTORY_TAX
        tax_note = (f"the effective tax rate of {tax.display}" if tax and tax_rate == tax.value
                    else f"a tax rate of {STATUTORY_TAX:g}% (the US federal rate; no usable effective rate was found)")  # fmt: skip
        out.append(kd := _borrowing_rate(figs, anchor, rf.value, ke.value))
        inputs += ["calc:cost_of_debt", *(["calc:" + tax.id] if tax and tax_rate == tax.value else [])]
        after_tax = owed * (1 - tax_rate / 100)
        value, uncertainty = value + after_tax * kd.value, after_tax * kd.uncertainty
        note = f"{kd.estimate} {note}".strip()
        formula += (f" + cost of debt x (1 - tax rate) x {plus:.{places}f}%{minus}, weighted by market common equity and "
                    f"carrying borrowings (a market-debt proxy) at {debt['period_end']}, with {tax_note}")  # fmt: skip
    else:
        formula += f"{minus}, because borrowings at {anchor} are zero and require no interest expense"
    return [*out, _EstimatedCapitalCost("cost_of_capital", "Cost of capital (weighted average)", value, "percent",
                                        formula, inputs, estimate=note, uncertainty=uncertainty)]  # fmt: skip


def derived_rate(calcs: list[Calc], bank: bool) -> Row | None:
    """Return a bounded three-case rate assumption from financing costs, or None if unavailable."""
    name, cid = ("cost_of_equity", "cost_of_equity") if bank else ("discount_rate", "cost_of_capital")
    low, k = (next((c for c in calcs if c.id == wanted), None) for wanted in ("risk_free_rate", cid))
    if low is None or k is None or not low.value <= k.value <= 20:
        return None
    value = round(k.value, 1)
    ids = ["calc:" + c.id for c in calcs]
    result = {"name": name, "lower": value, "base": value, "upper": value, "evidence": ids, "derived": True,
            "reason": "Worked out by code from market data, not chosen: " + k.formula + ". The same rate is used in "
                      "all three scenarios; the sensitivity table shows the effect of a higher or lower rate."}  # fmt: skip
    if isinstance(k, _EstimatedCapitalCost) and k.estimate:
        result.update(estimate=k.estimate, uncertainty=k.uncertainty)
    return result


def _recent(row: Row, anchor: str, days: int) -> bool:
    try:
        return 0 <= (iso_day(anchor) - iso_day(row.get("date"))).days <= days
    except ValueError:
        return False


def _sourced(row: Row, key: str) -> bool:
    source = row.get("source")
    return _number(row.get(key)) and isinstance(source, str) and bool(source.strip())


def _usable_beta(beta: Row, anchor: str) -> bool:
    if not _sourced(beta, "raw") or beta.get("index") != "SPY":
        return False
    slope = beta_window_slope(beta, anchor)
    return slope is not None and math.isclose(slope, beta["raw"], rel_tol=1e-8, abs_tol=1e-10)


def model_capital(
    figs: list[Row], hist: list[Calc], valuation: Row, price: Row, rates: Row, beta: Row, bank: bool, bridge: Row
) -> Row:
    """Calculate a capital cost using the exact share denominator of the valuation."""
    date = valuation["valuation_date"]
    price = price.get("model_quote", price)
    record: Row = dict(status="unavailable", model_date=date, treasury=rates, beta=beta, quote=price)
    if failures := [row["error"] for row in (rates, beta, price) if row.get("error")]:
        return {**record, "reason": " ".join(failures)}
    if not _sourced(rates, "rate") or not _recent(rates, date, YIELD_MAX_AGE.days) or not _usable_beta(beta, date):
        return {**record, "reason": "Dated Treasury or SPY beta evidence is incomplete."}
    if not _positive(price.get("price")) or not _recent(price, date, CLOSE_TOLERANCE_DAYS):
        return {**record, "reason": "A comparable close near the model date is required."}
    shares = valuation["shares"]
    label = "Estimated market equity" if shares.get("diluted") else "Market equity"
    count = share_caption(shares, common="common shares at")
    cap = Calc(
        "model_market_equity",
        f"{label} at the {long_date(price['date'])} close",
        price["price"] * shares["value"],
        "usd",
        f"USD as-traded close x {count}",
        ["calc:fiscal_close_price", *shares["inputs"]],
    )
    known = [f for f in figs if f["period_end"] <= date]
    taxes = [c for c in hist if c.id.startswith("tax_rate_") and c.id <= "tax_rate_" + date]
    tax = max(taxes, key=lambda c: c.id, default=None)
    capital = cost_of_capital(known, tax, cap.value, rates, beta, bank, model_date=date, bridge=bridge)
    rate = derived_rate(capital, bank)
    if not rate:
        found = bank or any(row.id == "cost_of_capital" for row in capital)
        return {**record, "reason": REPORT_LABELS["no_model_rate"]["out_of_range" if found else "no_borrowing_cost"]}
    rate["model_date"] = date
    record["confidence"] = "Estimated" if rate.get("estimate") else "Standard"
    return {**record, "status": "derived", "rate": rate, "calculations": [asdict(row) for row in [cap, *capital]]}


def market_authorities(valuation: Row, company: Row) -> dict[str, Row]:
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
