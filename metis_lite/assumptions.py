"""Valuation assumption bounds, scenario ordering and validation."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from .scenario_records import AssumptionCoverage, CaseAssumption, DriverEvidence, ScenarioAssumption

SCENARIOS: tuple[Literal["lower"], Literal["base"], Literal["upper"]] = ("lower", "base", "upper")
YEARS = 10  # forecast years

# Koller, Goedhart and Wessels, Valuation: growth above 20% typically fades rapidly.
REVENUE_GROWTH_CAP = 20.0
POLICY_VERSION = "m4"
REINVESTMENT = "reinvestment_per_added_sales"
LONG_RUN = "long_run_reinvestment_per_added_sales"
# Every driver of each method, in model order. Each comes from the company's filings or dated market evidence.
DRIVERS = {
    False: ("revenue_growth", "operating_margin", "tax_rate", REINVESTMENT, LONG_RUN, "discount_rate", "terminal_growth"),
    True: ("return_on_equity", "cost_of_equity", "long_term_growth", "payout_rate"),
}  # fmt: skip


def parameter(
    name: str,
    values: tuple[float, float, float],
    source_type: str,
    formula: str,
    as_of: str,
    observations: Sequence[DriverEvidence],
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
        universe="three case fields per versioned driver, including shared market rates",
        fields=sum(counts.values()),
        counts=counts,
        by_driver=by_driver,
    )
