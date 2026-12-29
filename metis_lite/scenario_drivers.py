"""Select scenario drivers from compatible dated observations."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from statistics import median
from typing import Any, cast

from . import figures as financial
from . import scorecard_inputs
from .assumptions import DRIVERS, LONG_RUN, REINVESTMENT, REVENUE_GROWTH_CAP, SCENARIOS, parameter
from .binding import derived_authority, filed_shape
from .figures import Calc, Row, _agrees, one_year_apart, rounded, same_value, trailing_parts
from .financial_factors import Facts, Unavailable
from .financial_history import primary_revenue, revenue_pair
from .input_confidence import CONFLICT, GROUPS, revenue_comparative
from .reference_data import REPORT_LABELS
from .scenario_records import DriverEvidence, DriverObservation, ScenarioAssumption
from .xbrl_facts import capital_direction

History = dict[str, list[DriverObservation]]
SHOWN_CONFLICTS = {*GROUPS["shares"], "long_term_investments"}  # the model says when these filed amounts disagree
TAX_BASES: dict[str, list[str]] = REPORT_LABELS["tax_bases"]  # each basis with its metric and formula, best first
PARTIAL_PROFIT = 2.0  # percent of pretax income that profit after tax may differ from consolidated profit
RATE_CAPS = {**dict.fromkeys([*TAX_BASES, "tax_rate"], 40), "payout_rate": 100}  # percent; none can be negative


def rejection(name: str, row: DriverObservation) -> str:
    """State why a historical value cannot set a forecast input."""
    value = row["value"]
    if row.get("rejection"):
        return row["rejection"]
    if not math.isfinite(value):
        return "The ratio must be finite."
    if name in RATE_CAPS and not 0 <= value <= RATE_CAPS[name]:
        return f"Outside the admissible range of 0% to {RATE_CAPS[name]}% for this ratio."
    return ""


def eligible(
    figures: list[Row], company: Row, sources: dict[str, Any] | None = None, *, comparatives: bool = False
) -> list[Row]:
    """Return figures whose authority matches the issuer, dates, and measurement basis."""
    issuer = financial.cik(company.get("cik"))
    as_of = company.get("as_of", "")
    excluded = financial.excluded_accessions(company)

    def valid(row: Row) -> bool:
        """Return whether a figure satisfies the current issuer and filing constraints."""
        if (
            not scorecard_inputs.finite_number(row.get("value"))
            or not all(row.get(key) for key in ("id", "period_type", "metric", "period_end"))
            or (
                row.get("confidence_blocker")
                and (row["metric"] not in SHOWN_CONFLICTS or row["confidence_blocker"] != CONFLICT)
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
            financial.cik(authority["cik"]) == issuer
            and authority["end"] == row["period_end"]
            and authority["metric"] == row["metric"]
            and authority["unit"] == row.get("unit", authority["unit"])
            and authority["currency"] == row.get("currency", authority["currency"])
            and authority["currency"] in ("USD", "")
            and authority["filed"] <= as_of
            and authority["accession"].replace("-", "") not in excluded
        )

    return financial.with_treasury_treatment([row for row in figures if valid(row)], sources or {}, company)


def at(figures: list[Row], metric: str, end: str, kind: str = "balance_sheet_date") -> Row | None:
    """Return the reconciled metric for one issuer period and measurement type."""
    rows = [f for f in figures if f["metric"] == metric and f["period_end"] == end and f["period_type"] == kind]
    return _same_period(rows)


def _same_period(rows: list[Row]) -> Row | None:
    rows = [r for r in rows if not revenue_comparative(r)]
    if filed := [r for r in rows if r["metric"] == "revenue" and r["id"].startswith("sec_data.primary_")]:
        rows = primary_revenue(filed)
    if len({(f.get("authority") or {}).get("start", f.get("period_start", "")) for f in rows}) != 1:
        return None
    return same_value(rows)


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
    days_a, days_b = scorecard_inputs.period_days(start_a, prior), scorecard_inputs.period_days(start_b, end)
    value_a, value_b = earlier["value"], later["value"]
    formula, scale = "fiscal-year revenue divided by preceding comparable fiscal-year revenue minus one", 1
    if {days_a, days_b} == {364, 371}:
        weeks_a, weeks_b, scale = days_a // 7, days_b // 7, 52
        value_a, value_b = value_a / weeks_a, value_b / weeks_b
        formula = f"revenue per week for {weeks_b} weeks divided by revenue per week for {weeks_a} weeks minus one"
    if not math.isfinite(value := 100 * (value_b / value_a - 1)):
        return None
    observation = _observation(value, [earlier, later], formula, end)
    observation["amount"] = scale * (value_b - value_a)  # sales added over a year of normal length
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
    return row.get("direction", capital_direction((row.get("authority") or {}).get("basis", ""))) * row["value"]


def _operating_capital(flow: dict[str, list[Row]], start: str) -> list[Row]:
    """Return a year's statement-checked operating-capital changes only when the whole set is usable."""
    rows = flow.get("operating_capital_change", [])
    usable = [r for r in rows if _compatible({"": [r]}, "") and period_start(r) == start and _capital_effect(r)]
    return usable if rows and len(usable) == len(rows) == rows[0].get("components") else []


def _add(out: History, end: str, name: str, value: float, rows: list[Row], formula: str) -> None:
    if math.isfinite(value):
        out.setdefault(name, []).append(_observation(value, rows, formula, end))


def _tax_rates(flow: dict[str, list[Row]], metric: str, end: str, out: History) -> None:
    """Record a year's tax rate on each basis its filed figures support."""
    total = "statement_consolidated_pretax"
    scope = _compatible(flow, "pretax_income", "income_tax_expense", "consolidated_profit")
    gap = abs(scope[0]["value"] - scope[1]["value"] - scope[2]["value"]) if scope else 0
    partial = scope and not _agrees([scope[0]], scope[1:]) and gap > PARTIAL_PROFIT / 100 * abs(scope[0]["value"])
    for basis, (tax_metric, formula) in TAX_BASES.items():
        pretax = total if basis != "accrual" and total in flow else "pretax_income"
        taxes = _compatible(flow, metric, tax_metric, pretax)
        if not taxes or taxes[2]["value"] <= 0:
            continue
        _add(out, end, basis, 100 * taxes[1]["value"] / taxes[2]["value"], taxes[1:], formula)
        if basis != "accrual" and pretax != total and partial:  # such as a discontinued business
            out[basis][-1]["rejection"] = (
                f"Profit after tax differs from consolidated profit by more than {PARTIAL_PROFIT:g}% of pretax income, "
                "so the cash taxes can cover other profit."
            )


def _capital_change(flow: dict[str, list[Row]], start: str) -> tuple[float, list[Row], str]:
    """Return a period's increase in operating capital with its filed rows, or no rows when one is missing."""
    if "working_capital_investment" in flow:
        rows = [row for row in _compatible(flow, "working_capital_investment") if period_start(row) == start]
        return sum(row["value"] for row in rows), rows, "filed noncash operating capital investment"
    rows = _operating_capital(flow, start)  # an asset increase uses cash and a liability increase supplies it
    formula = "filed increases in operating assets less increases in operating liabilities"
    return -sum(map(_capital_effect, rows)), rows, formula


def _new_capital(
    flow: dict[str, list[Row]], end: str, added: float | None, change: float | None = None
) -> list[DriverObservation]:
    """Return a period's net new capital in dollars, which needs neither a profit nor a usable tax rate."""
    spending = _compatible(flow, "revenue", "capital_expenditures", "depreciation_amortization")[1:]
    filed, changes, formula = _capital_change(flow, period_start(spending[0])) if spending else (0.0, [], "")
    if not changes:
        return []
    # Capital released in one year is no recurring source of cash, so it counts as none.
    build = filed if change is None else change
    if added and added > 0:  # added sales can't need more: the rest is another payment, such as a tax deposit
        build = min(build, added)
    net = max(abs(spending[0]["value"]) - abs(spending[1]["value"]) + build, 0.0)
    return [_observation(net, [*spending, *changes], f"cash capex - depreciation + {formula}, not below zero", end)]


def since_fiscal_year(parts: list[Row], figures: list[Row]) -> History:
    """Measure sales growth and new capital in the months since the last fiscal year, or neither without both."""
    if not parts or not all(r.get("period_start") for r in parts):
        return {}
    days = [scorecard_inputs.period_days(r["period_start"], r["period_end"]) for r in parts[1:]]
    if min(days) < 180 or abs(days[0] - days[1]) > 1 or min(r["value"] for r in parts) <= 0:
        return {}
    rows, end = scorecard_inputs.with_spending_totals(figures), parts[1]["period_end"]
    years, months = scorecard_inputs.period_metrics(rows), scorecard_inputs.period_metrics(rows, "year_to_date")
    flows = [group.get(r["period_end"], {}) for group, r in zip((years, months, months), parts, strict=True)]
    changes = [_capital_change(flow, r["period_start"]) for flow, r in zip(flows, parts, strict=True)]
    if not all(filed for _, filed, _ in changes) or len({formula for *_, formula in changes}) != 1:
        return {}
    # Working capital is seasonal, so these months take their share of the change over the whole trailing year.
    change = (changes[0][0] + changes[1][0] - changes[2][0]) * days[0] / 365
    rate = 100 * (parts[1]["value"] / parts[2]["value"] - 1)
    growth = _observation(
        rate, parts[1:], "revenue divided by revenue of the same months a year earlier minus one", end
    )
    growth["amount"] = parts[1]["value"] - parts[2]["value"]
    capital = _new_capital(flows[1], end, growth["amount"], change)
    for point in (growth, *capital):
        point["start"], point["trailing"] = parts[1]["period_start"], "year to date"
    return {"revenue_growth": [growth], "new_capital": capital} if capital else {}


def observations(figures: list[Row], anchor: str, bank: bool, company: Row | None = None) -> History:
    """Return comparable annual driver observations through the anchor date."""
    metric = "common_income" if bank else "revenue"
    years = scorecard_inputs.period_metrics(scorecard_inputs.with_spending_totals(figures))
    ends = sorted(end for end, year in years.items() if metric in year and end <= anchor)[-6:]
    out: History = {}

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
            if prior and (book := financial.book_equity(figures, prior, common=True)):
                formula = "common earnings divided by opening common equity"
                _add(out, end, "return_on_equity", 100 * main["value"] / book["value"], [main, book], formula)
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
                _add(out, end, "payout_rate", min(100 * distributions / main["value"], 100), parts,
                     "(" + " ".join(terms) + ") / positive common earnings, counting at most all of them")  # fmt: skip
            continue
        if main["value"] > 0 and (parts := _compatible(flow, metric, "operating_income")):
            margin = 100 * parts[1]["value"] / main["value"]
            _add(out, end, "operating_margin", margin, parts, "operating profit / revenue")
        _tax_rates(flow, metric, end, out)
        added = next((o.get("amount") for o in out.get("revenue_growth", []) if o["end"] == end), None)
        out.setdefault("new_capital", []).extend(_new_capital(flow, end, added))
    samples = {basis: [row for row in out.get(basis, []) if not rejection(basis, row)] for basis in TAX_BASES}
    # Cash taxes first when they cover the latest three years. Otherwise the basis with the most of those years, and on
    # a tie the filed effective rate, since one year's tax payments can fall in a different year from the profit they tax.
    latest = set(sorted({row["end"] for rows in samples.values() for row in rows})[-3:])
    recent = {basis: len(latest & {row["end"] for row in rows}) for basis, rows in samples.items()}
    full = [basis for basis in TAX_BASES if recent[basis] == 3]
    basis = full[0] if full else max(reversed(TAX_BASES), key=lambda name: recent[name])
    if samples[basis] and samples[basis][-1]["end"] >= ends[-3:][0]:  # an older rate says nothing about today's
        out["tax_rate"] = samples[basis]
    return out


# What a driver needs when no filed or market year supports it, which leaves the valuation unavailable.
GAPS = REPORT_LABELS["driver_requirements"]
# How the forecast uses each company driver, after the sentence that says which years set it.
USES = REPORT_LABELS["driver_uses"]
CAPITAL_RULES = REPORT_LABELS["capital_rules"]


def _ended(obs: Sequence[DriverObservation]) -> str:
    """Join the closing dates of the observations, naming a period that is no fiscal year."""
    return _listed([f"{o['end']} ({o['trailing']})" if o.get("trailing") else o["end"] for o in obs])


def _listed(ends: list[str]) -> str:
    """Join dates as a reader would: "a", "a and b" or "a, b and c"."""
    return " and ".join(filter(None, [", ".join(ends[:-1]), ends[-1]]))


def _capped_growth(rate: float) -> float:
    return min(max(rate, -REVENUE_GROWTH_CAP), REVENUE_GROWTH_CAP)


def interim_sales(start: Row, figures: list[Row]) -> list[Row]:
    """Recover the matched filing rows for the sales series used to open the forecast."""
    inputs = set(start.get("inputs") or [])
    parts = trailing_parts([f for f in figures if f["id"] in inputs], "revenue")
    if parts and (parts[1]["value"], parts[1]["period_end"]) == (start.get("revenue_ytd"), start.get("end")):
        return parts
    return []


def seasonal_sales(parts: list[Row], end: str) -> Calc | None:
    """Check the last quarter against last year's same quarter at bounded year-to-date sales growth."""
    annual, current, prior = parts
    ytd, before = current["value"], prior["value"]
    remaining = annual["value"] - before
    if min(remaining, ytd, before) <= 0 or not all(r.get("period_start") for r in parts):
        return None
    days = [scorecard_inputs.period_days(r["period_start"], r["period_end"]) for r in (current, prior)]
    if min(days) < 273 or max(days) > 276 or abs(days[0] - days[1]) > 1:  # nine months, allowing a leap day
        return None
    for close, period in ((end, current), (annual["period_end"], prior)):
        if (dt.date.fromisoformat(close) - dt.date.fromisoformat(period["period_end"])).days not in range(89, 93):
            return None
    growth = _capped_growth(100 * (ytd / before - 1))
    formula = (f"Growth through {current['period_end']} vs {prior['period_end']} = {ytd!r} ÷ {before!r} − 1, "
               f"limited to ±{REVENUE_GROWTH_CAP:g}%. Full-year sales = {ytd!r} + ({annual['value']!r} − {before!r}) × "
               f"(1 + {growth!r} ÷ 100).")  # fmt: skip
    return Calc("seasonal_sales", f"Full-year sales at {rounded(growth, 1)}% year-over-year growth in the final quarter",
                ytd + remaining * (1 + growth / 100), annual["currency"], formula, [r["id"] for r in parts])  # fmt: skip


def _company_cases(name: str, obs: list[DriverObservation]) -> tuple[tuple[float, float, float], str]:
    """Return the lowest, median and highest of the latest years, ordered from bear to bull, and the rule."""
    sample = sorted(o["value"] for o in obs)
    if name == "revenue_growth":
        sample = [_capped_growth(value) for value in sample]
    low, middle, high = sample[0], median(sample), sample[-1]
    worse = name == "tax_rate"  # a higher rate lowers the value, so the bear case takes the highest
    fiscal = [o for o in obs if not o.get("trailing")]
    period = "year" if len(fiscal) == len(obs) else "period"
    span = f"{len(obs)} usable {period}{'s' if len(obs) > 1 else ''} (ended {_ended(obs)})"
    formula = (fiscal or obs)[-1]["formula"]
    rule = (f"The bear, base and bull cases take the {'highest' if worse else 'lowest'}, median and "
            f"{'lowest' if worse else 'highest'} of the latest {span} of {formula}")  # fmt: skip
    if name == "payout_rate":  # a policy, not a result: retaining more adds value only above the cost of equity
        low = high = middle
        rule = f"All three cases take the median of the latest {span} of {formula}"
    if any("per week" in o["formula"] for o in obs):
        rule += ", comparing 52- and 53-week years per week"
    use = USES.get("accrual" if obs[-1]["formula"].startswith("accrual") else name)
    rule += "." + (f" {use}." if use else "")
    return ((high, middle, low) if worse else (low, middle, high)), rule


def scenario_assumptions(history: History, bank: bool, as_of: str, rate: Row | None) -> dict[str, ScenarioAssumption]:
    """Choose each scenario driver from evidence, leaving out a driver that no filed or market year supports."""
    selected: dict[str, ScenarioAssumption] = {}
    for name in DRIVERS[bank]:
        obs = [o for o in history.get(name, []) if not rejection(name, o)][-3:]
        if rate and name == rate["name"] and rate.get("derived") and rate.get("evidence"):
            evidence = [DriverEvidence(inputs=rate["evidence"], value=rate["base"], end=rate.get("model_date", as_of))]
            selected[name] = parameter(name, (rate["base"],) * 3, "market", rate["reason"], as_of, evidence)
        elif obs:
            values, rule = _company_cases(name, obs)
            selected[name] = parameter(name, values, "company", rule, as_of, obs)
        else:
            continue
        if rejected := [
            cast(DriverObservation, {**row, "rejection": why})
            for basis in (TAX_BASES if name == "tax_rate" else (name,))
            for row in history.get(basis, [])
            if (why := rejection(basis, row))
        ]:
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
    rule = CAPITAL_RULES["rate_cap"].format(rate, treasury["date"])
    growth: Row = dict(selected.get("revenue_growth") or {})  # a bank has no sales growth: it grows at the yield
    values = cast(tuple[float, float, float], tuple(min(rate, growth.get(case, rate)) for case in SCENARIOS))
    if min(values) < rate:
        evidence = [*evidence, *growth["observations"]]
        rule += ". A case whose year-one growth is lower keeps it, since a slower company is not assumed to speed up"
    if bank or growth:
        name = "long_term_growth" if bank else "terminal_growth"
        selected[name] = parameter(name, values, "market", rule + ".", as_of, evidence)


def competitive_capital(margin: float, tax: float, rate: float) -> float:
    """Return capital per added sales, in percent, when its after-tax return equals the cost of capital."""
    return margin * (100 - tax) / rate


def _reinvestment(selected: dict[str, ScenarioAssumption], history: History, as_of: str) -> None:
    """Set the net new capital each added dollar of sales needs, from the latest years that show both."""
    growth = {o["end"]: o for o in history.get("revenue_growth", [])}
    pairs = [(growth[o["end"]], o) for o in history.get("new_capital", []) if o["end"] in growth][-3:]
    if not pairs:
        return
    inputs = list(dict.fromkeys(i for pair in pairs for o in pair for i in o["inputs"]))
    # Only years in which sales grew measure the capital growth needs: a year of falling sales would shrink the
    # added sales toward zero and inflate the ratio, and shrinking sales release no capital in the forecast.
    grew = [(sales, o) for sales, o in pairs if sales.get("amount", 0.0) > 0]
    added = sum(sales["amount"] for sales, _ in grew)
    value = 100 * sum(o["value"] for _, o in grew) / added if grew else None
    if value is not None:
        used = list(dict.fromkeys(i for pair in grew for o in pair for i in o["inputs"]))
        evidence = [DriverEvidence(inputs=used, value=value, end=grew[-1][1]["end"])]
        fell = [o for sales, o in pairs if sales.get("amount", 0.0) <= 0]
        skipped = f" (sales did not grow in the period{'s' * (len(fell) > 1)} ended {_ended(fell)})" if fell else ""
        rule = CAPITAL_RULES["measured"].format(_ended([o for _, o in grew]), skipped)
        selected[REINVESTMENT] = parameter(REINVESTMENT, (value,) * 3, "company", rule, as_of, evidence)
    if not all(name in selected for name in ("operating_margin", "tax_rate", "discount_rate")):
        return
    margin, tax, rate = (selected[name] for name in ("operating_margin", "tax_rate", "discount_rate"))
    fair = cast(tuple[float, float, float], tuple(competitive_capital(margin[c], tax[c], rate[c]) for c in SCENARIOS))
    market = [*inputs, *margin["evidence"], *tax["evidence"], *rate["evidence"]]
    if value is not None:
        long_run = (max(value, fair[0]), min(value, fair[1]), min(value, fair[2]))
        rule = CAPITAL_RULES["continuing"]
    else:
        long_run = fair
        rule = CAPITAL_RULES["no_growth"].format(_ended([o for _, o in pairs]))
    evidence = [DriverEvidence(inputs=market, value=long_run[1], end=pairs[-1][1]["end"])]
    if value is None:
        selected[REINVESTMENT] = parameter(REINVESTMENT, fair, "market", rule, as_of, evidence)
    selected[LONG_RUN] = parameter(LONG_RUN, long_run, "market", rule, as_of, evidence)
