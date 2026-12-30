"""Filed measurement inputs and period selection for the scorecard and scenario drivers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any, TypeGuard

from .figures import MAGNITUDES, FigureAuthority, Row, _filed, _scope, filed_authority, same_value
from .filing_types import FILING_CONCEPTS, row_authority
from .scorecard_evidence import _checked_source, own_sources
from .xbrl_facts import fact_scope

# Scope-specific concepts. Generic provisions and gross charge-offs are different measures.
CREDIT_TAGS, DECLARED_DIVIDEND_TAGS, REVENUE_TAGS, BORROWING_TAGS, CAPITAL_TAGS, ADDITIONAL_TAGS, ACQUISITION_TAGS = (
    {key: (metric, label) for key, (metric, label) in FILING_CONCEPTS[group + "_tags"].items()}
    for group in ("credit", "declared_dividend", "revenue", "borrowing", "capital", "additional", "acquisition")
)
REVENUE_TOTALS = ("Revenues", "RegulatedAndUnregulatedOperatingRevenue", "Revenue", "SalesRevenueNet")
CAPEX_COMPONENTS, CAPEX_TOTALS = FILING_CONCEPTS["capex_components"], FILING_CONCEPTS["capex_totals"]
CAPEX_TAGS = {
    tag: ("capital_expenditures", "Capital spending") for group in (CAPEX_TOTALS, *CAPEX_COMPONENTS) for tag in group
}
EXTRA_TAGS = REVENUE_TAGS | CREDIT_TAGS | DECLARED_DIVIDEND_TAGS | CAPITAL_TAGS | ADDITIONAL_TAGS
SCORECARD_TAGS = EXTRA_TAGS | BORROWING_TAGS | CAPEX_TAGS | ACQUISITION_TAGS
SCORECARD_TAGS.update(dict.fromkeys(REVENUE_TOTALS, ("revenue", "Reported revenue")))
SCORECARD_TAGS["WeightedAverageNumberOfDilutedSharesOutstanding"] = ("diluted_shares", "Diluted shares")


SOURCE = "sources/sec/structured-data.txt"
PeriodMetrics = dict[str, dict[str, list[Row]]]
FULL_FISCAL_YEAR_DAYS = range(350, 379)


def iso_day(value: Any) -> date:
    """Require a calendar date that sorts in the same order as its saved text."""
    if isinstance(value, str) and (day := date.fromisoformat(value)).isoformat() == value:
        return day
    raise ValueError("Expected an ISO calendar date.")


def finite_number(value: Any) -> TypeGuard[int | float]:
    """Require a finite numeric measurement, excluding Boolean flags."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def period_days(start: str, end: str) -> int:
    """Return the inclusive number of days between two ISO dates."""
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def period_metrics(rows: list[Row], kind: str = "fiscal_year") -> PeriodMetrics:
    """Group candidates of one period type by end and metric, preserving filing order and alternatives."""
    periods: PeriodMetrics = {}
    for row in rows:
        if row["period_type"] == kind:
            periods.setdefault(row["period_end"], {}).setdefault(row["metric"], []).append(row)
    return periods


def spending_groups(rows: list[Row]) -> list[list[Row]]:
    """Group alternative observations of each distinct spending line, preferring an inclusive total."""
    if len({_scope(r) for r in rows}) != 1 or not all(r.get("authority") for r in rows):
        return []
    primary = [r for r in rows if r["id"].startswith("sec_data.primary_")]
    if primary:
        latest = max(map(_filed, primary))
        rows = [r for r in primary if _filed(r) == latest]
        if len({(r["authority"]["accession"], r["authority"]["column"]) for r in rows}) != 1:
            return []
    tags: dict[str, list[Row]] = {}
    for row in rows:
        tag = row["authority"]["basis"].split(":")[-1]
        if tag == "PaymentsToAcquirePropertyAndEquipment":
            tag = "PaymentsToAcquirePropertyPlantAndEquipment"
        if primary and tag not in CAPEX_TOTALS:
            tag += f" {row['value']}"  # one filed fact can be printed in two tables
        tags.setdefault(tag, []).append(row)
    if total := next((tags[tag] for tag in CAPEX_TOTALS if tag in tags), None):
        if primary and any(abs(r["value"]) > abs(total[0]["value"]) for r in rows):
            return []
        return [total]
    if primary:
        return list(tags.values())
    groups = [tags[t] for group in CAPEX_COMPONENTS if (t := next((k for k in group if k in tags), ""))]
    fallbacks = ("capital_expenditures", "Purchases of property and equipment in investing cash flows")
    return groups or [tags[t] for t in fallbacks if t in tags][:1]


def with_spending_totals(figures: list[Row]) -> list[Row]:
    """Give history and reinvestment the same spending lines, preserving every contributing figure ID."""
    out = []
    periods: dict[tuple[str, str], list[Row]] = {}
    owed = {row["metric"] for row in figures if row["metric"].startswith("finance_lease_") and row["value"]}
    if owed == {"finance_lease_additions"}:  # no such lease is owed, so the tag was put on operating leases
        figures = [row for row in figures if row["metric"] not in owed]
    for row in figures:
        if row["metric"] != "capital_expenditures":
            out.append(row)
        else:
            periods.setdefault((row["period_type"], row["period_end"]), []).append(row)
    for rows in periods.values():
        groups = spending_groups(rows) if len(rows) > 1 else [rows]
        parts = [f for group in groups if (f := same_value(group))]
        if len(parts) != len(groups) or len({(f.get("period_start"), perimeter(f)) for f in parts}) != 1:
            continue
        total = dict(parts[0], inputs=[r["id"] for r in parts])
        if len(parts) > 1:
            total.pop("authority", None)
            total["value"] = sum(abs(r["value"]) for r in parts)
            total["definition"] = " + ".join(sorted(r["authority"]["basis"].removeprefix("us-gaap:") for r in parts))
        out.append(total)
    return out


def consolidated(row: Row) -> bool:
    """Exclude dimensioned and security-class observations from company totals."""
    authority = row.get("authority") or {}
    return not authority.get("dimensions") and not authority.get("security_class")


def filing_form(row: Row, sources: Row) -> str:
    """Read the statement form from its saved source or structured citation."""
    a = row.get("authority") or {}
    cited, filed, _ = a.get("passage", "").rsplit(" | ", 1)[-1].partition(" filed ")
    form = a.get("form") or (cited if filed else sources.get(a.get("source", ""), {}).get("form", ""))
    return form.removesuffix("/A")


def perimeter(row: Row) -> str:
    """Identify a documented accounting perimeter, including reader scope."""
    a = row.get("authority") or {}
    question = (row.get("reader_evidence") or {}).get("question") or {}
    return row.get("scope") or a.get("scope") or question.get("scope") or "consolidated"


def saved_inputs(run_dir: Path, sources: Row) -> list[Row]:
    """Load archived operational input rows whose source records are present."""
    lines = set(sources.get(SOURCE, {}).get("content", "").splitlines())
    path = run_dir / "structured.json"
    if not lines or not path.is_file():
        return []
    data = json.loads(path.read_bytes())
    rows = [*data["rows"], *data.get("scorecard_revisions", []), *data.get("scorecard_disclosures", [])]
    years = set(data["fiscal_years"])
    return [r for r in typed_rows(rows, lines) if r["period_type"] != "fiscal_year" or r["period_end"] in years]


def _filed_measure(figure_id: str, authority: FigureAuthority, kind: str, approach: str) -> Row:
    metric, value = authority["metric"], authority["value"]
    return dict(
        id=figure_id, authority=authority, metric=metric, regulatory_approach=approach,
        value=abs(value) if metric in MAGNITUDES else value, unit=authority["unit"], currency=authority["currency"],
        period_start=authority["start"], period_end=authority["end"], period_type=kind,
    )  # fmt: skip


def typed_rows(rows: list[Row], lines: set[str]) -> list[Row]:
    """Filter disclosure rows to supported metrics and exact saved source passages."""
    revisions = {
        (r["tag"], fact_scope(r)): r["scorecard_revision_metric"]
        for r in rows
        if r.get("scorecard_revision_metric") and r["line"] in lines
    }
    out = []
    for row in rows:
        tag = row["tag"]
        revision = row.get("scorecard_revision_metric") or revisions.get((tag, fact_scope(row)))
        metric = revision or SCORECARD_TAGS.get(tag, ("", ""))[0]
        if row.get("derivation_rows") or not metric or row["line"] not in lines:
            continue
        authority = row_authority(row, metric, SOURCE)
        if authority is None:
            continue
        kind = row["kind"] if row["start"] else "balance_sheet_date"
        measure = _filed_measure(row["row_id"], authority, kind, row.get("regulatory_approach", ""))
        measure.update(
            issuer=authority["cik"],
            definition=tag,
            decimals=row.get("decimals"),
            share_classes=row.get("share_classes", []),
        )
        out.append(measure)
    return out


# The stated requirement must already include buffers. A reported regulatory minimum alone
# and a ratio from an unnamed regulatory approach do not authorize a buffer calculation.
CET1_LABELS = FILING_CONCEPTS["cet1_labels"]


def regulatory_inputs(company: Row, sources: Row, claims: list[Row]) -> list[Row]:
    """Derive regulatory capital rows from archived bank disclosures and checked claims."""
    out = []
    filed = own_sources(company, sources)
    for claim in claims:
        metric = claim.get("question", "").removeprefix("scorecard.feature.")
        if metric not in CET1_LABELS or not (source := _checked_source(claim, filed)):
            continue
        passage = " ".join(claim["passage"].split())
        approach = re.findall(r"\b(standardized|advanced) approach\b", passage, re.I)
        amounts = re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%", passage)
        if len(set(a.lower() for a in approach)) != 1 or len(amounts) != 1:
            continue
        if not all(re.search(pattern, passage, re.I) for pattern in CET1_LABELS[metric]):
            continue
        value = float(amounts[0])
        end = source.get("period") or ""
        try:
            period = date.fromisoformat(end)
        except ValueError:
            continue
        spelled_date = f"{period:%B} {period.day}, {period.year}"
        if end not in passage and spelled_date.casefold() not in passage.casefold():
            continue
        basis = f"filing:reported {metric} under {approach[0].lower()} approach"
        authority = filed_authority(
            cik=str(company["cik"]), metric=metric, basis=basis, start="", end=end,
            filed=source["filed"], accession=source["accession"], unit="percent", scale="units",
            value=value, source=claim["source"], passage=claim["passage"],
        )  # fmt: skip
        if authority and 0 <= value <= 100:
            immutable = hashlib.sha256(repr(authority).encode()).hexdigest()[:20]
            out.append(
                _filed_measure("scorecard.cet1_" + immutable, authority, "balance_sheet_date", approach[0].lower())
            )
    return out
