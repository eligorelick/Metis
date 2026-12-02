"""Price operating and bank cash flows, sensitivities and implied drivers on a dated fiscal basis."""

import math
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .assumptions import LONG_RUN, REINVESTMENT
from .figures import _series, rounded

CASE_NAMES = {"lower": "Bear", "base": "Base", "upper": "Bull"}
# The perpetuity divides by the discount rate less long-run growth, so a gap under one point makes the value a
# multiple of hundreds that tiny input changes swing (less a rounding allowance, so exactly one point passes).
MIN_SPREAD = 0.01 - 1e-12


def solve(f: Callable[[float], float], lo: float, hi: float) -> float | None:
    """Return the bracketed zero in either direction or None for an unusable interval."""
    try:
        a, b = f(lo), f(hi)
        sign = 1 if a <= 0 else -1
        if sign * b < 0:
            return None
        for _ in range(60):
            mid = (lo + hi) / 2
            if sign * f(mid) < 0:
                lo = mid
            else:
                hi = mid
    except (ValueError, ArithmeticError):
        return None
    return (lo + hi) / 2


def sensitivity(
    value: Callable[[dict[str, float]], float], vals: dict[str, float], rate: str, growth: str, shares: float
) -> dict[str, Any]:
    """Return per-share values across rate and growth assumptions, with nulls for invalid cells."""
    rates = [vals[rate] + d for d in (-1.0, -0.5, 0.0, 0.5, 1.0)]
    growths = [vals[growth] + d for d in (-0.5, 0.0, 0.5)]
    rows: list[list[float | None]] = []
    for r in rates:
        row: list[float | None] = []
        for g in growths:
            try:
                cell = value({**vals, rate: r, growth: g}) / shares
                row.append(cell if math.isfinite(cell) else None)
            except (ValueError, ArithmeticError):
                row.append(None)
        rows.append(row)
    return dict(rate=rate, growth=growth, rates=[round(r, 2) for r in rates],
                growths=[round(g, 2) for g in growths], per_share=rows)  # fmt: skip


def fiscal_anchor(figs: list[dict[str, Any]], bank: bool) -> str:
    """Return the latest annual measurement date supported by the issuer's figures."""
    for metric in ("net_income", "diluted_shares", "common_income") if bank else ("revenue",):
        if dates := _series(figs, metric, "fiscal_year"):
            return max(dates)
    return ""


def _check(fraction: float, inputs: Mapping[str, float], bounds: tuple[tuple[bool, str], ...]) -> None:
    if not 0 < fraction <= 1:
        raise ValueError("The first forecast period must be longer than zero and at most one year.")
    if name := next((key for key, value in inputs.items() if not math.isfinite(value)), ""):
        raise ValueError(f"The {name.replace('_', ' ')} is not a finite number.")
    if reason := next((message for valid, message in bounds if not valid), ""):
        raise ValueError(reason)


def _timeline(fraction: float) -> Iterator[tuple[int, float, float, float, float]]:
    """Yield period length, elapsed years and the common five-year transition and terminal fade."""
    for year in range(11):
        t = year + fraction
        yield year, fraction if year == 0 else 1.0, t, min(t / 5, 1.0), min(max((t - 5) / (4 + fraction), 0.0), 1.0)


def dcf_rows(
    revenue: float,
    margin: float,
    a: Mapping[str, float],
    fraction: float = 1,
    *,
    revenue_ytd: float | None = None,
) -> list[dict[str, float]]:
    """Project firm cash flows and a terminal year from opening sales, margin, and scenario drivers."""
    growth, g, r = (a[k] / 100 for k in ("revenue_growth", "terminal_growth", "discount_rate"))
    tax, target, capital, later = (a[k] / 100 for k in ("tax_rate", "operating_margin", REINVESTMENT, LONG_RUN))
    bounds = (
        (revenue > 0, "Opening revenue must be positive."),
        (growth > -1, "Revenue growth must exceed -100%."),
        (g > -1, "Terminal revenue growth must exceed -100%."),
        (r > 0, "The discount rate must be positive."),
        (r - g >= MIN_SPREAD, "The discount rate is within one point of long-run growth, so no stable value exists."),
        (0 <= tax < 1, "The tax rate must be at least 0% and below 100%."),
        (min(capital, later) >= 0, "Reinvestment per added sales must be at least 0%."),
        (
            target > 0,
            f"The case operating margin is {rounded(target * 100, 2, grouping=False)}%. "
            "It must be positive to value terminal cash flow.",
        ),  # fmt: skip
    )
    _check(fraction, {"opening_revenue": revenue, "opening_operating_margin": margin, **a}, bounds)
    rows = []
    for year, duration, t, early, _ in _timeline(fraction):
        year_growth = growth + (g - growth) * min(year / 9, 1.0)  # long-run growth from year ten
        year_margin = margin + (target - margin) * early
        old_revenue = revenue
        revenue *= (1 + year_growth) ** duration
        period_revenue = revenue
        if not year and duration < 1:
            ytd = old_revenue * (1 - duration) if revenue_ytd is None else revenue_ytd
            period_revenue -= ytd
        ebit = period_revenue * year_margin
        taxes = max(ebit, 0.0) * tax  # losses earn no tax refund
        # Each added dollar of sales needs new capital. From year eleven it is the long-run rate on the following
        # year's added sales, so the perpetuity is the value-driver formula. Shrinking sales release none.
        added = revenue - old_revenue if year < 10 else revenue * year_growth
        reinvestment = max((capital if year < 10 else later) * added, 0.0)
        if period_revenue <= 0:
            raise ValueError(f"Projected revenue in forecast period {year + 1} must be positive.")
        fcff = ebit - taxes - reinvestment
        rows.append(
            dict(
                time=t,
                duration=duration,
                growth=year_growth * 100,
                revenue=period_revenue,
                operating_margin=100 * ebit / period_revenue,
                operating_profit=ebit,
                cash_tax=taxes,
                reinvestment=reinvestment,
                fcff=fcff,
                present_value=fcff / (1 + r) ** (t - duration / 2),  # cash arrives through the period
            )
        )
    if not all(math.isfinite(v) for row in rows for v in row.values()) or rows[-1]["fcff"] <= 0:
        raise ValueError("The forecast must have finite amounts and positive terminal cash flow.")
    return rows


def bank_rows(
    book: float,
    a: Mapping[str, float],
    fraction: float = 1,
) -> list[dict[str, float]]:
    """Project residual income and a terminal year from opening book and scenario drivers."""
    roe, k, g, payout = (a[n] / 100 for n in ("return_on_equity", "cost_of_equity", "long_term_growth", "payout_rate"))
    mature = k  # in the long run a bank earns its cost of equity
    start = a.get("starting_roe", a["return_on_equity"]) / 100
    bounds = (
        (book > 0, "Opening common equity must be positive."),
        (g >= 0, "Terminal growth must be at least 0%."),
        (k - g >= MIN_SPREAD, "The cost of equity is within one point of long-run growth, so no stable value exists."),
        (0 <= payout <= 1, "The payout rate must be between 0% and 100%."),
    )
    _check(fraction, {"opening_common_equity": book, **a}, bounds)
    rows = []
    for _, duration, t, early, fade in _timeline(fraction):
        projected = (start + (roe - start) * early) * (1 - fade) + mature * fade
        retention = (1 - payout) * (1 - fade) + g / mature * fade
        if duration < 1 and projected <= -1:
            raise ValueError("The first partial year's return on common equity must exceed -100%.")
        # Annual effective returns and the discount rate accrue on the same compounded basis.
        period_roe = projected if duration == 1 else (1 + projected) ** duration - 1
        period_charge = k if duration == 1 else (1 + k) ** duration - 1
        earnings = period_roe * book
        distributions = max(earnings, 0.0) * (1 - retention)
        closing = book + earnings - distributions
        capital_charge = period_charge * book
        residual = earnings - capital_charge
        if closing <= 0:
            raise ValueError(f"Projected common equity becomes zero or negative after {t:g} years.")
        rows.append(
            dict(
                time=t,
                duration=duration,
                opening_common_book=book,
                common_equity=closing,
                common_earnings=earnings,
                common_distributions=distributions,
                period_return_on_opening_equity=100 * period_roe,
                effective_annual_return_on_opening_equity=100 * projected,
                equity_growth=100 * (closing / book - 1),
                capital_charge=capital_charge,
                residual_income=residual,
                present_value=residual / (1 + k) ** t,
            )
        )
        book = closing
    if not all(math.isfinite(v) for row in rows for v in row.values()):
        raise ValueError("The bank forecast produced an amount outside the model's numeric limits.")
    return rows


def present_value(rows: list[dict[str, float]], rate: float, growth: float, measure: str) -> tuple[float, float]:
    """Return discounted forecast and terminal values for the selected cash flow and rates.

    Firm cash flows arrive through each year, so the perpetuity of year-eleven flows is discounted from half a year
    before the end of year ten, as each explicit year is from its middle. Residual income is earned on book value held
    for the whole year and is discounted from the year's end."""
    explicit = sum(row["present_value"] for row in rows[:-1])
    years = rows[-2]["time"] - (0.5 if measure == "fcff" else 0)
    terminal = rows[-1][measure] / ((rate - growth) / 100) / (1 + rate / 100) ** years
    if not math.isfinite(explicit + terminal):
        raise ValueError("nonfinite valuation")
    return explicit, terminal
