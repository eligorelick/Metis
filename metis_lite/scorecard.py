"""Deterministic point-in-time business and standalone market grades."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any, cast

from . import captive_finance, input_confidence, run_settings, scenario_model, scorecard_evidence, scorecard_inputs
from .binding import authorities
from .financial_factors import Facts, Unavailable, _date, _measure, _number, _operating_profitability
from .financial_factors import _ratio as _ratio
from .market import TECHNICAL_HISTORY_DAYS, accepted_snapshot
from .reader import primary_rows
from .reference_data import SCORECARD_RUBRIC
from .research import bank_method
from .scorecard_types import (
    BusinessGrade,
    FinancialFactor,
    FinancialMeasure,
    Grade,
    MarketGrade,
    MarketMeasure,
    QualitativeFamily,
    QualitativeSlot,
    Scorecard,
    WeightedScore,
)

FILENAME = "scorecard.json"
HISTORY_FILENAME = ".scorecard-evidence.sqlite3"
VERSION = "1.0"
TECHNICAL_CLOSE_TOLERANCE_DAYS = 7
FINANCIAL_WEIGHTS = (15, 15, 15, 15, 10)
BANDS = ((80, "A"), (65, "B"), (50, "C"), (35, "D"), (0, "F"))
POINTS = (0, 25, 50, 75, 100)
# A share count that moves less than this many percent a year is flat: equity awards and rounding, not a decision.
# Flat scores the neutral 50 (a C) instead of falling a hair under the C floor on any net issuance.
FLAT_SHARE_CHANGE = 0.5


def _rubric(group: str) -> dict[str, tuple[str, tuple[float, ...]]]:
    return {key: (row["label"], tuple(row["knots"])) for key, row in SCORECARD_RUBRIC[group].items()}


GENERAL = _rubric("general")
INDUSTRIAL_BALANCE = "Industrial operations external net financial debt / assets after eliminations"
BANK = _rubric("bank")
PAYOUT_POINTS = (30, 65, 100, 65, 40, 0)
BANK_ALLOCATION_INPUTS: dict[str, str] = SCORECARD_RUBRIC["bank_allocation_inputs"]


def interpolate(value: float, knots: tuple[float, ...], scores: tuple[int, ...] = POINTS) -> float:
    """Interpolate a raw measure between the supplied scoring knots."""
    pairs = sorted(zip(knots, scores, strict=True))
    if value <= pairs[0][0]:
        return float(pairs[0][1])
    for (left, low), (right, high) in zip(pairs, pairs[1:], strict=False):
        if value <= right:
            return low + (value - left) / (right - left) * (high - low)
    return float(pairs[-1][1])


# Revenue growth and share dilution mean the same thing for an insurer, a REIT or a holding company as for anyone
# else, so they are graded on every route. Margins, free cash flow and leverage need a sector's own measures.
ROUTE_NEUTRAL = frozenset({"growth", "capital_allocation"})
# REITs (6798), investment funds and BDCs (6722, 6726) and blank checks (6770) fund themselves by issuing shares, so
# share growth there is the business model, not dilution, and is not graded.
EQUITY_FUNDED_SIC = frozenset({"6722", "6726", "6770", "6798"})


def route(company: dict[str, Any]) -> str:
    """Choose the financial rubric for the company profile."""
    if bank_method(company):
        return "bank"
    sic = str(company.get("sic", ""))
    return "research_only" if sic.isdecimal() and 6000 <= int(sic) <= 6799 else "general"


def _band(score: float) -> str:
    return next(letter for minimum, letter in BANDS if score >= minimum)


VALUATION_RULE = (
    "The letter places the closing price against the case values: A at or below the bear value, B up to the base "
    "value, C up to the bull value, D up to twice the bull value, and F above that or when the base value is zero."
)


def price_position(close: float, bear: float, base: float, bull: float) -> str:
    """Return the valuation letter for where the closing price sits against the bear, base and bull values."""
    return next((letter for letter, top in zip("ABCD", (bear, base, bull, 2 * bull), strict=True) if close <= top), "F")


def _summary(slots: Sequence[WeightedScore], *, allowed: bool = True) -> Grade:
    """Score the observed evidence over the weight it covers; unobserved parts are left out, not guessed."""
    weight = sum(slot["weight"] for slot in slots)
    observed = [slot for slot in slots if slot["score"] is not None]
    covered = sum(slot["weight"] for slot in observed)
    score = sum(cast(float, slot["score"]) * slot["weight"] for slot in observed) / covered if covered else None
    graded = allowed and score is not None
    confidence = input_confidence.weakest(s.get("confidence") or "Standard" for s in observed) if covered else None
    return {
        "weight": weight,
        "confidence": confidence,
        "observed_weight": covered,
        "coverage": 100 * covered / weight,
        "score": score,
        "letter": _band(cast(float, score)) if graded else None,
        "status": "graded" if graded else "withheld",
    }


def _raw(row: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "id", "metric", "value", "unit", "authority", "derivation", "confidence", "basis",
        "confidence_reason", "period_start", "period_end", "cross_checks",
    )  # fmt: skip
    return {key: row[key] for key in fields if key in row}


def _grade_market(
    grade: MarketMeasure, result: float, day: str, basis: str, inputs: list[dict[str, Any]], reason: str
) -> None:
    score = interpolate(result, tuple(x for x, _ in grade["knots"]))
    grade.update({
        "score": score, "status": "graded", "letter": _band(score), "coverage": 100, "value": result,
        "price_date": day, "market_basis": basis, "inputs": inputs, "reason": reason, "unavailable": [],
        "positive": [reason] if score > 50 else [], "negative": [reason] if score < 50 else [],
    })  # fmt: skip


def _technical_grade(ticker: str | None, cutoff: date, history: list[dict[str, Any]], grade: MarketMeasure) -> None:
    groups: dict[tuple[str, str, str], dict[date, set[float]]] = {}
    for r in history:
        if (
            r.get("ticker") != ticker
            or r.get("basis") != "split_adjusted_close"
            or not all(r.get(k) for k in ("source", "adjustment_basis", "currency"))
            or not _number(r.get("price"))
            or r["price"] <= 0
        ):
            continue
        try:
            day = _date(r.get("date"))
        except ValueError:
            continue
        if 0 <= (cutoff - day).days <= TECHNICAL_HISTORY_DAYS:
            identity = (r["source"], r["adjustment_basis"], r["currency"])
            groups.setdefault(identity, {}).setdefault(day, set()).add(r["price"])
    if len(groups) != 1:
        return
    (source, adjustment, currency), closes = next(iter(groups.items()))
    dates = sorted(closes)
    end = dates[-1]
    if (
        len(dates) < 40
        or (cutoff - end).days > TECHNICAL_CLOSE_TOLERANCE_DAYS
        or any((b - a).days > 14 for a, b in zip(dates, dates[1:], strict=False))
        or any(len(values) != 1 for values in closes.values())
    ):
        return
    anniversary = end.replace(year=end.year - 1, day=28 if (end.month, end.day) == (2, 29) else end.day)
    index = bisect_right(dates, anniversary) - 1
    if index < 0 or (anniversary - dates[index]).days > TECHNICAL_CLOSE_TOLERANCE_DAYS:
        return
    dates = dates[index:]
    if len(dates) < 40:
        return
    reason = "Trailing calendar-year split-adjusted price return. Dividends are excluded."
    start = dates[0]
    opening, closing = (next(iter(closes[d])) for d in (start, end))
    summary = dict(
        start=start.isoformat(), end=end.isoformat(), opening=opening, closing=closing, observations=len(dates),
        source=source, adjustment_basis=adjustment, currency=currency, anniversary=anniversary.isoformat(),
    )  # fmt: skip
    _grade_market(grade, 100 * (closing / opening - 1), end.isoformat(), "split_adjusted_close", [summary], reason)


def _market_measures(price: dict[str, Any]) -> dict[str, MarketMeasure]:
    market: dict[str, MarketMeasure] = {}
    valuation = "A reconciled positive base value and comparable dated price are required."
    technicals = "A full year of comparable split-adjusted prices is required. Dividends are excluded."
    for key, knots, reason in (("valuation", (), valuation), ("technicals", (-40, -15, 0, 20, 50), technicals)):
        error = price.get("error" if key == "valuation" else "history_error")
        if isinstance(error, str) and error:
            reason = error
        market[key] = MarketMeasure(
            score=None, status="unavailable", value=None, letter=None, coverage=0, reason=reason,
            knots=list(zip(knots, POINTS, strict=True)) if knots else [], inputs=[], price_date=None,
            market_basis=None, positive=[], negative=[], unavailable=[reason],
        )  # fmt: skip
    return market


def _market_score(
    company: dict[str, Any],
    valuation: dict[str, Any],
    price: dict[str, Any],
    history: list[dict[str, Any]],
    route_name: str,
    fact_ids: set[str],
) -> dict[str, MarketGrade]:
    cutoff = _date(company["as_of"][:10])
    ticker = company.get("ticker")
    quote_date = price.get("date", "")
    base = valuation.get("scenarios", {}).get("base", {})
    anchor = valuation.get("valuation_date", "")
    ref: dict[str, Any] = next((row for row in valuation.get("calcs", []) if row["id"] == "value_per_share_base"), {})
    refs = ref.get("figure_inputs") or ref.get("inputs", [])
    rate = valuation.get("market_rate", {})
    rate_usable = rate.get("confidence") in ("Standard", "Verified") or (
        rate.get("confidence") == "Estimated" and rate.get("rate", {}).get("estimate") in valuation.get("estimates", [])
    )
    bridge = valuation.get("equity_bridge", {})
    problems = valuation.get("problems") or bridge.get("problems", [])
    historical_shares = valuation.get("shares") or {}
    measured = [historical_shares, *bridge.get("components", [])]
    confidence = input_confidence.weakest(r.get("confidence", "Estimated") for r in measured)
    comparable = scenario_model.comparable_model_quote(valuation, price) and _date(quote_date) <= cutoff
    cap_check = input_confidence.capitalization_check(historical_shares, price) if comparable else "unavailable"
    market = _market_measures(price)
    card = market["valuation"]
    usable_base = (
        valuation.get("ticker") == ticker
        and valuation.get("currency") == company.get("reporting_currency", "USD")
        and not problems
        and refs
        and set(refs) <= fact_ids
        and _number(base.get("per_share"))
        and bool(anchor)
        and _date(anchor) <= cutoff
    )
    if route_name == "research_only" or valuation.get("research_only"):
        reason = valuation.get("research_only") or "Research-only valuation route."
        card.update({"reason": reason, "unavailable": [reason]})
    elif usable_base and base["per_share"] <= 0:
        reason = "The base-case common equity value is zero or less, which earns an F."
        card.update({"status": "graded", "letter": "F", "reason": reason, "negative": [reason], "unavailable": []})
    elif usable_base and comparable and rate.get("status") == "derived" and rate_usable and cap_check != "fail":
        days = abs((_date(quote_date) - _date(anchor)).days)
        # A missing bear case counts as worthless; a missing bull case gives no room above the base. The model
        # publishes no cases out of bear-to-bull order, so the letter reads them as a range.
        cases = {c: valuation["scenarios"].get(c, {}).get("per_share") for c in ("lower", "upper")}
        bear = 0.0 if cases["lower"] is None else cases["lower"]
        bull = base["per_share"] if cases["upper"] is None else cases["upper"]
        reason = VALUATION_RULE
        letter = price_position(price["price"], bear, base["per_share"], bull)
        stale_bridge = days > 120 or historical_shares.get("confidence") == "Estimated"
        inputs = dict(price=price, per_share=base["per_share"], bear=bear, bull=bull, model_date=anchor,
                      missing_cases=[case for case, value in cases.items() if value is None],
                      figure_inputs=refs, capitalization_check=cap_check, balance_to_close_days=days,
                      bridge_comparability="Estimated" if stale_bridge else "Standard",
                      measurement_confidence="Estimated" if valuation.get("estimates") else confidence)  # fmt: skip
        card.update({
            "status": "graded", "letter": letter, "coverage": 100, "value": price["price"] / base["per_share"],
            "price_date": quote_date, "market_basis": price["share_basis"], "reason": reason, "unavailable": [],
            "positive": [reason] if letter in "AB" else [],
            "negative": [reason] if letter in "DF" else [],
            "formula": "closing price against the bear, base and bull values per share",
            "inputs": [inputs],
        })  # fmt: skip
    else:
        capitalization = f"Filed shares times the {quote_date} close differ by more than 5% from the independently reported company market value for that session."
        reasons = [capitalization, *problems] if cap_check == "fail" else list(problems)
        if rate.get("status") != "derived":
            reasons.append(rate.get("reason") or "The company-specific market discount rate is unavailable.")
        if price.get("error"):
            reasons.append(price["error"])
        if unique := list(dict.fromkeys(reasons)):
            card.update({"reason": " ".join(unique), "unavailable": unique})
    for reason in valuation.get("case_problems", {}).values():
        card["reason"] += " " + reason
        card["unavailable"].append(reason)
    if not price.get("history_error"):
        _technical_grade(ticker, cutoff, history, market["technicals"])
    graded = {}
    for key, grade in market.items():
        confidence = "Estimated" if key == "valuation" else "Standard"
        summary = _summary([{"score": grade["score"], "weight": 100, "confidence": confidence}])
        if grade["status"] == "graded" and grade["score"] is None:  # a valuation letter is set by its rule
            summary.update({"letter": grade["letter"], "status": "graded"})
        graded[key] = MarketGrade(**grade, grade=summary)
    return graded


def _factor_evidence(
    key: str, features: dict[str, Any], facts: Facts, label: str, value: float | None, score: float | None
) -> list[dict[str, Any]]:
    applicable_features = scorecard_evidence.FACTOR_FEATURES.get(key, ())
    evidence = [f for kind in applicable_features for f in features.get(kind, [])]
    facts.notes.extend(f["reason"] for f in evidence)
    if score is not None and value is not None and score != 50:
        notes = facts.positives if score > 50 else facts.negatives
        notes.append(f"{label} measured {value:.4g}% and earned {score:.4g} points before weighting.")
    return evidence


def _financial_factor(
    company: dict[str, Any],
    facts: Facts,
    calcs: list[dict[str, Any]],
    features: dict[str, Any],
    route_name: str,
    key: str,
    label: str,
    knots: tuple[float, ...],
    weight: int,
) -> FinancialFactor:
    bank = route_name == "bank"
    facts.used, facts.notes, facts.positives, facts.negatives, facts.alternate_label = {}, [], [], [], ""
    score, value, cap = None, None, None
    measurement: dict[str, Any] = {}
    conflict = False
    anchors = PAYOUT_POINTS if bank and key == "capital_allocation" else POINTS
    try:
        if route_name == "research_only" and key not in ROUTE_NEUTRAL:
            raise Unavailable("An applicable sector-specific financial rubric is unavailable.")
        if key == "capital_allocation" and str(company.get("sic", "")) in EQUITY_FUNDED_SIC:
            raise Unavailable("This kind of company funds itself by issuing shares, so share growth isn't dilution.")
        if not bank and key == "profitability":
            value, label, knots, measurement = _operating_profitability(company, facts)
        else:
            value, cap = _measure(key, bank, facts, features)
            if facts.alternate_label:
                label = facts.alternate_label
            elif key in ("growth", "capital_allocation") and any(
                note.startswith("Full-year observations exclude") for note in facts.notes
            ):
                first, *_, last = facts.dates(4)
                label = label.replace("Three-year ", "").replace("three-year ", "")
                label = f"{label[:1].upper() + label[1:]} ({first} to {last}, annualized)"
        reason = label + "."
        if not _number(value):
            raise Unavailable("Arithmetic falls outside the supported range.")
        if not bank and key == "balance_sheet" and facts.balance_estimated and len({
            _band(interpolate(x, knots, anchors)) for x in facts.balance_range
        }) > 1:  # fmt: skip
            raise Unavailable("The filed balance-sheet uncertainty crosses a factor letter boundary.")
        score = interpolate(value, knots, anchors)
        if not bank and key == "capital_allocation" and 0 < value <= FLAT_SHARE_CHANGE and score < 50:
            score = 50.0  # a buyback keeps its credit; only a tiny increase is lifted to flat
            facts.notes.append(f"A change within {FLAT_SHARE_CHANGE:g}% a year counts as a flat share count.")
        if cap is not None:
            score = min(cap, score)
    except Unavailable as exc:
        reason = str(exc)
        conflict = reason.startswith("Conflicting ")
    if (
        key == "balance_sheet"
        and not bank
        and any(r["metric"] == captive_finance.SCOPE and r["value"] == 1 for r in facts.used.values())
    ):
        label = INDUSTRIAL_BALANCE
        if score is not None:
            reason = label + "."
    evidence = _factor_evidence(key, features, facts, label, value, score)
    shown_inputs = [_raw(r) for r in facts.used.values()]
    confidence = input_confidence.weakest(r["confidence"] for r in shown_inputs)
    if key == "balance_sheet" and facts.balance_estimated:
        confidence = "Estimated"
    if bank and key == "capital_allocation":
        for entry in shown_inputs:
            entry["label"] = BANK_ALLOCATION_INPUTS[entry["metric"]]
    ids = set(facts.used)
    factor: FinancialMeasure = {
        "id": key,
        "label": label,
        "unit": "percentage_points" if bank and key == "balance_sheet" else "percent",
        "score": score,
        "value": value,
        "score_cap": cap,
        "confidence": confidence if score is not None else None,
        "conflict": conflict,
        "weight": weight,
        "knots": list(zip(knots, anchors, strict=True)) if knots else [],
        "reason": reason,
        "notes": facts.notes,
        "positive": facts.positives,
        "negative": facts.negatives,
        "unavailable": [reason] if score is None else [],
        "inputs": shown_inputs,
        "evidence": evidence,
        "calculation_ids": [
            "calc:" + c["id"] for c in calcs if c.get("figure_inputs") and set(c["figure_inputs"]) <= ids
        ],
    }
    if measurement:
        factor["measurement"] = measurement
    return FinancialFactor(
        **factor, grade=_summary([factor], allowed=route_name != "research_only" or key in ROUTE_NEUTRAL)
    )


FAMILY_TOO_FEW = "Fewer than two of its three evidence areas could be graded."


def _qualitative_families(qual: dict[str, QualitativeSlot]) -> list[QualitativeFamily]:
    factors: list[QualitativeFamily] = []
    for family in ("moat", "leadership"):
        slots = [qual[s] for s, f in scorecard_evidence.SLOTS.items() if f == family]
        # A family is graded on two of its three areas, or one graded adverse; otherwise the grade leaves it out.
        enough = sum(s["score"] is not None for s in slots) >= 2 or any(s["score"] == 0 for s in slots)
        grade = _summary(slots, allowed=enough)
        if not enough:
            grade["score"] = None
        factors.append(
            {
                "id": family,
                "label": "Leadership and governance" if family == "leadership" else "Moat",
                "weight": 15,
                "score": grade["score"],
                "grade": grade,
                "slots": slots,
                "reason": "Three five-point evidence slots." if enough else FAMILY_TOO_FEW,
                "positive": [f["reason"] for s in slots for f in s["findings"] if f["stance"] == "favorable"],
                "negative": [f["reason"] for s in slots for f in s["adverse"]],
                "unavailable": [s["reason"] for s in slots if s["score"] is None],
            }
        )
    return factors


def build(
    company: dict[str, Any],
    rows: list[dict[str, Any]],
    calcs: list[dict[str, Any]],
    *,
    sources: dict[str, Any] | None = None,
    claims: list[dict[str, Any]] | None = None,
    fiscal_years: list[str] | None = None,
    previous: Mapping[str, Any] | None = None,
    valuation: dict[str, Any] | None = None,
    price: dict[str, Any] | None = None,
    market_history: list[dict[str, Any]] | None = None,
    evidence_history: dict[str, Any] | None = None,
    structured: dict[str, Any] | None = None,
    market_snapshot: dict[str, Any] | None = None,
) -> Scorecard:
    """Calculate business and market grades from archived financial and research inputs."""
    regulatory = scorecard_inputs.regulatory_inputs(company, sources or {}, claims or [])
    assessed = input_confidence.assess(
        [*rows, *regulatory], company, structured=structured, market=market_snapshot, sources=sources
    )
    facts = Facts(company, assessed, fiscal_years or [], sources or {})
    facts.valuation = valuation or {}
    route_name = route(company)
    bank = route_name == "bank"
    rubric = BANK if bank else GENERAL
    features = scorecard_evidence.checked_features(company, sources or {}, claims or [])
    prior = previous or {}
    if prior.get("cik") != facts.cik or prior.get("as_of", "") > company["as_of"]:
        prior = {}
    qual = scorecard_evidence.qualitative(company, sources or {}, claims or [], prior, evidence_history)
    financial = [
        _financial_factor(company, facts, calcs, features, route_name, key, label, knots, weight)
        for (key, (label, knots)), weight in zip(rubric.items(), FINANCIAL_WEIGHTS, strict=True)
    ]
    families = _qualitative_families(qual)
    factors: list[FinancialFactor | QualitativeFamily] = [*financial, *families]
    # An ungraded family's areas count as missing parts of the business grade.
    slots = [WeightedScore(score=s["score"] if f["score"] is not None else None, weight=s["weight"],
                           confidence=s.get("confidence")) for f in families for s in f["slots"]]  # fmt: skip
    all_slots: list[WeightedScore] = [*financial, *slots]
    observed_fundamentals = sum(f["score"] is not None for f in financial)
    aggregate = _summary(all_slots, allowed=route_name != "research_only" and observed_fundamentals >= 4)
    reason = "Scored on the factors and evidence areas that could be graded, over the weight they cover."
    if route_name == "research_only":
        reason = "This type of company needs a different grading method."
    elif observed_fundamentals < 4:
        reason = f"Only {observed_fundamentals} of the 5 financial factors could be measured, and a business grade needs at least 4."
    business = BusinessGrade(**aggregate, reason=reason)
    annual = facts.annual[-1] if facts.annual else None
    starts = {
        _date(r["period_start"])
        for r in facts.rows
        if r["period_end"] == annual and r["period_type"] == "fiscal_year" and r.get("period_start")
    }
    days = (_date(annual) - next(iter(starts))).days + 1 if annual and len(starts) == 1 else None
    fact_ids = {
        r["id"]
        for r in facts.rows
        if r.get("confidence") in ("Verified", "Standard") and not r.get("confidence_blocker")
    } | scenario_model.bridge_authorities(valuation or {}).keys()
    return {
        "schema_version": 1,
        "rubric_version": VERSION,
        "status": "calculated",
        "cik": facts.cik,
        "ticker": company.get("ticker"),
        "as_of": company["as_of"],
        "cutoff": company.get("cutoff", company["as_of"]),
        "route": route_name,
        "currency": facts.currency,
        "fiscal_year_end": annual,
        "fiscal_year_days": days,
        "fiscal_year_weeks": days // 7 if days in (364, 371) else None,
        "business": business,
        "qualitative_history": (evidence_history or {}).get("coverage", {}),
        "fundamentals": _summary(financial, allowed=observed_fundamentals >= 4),
        "factors": factors,
        "market": _market_score(company, valuation or {}, price or {}, market_history or [], route_name, fact_ids),
        "rubric": {
            "bands": BANDS,
            "business_basis": "Observed points over observed weight, given at least four financial factors.",
            "minimum_observed_fundamentals": 4,
            "reuse": {
                "revenue": "Sales denominator for margins; independent endpoint changes for growth.",
                "net_interest_income": "Earnings component for profitability; endpoint changes for growth.",
                "common_income": "Denominator for bank common payouts.",
                "cash_flow": "Free cash flow margin; payout funding can lift the share-reduction cap.",
            },
        },
    }


def load(run_dir: Path) -> Scorecard:
    """Read a saved scorecard and restore financial finding identities for evidence replay."""
    saved = json.loads((run_dir / FILENAME).read_bytes())
    if (saved.get("status"), saved.get("schema_version"), saved.get("rubric_version")) != ("calculated", 1, VERSION):
        raise ValueError("Unsupported saved scorecard.")
    for factor in saved["factors"]:
        for record in factor.get("evidence", []):
            scorecard_evidence.fingerprint_feature(record)
    return cast(Scorecard, saved)


def _history_path(run_dir: Path, company: dict[str, Any], root: Path | None) -> Path | None:
    if root is None or "excluded_accessions" in company or "cutoff" in company:
        return None
    if run_dir.resolve().parent != root.resolve():
        raise ValueError("Scorecard history is scoped to direct children of the run root.")
    path = root.resolve() / HISTORY_FILENAME
    if path.is_symlink():
        raise ValueError("The scorecard history database must reside in the run root.")
    return path


def _history(
    db: sqlite3.Connection, company: dict[str, Any], run_dir: Path, before: int | None = None
) -> dict[str, Any]:
    rows = db.execute(
        "SELECT run_name, cutoff, evidence FROM reports WHERE cik = ? AND cutoff <= ? "
        "AND (? IS NULL OR rowid < ?) ORDER BY cutoff, run_name, evidence",
        (str(company["cik"]).lstrip("0"), company["as_of"], before, before),
    )
    adverse: dict[str, dict[str, Any]] = {slot: {} for slot in scorecard_evidence.SLOTS}
    retired: dict[str, dict[str, str]] = {slot: {} for slot in scorecard_evidence.SLOTS}
    coverage: dict[str, list[dict[str, Any]]] = {}
    for run, cutoff, payload in rows:
        report = json.loads(payload)
        if str(report.get("cik", company["cik"])).lstrip("0") != str(company["cik"]).lstrip("0"):
            raise RuntimeError("Saved scorecard history belongs to another issuer.")
        if run != run_dir.name:
            entry = {"run": run, "checked_negative_slots": sorted(report["negative_searches"])}
            if entry not in coverage.setdefault(cutoff, []):
                coverage[cutoff].append(entry)
        for slot, findings in report["adverse"].items():
            for finding in findings:
                if scorecard_evidence.eligible_filing(finding, company):
                    adverse[slot][finding["fingerprint"]] = finding
        for slot, resolutions in report["resolutions"].items():
            eligible = (r for r in resolutions if scorecard_evidence.eligible_filing(r, company))
            retired[slot] = scorecard_evidence.retirement_dates(retired[slot], eligible)
    return {
        "coverage": {"status": "prior_report" if coverage else "no_prior_report", "reports": coverage},
        "retired": retired,
        "adverse": {
            slot: [f for f in findings.values() if f["filed"] >= retired[slot].get(f["resolution_id"], "")]
            for slot, findings in adverse.items()
        },
    }


def prior_evidence(
    run_dir: Path, company: dict[str, Any], history_root: Path | None, *, replay: Scorecard | None = None
) -> dict[str, Any]:
    """Read eligible evidence, stopping before the archived run's own receipt during replay."""
    if replay and replay["qualitative_history"].get("status") not in ("no_prior_report", "prior_report"):
        history_root = None
    path = _history_path(run_dir, company, history_root)
    empty: dict[str, Any] = {"coverage": {"status": "no_prior_report" if path else "disabled", "reports": {}}}
    if path is None or not path.exists():
        return empty
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reports'").fetchone():
            return empty
        if replay is None:
            return _history(db, company, run_dir)
        archived = _journal_entry(replay)
        rows = db.execute(
            "SELECT rowid, evidence FROM reports WHERE cik=? AND cutoff=? AND run_name=? ORDER BY rowid DESC",
            (replay["cik"], replay["as_of"], run_dir.name),
        ).fetchall()
        for before, payload in rows:
            report = json.loads(payload)
            # Negative searches need only their slot names for cross-run coverage.
            report["negative_searches"] = sorted(report["negative_searches"])
            if archived != {"receipt": archived["receipt"], "cik": replay["cik"], **report}:
                continue
            prior = _history(db, company, run_dir, before)
            for slot in _saved_slots(replay):
                key = slot["id"]
                # Identical same-run saves can share a single journal row.
                if slot["reason"] == scorecard_evidence.ACTIVE_ADVERSE and not prior["adverse"][key]:
                    prior["adverse"][key] = [
                        f
                        for f in report["adverse"].get(key, [])
                        if scorecard_evidence.eligible_filing(f, company)
                        and f["filed"] >= prior["retired"][key].get(f["resolution_id"], "")
                    ]
            return prior
        if rows:
            raise ValueError("Archived qualitative evidence has no matching journal receipt.")
        return empty


def _saved_slots(result: Scorecard) -> list[QualitativeSlot]:
    return [slot for factor in result["factors"] for slot in cast(list[QualitativeSlot], factor.get("slots", []))]


def previous_inventory(result: Scorecard) -> dict[str, Any]:
    """Use the saved source hashes while the journal supplies the dated findings."""
    slots = [{"id": s["id"], "inventory_history": s["inventory_history"]} for s in _saved_slots(result)]
    return {"cik": result["cik"], "as_of": result["as_of"], "factors": [{"slots": slots}]}


def _journal_entry(result: Scorecard) -> dict[str, Any]:
    slots = _saved_slots(result)
    return {
        "cik": result["cik"],
        "adverse": {s["id"]: s["checked_adverse"] for s in slots if s["checked_adverse"]},
        "resolutions": {s["id"]: s["checked_resolutions"] for s in slots if s["checked_resolutions"]},
        "receipt": hashlib.sha256(json.dumps(slots, sort_keys=True).encode()).hexdigest(),
        "negative_searches": sorted(
            s["id"]
            for s in slots
            if s["searches"] and not s["inventory_gaps"] and not s["candidates"] and not s["adverse"]
        ),
    }


def from_run(
    run_dir: Path,
    company: dict[str, Any],
    rows: list[dict[str, Any]],
    calcs: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    sources: dict[str, Any],
    valuation: dict[str, Any],
    price: dict[str, Any],
    history: dict[str, Any],
    previous: Mapping[str, Any] | None,
    market_history: list[dict[str, Any]] | None = None,
) -> Scorecard:
    """Calculate the run scorecard from the same inputs during generation and publication."""
    if not bank_method(company) and any(claim.get("type") == "figure" for claim in claims):
        bound = authorities(claims, sources, company)
        rows = [row for row in rows if row["id"] in bound]
    market_path, structured_path = run_dir / "market_history.json", run_dir / "structured.json"
    if market_history is None:
        market_history = json.loads(market_path.read_bytes()) if market_path.exists() else []
    return build(
        company,
        [*rows, *primary_rows(scorecard_inputs.saved_inputs(run_dir, sources), sources)],
        calcs,
        sources=sources,
        claims=claims,
        previous=previous,
        fiscal_years=[s["period"] for s in scorecard_evidence.own_sources(company, sources, annual=True).values()],
        valuation=valuation,
        price=price,
        market_history=market_history,
        evidence_history=history,
        structured=json.loads(structured_path.read_bytes()) if structured_path.is_file() else {},
        market_snapshot=accepted_snapshot(run_dir),
    )


def save(
    run_dir: Path,
    company: dict[str, Any],
    rows: list[dict[str, Any]],
    calcs: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    sources: dict[str, Any],
    valuation: dict[str, Any],
    price: dict[str, Any],
    *,
    history_root: Path | None = None,
) -> Scorecard:
    """Calculate and archive the run scorecard and record checked evidence in its journal."""
    stored = json.loads((run_dir / FILENAME).read_bytes()) if (run_dir / FILENAME).exists() else {}
    saved = load(run_dir) if stored.get("rubric_version", VERSION) == VERSION and stored else None
    previous: Mapping[str, Any] | None = saved

    def calculate(history: dict[str, Any]) -> Scorecard:
        """Return the scorecard built from the saved findings and the supplied prior history."""
        return from_run(run_dir, company, rows, calcs, claims, sources, valuation, price, history, previous)

    path = _history_path(run_dir, company, history_root)
    if path is None:
        result = calculate({"coverage": {"status": "disabled", "reports": {}}})
    else:
        # New connections see either the last completed snapshot or the fully committed new one.
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS reports (cik TEXT, cutoff TEXT, run_name TEXT, evidence TEXT, "
                "PRIMARY KEY (cik, cutoff, run_name, evidence))"
            )
            history = _history(db, company, run_dir)
            if saved and saved["qualitative_history"].get("status") in ("no_prior_report", "prior_report"):
                previous = previous_inventory(saved)
            result = calculate(history)
            db.execute(
                "INSERT OR IGNORE INTO reports VALUES (?, ?, ?, ?)",
                (result["cik"], result["as_of"], run_dir.name, json.dumps(_journal_entry(result), sort_keys=True)),
            )
    run_settings.write(run_dir / FILENAME, result, indent=1, ensure_ascii=False)
    return result
