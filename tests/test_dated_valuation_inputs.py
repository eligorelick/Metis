"""Valuation-grade regressions for dated filing and market inputs."""

import pytest

from metis_lite import report_presentation, scorecard


@pytest.mark.parametrize(("ticker", "days"), [("WMT", 121), ("COST", 120)])
def test_valuation_grade_says_how_old_its_balance_sheet_is(ticker, days):
    anchor = "2025-12-31"
    day = "2026-05-01" if days == 121 else "2026-04-30"
    quote = dict(
        ticker=ticker,
        date=day,
        as_of=day,
        price=21,
        currency="USD",
        instrument=f"XNYS:{ticker}",
        share_basis="common",
        equivalence_source="filed common listing",
        source="exchange",
        basis="as_traded_close",
        security_type="common_share",
    )
    value = dict(
        ticker=ticker,
        currency="USD",
        valuation_date=anchor,
        knowledge_cutoff=day,
        share_basis="common",
        shares=dict(period_end=anchor, confidence="Standard", value=100),
        scenarios={"base": {"per_share": 25}},
        market_rate=dict(status="derived", confidence="Standard"),
        calcs=[dict(id="value_per_share_base", inputs=["filed"])],
    )
    market = scorecard._market_score({"ticker": ticker, "as_of": day}, value, quote, [], "general", {"filed"})
    grade = market["valuation"]
    html = report_presentation._market_grade_block(market, {})
    (evidence,) = grade["inputs"]
    assert grade["letter"] and evidence["bridge_comparability"] == ("Estimated" if days == 121 else "Standard")
    assert ("121 days before the close" in html) == (days == 121)
    assert day in html and anchor in html
