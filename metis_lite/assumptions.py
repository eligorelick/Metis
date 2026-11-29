"""Valuation assumption bounds, scenario ordering and validation."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from .scenario_records import AssumptionCoverage, CaseAssumption, DriverEvidence, ScenarioAssumption

SCENARIOS: tuple[Literal["lower"], Literal["base"], Literal["upper"]] = ("lower", "base", "upper")
YEARS = 10  # forecast years
# Assumptions where a higher number lowers the model value; the lower scenario takes their highest value.
HIGHER_IS_WORSE = {"tax_rate", "reinvestment_rate", "discount_rate", "cost_of_equity"}

# Koller, Goedhart and Wessels, Valuation: growth above 20% typically fades rapidly.
REVENUE_GROWTH_CAP = 20.0
LEGACY_POLICY_VERSION = "m3-2"
POLICY_VERSION = "m3-3"
GENERAL_DEFAULTS = {
    "revenue_growth": ((-2.0, 3.0, 8.0), "Unanchored demand spans mild contraction to moderate expansion"),
    "operating_margin": ((5.0, 10.0, 15.0), "Illustrative profitable operating margins"),
    "tax_rate": ((25.0, 25.0, 25.0), "Normalized cash tax proxy where cash tax history is thin"),
    "reinvestment_rate": ((40.0, 30.0, 20.0), "Reinvestment as a share of absolute after-tax operating profit"),
    "discount_rate": ((10.0, 10.0, 10.0), "Nominal USD enterprise discount rate absent market-derived capital costs"),
    "terminal_growth": ((2.0, 2.0, 2.0), "Mature nominal growth policy"),
    "terminal_ronic": ((12.0, 12.0, 12.0), "Independent mature return on incremental invested capital"),
}
BANK_DEFAULTS = {
    "return_on_equity": ((8.0, 11.0, 14.0), "Illustrative opening-book returns where comparable history is thin"),
    "terminal_roe": ((10.0, 10.0, 10.0), "Mature return on opening common book"),
    "cost_of_equity": ((10.0, 10.0, 10.0), "Nominal USD equity discount rate absent market-derived capital costs"),
    "long_term_growth": ((2.0, 2.0, 2.0), "Mature nominal book growth financed by retention"),
    "payout_rate": (
        (50.0, 50.0, 50.0),
        "Assumes net common distributions of half of positive earnings, with no separate issuance forecast",
    ),
}


def parameter(
    name: str,
    values: tuple[float, float, float],
    source_type: str,
    formula: str,
    as_of: str,
    observations: Sequence[DriverEvidence],
    *,
    default: str = "",
) -> ScenarioAssumption:
    """Build a three-case assumption from rates, provenance and dated observations."""
    inputs = list(dict.fromkeys(ref for row in observations for ref in row["inputs"]))
    cases = {
        case: CaseAssumption(
            value=value,
            source_type=source_type,
            unit="percent",
            as_of=as_of,
            formula=formula,
            inputs=inputs,
            default=default or None,
        )
        for case, value in zip(SCENARIOS, values, strict=True)
    }
    return ScenarioAssumption(
        name=name,
        lower=cases["lower"]["value"],
        base=cases["base"]["value"],
        upper=cases["upper"]["value"],
        cases=cases,
        evidence=inputs,
        reason=formula,
        plain=source_type == "default",
        observations=observations,
    )


def coverage(assumptions: dict[str, ScenarioAssumption]) -> AssumptionCoverage:
    """Summarize the case-level provenance of the supplied assumptions by driver and source type."""
    counts: dict[str, int] = {}
    by_driver = {}
    for name, entry in assumptions.items():
        fields = {case: spec["source_type"] for case, spec in entry["cases"].items()}
        by_driver[name] = fields
        for source_type in fields.values():
            counts[source_type] = counts.get(source_type, 0) + 1
    return AssumptionCoverage(
        universe="three case fields per versioned driver, including shared rates and terminal policies",
        fields=sum(counts.values()),
        counts=counts,
        by_driver=by_driver,
    )
