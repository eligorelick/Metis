"""Read-only validation of saved report inputs before publication."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from . import figures as filing_figures
from . import market, scorecard, scorecard_inputs, treasury
from .figures import Row
from .reader_inventory import canonical
from .scorecard_types import DisplayScorecard, MarketGrade, Scorecard, ScorecardView, UnboundMarketGrade
from .source_records import EvidenceSource


def read(path: Path, default: Any = None) -> Any:
    """Load a JSON record from disk or return the supplied default."""
    return json.loads(path.read_bytes()) if path.exists() else default


def distinct_rivals(company: Row, candidates: Iterable[Row]) -> Iterator[Row]:
    """Keep the first eligible peer per issuer, including when replaying older research."""
    listings = [company["ticker"], *(company.get("listed_tickers") or [])]
    tickers = {ticker.upper().replace(".", "-") for ticker in listings}
    issuers = {filing_figures.cik(company.get("cik"))}
    names = {str(company.get("name", "")).casefold()}
    for peer in candidates:
        ticker = peer["ticker"].upper().replace(".", "-")
        cik = filing_figures.cik((peer.get("report") or {}).get("cik"))
        name = peer["name"].casefold()
        if (ticker and ticker in tickers) or (cik in issuers if cik else name in names):
            continue
        tickers.add(ticker)
        issuers.add(cik)
        names.add(name)
        yield peer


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
            calcs = [row.copy() for row in self.calcs]
            expected = pipeline.estimate(
                self.run, self.company, self.figures.copy(), hist, calcs, self.sources, materialize=False
            )
            actual = dict(saved)
            # A failed market capture saves no response, so this rebuild cannot repeat the failure's own wording.
            for record in (expected, actual):
                if (rate := record.get("market_rate", {})).get("status") == "unavailable":
                    record["market_rate"] = {k: v for k, v in rate.items() if k != "reason" and "error" not in v}
            return canonical(actual) == canonical(expected)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
            return False

    def grade_sources(self, score: Mapping[str, Any]) -> dict[str, Row]:
        """Resolve supplemental grade inputs against the exact filing rows used in the scorecard."""
        if score["status"] != "calculated":
            return {}
        known = {row["id"] for row in self.claims}
        needed = {
            r["id"]: r["authority"]
            for f in score["factors"]
            for r in f.get("inputs", [])
            if r.get("authority") and r["id"] not in known
        }
        if not needed:
            return {}
        rows = scorecard_inputs.saved_inputs(self.run, self.sources)
        rows.extend(scorecard_inputs.regulatory_inputs(self.company, self.sources, self.claims))
        cik = filing_figures.cik(self.company["cik"])
        return {row["id"]: a for row in rows if (a := row["authority"]) == needed.get(row["id"]) and a["cik"] == cik}

    def score(self, valuation: Row) -> ScorecardView:
        """Compare to eligible evidence, then return the saved grades verbatim."""
        try:
            saved = scorecard.load(self.run)
            c = self.company
            identity = filing_figures.cik(c["cik"]), c["ticker"], c["as_of"], c.get("cutoff") or c["as_of"]
            if (saved["cik"], saved["ticker"], saved["as_of"], saved["cutoff"]) != identity:
                raise ValueError("Scorecard identity differs from run.")
            price, history = market.snapshot(self.run, c, valuation)
            journal = scorecard.prior_evidence(self.run, c, self.run.parent, replay=saved)
            expected = scorecard.from_run(
                self.run, c, self.figures, self.calcs, self.claims, self.sources, valuation, price,
                journal, scorecard.previous_inventory(saved), market_history=history,
            )  # fmt: skip
            business = {k: v for k, v in expected.items() if k not in ("market", "qualitative_history")}
            saved_business: Mapping[str, Any] = saved
            market_rows = _matched_market_rows(saved, expected)
            if any(canonical(saved_business.get(k)) != canonical(v) for k, v in business.items()):
                return {
                    "status": "unbound",
                    "reason": "Saved scorecard could not be bound to this run's business evidence.",
                    "market": market_rows,
                }
            display: DisplayScorecard = {**saved, "market": market_rows}
            return display
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, StopIteration):
            return {"status": "unbound", "reason": "Saved scorecard could not be bound to this run's evidence."}


def _matched_market_rows(saved: Scorecard, expected: Scorecard) -> dict[str, MarketGrade | UnboundMarketGrade]:
    """Keep each saved market grade that this run's evidence reproduces; mark the others as unbound."""
    rows: dict[str, MarketGrade | UnboundMarketGrade] = {}
    for key, row in expected["market"].items():
        old = saved["market"][key]
        if canonical(row) == canonical(old):
            rows[key] = old
        else:
            rows[key] = UnboundMarketGrade(
                status="unavailable", reason="Saved market evidence differs from this run.", unbound=True
            )
    return rows
