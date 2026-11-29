"""Valuation-grade regressions for dated filing and market inputs."""

import pytest

from metis_lite import report_presentation, scorecard


@pytest.mark.parametrize(
    ("ticker", "cap", "state", "days", "letter"),
    [
        ("WMT", {"value": 2000}, "pass", 121, True),
        ("COST", {"value": 2000}, "pass", 120, True),
        ("ADBE", {"value": 1900}, "fail", 121, False),
        ("ORLY", {"value": 2000, "derived": True}, "unavailable", 121, True),
        ("LEN", {"value": 1800, "scope": "symbol"}, "unavailable", 121, True),
        ("NKE", {"value": 2000, "as_of_date": "2026-03-31"}, "unavailable", 121, True),
        ("EXPE", None, "unavailable", 121, True),
    ],
)
def test_valuation_grade_binds_capitalization_scope_and_dates(ticker, cap, state, days, letter):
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
    if cap:
        quote["market_cap"] = {
            **{k: quote[k] for k in ("ticker", "date", "instrument", "currency")},
            "scope": "company",
            "source": "independent provider",
            **cap,
        }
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
    assert bool(grade["letter"]) == letter
    html = report_presentation._market_grade_block(market, {})
    if letter:
        (evidence,) = grade["inputs"]
        assert evidence["capitalization_check"] == state
        assert evidence["bridge_comparability"] == ("Estimated" if days == 121 else "Standard")
        assert ("121 days before the close" in html) == (days == 121)
        assert day in html and anchor in html
    else:
        assert "independently reported" in grade["reason"]
        assert "121 days before the close" not in html
