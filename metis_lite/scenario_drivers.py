"""Select scenario drivers from compatible dated observations."""

from __future__ import annotations

import datetime as dt
import math
from statistics import median
from typing import Any, cast

from . import scorecard_inputs
from .assumptions import DRIVERS, LONG_RUN, REINVESTMENT, REVENUE_GROWTH_CAP, SCENARIOS, parameter
from .binding import derived_authority, filed_shape
from .figures import _agrees, one_year_apart, preferred_at, same_value
from .financial_factors import Facts, Unavailable
from .financial_history import primary_revenue, revenue_pair
from .input_confidence import CONFLICT, GROUPS, revenue_comparative
from .scenario_records import DriverEvidence, DriverObservation, ObservationPeriod, ScenarioAssumption
from .scorecard_inputs import period_days as period_days
from .share_reconciliation import with_treasury_treatment
from .xbrl_facts import OPERATING_CAPITAL_COMPONENTS

Row = dict[str, Any]
History = dict[str, list[DriverObservation]]
TAX_BASES = ("cash_net", "cash_paid", "accrual")
TAX_MAX = 40


def rejection(name: str, value: float) -> str:
    """State why a historical value cannot set a forecast input."""
    if not math.isfinite(value):
        return "The ratio must be finite."
    cap = TAX_MAX if name in (*TAX_BASES, "tax_rate") else 100
    if name in (*TAX_BASES, "tax_rate", "payout_rate") and not 0 <= value <= cap:
        return f"Outside the admissible range of 0% to {cap}% for this ratio."
    return ""


def eligible(
    figures: list[Row], company: Row, sources: dict[str, Any] | None = None, *, comparatives: bool = False
) -> list[Row]:
    """Return figures whose authority matches the issuer, dates, and measurement basis."""
    cik = str(company.get("cik", "")).lstrip("0")
    as_of = company.get("as_of", "")
    excluded = company.get("excluded_accessions", [])

    def valid(row: Row) -> bool:
        """Return whether a figure satisfies the current issuer and filing constraints."""
        if (
            not scorecard_inputs.finite_number(row.get("value"))
            or not all(row.get(key) for key in ("id", "period_type", "metric", "period_end"))
            or (
                row.get("confidence_blocker")
                and (row["metric"] not in GROUPS["shares"] or row["confidence_blocker"] != CONFLICT)
                and not (comparatives and revenue_comparative(row))
            )
            or row.get("incompatible")
        ):
            return False
        authority = row.get("authority")
        if authority is None:
            authority = derived_authority(row, company, sources)
        elif not filed_shape(authority):
            return False
        if not authority:
            return False
        return (
            authority["cik"] == cik
            and authority["end"] == row["period_end"]
            and authority["metric"] == row["metric"]
            and authority["unit"] == row.get("unit", authority["unit"])
            and authority["currency"] == row.get("currency", authority["currency"])
            and authority["currency"] in ("USD", "")
            and authority["filed"] <= as_of
            and authority["accession"] not in excluded
        )

    return with_treasury_treatment([row for row in figures if valid(row)], sources or {}, company)


def at(figures: list[Row], metric: str, end: str, kind: str = "balance_sheet_date") -> Row | None:
    """Return the reconciled metric for one issuer period and measurement type."""
    rows = [f for f in figures if f["metric"] == metric and f["period_end"] == end and f["period_type"] == kind]
    filed = [f for f in rows if f["id"].startswith("sec_data.primary_")] if metric == "revenue" else []
    return _same_period(primary_revenue(filed) if filed else rows)


def _same_period(rows: list[Row]) -> Row | None:
    rows = [r for r in rows if not revenue_comparative(r)]
    if len({(f.get("authority") or {}).get("start", f.get("period_start", "")) for f in rows}) != 1:
        return None
    return same_value(rows)


def common_book(figures: list[Row], end: str) -> Row | None:
    """Return reconciled common book equity and evidence for the supplied date."""
    equity = at(figures, "total_equity", end)
    pref = preferred_at(figures, end, verified=True)
    if not equity or not pref or not 0 <= pref["value"] < equity["value"]:
        return None
    if equity["authority"]["basis"].split(":")[-1] not in ("StockholdersEquity", "total_equity"):
        return None
    return dict(
        value=equity["value"] - pref["value"],
        inputs=[equity["id"], pref["id"]],
        formula="parent stockholders' equity less preferred carrying equity",
        end=end,
    )


def _observation(value: float, rows: list[Row], formula: str, end: str) -> DriverObservation:
    return DriverObservation(
        value=value,
        inputs=list(dict.fromkeys(i for f in rows for i in f.get("inputs", [f.get("id")]))),
        formula=formula,
        end=end,
        start=min((f.get("authority") or {}).get("start") or f.get("end", end) for f in rows),
    )


def _annual_revenue_growth(earlier: Row, later: Row) -> DriverObservation | None:
    prior, end = earlier["period_end"], later["period_end"]
    start_a, start_b = earlier["period_start"], later["period_start"]
    if min(earlier["value"], later["value"]) <= 0 or not one_year_apart(prior, end):
        return None
    if dt.date.fromisoformat(start_b) - dt.date.fromisoformat(prior) != dt.timedelta(days=1):
        return None
    days_a, days_b = period_days(start_a, prior), period_days(start_b, end)
    value_a, value_b = earlier["value"], later["value"]
    formula = "fiscal-year revenue divided by preceding comparable fiscal-year revenue minus one"
    if {days_a, days_b} == {364, 371}:
        weeks_a, weeks_b = days_a // 7, days_b // 7
        value_a, value_b = value_a / weeks_a, value_b / weeks_b
        formula = f"revenue per week for {weeks_b} weeks divided by revenue per week for {weeks_a} weeks minus one"
    if not math.isfinite(value := 100 * (value_b / value_a - 1)):
        return None
    observation = _observation(value, [earlier, later], formula, end)
    observation["amount"] = later["value"] - earlier["value"]
    observation["periods"] = [
        ObservationPeriod(start=start_a, end=prior, days=days_a),
        ObservationPeriod(start=start_b, end=end, days=days_b),
    ]
    return observation


def period_start(row: Row) -> str:
    """Return the opening date from the filed authority or, for a figure worked out by code, from its row."""
    return (row.get("authority") or {}).get("start") or row.get("period_start") or ""


def _compatible(flow: dict[str, list[Row]], *metrics: str) -> list[Row]:
    selected, starts = [], set()
    for row in (_same_period(flow.get(metric, [])) for metric in metrics):
        if not row:
            return []
        authority = row.get("authority") or {}
        start = period_start(row)
        if not start or authority.get("unit", row.get("unit")) != "USD" or authority.get("dimensions"):
            return []
        starts.add(start)
        selected.append(row)
    return selected if len(starts) == 1 else []


def _capital_effect(row: Row) -> float:
    """Return the cash effect of a filed operating-capital increase, or zero for a concept outside the catalog."""
    tag = (row.get("authority") or {}).get("basis", "").split(":")[-1]
    return OPERATING_CAPITAL_COMPONENTS.get(tag, 0) * row["value"]


def _operating_capital(flow: dict[str, list[Row]], start: str) -> list[Row]:
    """Return a year's statement-checked operating-capital changes only when the whole set is usable."""
    rows = flow.get("operating_capital_change", [])
    usable = [r for r in rows if _compatible({"": [r]}, "") and period_start(r) == start and _capital_effect(r)]
    return usable if rows and len(usable) == len(rows) == rows[0].get("components") else []


def _add(out: History, end: str, name: str, value: float, rows: list[Row], formula: str) -> None:
    if math.isfinite(value):
        out.setdefault(name, []).append(_observation(value, rows, formula, end))


def _tax_and_reinvestment(
    flow: dict[str, list[Row]],
    metric: str,
    end: str,
    out: History,
    investment_by_tax: History,
) -> None:
    direct_wc = "working_capital_investment" in flow
    wc_terms = ("working_capital_investment",) if direct_wc else ()
    invest_terms = ("operating_income", "capital_expenditures", "depreciation_amortization", *wc_terms)
    total = "statement_consolidated_pretax"
    scope = _compatible(flow, "pretax_income", "income_tax_expense", "consolidated_profit")
    continuing_only = bool(scope and not _agrees([scope[0]], scope[1:]))
    for basis, tax_metric, formula in (
        ("cash_net", "cash_taxes", "cash income taxes paid net / positive consolidated pretax income"),
        ("cash_paid", "cash_taxes_paid", "cash income taxes paid / positive consolidated pretax income"),
        (
            "accrual",
            "income_tax_expense",
            "accrual effective tax proxy: filed income tax expense / pretax income on the same scope",
        ),
    ):
        pretax = total if basis != "accrual" and total in flow else "pretax_income"
        if basis != "accrual" and pretax != total and continuing_only:
            continue
        taxes = _compatible(flow, metric, tax_metric, pretax)
        if not taxes or taxes[2]["value"] <= 0:
            continue
        rate = taxes[1]["value"] / taxes[2]["value"]
        _add(out, end, basis, 100 * rate, taxes[1:], formula)
        if rejection(basis, 100 * rate):
            continue
        investment = _compatible(flow, *invest_terms, tax_metric, pretax)
        if not investment or investment[0]["value"] <= 0 or rate >= 1:
            continue
        ebit, capex, depreciation = [f["value"] for f in investment[:3]]
        wc_rows = investment[3:-2] or _operating_capital(flow, period_start(investment[0]))
        if not wc_rows:
            continue
        wc, wc_formula = wc_rows[0]["value"], "filed noncash operating capital investment"
        if not direct_wc:  # An asset increase uses cash and a liability increase supplies it.
            wc = -sum(map(_capital_effect, wc_rows))
            wc_formula = "filed increases in operating assets less increases in operating liabilities"
            investment = [*investment[:3], *wc_rows, *investment[3:]]
        # Capital released in one year is no recurring source of cash, so it counts as none.
        net, wc_formula = max(abs(capex) - abs(depreciation) + wc, 0.0), wc_formula + ", not below zero"
        share = 100 * net / (ebit * (1 - rate))
        text = f"(cash capex - depreciation + {wc_formula}) / NOPAT using {formula}"
        observation = _observation(share, investment, text, end)
        observation["amount"] = net
        investment_by_tax.setdefault(basis, []).append(observation)


def observations(figures: list[Row], anchor: str, bank: bool, company: Row | None = None) -> History:
    """Return comparable annual driver observations through the anchor date."""
    metric = "common_income" if bank else "revenue"
    years = scorecard_inputs.period_metrics(figures)
    ends = sorted(end for end, year in years.items() if metric in year and end <= anchor)[-6:]
    out: History = {}
    investment_by_tax: History = {}

    if not bank and company and company.get("cik") and ends:
        facts = Facts(company, [r for r in figures if r["period_end"] <= anchor], [], {})
        for a, b in zip(ends, ends[1:], strict=False):
            try:
                pair = facts.comparable_revenue([a, b])
            except Unavailable:
                continue
            matched = revenue_pair(figures, *pair)
            if matched and (point := _annual_revenue_growth(*matched)):
                out.setdefault("revenue_growth", []).append(point)

    for index, end in enumerate(ends):
        prior = ends[index - 1] if index and one_year_apart(end, ends[index - 1]) else ""
        flow = years[end]
        main = _same_period(flow[metric])
        if not main:
            continue
        if bank:
            book = common_book(figures, prior) if prior else None
            if book:
                _add(
                    out,
                    end,
                    "return_on_equity",
                    100 * main["value"] / book["value"],
                    [main, book],
                    "common earnings divided by opening common equity",
                )
            parts = _compatible(flow, metric, "dividends_paid")
            terms = ["common cash dividends paid"]
            if not parts or not parts[1]["authority"]["basis"].endswith("PaymentsOfDividendsCommonStock"):
                parts = _compatible(flow, metric, "common_cash_dividends_declared")
                terms = ["common cash dividends declared"]
            if parts and main["value"] > 0:
                distributions = abs(parts[1]["value"])
                for item, sign, term in (
                    ("share_repurchases", 1, "plus common buybacks"),
                    ("common_stock_issuance", -1, "less common issuance proceeds"),
                ):
                    if extra := _compatible(flow, metric, item):
                        parts.append(extra[1])
                        distributions += sign * abs(extra[1]["value"])
                        terms.append(term)
                _add(out, end, "payout_rate", 100 * distributions / main["value"], parts,
                     "(" + " ".join(terms) + ") / positive common earnings")  # fmt: skip
            continue
        if main["value"] > 0 and (parts := _compatible(flow, metric, "operating_income")):
            margin = 100 * parts[1]["value"] / main["value"]
            _add(out, end, "operating_margin", margin, parts, "operating profit / revenue")
        _tax_and_reinvestment(flow, metric, end, out, investment_by_tax)
    samples = {basis: [row for row in out.get(basis, []) if not rejection(basis, row["value"])] for basis in TAX_BASES}
    # Cash taxes first once three years support them. With fewer, the basis with the most years, and on a tie the
    # filed effective rate, since one year's tax payments can fall in a different year from the profit they tax.
    full = [basis for basis in TAX_BASES if len(samples[basis]) >= 3]
    basis = full[0] if full else max(reversed(TAX_BASES), key=lambda name: len(samples[name]))
    if samples[basis]:
        out["tax_rate"] = samples[basis]
        out["reinvestment_rate"] = investment_by_tax.get(basis, [])
    return out


# What a driver needs when no filed or market year supports it, which leaves the valuation unavailable.
GAPS = {
    "revenue_growth": "two consecutive years of comparable filed revenue",
    "operating_margin": "a year of filed operating profit and revenue for the same period",
    "tax_rate": "a year of filed income tax, paid or expensed, on positive pretax income",
    REINVESTMENT: "a year of filed capital spending, depreciation and working-capital changes with positive after-tax "
    "operating profit, and comparable revenue growth for the same year",
    LONG_RUN: "the reinvestment record, operating margin, tax rate and discount rate",
    "discount_rate": "a dated Treasury yield, the share's beta and a comparable closing price",
    "cost_of_equity": "a dated Treasury yield, the share's beta and a comparable closing price",
    "terminal_growth": "a dated Treasury yield and the company's revenue growth",
    "long_term_growth": "a dated Treasury yield",
    "return_on_equity": "a year of common earnings and reconciled opening common equity",
    "payout_rate": "a year of filed common distributions and positive common earnings",
}
# How the forecast uses each company driver, after the sentence that says which years set it.
USES = {
    "revenue_growth": "Growth beyond 20% either way is held at 20%, because such rates rarely last. Year-one growth "
    "then moves in equal steps to the long-run growth rate by year ten",
    "operating_margin": "The margin starts at the latest twelve months' and moves in equal steps to the case margin by year "
    "five, so a single unusual year neither sets the base case nor is ignored",
    "return_on_equity": "Return on equity starts at the latest year's and moves to the case value by year five, then "
    "to the cost of equity by year ten, as competition erodes returns above it",
    "payout_rate": "Payout is a policy rather than a result, so the cases differ by return on equity instead",
}


def _listed(ends: list[str]) -> str:
    """Join dates as a reader would: "a", "a and b" or "a, b and c"."""
    return " and ".join(filter(None, [", ".join(ends[:-1]), ends[-1]]))


def _company_cases(name: str, obs: list[DriverObservation]) -> tuple[tuple[float, float, float], str]:
    """Return the lowest, median and highest of the latest years, ordered from bear to bull, and the rule."""
    sample = sorted(o["value"] for o in obs)
    if name == "revenue_growth":
        sample = [min(max(value, -REVENUE_GROWTH_CAP), REVENUE_GROWTH_CAP) for value in sample]
    low, middle, high = sample[0], median(sample), sample[-1]
    worse = name == "tax_rate"  # a higher rate lowers the value, so the bear case takes the highest
    span = f"{len(obs)} year{'s' if len(obs) > 1 else ''} (ended {_listed([o['end'] for o in obs])})"
    if any(o.get("trailing") for o in obs):  # name the trailing twelve months as such
        fiscal = [o["end"] for o in obs if not o.get("trailing")]
        named = [f"the year{'s' if len(fiscal) > 1 else ''} ended {_listed(fiscal)}"] if fiscal else []
        named += [f"the twelve months ended {o['end']}" for o in obs if o.get("trailing")]
        span = f"{len(obs)} period{'s' if len(obs) > 1 else ''} ({' and '.join(named)})"
    rule = (f"The bear, base and bull cases take the {'highest' if worse else 'lowest'}, median and "
            f"{'lowest' if worse else 'highest'} of the latest {span} of {obs[-1]['formula']}")  # fmt: skip
    if name == "payout_rate":  # a policy, not a result: retaining more adds value only above the cost of equity
        low = high = middle
        rule = f"All three cases take the median of the latest {span} of {obs[-1]['formula']}"
    if any("per week" in o["formula"] for o in obs):
        rule += ", comparing 52- and 53-week years per week"
    rule += "." + (f" {USES[name]}." if name in USES else "")
    return ((high, middle, low) if worse else (low, middle, high)), rule


def scenario_assumptions(history: History, bank: bool, as_of: str, rate: Row | None) -> dict[str, ScenarioAssumption]:
    """Choose each scenario driver from evidence, leaving out a driver that no filed or market year supports."""
    selected: dict[str, ScenarioAssumption] = {}
    for name in DRIVERS[bank]:
        obs = [o for o in history.get(name, []) if not rejection(name, o["value"])][-3:]
        if rate and name == rate["name"] and rate.get("derived") and rate.get("evidence"):
            evidence = [DriverEvidence(inputs=rate["evidence"], value=rate["base"], end=rate.get("model_date", as_of))]
            selected[name] = parameter(name, (rate["base"],) * 3, "market", rate["reason"], as_of, evidence)
        elif obs:
            values, rule = _company_cases(name, obs)
            selected[name] = parameter(name, values, "company", rule, as_of, obs)
        else:
            continue
        rejected = [
            DriverObservation(**row, rejection=why)
            for basis in (TAX_BASES if name == "tax_rate" else (name,))
            for row in history.get(basis, [])
            if (why := rejection(basis, row["value"]))
        ]
        if rejected:
            selected[name]["rejected_observations"] = rejected
    if ("cost_of_equity" if bank else "discount_rate") in selected and (treasury := (rate or {}).get("risk_free")):
        _long_run_growth(selected, bank, treasury, as_of)
    if not bank:
        _reinvestment(selected, history, as_of)
    return selected


def _long_run_growth(selected: dict[str, ScenarioAssumption], bank: bool, treasury: Row, as_of: str) -> None:
    """Grow with the economy's nominal rate, read from the dated Treasury yield, or slower when the company does."""
    rate = float(treasury["rate"])
    evidence = [DriverEvidence(inputs=["calc:risk_free_rate"], value=rate, end=treasury["date"])]
    rule = (f"The ten-year Treasury yield of {rate:g}% on {treasury['date']}, the market's rate for a long-lived "
            "nominal investment, is the most a company can grow forever")  # fmt: skip
    growth: Row = dict(selected.get("revenue_growth") or {})  # a bank has no sales growth: it grows at the yield
    values = cast(tuple[float, float, float], tuple(min(rate, growth.get(case, rate)) for case in SCENARIOS))
    if min(values) < rate:
        evidence = [*evidence, *growth["observations"]]
        rule += ". A case whose year-one growth is lower keeps it, since a slower company is not assumed to speed up"
    if bank or growth:
        name = "long_term_growth" if bank else "terminal_growth"
        selected[name] = parameter(name, values, "market", rule + ".", as_of, evidence)


def _reinvestment(selected: dict[str, ScenarioAssumption], history: History, as_of: str) -> None:
    """Set the net new capital each added dollar of sales needs, from the latest years that show both."""
    growth = {o["end"]: o for o in history.get("revenue_growth", [])}
    pairs = [(growth[o["end"]], o) for o in history.get("reinvestment_rate", []) if o["end"] in growth][-3:]
    if not pairs:
        return
    years = _listed([o["end"] for _, o in pairs])
    inputs = list(dict.fromkeys(i for pair in pairs for o in pair for i in o["inputs"]))
    # Only years in which sales grew measure the capital growth needs: a year of falling sales would shrink the
    # added sales toward zero and inflate the ratio, and shrinking sales release no capital in the forecast.
    grew = [(sales, o) for sales, o in pairs if sales.get("amount", 0.0) > 0]
    added = sum(sales["amount"] for sales, _ in grew)
    value = 100 * sum(o.get("amount", 0.0) for _, o in grew) / added if grew else None
    if value is not None:
        used = list(dict.fromkeys(i for pair in grew for o in pair for i in o["inputs"]))
        evidence = [DriverEvidence(inputs=used, value=value, end=grew[-1][1]["end"])]
        fell = [o["end"] for sales, o in pairs if sales.get("amount", 0.0) <= 0]
        skipped = f" (sales did not grow in the year{'s' * (len(fell) > 1)} ended {_listed(fell)})" if fell else ""
        rule = (f"Net new capital (capital spending less depreciation plus the increase in working capital) per dollar "
                f"of added sales over the years in which sales grew, ended {_listed([o['end'] for _, o in grew])}"
                f"{skipped}: the company's own record, used through year ten.")  # fmt: skip
        selected[REINVESTMENT] = parameter(REINVESTMENT, (value,) * 3, "company", rule, as_of, evidence)
    if not all(name in selected for name in ("operating_margin", "tax_rate", "discount_rate")):
        return
    margin, tax, rate = (selected[name] for name in ("operating_margin", "tax_rate", "discount_rate"))
    # Capital per added dollar of sales on which the case's after-tax margin earns exactly the cost of capital.
    fair = cast(tuple[float, float, float], tuple(margin[c] * (100 - tax[c]) / rate[c] for c in SCENARIOS))
    market = [*inputs, *margin["evidence"], *tax["evidence"], *rate["evidence"]]
    if value is not None:
        long_run = (max(value, fair[0]), min(value, fair[1]), min(value, fair[2]))
        rule = ("After year ten new capital earns no more than the cost of capital in the bear case, as if competition "
                "removed the company's advantage, while the base and bull cases keep the company's own record, but "
                "earn no less than the cost of capital.")  # fmt: skip
    else:
        rule = (f"Sales did not grow over the years ended {years}, so the company's own capital per added dollar of "
                "sales cannot be measured. New capital earns exactly the cost of capital: the case's after-tax margin "
                "divided by the discount rate.")  # fmt: skip
        selected[REINVESTMENT] = parameter(REINVESTMENT, fair, "market", rule, as_of,
                                           [DriverEvidence(inputs=market, value=fair[1], end=pairs[-1][1]["end"])])  # fmt: skip
        long_run = fair
    evidence = [DriverEvidence(inputs=market, value=long_run[1], end=pairs[-1][1]["end"])]
    selected[LONG_RUN] = parameter(LONG_RUN, long_run, "market", rule, as_of, evidence)
