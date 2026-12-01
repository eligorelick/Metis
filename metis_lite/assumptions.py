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
# Every driver of each method, in model order. Each must come from company or market evidence, except the long-run
# policies, which are the same for every company because finite filings cannot establish them.
DRIVERS = {
    False: ("revenue_growth", "operating_margin", "tax_rate", "reinvestment_rate", "discount_rate", "terminal_growth",
            "terminal_ronic"),
    True: ("return_on_equity", "terminal_roe", "cost_of_equity", "long_term_growth", "payout_rate"),
}  # fmt: skip
_PERPETUAL = "Finite-period filings cannot establish a sustainable perpetual nominal growth rate."
_MATURE = "Finite-period filings cannot establish a mature incremental return."
POLICIES = {
    "terminal_growth": (2.0, "Mature nominal growth policy", _PERPETUAL),
    "terminal_ronic": (12.0, "Independent mature return on incremental invested capital", _MATURE),
    "terminal_roe": (10.0, "Mature return on opening common book", _MATURE),
    "long_term_growth": (2.0, "Mature nominal book growth financed by retention", _PERPETUAL),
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
