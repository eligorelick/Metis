"""Read-only validation of saved report inputs before publication."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from . import figures as filing_figures
from . import market, scorecard, treasury
from .assumptions import LEGACY_POLICY_VERSION
from .scorecard_types import DisplayScorecard, MarketGrade, Scorecard, ScorecardView, UnboundMarketGrade
from .source_records import EvidenceSource

Row = dict[str, Any]


def read(path: Path, default: Any = None) -> Any:
    """Load a JSON record from disk or return the supplied default."""
    return json.loads(path.read_bytes()) if path.exists() else default


def canonical(value: Any) -> str:
    # The saved records use JSON arrays and string keys.
    """Serialize a record for a stable comparison across JSON round trips."""
    return json.dumps(value, sort_keys=True, allow_nan=False)


cached_price = partial(market.scorecard_price, materialize=False)
cached_beta = partial(market.model_beta, cached_only=True)
cached_yield = partial(treasury.model_yield, cached_only=True)


@dataclass
class Inputs:
    """Saved evidence and calculations available when checking a report for display."""

    run: Path
    company: Row
    figures: list[Row]
    calcs: list[Row]
    claims: list[Row]
    sources: dict[str, EvidenceSource]

    def model_matches(self, saved: Row) -> bool:
        """Rebuild the model from bound figures and read-only market observations."""
        from . import pipeline

        try:
            hist = [
                filing_figures.Calc(**{k: row[k] for k in ("id", "label", "value", "unit", "formula", "inputs")})
                for row in self.calcs
            ]
            expected = pipeline.estimate(
                self.run,
                self.company,
                self.figures.copy(),
                hist,
                [r.copy() for r in self.calcs],
                self.sources,
                materialize=False,
                legacy=saved.get("schema_version") == LEGACY_POLICY_VERSION,
            )
            actual = dict(saved)
            # A failed market capture saves no response, so this rebuild cannot repeat the failure's own wording.
            for record in (expected, actual):
                if (rate := record.get("market_rate", {})).get("status") == "unavailable":
                    record["market_rate"] = {k: v for k, v in rate.items() if k != "reason" and "error" not in v}
            return canonical(actual) == canonical(expected)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
            return False

    def score(self, valuation: Row) -> ScorecardView:
        """Compare to eligible evidence, then return the saved grades verbatim."""
        try:
            saved = scorecard.load(self.run)
            c = self.company
            if (saved["cik"], saved["ticker"], saved["as_of"], saved["cutoff"]) != (
                str(c["cik"]).lstrip("0"),
                c["ticker"],
                c["as_of"],
                c.get("cutoff", c["as_of"]),
            ):
                raise ValueError("Scorecard identity differs from run.")
            price, history = market.snapshot(self.run, self.company, valuation)
            journal = scorecard.prior_evidence(self.run, c, self.run.parent, replay=saved)
            saved_inputs = saved["market"]["valuation"]["inputs"]
            reference = saved_inputs[0].get("reference", {}) if saved_inputs else {}
            legacy = scorecard.LEGACY_VALUATION_REFERENCE
            expected = scorecard.from_run(
                self.run,
                c,
                self.figures,
                self.calcs,
                self.claims,
                self.sources,
                valuation,
                price,
                journal,
                scorecard.previous_inventory(saved),
                market_history=history,
                reference=legacy
                if reference.get("frozen_at") == legacy["frozen_at"]
                else scorecard.VALUATION_REFERENCE,
            )
            business = {k: v for k, v in expected.items() if k not in ("market", "qualitative_history")}
            saved_business: Mapping[str, Any] = saved
            market_rows = _matched_market_rows(saved, expected, history)
            if any(canonical(saved_business.get(k)) != canonical(v) for k, v in business.items()):
                return {
                    "status": "unbound",
                    "reason": "Saved scorecard could not be bound to this run's business evidence.",
                    "market": market_rows,
                }
            display: DisplayScorecard = {**saved, "market": market_rows}
            return display
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, StopIteration):
            return {
                "status": "unbound",
                "reason": "Saved scorecard could not be bound to this run's evidence.",
            }


def _matched_market_rows(
    saved: Scorecard,
    expected: Scorecard,
    history: list[Row],
) -> dict[str, MarketGrade | UnboundMarketGrade]:
    market_rows: dict[str, MarketGrade | UnboundMarketGrade] = {}
    for key, row in expected["market"].items():
        old = saved["market"][key]
        if canonical(row) != canonical(old):
            market_rows[key] = {
                "status": "unavailable",
                "reason": "Saved market evidence differs from this run.",
                "unbound": True,
            }
            continue
        if key == "technicals" and history and old["status"] == "graded":
            summary = old["inputs"][0]
            fields = ("source", "adjustment_basis", "currency")
            endpoint = next(
                h for h in history if h["date"] == summary["end"] and all(h[k] == summary[k] for k in fields)
            )
            old = {**old, "source_url": endpoint.get("source_url"), "instrument": endpoint.get("instrument")}
        market_rows[key] = old
    return market_rows
