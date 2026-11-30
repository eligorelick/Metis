"""Build a reproducible valuation record from filing figures and dated event evidence."""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from dataclasses import asdict, dataclass
from functools import cache
from itertools import pairwise
from typing import Any, cast

from . import scenario_drivers as drivers
from .assumptions import LEGACY_POLICY_VERSION, POLICY_VERSION, REVENUE_GROWTH_CAP, SCENARIOS, coverage, parameter
from .figures import Calc, rounded, trailing_parts
from .financial_history import BRIDGE_BALANCES, dated_balance
from .input_confidence import GROUPS, valuation_share_counts, valuation_share_restriction, weakest
from .market_metrics import price_calc
from .research import bank_method
from .scenario_records import DriverInvalidation, ScenarioOutcome, ScenarioResult
from .scorecard_inputs import finite_number
from .valuation import CASE_NAMES, bank_rows, dcf_rows, fiscal_anchor, present_value, sensitivity, solve

Row = dict[str, Any]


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
        rates = vals["cost_of_equity"], vals["long_term_growth"]
    else:
        margin = vals["operating_margin"] / 100 if start.get("forecast_margin_at_target") else start["margin"]
        rows = dcf_rows(start["revenue"], margin, vals, fraction, revenue_ytd=start.get("revenue_ytd"))
        rates = vals["discount_rate"], vals["terminal_growth"]
    explicit, terminal = present_value(rows, *rates, "residual_income" if bank else "fcff")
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


def _bridge(figures: list[Row], end: str, sources: dict[str, Any] | None = None) -> Row:
    """Return the equity bridge and the filed state of each required senior claim."""
    components, assumptions, claims, problems = [], [], {}, []
    treatments = {
        "carrying_basis": "Cash and securities outside operations add to enterprise value. Borrowings and senior equity claims reduce it. Operating leases remain in operating profit."
    }
    for metric, name, sign in BRIDGE_BALANCES:
        claim = dated_balance(figures, metric, name, end, sources)
        state = claim["state"]
        if state == "unresolved":
            if metric in {
                "redeemable_minority",
                "statement_marketable_equity",
                "statement_marketable_debt",
            } and not any(f["metric"] == metric and (f["value"] or f.get("confidence_blocker")) for f in figures):
                assumptions.append(name)
                continue
            problems.append(f"Filed {name} could not be established at {end}.")
        if proof := claim.get("evidence"):
            treatments[name] = proof
        claims[name] = claim
        if state not in ("unresolved", "bounded", "included"):
            components.append({"name": name, "value": sign * claim["value"]}
                              | {k: claim[k] for k in ("inputs", "period_end", "confidence", "basis")})  # fmt: skip
    if assumptions:
        treatments["unreported_adjustments"] = "Estimated: no separate adjustment for " + ", ".join(assumptions) + "."
    return dict(
        value=None if problems else sum(c["value"] for c in components),
        period_end=end, components=components, claims=claims, problems=problems, treatments=treatments,
        confidence="Estimated" if assumptions or any(c["state"] in {"bounded", "unresolved", "estimated"} for c in claims.values())
        else weakest(c["confidence"] for c in components),
        inputs=list(dict.fromkeys(i for c in claims.values() for i in c["inputs"])),
        formula="signed sum of separately filed carrying balances",
    )  # fmt: skip


def bridge_authorities(valuation: Row) -> dict[str, Row]:
    """Return supplemental numeric leaves from a freshly built or independently matched model."""
    if valuation.get("schema_version") in (LEGACY_POLICY_VERSION, POLICY_VERSION):
        return dict(valuation.get("shares", {}).get("filed_inputs", {}))
    return {}


def _start_general(figures: list[Row], end: str, fiscal: str) -> Row | None:
    metrics = ("revenue", "operating_income")
    if end == fiscal:
        revenue_row, income_row = (drivers.at(figures, metric, end, "fiscal_year") for metric in metrics)
        if not revenue_row or not income_row:
            return None
        sales, profits = [revenue_row], [income_row]
        start = revenue_row.get("authority", {}).get("start")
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
        sale_start = sale.get("authority", {}).get("start")
        if not sale_start or (sale_start, sale["period_end"]) != (
            profit.get("authority", {}).get("start"),
            profit["period_end"],
        ):
            return None
    revenue, income = (
        sum(row["value"] * sign for row, sign in zip(parts, (1, 1, -1), strict=False)) for parts in (sales, profits)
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
                sources: dict[str, Any] | None = None) -> ModelBasis:  # fmt: skip
    """Resolve the filed model date and common denominator before requesting a market quote."""
    bank = bank_method(company)
    fiscal = fiscal_anchor(figs, bank)
    balance_metrics = GROUPS["cash"] | {"total_assets", "total_equity", "total_liabilities"}
    anchor = max(
        {reported_quarter, fiscal}
        | {f["period_end"] for f in figs if f["period_type"] == "balance_sheet_date" and f["metric"] in balance_metrics}
    )
    result = ModelBasis(figs, dict(currency="USD", ticker=company["ticker"],
                                  valuation_date=anchor, fiscal_anchor=fiscal, measurement_date=anchor,
                                  discount_anchor=anchor, knowledge_cutoff=company.get("cutoff") or company["as_of"],
                                  problems=[]))  # fmt: skip
    if not anchor or not (shares := valuation_share_counts(figs, anchor, bank=bank, ticker=company["ticker"])):
        reason = (
            f"No comparable common share count was available at {anchor}"
            if anchor
            else "No verified comparable fiscal year"
        )
        if anchor and (restriction := valuation_share_restriction(figs)):
            reason = (
                f"{restriction}. No filed economic common share count for the valuation was established at {anchor}."
            )
        elif anchor and any(len(r.get("share_classes", [])) > 1 for r in figs if r["metric"] in GROUPS["shares"]):
            reason = f"The filings lack a complete dated share count supported by equal, nonzero diluted earnings per share for each outstanding class at {anchor}."
        result.header["problems"].append(reason)
        return result
    result.header.update(shares=shares, share_basis=f"{company['ticker']}:economic-common:{shares['period_end']}")
    try:
        opening = _dated_opening(figs, bank, fiscal, anchor, ends, shares, sources)
    except (ValueError, OverflowError) as exc:
        result.header["problems"].append(str(exc))
        return result
    if missing := opening.bridge.get("problems"):
        result.header.update(equity_bridge=opening.bridge, problems=missing)
    else:
        result.header["calendar_source"] = "observed fiscal calendar" if ends else "same month/day as last fiscal close"
        result.header["discount_anchor"] = (opening.periods[0][0] - dt.timedelta(days=1)).isoformat()
        result.opening = opening
    return result


def _materiality(
    bridge: Row, shares: Row, equity: float, rate_effect: tuple[str, float] | None = None, *, case: str = "base"
) -> tuple[list[str], list[str]]:
    effects = [
        (f"Uncertainty in {name} at {bridge['period_end']}", claim["upper"] / equity)
        for name, claim in bridge.get("claims", {}).items() if equity > 0 and claim.get("upper")
    ]  # fmt: skip
    effects.extend((
            f"Using common shares at {old['period_end']} in place of the filed count at {shares['period_end']}",
            abs(shares["value"] / old["value"] - 1),
        ) for old in shares.get("comparisons", []) if equity > 0 and old["value"] != shares["value"])  # fmt: skip
    if rate_effect:
        effects.append(rate_effect)
    problems: list[str] = []
    estimates = [c["evidence"] for c in bridge.get("claims", {}).values() if c["state"] == "estimated"]
    for name, effect in effects:
        messages = problems if effect > 0.05 and not math.isclose(effect, 0.05) else estimates
        magnitude = "less than 0.1%" if 0 < effect < 0.001 else f"up to {rounded(effect * 100, 1)}%"
        messages.append(f"{name} could move the {case} value per share by {magnitude}.")
    day = shares["period_end"]
    days = abs((dt.date.fromisoformat(day) - dt.date.fromisoformat(bridge.get("period_end") or day)).days)
    if shares.get("diluted"):
        estimates.append(
            f"Value per share uses filed diluted weighted-average common shares for the period ended {day}."
        )
    elif days and ("comparisons" not in shares or days > 120 or not estimates):
        estimates.append(f"The filed share count is dated {shares['period_end']}, {days} days from the balance sheet.")
    return problems, estimates


def _dated_opening(
    figs: list[Row],
    bank: bool,
    fiscal: str,
    anchor: str,
    ends: list[dt.date],
    shares: Row,
    sources: dict[str, Any] | None = None,
) -> OpeningModel:
    start: Row | None
    if bank:
        dated = [f for f in figs if f["period_end"] == anchor]
        book = drivers.common_book([f for f in dated if f.get("confidence") in ("Standard", "Verified")], anchor)
        if not book or any(f["metric"] in ("redeemable_minority", "convertible_debt") and f["value"] for f in dated):
            raise ValueError(f"Reconciled common book equity was unavailable at {anchor}")
        start = dict(**book, period=f"common book at {anchor}")
        bridge: Row = dict(value=0.0, period_end=anchor, inputs=[], treatments={})
    else:
        bridge = _bridge(figs, anchor, sources)
        start = _start_general(figs, anchor, fiscal) or _start_general(figs, fiscal, fiscal)
        if start is None:
            raise ValueError(
                f"Aligned operating profit and sales are unavailable for the fiscal year ended {fiscal or anchor}."
            )
    periods, fraction = fiscal_periods(start["end"], fiscal or anchor, ends)
    return OpeningModel(bank, periods, fraction, shares, start, bridge)


def _starting_assumptions(result: ScenarioResult, bank: bool, as_of: str, *, legacy: bool = False) -> None:
    assumptions = result["assumptions"]
    starts = (
        (("return_on_equity", "starting_roe"),)
        if bank
        else (("revenue_growth", "starting_growth"), ("reinvestment_rate", "starting_reinvestment"))
    )
    for name, starting_name in starts:
        obs = result["history"].get(name, [])
        if legacy and name == "reinvestment_rate":
            obs = [o for o in obs if 0 <= o["value"] <= 100]
        last = obs[-1] if obs else None
        target = assumptions[name]
        if not legacy and (not last or target["plain"] or drivers.rejection(name, last["value"])):
            # Absent a separate seed, both forecast methods start at the case target.
            continue
        if last:
            value = last["value"]
            reason = "Latest comparable observation: " + last["formula"]
            if name == "revenue_growth" and value > REVENUE_GROWTH_CAP:
                value = REVENUE_GROWTH_CAP
                reason += f", capped at {REVENUE_GROWTH_CAP:g}% a year"
            assumptions[starting_name] = parameter(starting_name, (value,) * 3, "company", reason, as_of, [last])
            continue
        assumptions[starting_name] = parameter(
            starting_name,
            (target["base"],) * 3,
            "default",
            "Starting observation unavailable; hold the tier's default base driver",
            as_of,
            [],
            default=f"{LEGACY_POLICY_VERSION}:{starting_name}",
        )
    result["assumption_coverage"] = coverage(assumptions)
    thin = [n.replace("_", " ") for n, a in assumptions.items() if a.get("evidence_gap", "").startswith("Fewer than three")]  # fmt: skip
    result.setdefault("problems", []).extend([] if legacy or not thin else [f"Fewer than three years of filed evidence support the {' and '.join(thin)}, so the forecast would rest on illustrative defaults."])  # fmt: skip


def _run_case(
    model: OpeningModel,
    vals: dict[str, float],
) -> ScenarioOutcome:
    bank, start, bridge, shares = model.bank, model.start, model.bridge, model.shares
    rows, explicit, terminal, common = _project(start, vals, model.fraction, bank, bridge["value"])
    for row, (first, end) in zip(rows[:-1], model.periods, strict=True):
        row.update(start=first.isoformat(), end=end.isoformat())
    outcome: ScenarioOutcome = {
        "pv_terminal": terminal,
        "equity_value": common,
        "per_share": common / shares["value"],
        "rows": rows,
        "drivers": vals,
    }
    if bank:
        outcome["common_equity"] = start["value"]
        outcome["pv_residual_income"] = explicit
    else:
        outcome["enterprise_value"] = explicit + terminal
        outcome["pv_cash_flows"] = explicit
        outcome["revenue_final"] = rows[-2]["revenue"]
    return outcome


def _publish_cases(
    result: ScenarioResult,
    model: OpeningModel,
    resolved: dict[str, ScenarioOutcome],
    rate: Row | None = None,
) -> None:
    bank, start, bridge, shares = model.bank, model.start, model.bridge, model.shares
    rate_name, growth_name = ("cost_of_equity", "long_term_growth") if bank else ("discount_rate", "terminal_growth")
    assumptions = result["assumptions"]
    base = resolved.get("base")
    comparison = base or min(resolved.values(), key=lambda row: row["equity_value"] or math.inf)
    base_drivers = comparison["drivers"]

    def value(vals: dict[str, float]) -> float:
        """Reprice the base cash flows at the supplied sensitivity assumptions."""
        return _project(start, vals, model.fraction, bank, bridge["value"])[3]

    equity = comparison["equity_value"]
    rate_effect = None
    if rate and rate.get("estimate"):
        shift = rate["uncertainty"]
        # Reprice with the sensitivity table's cash flows across the plausible borrowing-cost range.
        try:
            moves = [abs(value({**base_drivers, rate_name: base_drivers[rate_name] + d}) - equity)
                     for d in (-shift, shift)]  # fmt: skip
            effect = max(moves) / equity if equity else (math.inf if any(moves) else 0)
        except (ValueError, ArithmeticError):
            effect = math.inf
        rate_effect = (f"Uncertainty in borrowing cost at {result['valuation_date']}", effect)
    problems, estimates = _materiality(bridge, shares, equity, rate_effect, case="base" if base else "modeled case")
    if problems and bank:
        result["problems"].extend(problems)
        return
    if rate_effect and rate:
        estimates.insert(0, rate["estimate"])
    if result.get("calendar_source", "").startswith("same month"):
        estimates.append(
            f"Projected fiscal year ends use the month and day of the last filed fiscal close, {result['fiscal_anchor']}."
        )
    if result.get("discount_anchor", result["valuation_date"]) != result["valuation_date"]:
        estimates.append(
            f"The forecast starts with a full fiscal year after {start['end']} because comparable interim sales and operating profit were unavailable."
        )
    if estimates:
        cast(Row, result)["estimates"] = estimates
    if problems:
        result["problems"].extend(problems)
        return
    result["range"] = {case: outcome["per_share"] for case, outcome in resolved.items()}
    result["forecast_inputs"] = {k: start[k] for k in ("revenue", "margin", "value") if k in start}
    inputs = list(dict.fromkeys([*start["inputs"], *bridge["inputs"], *shares["inputs"],
                                 *(i for a in assumptions.values() for i in a["evidence"])]))  # fmt: skip
    span_drivers = ("return_on_equity",) if bank else ("revenue_growth", "operating_margin")
    numerator = ("opening common book + discounted residual income and perpetuity" if bank
                 else "discounted FCFF and perpetuity + carrying-value equity bridge")  # fmt: skip
    denominator = (
        shares.get("formula")
        if shares.get("diluted") or shares.get("equal_eps_classes")
        else "dated common shares outstanding"
    )
    formula = f"max(0, {numerator}) / {denominator}"
    calcs = []
    first, last = resolved[next(iter(resolved))]["drivers"], resolved[next(reversed(resolved))]["drivers"]
    for case, outcome in resolved.items():
        direction = "above" if case == "lower" else "below" if case == "upper" else "outside"
        invalidation = [
            DriverInvalidation(
                driver=name,
                comparison=direction,
                threshold=outcome["drivers"][name],
                band=[first[name], last[name]],
                unit="percent",
                period_end=model.periods[4][1].isoformat(),
                observation="comparable annual filing observation",
            )
            for name in span_drivers
        ]
        if base:
            outcome["delta_from_base"] = outcome["per_share"] - base["per_share"]
        outcome["invalidation"] = invalidation
        outcome["primary_driver"] = span_drivers[0]
        if base:
            outcome["driver_delta_from_base"] = {k: v - base_drivers[k] for k, v in outcome["drivers"].items()}
        calc = Calc(f"value_per_share_{case}", f"Model value per share, {case} scenario (judgment)",
                    outcome["per_share"], "usd_per_share", formula, inputs)  # fmt: skip
        calc_row = asdict(calc)
        calc_row["model"] = dict(
            version=result.get("schema_version", POLICY_VERSION),
            case=case,
            parameters={n: a["cases"][case] for n, a in assumptions.items()},
        )
        calcs.append(calc_row)
    result["scenarios"] = resolved

    if base is not None:
        result["sensitivity"] = sensitivity(value, base_drivers, rate_name, growth_name, shares["value"])
        result["implied_note"] = "Price-implied drivers require a dated comparable closing quote."
    result["calcs"] = calcs


def build(
    basis: ModelBasis,
    company: Row,
    rate: Row | None,
    *,
    legacy: bool = False,
) -> ScenarioResult:
    """Build a dated valuation record from company filings, rates, events, and fiscal dates."""
    bank = bank_method(company)
    header = basis.header
    observations = drivers.observations(basis.figures, header["valuation_date"], bank, company, legacy=legacy)
    assumptions = drivers.scenario_assumptions(observations, bank, company["as_of"], rate, legacy=legacy)
    result = cast(ScenarioResult, dict(
        header,
        schema_version=LEGACY_POLICY_VERSION if legacy else POLICY_VERSION,
        method="residual income on opening common equity" if bank else "discounted cash flow to the firm",
        horizon="Ten fiscal forecast periods and a year-eleven perpetuity", report_date=company["as_of"],
        assumptions=assumptions,
        assumption_coverage=coverage(assumptions), history=observations, problems=list(header["problems"]),
        scenarios={}, calcs=[], market_status="unavailable",
        valuation_grade=None,
    ))  # fmt: skip
    model = basis.opening
    if model is None:
        return result
    start, bridge = model.start, model.bridge
    default_margin = not bank and assumptions["operating_margin"]["plain"]
    if default_margin and start["margin"] <= 0:
        result["problems"].append("loss-making baseline lacks company evidence for a profitable transition")
        return result
    result["starting_state"] = start
    result["base_period"] = start["period"]
    result["bridge_treatments"] = bridge["treatments"]
    if not bank:
        result["equity_bridge"] = bridge
        if not legacy and (default_margin or not math.isfinite(start["margin"])):
            start["forecast_margin_at_target"] = True
    _starting_assumptions(result, bank, company["as_of"], legacy=legacy)

    resolved: dict[str, ScenarioOutcome] = {}
    for case in SCENARIOS:
        try:
            resolved[case] = _run_case(model, {name: assumption[case] for name, assumption in assumptions.items()})
        except (ValueError, ArithmeticError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "The forecast exceeded the model's numeric limits."
            result.setdefault("case_problems", {})[case] = f"{CASE_NAMES[case]} case unavailable. {reason}"
    if resolved:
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


def add_market_cross_checks(val: Row, price: Row, capital: list[Row] | None = None) -> None:
    """Add price comparisons and implied drivers to a valuation using a compatible quote."""
    price = price.get("model_quote", price)
    if not comparable_model_quote(val, price):
        return
    quote = price_calc(price)
    if capital:
        quote.inputs = ["market:model_quote"]
        val["calcs"][:0] = [asdict(quote), *capital]
    if not (base := val.get("scenarios", {}).get("base")):
        return
    shares = val["shares"]["value"]
    start = val["starting_state"]
    bank = "common_equity" in base
    fraction = base["rows"][0]["duration"]
    target = "return_on_equity" if bank else "revenue_growth"
    seed = "starting_roe" if bank else "starting_growth"
    vals = {seed: base["drivers"][target], **base["drivers"]}

    bridge = 0.0 if bank else val["equity_bridge"]["value"]

    @cache
    def gap(driver: float) -> float:
        """Return the per-share pricing gap for the proposed implied driver."""
        return _project(start, {**vals, target: driver}, fraction, bank, bridge)[3] / shares - quote.value

    low, high = (-20.0, 40.0) if bank else (-30.0, 60.0)
    points = (low + (high - low) * step / 180 for step in range(181))
    roots: list[float] = []
    for left, right in pairwise(points):
        root = solve(gap, left, right)
        if root is not None and all(abs(root - old) > 1e-6 for old in roots):
            roots.append(root)
    val["market_status"] = "dated close available"
    val["market_relative"] = dict(
        close=quote.value,
        date=price["date"],
        valuation_date=val["valuation_date"],
        base_to_price=base["per_share"] / quote.value - 1,
        observation=price,
    )
    if not capital:
        val["calcs"].append(asdict(quote))
    if len(roots) == 1:
        implied = Calc(
            "implied_" + target,
            f"Price-implied {target.replace('_', ' ')} (judgment)",
            roots[0],
            "percent",
            "Reprice the base cash flows until common value per share equals the dated close",
            ["calc:value_per_share_base", "calc:fiscal_close_price"],
        )
        val["calcs"].append(asdict(implied))
        if bank:
            val["implied_note"] = (
                "The bank model solves for near-term common ROE with payout and terminal assumptions held fixed. "
                "Earnings and book growth follow from ROE and retention, so the share price alone cannot identify "
                "a standalone growth rate."
            )
        elif val.get("schema_version") == POLICY_VERSION and roots[0] > REVENUE_GROWTH_CAP:
            val["implied_note"] = "The price requires revenue growth beyond the 20% forecast policy."
        else:
            val.pop("implied_note", None)
    else:
        val["implied_note"] = "No unique admissible price-implied driver was found in the defined search interval."
