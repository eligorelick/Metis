"""Build a reproducible valuation record from filing figures and dated event evidence."""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from functools import cache
from itertools import pairwise
from typing import Any, cast

from . import captive_finance, operating_profit
from . import scenario_drivers as drivers
from .assumptions import DRIVERS, LONG_RUN, POLICY_VERSION, REINVESTMENT, SCENARIOS, parameter
from .figures import Calc, Row, book_equity, fmt, rounded, trailing_parts
from .financial_history import BRIDGE_BALANCES, dated_balance
from .input_confidence import (
    GROUPS,
    dilution,
    split_between,
    standard_balance,
    valuation_share_counts,
    valuation_share_restriction,
    weakest,
)
from .market_metrics import price_calc
from .reference_data import REPORT_LABELS, bank_method
from .scenario_records import DriverObservation, ScenarioOutcome, ScenarioResult
from .scorecard_inputs import finite_number
from .valuation import CASE_NAMES, bank_rows, dcf_rows, fiscal_anchor, present_value, sensitivity, solve

NOTES: dict[str, str] = REPORT_LABELS["m4_notes"]
RATES = {True: ("cost_of_equity", "long_term_growth"), False: ("discount_rate", "terminal_growth")}  # by bank
OUT_OF_ORDER = "At this company's record, faster growth lowers value, so the three cases do not form a range."
UNPAID_SPENDING: str = REPORT_LABELS["spending_without_return"]
WIDEST = 5  # the most base values that a bull value can be worth
UNUSUAL_YEAR = 0.1  # the share of the base value that may rest on the latest year's own margin without a note


@dataclass
class OpeningModel:
    """Starting capital or revenue, bridge, shares and periods for a dated valuation."""

    bank: bool
    periods: list[tuple[dt.date, dt.date]]
    fraction: float
    shares: Row
    start: Row
    bridge: Row


def _project(
    start: Row, vals: dict[str, float], fraction: float, bank: bool, bridge: float
) -> tuple[list[Row], float, float, float]:
    if bank:
        rows = bank_rows(start["value"], vals, fraction)
    else:
        rows = dcf_rows(start["revenue"], start["margin"], vals, fraction, revenue_ytd=start.get("revenue_ytd"))
    rate, growth = (vals[name] for name in RATES[bank])
    explicit, terminal = present_value(rows, rate, growth, "residual_income" if bank else "fcff")
    common = explicit + terminal + (start["value"] if bank else bridge)
    if not math.isfinite(common):
        raise ValueError("The resulting common equity is outside the model's numeric limits.")
    return rows, explicit, terminal, max(0.0, common)


def fiscal_periods(anchor: str, fiscal_end: str, ends: list[dt.date]) -> tuple[list[tuple[dt.date, dt.date]], float]:
    """Return ten dated periods and the opening stub fraction from the anchor and fiscal calendar."""
    measured, fiscal = map(dt.date.fromisoformat, (anchor, fiscal_end))
    last = ends[-1] if ends else fiscal
    closes = [fiscal, *ends] + [
        last.replace(year=year, day=min(last.day, calendar.monthrange(year, last.month)[1]))
        for year in range(last.year + 1, max(last.year, measured.year) + 11)
    ]
    prior = max(day for day in closes if day <= measured)
    ends = [day for day in closes if day > measured][:10]
    periods = [(previous + dt.timedelta(days=1), end) for previous, end in pairwise([measured, *ends])]
    return periods, (ends[0] - measured).days / (ends[0] - prior).days


def _bridge(figures: list[Row], end: str, sources: Row | None = None) -> Row:
    """Return the equity bridge and the filed state of each required senior claim."""
    components, assumptions, claims, problems = [], [], {}, []
    treatments = {"carrying_basis": NOTES["carrying_basis"]}
    for metric, name, sign in BRIDGE_BALANCES:
        claim = dated_balance(figures, metric, name, end, sources)
        state = claim["state"]
        if state == "unresolved":
            owed = metric == "dividends_payable"  # one of another date is paid or not yet declared
            filed = [f for f in figures if f["metric"] == metric and (not owed or f["period_end"] == end)]
            last = max((f["period_end"] for f in filed if f["period_end"] <= end), default="")
            open_rows = [f for f in filed if f["period_end"] >= last and (f["value"] or f.get("confidence_blocker"))]
            optional = {
                "redeemable_minority",
                "statement_marketable_equity",
                "statement_marketable_debt",
                "dividends_payable",
            }
            if metric in optional and not open_rows:  # never filed, or last filed as zero
                assumptions.append(name)
                continue
            problems.append(f"Filed {name} could not be established at {end}.")
        if proof := claim.get("evidence"):
            treatments[name] = proof
        claims[name] = claim
        if state not in ("unresolved", "bounded", "included"):
            components.append({"name": name, "value": sign * claim["value"]}
                              | {k: claim[k] for k in ("inputs", "period_end", "confidence", "basis")})  # fmt: skip
    if finance_arm(figures, year := fiscal_anchor(figures, False)):
        problems.append(NOTES["finance_arm"].format(end=end))
    if assumptions:
        treatments["unreported_adjustments"] = "Estimated: no separate adjustment for " + ", ".join(assumptions) + "."
    omitted = _omitted_investments(figures, year, end, claims, sources)
    return dict(
        **({"omitted": omitted} if omitted else {}),
        value=None if problems else sum(c["value"] for c in components),
        period_end=end, components=components, claims=claims, problems=problems, treatments=treatments,
        confidence="Estimated" if assumptions or any(c["state"] in {"bounded", "unresolved", "estimated"} for c in claims.values())
        else weakest(c["confidence"] for c in components),
        inputs=list(dict.fromkeys(i for c in claims.values() for i in c["inputs"])),
        formula="signed sum of separately filed carrying balances",
    )  # fmt: skip


def finance_arm(figures: list[Row], year: str) -> bool:
    """Say whether a large finance arm is still reported; one last reported before this year end may have been sold."""
    return any(f["metric"] == captive_finance.SCOPE and f["value"] == 1 and f["period_end"] >= year for f in figures)


def _omitted_investments(figures: list[Row], year: str, end: str, claims: Row, sources: Row | None) -> Row | None:
    """Return the latest filed long-term investments that the bridge leaves out, less securities it already counts."""
    metric = "long_term_investments"
    days = [f["period_end"] for f in figures if f["metric"] == metric and year <= f["period_end"] <= end]
    if not days:
        return None
    if not (held := standard_balance(figures, metric, end := max(days))):
        return dict(value=None, period_end=end)
    total, inputs, counted = held["value"], held["inputs"], 0
    if any(f["id"] in inputs and f["authority"]["basis"].endswith(":LongTermInvestments") for f in figures):
        securities, name, _ = BRIDGE_BALANCES[-1]  # this tag is the total, so it includes securities of the same day
        same_day = dated_balance(figures, securities, name, end, sources)
        if same_day["value"] is None and claims.get(name, {}).get("value"):
            return dict(value=None, period_end=end)
        counted, inputs = same_day["value"] or 0, [*inputs, *same_day["inputs"]]
    return dict(value=total - counted, counted=counted, inputs=inputs, period_end=end) if total > counted else None


def _start_general(figures: list[Row], end: str, fiscal: str) -> Row | None:
    metrics = ("revenue", "operating_income")
    if end == fiscal:
        revenue_row, income_row = (drivers.at(figures, metric, end, "fiscal_year") for metric in metrics)
        if not revenue_row or not income_row:
            return None
        sales, profits = [revenue_row], [income_row]
        start = drivers.period_start(revenue_row)
        period = "fiscal year"
        basis: Row = {}
    else:
        through = [f for f in figures if f["period_end"] <= end]
        sales, profits = (trailing_parts(through, metric) for metric in metrics)
        if not sales or not profits or sales[1]["period_end"] != end:
            return None
        start = (dt.date.fromisoformat(sales[2]["period_end"]) + dt.timedelta(days=1)).isoformat()
        period = "trailing year"
        basis = dict(revenue_ytd=sales[1]["value"])
    for sale, profit in zip(sales, profits, strict=True):
        sale_start = drivers.period_start(sale)
        if not sale_start or (sale_start, sale["period_end"]) != (drivers.period_start(profit), profit["period_end"]):
            return None
    revenue, income = (
        sum(row["value"] * sign for row, sign in zip(parts, (1, 1, -1), strict=False)) for parts in (sales, profits)
    )
    other = sum(operating_profit.unexplained(row) * sign for row, sign in zip(profits, (1, 1, -1), strict=False))
    if abs(other) > abs(income) / 10:
        raise ValueError(
            NOTES["other_line"].format(period=period, end=end, share=100 * abs(other / income) if income else 100)
        )
    return dict(period=f"the {period} from {start} to {end}", start=start, end=end, revenue=revenue,
                margin=income / revenue, inputs=[r["id"] for r in [*sales, *profits]], **basis) if revenue > 0 else None  # fmt: skip


@dataclass
class ModelBasis:
    """Opening date, common-share evidence and fiscal periods shared by pricing and projections."""

    figures: list[Row]
    header: Row
    opening: OpeningModel | None = None


def model_basis(figs: list[Row], company: Row, ends: list[dt.date], reported_quarter: str,
                sources: Row | None = None) -> ModelBasis:  # fmt: skip
    """Resolve the filed model date and common denominator before requesting a market quote."""
    bank = bank_method(company)
    fiscal = fiscal_anchor(figs, bank)
    balance_metrics = GROUPS["cash"] | {"total_assets", "total_equity", "total_liabilities"}
    anchor = max(
        {reported_quarter, fiscal}
        | {f["period_end"] for f in figs if f["period_type"] == "balance_sheet_date" and f["metric"] in balance_metrics}
    )
    result = ModelBasis(figs, dict(currency="USD", ticker=company["ticker"],
                                  valuation_date=anchor, fiscal_anchor=fiscal,
                                  discount_anchor=anchor, knowledge_cutoff=company.get("cutoff") or company["as_of"],
                                  problems=[]))  # fmt: skip
    if not anchor or not (shares := valuation_share_counts(figs, anchor, bank=bank, ticker=company["ticker"])):
        if not anchor:
            reason = "No verified comparable fiscal year"
        elif restriction := valuation_share_restriction(figs):
            reason = NOTES["restricted_shares"].format(restriction=restriction, anchor=anchor)
        else:
            reason = f"Métis could not work out from the filings how many common shares to count at {anchor}."
        result.header["problems"].append(reason)
        return result
    if not bank and (extra := dilution(figs)):
        shares["dilution"] = extra
    result.header.update(shares=shares, share_basis=f"{company['ticker']}:economic-common:{shares['period_end']}")
    try:
        opening = _dated_opening(figs, bank, fiscal, anchor, ends, shares, sources)
    except (ValueError, OverflowError) as exc:
        result.header["problems"].append(str(exc))
        if not bank:  # the discount rate and the enterprise value need net cash even when no forecast can start
            result.header["equity_bridge"] = _bridge(figs, anchor, sources)
        return result
    if not bank:
        result.header["equity_bridge"] = opening.bridge
    if missing := opening.bridge.get("problems"):
        result.header["problems"] = missing
    else:
        result.header["calendar_source"] = "observed fiscal calendar" if ends else "same month/day as last fiscal close"
        result.header["discount_anchor"] = (opening.periods[0][0] - dt.timedelta(days=1)).isoformat()
        result.opening = opening
        opened = opening.start["end"]
        if not bank and opened != anchor:  # net cash is from the opening date, so the shares then matter too
            days = sorted({f["period_end"] for f in figs if f["metric"] in GROUPS["shares"]})
            counts = (valuation_share_counts([f for f in figs if f["period_end"] <= day], day, ticker=company["ticker"])
                      for day in (opened, *(day for day in days if day > opened)))  # fmt: skip
            then = next(filter(None, counts), shares)  # the first count after that date stands in for a missing one
            first, last = then["period_end"], shares["period_end"]
            if first < last and not split_between(figs, first, last):
                known = {key: then[key] for key in ("period_end", "value", "inputs")}
                shares["comparisons"] = [*shares.get("comparisons", []), known]
            else:
                shares["unchecked"] = opened
    return result


def _materiality(
    bridge: Row, shares: Row, equity: float, other: Sequence[tuple[str, float]] = ()
) -> tuple[list[str], list[str]]:
    effects = [
        (f"Uncertainty in {name} at {bridge['period_end']}", claim["upper"] / equity)
        for name, claim in bridge.get("claims", {}).items() if equity > 0 and claim.get("upper")
    ]  # fmt: skip
    effects.extend((
            f"Using common shares at {day} in place of the filed count at {shares['period_end']}",
            abs(shares["value"] / old - 1),
        ) for day, old in dict.fromkeys((c["period_end"], c["value"]) for c in shares.get("comparisons", []))
        if equity > 0 and old != shares["value"])  # fmt: skip
    if (extra := shares.get("dilution")) and extra["effect"] > 0 and equity > 0:
        effects.append((f"Leaving out the options, awards and convertibles that diluted the year to {extra['period_end']}", extra["effect"]))  # fmt: skip
    effects.extend(other)
    problems: list[str] = []
    estimates = [c["evidence"] for c in bridge.get("claims", {}).values() if c["state"] == "estimated"]
    for name, effect in effects:
        messages = problems if effect > 0.05 and not math.isclose(effect, 0.05) else estimates
        magnitude = "less than 0.1%" if 0 < effect < 0.001 else f"up to {rounded(effect * 100, 1)}%"
        moved = f"could move the base value per share by {magnitude}" if math.isfinite(effect) else NOTES["unmeasured"]
        messages.append(f"{name} {moved}.")
    if opened := shares.get("unchecked"):
        estimates.append(NOTES["unchecked_shares"].format(opened=opened))
    day = shares["period_end"]
    days = abs((dt.date.fromisoformat(day) - dt.date.fromisoformat(bridge.get("period_end") or day)).days)
    if days and ("comparisons" not in shares or days > 120 or not estimates):
        estimates.append(f"The filed share count is dated {shares['period_end']}, {days} days from the balance sheet.")
    return problems, estimates


def _dated_opening(
    figs: list[Row], bank: bool, fiscal: str, anchor: str, ends: list[dt.date], shares: Row, sources: Row | None = None
) -> OpeningModel:
    start: Row | None
    if bank:
        dated = [f for f in figs if f["period_end"] == anchor]
        book = book_equity([f for f in dated if f.get("confidence") in ("Standard", "Verified")], anchor, common=True)
        if not book or any(f["metric"] in ("redeemable_minority", "convertible_debt") and f["value"] for f in dated):
            raise ValueError(f"Reconciled common book equity was unavailable at {anchor}")
        start = dict(**book, period=f"common book at {anchor}")
        bridge: Row = dict(value=0.0, period_end=anchor, inputs=[], treatments={})
    else:
        start = _start_general(figs, anchor, fiscal) or _start_general(figs, fiscal, fiscal)
        if start is None:
            reason = "finance_arm" if finance_arm(figs, fiscal) else "unaligned"
            raise ValueError(NOTES[reason].format(end=fiscal or anchor))
        bridge = _bridge(figs, start["end"], sources)  # net cash of the day the forecast starts from
    periods, fraction = fiscal_periods(start["end"], fiscal or anchor, ends)
    return OpeningModel(bank, periods, fraction, shares, start, bridge)


def _with_trailing_year(history: drivers.History, model: OpeningModel | None, figs: list[Row]) -> drivers.History:
    """Count the trailing year the forecast starts from. Its margin takes the place of a fiscal year that shares half
    or more of its months. Growth and new capital cover the months since the last fiscal year, which overlap none."""
    start = model.start if model else {}
    margins = history.get("operating_margin", [])
    if "margin" not in start or any(o["end"] >= start["end"] for o in margins):
        return history
    trailing = DriverObservation(value=100 * start["margin"], inputs=start["inputs"], end=start["end"],
                                 start=start["start"], formula="operating profit / revenue",
                                 trailing="trailing twelve months")  # fmt: skip
    shared = (dt.date.fromisoformat(start["start"]) + dt.timedelta(days=180)).isoformat()
    recent = drivers.since_fiscal_year(drivers.interim_sales(start, figs), figs)
    newest = {name: [*history.get(name, []), *points] for name, points in recent.items()}
    return {**history, **newest, "operating_margin": [*(o for o in margins if o["end"] < shared), trailing]}


def _run_case(model: OpeningModel, vals: dict[str, float]) -> ScenarioOutcome:
    bank, start, bridge, shares = model.bank, model.start, model.bridge, model.shares
    rows, explicit, terminal, common = _project(start, vals, model.fraction, bank, bridge["value"])
    for row, (first, end) in zip(rows[:-1], model.periods, strict=True):
        row.update(start=first.isoformat(), end=end.isoformat())
    outcome = ScenarioOutcome(pv_terminal=terminal, equity_value=common, per_share=common / shares["value"],
                              rows=rows, drivers=vals)  # fmt: skip
    if bank:
        return {**outcome, "common_equity": start["value"]}
    return {**outcome, "enterprise_value": explicit + terminal, "pv_cash_flows": explicit}


def _publish_cases(
    result: ScenarioResult, model: OpeningModel, resolved: dict[str, ScenarioOutcome], rate: Row | None = None
) -> None:
    bank, start, bridge, shares = model.bank, model.start, model.bridge, model.shares
    rate_name, growth_name = RATES[bank]
    assumptions = result["assumptions"]
    base = resolved["base"]
    base_drivers = base["drivers"]

    def value(vals: dict[str, float], *, alone: str = "") -> float:
        """Reprice the base cash flows, with new capital held to what earns the supplied rate unless it is the change."""
        if not bank and alone not in (REINVESTMENT, LONG_RUN):
            fair = drivers.competitive_capital(vals["operating_margin"], vals["tax_rate"], vals["discount_rate"])
            measured = assumptions[REINVESTMENT]["cases"]["base"]["source_type"] == "company"
            record = vals[REINVESTMENT] if measured else fair
            vals = {**vals, REINVESTMENT: record, LONG_RUN: min(record, fair)}
        return _project(start, vals, model.fraction, bank, bridge["value"])[3]

    equity = base["equity_value"]
    effects = []
    opened, measured = result.get("discount_anchor", result["valuation_date"]), result["valuation_date"]
    if opened != measured:
        years = (dt.date.fromisoformat(measured) - dt.date.fromisoformat(opened)).days / 365
        growth = (1 + base_drivers[rate_name] / 100) ** years
        # Debt stays the same size while the firm's value grows, so it raises the effect on the shares.
        later = max(equity * growth, base.get("enterprise_value", 0) * growth + bridge["value"])
        effect = later / equity - 1 if equity else math.inf if later else 0
        effects.append((NOTES["date_gap"].format(opened=opened, measured=measured), effect))
    if rate and rate.get("uncertainty"):
        try:
            moved = abs(value({**base_drivers, rate_name: base_drivers[rate_name] + rate["uncertainty"]}) - equity)
            effect = moved / equity if equity else math.inf if moved else 0
        except (ValueError, ArithmeticError):
            effect = math.inf
        effects.append((f"Uncertainty in borrowing cost at {measured}", effect))
    problems, estimates = _materiality(bridge, shares, equity, effects)
    if rate and rate.get("estimate"):
        estimates.insert(0, rate["estimate"])
    if result.get("calendar_source", "").startswith("same month"):
        estimates.append(NOTES["calendar"].format(close=result["fiscal_anchor"]))
    if not bank:
        usual = base_drivers["operating_margin"]
        settled = _project({**start, "margin": usual / 100}, base_drivers, model.fraction, bank, bridge["value"])[3]
        if abs(settled - equity) > UNUSUAL_YEAR * equity:
            estimates.append(NOTES["opening_margin"].format(
                opened=fmt(start["margin"] * 100, "percent"), usual=fmt(usual, "percent"),
                price=fmt(settled / shares["value"], "usd_per_share")))  # fmt: skip
    omitted = bridge.get("omitted")
    if omitted and omitted["value"] is None:
        estimates.append(NOTES["unsettled_investments"].format(day=omitted["period_end"]))
    elif omitted:
        omitted["per_share"], added = omitted["value"] / shares["value"], bridge["value"] + omitted["value"]
        omitted["cases"] = {case: _project(start, row["drivers"], model.fraction, bank, added)[3] / shares["value"]
                            for case, row in resolved.items()}  # fmt: skip
        held, each = fmt(omitted["value"], "usd"), fmt(omitted["per_share"], "usd_per_share")
        less = NOTES["counted_securities"].format(fmt(omitted["counted"], "usd")) if omitted["counted"] else ""
        cases = drivers._listed([fmt(price, "usd_per_share") for price in omitted["cases"].values()])
        note = NOTES["omitted_investments"].format(
            held=held, day=omitted["period_end"], less=less, each=each, cases=cases
        )
        omitted["note"] = note
        estimates.append(note)
    if estimates and not (bank and problems):  # a blocked bank model states only what blocks it
        cast(Row, result)["estimates"] = estimates
    if problems:
        result["problems"].extend(problems)
        return
    result["range"] = {case: outcome["per_share"] for case, outcome in resolved.items()}
    inputs = list(dict.fromkeys([*start["inputs"], *bridge["inputs"], *shares["inputs"],
                                 *(i for a in assumptions.values() for i in a["evidence"])]))  # fmt: skip
    numerator = ("opening common book + discounted residual income and perpetuity" if bank
                 else "discounted FCFF and perpetuity + carrying-value equity bridge")  # fmt: skip
    denominator = (
        shares.get("formula")
        if shares.get("equal_eps_classes") or shares.get("class_ratios")
        else "dated common shares outstanding"
    )
    formula = f"max(0, {numerator}) / {denominator}"
    calcs = []
    for case, outcome in resolved.items():
        outcome["delta_from_base"] = outcome["per_share"] - base["per_share"]
        outcome["driver_delta_from_base"] = {k: v - base_drivers[k] for k, v in outcome["drivers"].items()}
        outcome["value_effects"] = {}
        for name in (k for k, delta in outcome["driver_delta_from_base"].items() if delta):
            with suppress(ValueError, ArithmeticError):  # one change alone can have no value
                changed = value({**base_drivers, name: outcome["drivers"][name]}, alone=name) / shares["value"]
                outcome["value_effects"][name] = changed - base["per_share"]
        calc = Calc(f"value_per_share_{case}", f"Model value per share, {case} scenario (judgment)",
                    outcome["per_share"], "usd_per_share", formula, inputs)  # fmt: skip
        parameters = {n: a["cases"][case] for n, a in assumptions.items()}
        record = dict(version=result.get("schema_version", POLICY_VERSION), case=case, parameters=parameters)
        calcs.append({**asdict(calc), "model": record})
    result["scenarios"] = resolved

    result["sensitivity"] = sensitivity(value, base_drivers, rate_name, growth_name, shares["value"])
    result["calcs"] = calcs


def build(basis: ModelBasis, company: Row, rate: Row | None) -> ScenarioResult:
    """Build a dated valuation record, publishing case values only when every input has evidence."""
    bank = bank_method(company)
    header = basis.header
    observations = drivers.observations(basis.figures, header["valuation_date"], bank, company)
    observations = _with_trailing_year(observations, basis.opening, basis.figures)
    assumptions = drivers.scenario_assumptions(observations, bank, company["as_of"], rate)
    missing = [f"Métis could not establish the {name.replace('_', ' ')}. It needs {drivers.GAPS[name]}."
               for name in DRIVERS[bank] if name not in assumptions]  # fmt: skip
    result = cast(ScenarioResult, dict(
        header,
        schema_version=POLICY_VERSION,
        method="residual income on opening common equity" if bank else "discounted cash flow to the firm",
        report_date=company["as_of"],
        assumptions=assumptions,
        history=observations, problems=[*header["problems"], *missing],
        scenarios={}, calcs=[], market_status="unavailable",
    ))  # fmt: skip
    model = basis.opening
    if model is None or result["problems"]:
        return result
    result["starting_state"] = model.start
    if bank and (last := observations.get("return_on_equity", [])[-1:]):  # a bank starts from its latest return
        assumptions["starting_roe"] = parameter("starting_roe", (last[0]["value"],) * 3, "company",
                                                "Latest comparable observation: " + last[0]["formula"], company["as_of"], last)  # fmt: skip

    resolved: dict[str, ScenarioOutcome] = {}
    for case in SCENARIOS:
        try:
            resolved[case] = _run_case(model, {name: assumption[case] for name, assumption in assumptions.items()})
        except (ValueError, ArithmeticError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "The forecast exceeded the model's numeric limits."
            result.setdefault("case_problems", {})[case] = f"{CASE_NAMES[case]} case unavailable. {reason}"
    values = [outcome["per_share"] for outcome in resolved.values()]
    if "base" not in resolved:  # the price is compared with the base case, so without it there is no valuation
        result["problems"].append(result["case_problems"].pop("base"))
        return result
    base, rows = resolved["base"]["drivers"], resolved["base"]["rows"]
    # New capital above this level never earns its cost, if the case invests at all.
    if base.get(REINVESTMENT, 0) > base.get(LONG_RUN, 0) and any(row["reinvestment"] > 0 for row in rows):
        result["problems"].append(UNPAID_SPENDING)
    elif values != sorted(values):  # the letter reads the cases as a range, so they must run from bear to bull
        result["problems"].append(OUT_OF_ORDER)
    elif values[-1] > WIDEST * resolved["base"]["per_share"]:
        result["problems"].append(NOTES["wide_cases"])
    else:
        _publish_cases(result, model, resolved, rate)
    return result


def comparable_model_quote(val: Row, price: Row) -> bool:
    """Return whether the dated quote matches the issuer, currency and economic share basis."""
    ticker = val.get("ticker")
    try:
        day = dt.date.fromisoformat(price["date"])
        as_of = dt.date.fromisoformat(price.get("as_of") or val.get("valuation_date") or "")
        cutoff = dt.date.fromisoformat((val.get("knowledge_cutoff") or as_of.isoformat())[:10])
    except (TypeError, KeyError, ValueError):
        return False
    amount = price.get("price")
    return not (
        not as_of - dt.timedelta(days=7) <= day <= as_of
        or day > cutoff
        or day.isoformat() != price["date"]
        or not isinstance(ticker, str)
        or not ticker
        or price.get("ticker") != ticker
        or val.get("currency") != "USD"
        or price.get("currency") != val["currency"]
        or not val.get("share_basis")
        or price.get("share_basis") != val["share_basis"]
        or price.get("basis") != "as_traded_close"
        or price.get("security_type") != "common_share"
        or not re.fullmatch(r"[A-Z0-9]{4}:" + re.escape(ticker), str(price.get("instrument", "")))
        or not finite_number(amount)
        or amount <= 0
        or not all(isinstance(price.get(key), str) and price[key].strip() for key in ("source", "equivalence_source"))
    )


def case_price(val: Mapping[str, Any], case: str, **changes: float) -> float:
    """Reprice a verified case, preserving the opening stub, recorded claims and common-share basis."""
    row = val["scenarios"][case]
    bank = "common_equity" in row
    bridge = 0.0 if bank else val["equity_bridge"]["value"]
    equity = _project(val["starting_state"], row["drivers"] | changes, row["rows"][0]["duration"], bank, bridge)[3]
    return equity / val["shares"]["value"]


def price_driver(base: Row) -> tuple[str, float, float]:
    """Select the tested input and search bounds for this base case."""
    return ("return_on_equity", -20.0, 40.0) if "common_equity" in base else ("revenue_growth", -30.0, 60.0)


def price_match(val: Row, close: float, name: str, low: float, high: float, **held: float) -> tuple[float | None, str]:
    """Find the one input between two bounds that reprices the base case to the close, or say where the close lies."""

    @cache
    def gap(point: float) -> float:
        """Reprice the base case with just the tested driver changed. An invalid case has no price."""
        try:
            return case_price(val, "base", **held, **{name: point}) - close
        except (ValueError, ArithmeticError):
            return math.nan

    points = [low + (high - low) * step / 180 for step in range(181)]
    roots: list[float] = []
    for left, right in pairwise(points):
        root = solve(gap, left, right, tolerance=close * 1e-9)
        if root is not None and not (roots and abs(root - roots[-1]) <= 1e-6):
            roots.append(root)
    if len(roots) == 1 and close > 0:
        return roots[0], ""
    signs = {gap(point) > 0 for point in points if math.isfinite(gap(point))}
    if roots or len(signs) != 1:
        return None, "matched by no single value"
    return None, f"{'below' if signs == {True} else 'above'} every value"


def add_market_cross_checks(val: Row, price: Row, capital: list[Row]) -> None:
    """Add price comparisons and implied drivers to a valuation using a compatible quote."""
    price = price.get("model_quote", price)
    if not comparable_model_quote(val, price):
        return
    quote = price_calc(price)
    quote.inputs = ["market:model_quote"]
    val["calcs"][:0] = [asdict(quote), *capital]
    if not (base := val.get("scenarios", {}).get("base")):
        return
    val["market_status"] = "dated close available"
    val["market_relative"] = dict(close=quote.value, date=price["date"], valuation_date=val["valuation_date"],
                                  base_to_price=base["per_share"] / quote.value - 1, observation=price)  # fmt: skip
    target, low, high = price_driver(base)
    root, _ = price_match(val, quote.value, target, low, high)
    if root is not None:
        implied = Calc("implied_" + target, f"Price-implied {target.replace('_', ' ')} (judgment)", root, "percent",
                       "Reprice the base cash flows until common value per share equals the dated close",
                       ["calc:value_per_share_base", "calc:fiscal_close_price"])  # fmt: skip
        val["calcs"].append(asdict(implied))
