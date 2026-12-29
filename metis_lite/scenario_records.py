"""Records exchanged by the dated scenario engine and its evidence producers."""

from collections.abc import Sequence
from typing import Any, NotRequired, TypedDict


class DriverEvidence(TypedDict):
    """Measured driver value with its filing inputs and observation date."""

    inputs: list[str]
    value: float
    end: str


class DriverObservation(DriverEvidence):
    """A measured historical driver with its formula and eligible periods."""

    formula: str
    start: str
    rejection: NotRequired[str]
    amount: NotRequired[float]
    trailing: NotRequired[str]


class CaseAssumption(TypedDict):
    """Scenario input attributed to company or market evidence."""

    value: float
    source_type: str
    unit: str
    as_of: str
    formula: str
    inputs: list[str]


class ScenarioAssumption(TypedDict):
    """Three case choices for one driver and the evidence behind those choices."""

    name: str
    lower: float
    base: float
    upper: float
    cases: dict[str, CaseAssumption]
    evidence: list[str]
    reason: str
    observations: Sequence[DriverEvidence]
    rejected_observations: NotRequired[list[DriverObservation]]


class AssumptionCoverage(TypedDict):
    """Number of case values, in total and by source type."""

    fields: int
    counts: dict[str, int]


class ScenarioOutcome(TypedDict):
    """Discounted forecast results shared by operating-company and bank cases."""

    pv_terminal: float
    equity_value: float
    per_share: float
    rows: list[dict[str, Any]]
    drivers: dict[str, float]
    common_equity: NotRequired[float]
    enterprise_value: NotRequired[float]
    pv_cash_flows: NotRequired[float]
    delta_from_base: NotRequired[float]
    driver_delta_from_base: NotRequired[dict[str, float]]
    value_effects: NotRequired[dict[str, float]]  # what each changed input alone does to the base value per share


class ScenarioResult(TypedDict):
    """Dated financial model with case values, filing lineage and withholding reasons."""

    schema_version: str
    method: str
    currency: str
    fiscal_anchor: str
    ticker: str
    report_date: str
    knowledge_cutoff: str
    valuation_date: str
    discount_anchor: str
    assumptions: dict[str, ScenarioAssumption]
    assumption_coverage: AssumptionCoverage
    history: dict[str, list[DriverObservation]]
    problems: list[str]
    case_problems: NotRequired[dict[str, str]]
    scenarios: dict[str, ScenarioOutcome]
    calcs: list[dict[str, Any]]
    market_status: str
    calendar_source: NotRequired[str]
    shares: NotRequired[dict[str, Any]]
    share_basis: NotRequired[str]
    starting_state: NotRequired[dict[str, Any]]
    equity_bridge: NotRequired[dict[str, Any]]
    range: NotRequired[dict[str, float]]
    sensitivity: NotRequired[dict[str, Any]]
    market_relative: NotRequired[dict[str, Any]]
    market_rate: NotRequired[dict[str, Any]]
