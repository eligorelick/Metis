"""Records exchanged by the dated scenario engine and its evidence producers."""

from collections.abc import Sequence
from typing import Any, NotRequired, TypedDict


class DriverEvidence(TypedDict):
    """Measured driver value with its filing inputs and observation date."""

    inputs: list[str]
    value: float
    end: str


class ObservationPeriod(TypedDict):
    """Fiscal interval and its length for checking comparable growth periods."""

    start: str
    end: str
    days: int


class DriverObservation(DriverEvidence):
    """A measured historical driver with its formula and eligible periods."""

    formula: str
    start: str
    periods: NotRequired[list[ObservationPeriod]]
    rejection: NotRequired[str]


class CaseAssumption(TypedDict):
    """Scenario input attributed to company evidence or a stated default."""

    value: float
    source_type: str
    unit: str
    as_of: str
    formula: str
    inputs: list[str]
    default: str | None


class ScenarioAssumption(TypedDict):
    """Three case choices for one driver and the evidence behind those choices."""

    name: str
    lower: float
    base: float
    upper: float
    cases: dict[str, CaseAssumption]
    evidence: list[str]
    reason: str
    plain: bool
    observations: Sequence[DriverEvidence]
    unused_observations: NotRequired[list[DriverObservation]]
    rejected_observations: NotRequired[list[DriverObservation]]
    candidate_observations: NotRequired[dict[str, list[DriverObservation]]]
    evidence_gap: NotRequired[str]


class AssumptionCoverage(TypedDict):
    """Coverage counts by driver across the specified assumption universe."""

    universe: str
    fields: int
    counts: dict[str, int]
    by_driver: dict[str, dict[str, str]]


class DriverInvalidation(TypedDict):
    """A dated threshold against which a later filing can challenge a case."""

    driver: str
    comparison: str
    threshold: float
    band: list[float]
    unit: str
    period_end: str
    observation: str


class ScenarioOutcome(TypedDict):
    """Discounted forecast results shared by operating-company and bank cases.

    Valuation-method details and invalidation for one case.
    """

    pv_terminal: float
    equity_value: float
    per_share: float
    rows: list[dict[str, Any]]
    drivers: dict[str, float]
    common_equity: NotRequired[float]
    pv_residual_income: NotRequired[float]
    enterprise_value: NotRequired[float]
    pv_cash_flows: NotRequired[float]
    revenue_final: NotRequired[float]
    delta_from_base: NotRequired[float]
    invalidation: NotRequired[list[DriverInvalidation]]
    primary_driver: NotRequired[str]
    driver_delta_from_base: NotRequired[dict[str, float]]


class ScenarioResult(TypedDict):
    """Dated financial model with case values, filing lineage and withholding reasons."""

    schema_version: str
    method: str
    currency: str
    horizon: str
    fiscal_anchor: str
    ticker: str
    report_date: str
    knowledge_cutoff: str
    valuation_date: str
    measurement_date: str
    discount_anchor: str
    assumptions: dict[str, ScenarioAssumption]
    assumption_coverage: AssumptionCoverage
    history: dict[str, list[DriverObservation]]
    problems: list[str]
    case_problems: NotRequired[dict[str, str]]
    scenarios: dict[str, ScenarioOutcome]
    calcs: list[dict[str, Any]]
    market_status: str
    valuation_grade: None
    calendar_source: NotRequired[str]
    shares: NotRequired[dict[str, Any]]
    share_basis: NotRequired[str]
    starting_state: NotRequired[dict[str, Any]]
    base_period: NotRequired[str]
    equity_bridge: NotRequired[dict[str, Any]]
    bridge_treatments: NotRequired[dict[str, str]]
    missing_basis: NotRequired[int]
    range: NotRequired[dict[str, float]]
    forecast_inputs: NotRequired[dict[str, Any]]
    sensitivity: NotRequired[dict[str, Any]]
    implied_note: NotRequired[str]
    market_relative: NotRequired[dict[str, Any]]
    market_rate: NotRequired[dict[str, Any]]
