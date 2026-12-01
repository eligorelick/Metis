"""Prove the saved Yahoo price and trailing split-only history bind independently."""

import datetime as dt
import json
from pathlib import Path

from test_market_yahoo import payload
from test_scorecard import fig

from metis_lite import market, market_yahoo, report_inputs, scorecard

TICKER = "TEST"
COMPANY = {
    "ticker": TICKER,
    "cik": 1,
    "as_of": "2026-02-20",
    "listed_tickers": [TICKER],
    "exchanges": ["Nasdaq"],
    "market_source": "yahoo",
}
ANCHOR = "2025-12-31"


def test_dated_grade_snapshot_preserves_independent_evidence(tmp_path: Path, monkeypatch):
    end = dt.date.fromisoformat(COMPANY["as_of"])
    bars = [
        ((end - dt.timedelta(weeks=52 - i, days=int(i == 0))).isoformat(), 100 + 20 * i / 52, 80) for i in range(53)
    ]
    bars.append((ANCHOR, 80, 65))
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **k: payload(sorted(bars), symbol=TICKER))
    monkeypatch.setattr(market_yahoo, "quarterly_cap", lambda *_: None)
    fact = fig("revenue", ANCHOR, 100)
    valuation = {
        "ticker": TICKER,
        "valuation_date": ANCHOR,
        "currency": "USD",
        "shares": {"period_end": ANCHOR, "classes": ["common"], "confidence": "Standard"},
        "scenarios": {"base": {"per_share": 100}},
        "market_rate": {"status": "derived", "confidence": "Standard"},
        "share_basis": f"{TICKER}:economic-common:{ANCHOR}",
        "calcs": [{"id": "value_per_share_base", "inputs": [fact["id"]]}],
    }
    quote = market.scorecard_price(tmp_path, COMPANY, valuation)
    assert quote["date"] == COMPANY["as_of"]
    assert quote["price"] == 120
    assert quote["model_quote"]["date"] == ANCHOR
    saved = (tmp_path / "market_snapshot.json").read_bytes()
    price, history = market.snapshot(tmp_path, COMPANY, valuation)
    assert price == quote
    measured = scorecard.build(COMPANY, [fact], [], valuation=valuation, price=price, market_history=history)["market"]
    assert measured["valuation"]["letter"] == "D"  # 120 is above the only case value, 100, and at most twice it
    assert measured["technicals"]["score"] == 75
    legacy = json.loads(saved)
    legacy["listing_transfer_source"] = "https://example.test/unverified"
    path = tmp_path / "market_snapshot.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    rejected = report_inputs.cached_price(tmp_path, COMPANY, valuation)
    grade = scorecard.build(COMPANY, [fact], [], valuation=valuation, price=rejected, market_history=history)["market"]
    assert grade["technicals"]["letter"] is None and "venue change" in grade["technicals"]["reason"]
    path.write_bytes(saved)
    moved = {**valuation, "valuation_date": "2026-01-31"}
    moved_quote = market.scorecard_price(tmp_path, COMPANY, moved)
    assert moved_quote["date"] == quote["date"]
    assert moved_quote["model_quote"]["date"] == "2026-01-30"
    assert moved_quote["model_quote"]["share_basis"] == valuation["share_basis"]
    assert market.snapshot(tmp_path, COMPANY, moved) == (moved_quote, history)
    future = {**moved, "shares": {**valuation["shares"], "period_end": "2026-02-23"}}
    assert "after the report cutoff" in report_inputs.cached_price(tmp_path, COMPANY, future)["error"]
    assert (tmp_path / "market_snapshot.json").read_bytes() == saved
    for changed in ({"ticker": "OTHER"}, {"cik": 2}, {"cutoff": "2026-02-20T10:00:00Z"}):
        wrong, missing = market.snapshot(tmp_path, {**COMPANY, **changed}, valuation)
        assert wrong["history_error"] and not missing
    (tmp_path / "market_history.json").write_text(json.dumps(history[:-1]), encoding="utf8")
    assert market.snapshot(tmp_path, COMPANY, valuation)[1] == []
