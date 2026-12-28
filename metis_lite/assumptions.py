"""Valuation assumption bounds, scenario ordering and validation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Literal

from .scenario_records import AssumptionCoverage, CaseAssumption, DriverEvidence, ScenarioAssumption

SCENARIOS: tuple[Literal["lower"], Literal["base"], Literal["upper"]] = ("lower", "base", "upper")
YEARS = 10  # forecast years

# Koller, Goedhart and Wessels, Valuation: growth above 20% typically fades rapidly.
REVENUE_GROWTH_CAP = 20.0
FEDERAL_TAX_RATE = 21.0  # The U.S. corporate rate, 26 U.S.C. 11(b). It tests a value and never sets one.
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
    lower, base, upper = values
    cases = {
        case: CaseAssumption(value=value, source_type=source_type, unit="percent",
                             as_of=as_of, formula=formula, inputs=inputs)
        for case, value in zip(SCENARIOS, values, strict=True)
    }  # fmt: skip
    return ScenarioAssumption(name=name, lower=lower, base=base, upper=upper, cases=cases,
                              evidence=inputs, reason=formula, observations=observations)  # fmt: skip


def coverage(assumptions: dict[str, ScenarioAssumption]) -> AssumptionCoverage:
    """Summarize the case-level provenance of the supplied assumptions by driver and source type."""
    by_driver = {
        name: {case: spec["source_type"] for case, spec in entry["cases"].items()}
        for name, entry in assumptions.items()
    }
    counts = Counter(source for fields in by_driver.values() for source in fields.values())
    return AssumptionCoverage(
        universe="three case fields per versioned driver, including shared market rates",
        fields=counts.total(),
        counts=dict(counts),
        by_driver=by_driver,
    )
