"""Records shared by scorecard calculation, archives and report presentation."""

from typing import Any, Literal, NotRequired, TypedDict


class WeightedScore(TypedDict):
    """A score and its contribution to an aggregate grade."""

    score: float | None
    weight: int
    conflict: NotRequired[bool]
    upper_score: NotRequired[float]
    confidence: NotRequired[str | None]


class Grade(TypedDict):
    """The calculated bounds and coverage of a weighted grade."""

    confidence: str | None
    weight: int
    observed_weight: int
    coverage: float
    observed_points: float
    lower: float
    upper: float
    band_range: list[str] | None
    letter: str | None
    status: Literal["conflict", "graded", "withheld"]


class BusinessGrade(Grade):
    """The grade across financial and qualitative evidence, with its rationale."""

    reason: str


class FinancialMeasure(WeightedScore):
    """A measured or withheld financial factor with its supporting inputs."""

    id: str
    label: str
    unit: str
    value: float | None
    score_cap: float | None
    knots: list[tuple[float, int]]
    reason: str
    notes: list[str]
    positive: list[str]
    negative: list[str]
    unavailable: list[str]
    inputs: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    calculation_ids: list[str]
    measurement: NotRequired[dict[str, Any]]


class FinancialFactor(FinancialMeasure):
    """A financial measure with its standalone grade."""

    grade: Grade


class QualitativeSlot(WeightedScore):
    """A qualitative slot and the filing search and findings behind its grade."""

    id: str
    reason: str
    adverse: list[dict[str, Any]]
    retained_findings: list[dict[str, Any]]
    anchors: dict[str, int]
    required_inventory: list[str]
    searches: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    checklist_version: int
    search_pattern: str
    trigger_rules: list[str]
    candidate_dispositions: dict[str, list[str]]
    event_groups: dict[str, list[str]]
    inventory_history: dict[str, str]
    inventory_gaps: list[str]
    unresolved_hits: list[str]
    findings: list[dict[str, Any]]
    dispositions: list[dict[str, Any]]
    resolved_findings: list[str]
    checked_resolutions: list[dict[str, Any]]
    checked_adverse: list[dict[str, Any]]


class QualitativeFamily(TypedDict):
    """A moat or leadership grade assembled from its evidence slots."""

    id: str
    label: str
    weight: int
    score: float | None
    grade: Grade
    slots: list[QualitativeSlot]
    reason: str
    positive: list[str]
    negative: list[str]
    unavailable: list[str]


Factor = FinancialFactor | QualitativeFamily


class MarketMeasure(TypedDict):
    """A valuation or technical measure with price provenance."""

    score: float | None
    status: Literal["graded", "unavailable"]
    value: float | None
    letter: str | None
    coverage: int
    reason: str
    knots: list[tuple[float, int]]
    inputs: list[dict[str, Any]]
    price_date: str | None
    market_basis: str | None
    positive: list[str]
    negative: list[str]
    unavailable: list[str]
    formula: NotRequired[str]
    source_url: NotRequired[str | None]
    instrument: NotRequired[str | None]


class MarketGrade(MarketMeasure):
    """A market measure with its aggregate grade."""

    grade: Grade


class UnboundMarketGrade(TypedDict):
    """A market result that could not be tied to the archived evidence."""

    status: Literal["unavailable"]
    reason: str
    unbound: Literal[True]


class CalculatedScorecard(TypedDict):
    """Scorecard fields shared by archive and display records."""

    schema_version: int
    rubric_version: str
    status: Literal["calculated"]
    cik: str
    ticker: str | None
    as_of: str
    cutoff: str
    route: str
    currency: str
    fiscal_year_end: str | None
    fiscal_year_days: int | None
    fiscal_year_weeks: int | None
    business: BusinessGrade
    qualitative_history: dict[str, Any]
    fundamentals: Grade
    factors: list[Factor]
    rubric: dict[str, Any]


class Scorecard(CalculatedScorecard):
    """The calculated record saved to scorecard.json."""

    market: dict[str, MarketGrade]


class DisplayScorecard(CalculatedScorecard):
    """A calculated scorecard with per-market evidence binding for display."""

    market: dict[str, MarketGrade | UnboundMarketGrade]


class UnboundScorecard(TypedDict):
    """A saved scorecard whose business evidence failed to bind."""

    status: Literal["unbound"]
    reason: str
    market: NotRequired[dict[str, MarketGrade | UnboundMarketGrade]]


ScorecardView = Scorecard | DisplayScorecard | UnboundScorecard
