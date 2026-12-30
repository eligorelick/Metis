"""Dated filing observations and listed common-share evidence."""

from metis_lite.filing_inputs import _share_contexts
from metis_lite.share_reconciliation import class_name, common_listings, listing_match


def fact(tag, value, *, end="2025-12-31", dimensions=None, line="", start=""):
    return {
        "definition": f"us-gaap:{tag}",
        "signed": value,
        "period_start": start,
        "period_end": end,
        "unit": "shares",
        "dimensions": dimensions or {},
        "row_text": line,
        "column": "dated",
        "decimals": "INF",
    }


def test_issued_less_dated_treasury():
    issued = fact("CommonStockSharesIssued", 100)
    treasury = fact("TreasuryStockCommonShares", 25)
    result = _share_contexts([issued, treasury], "", "2025-12-31")
    assert [r["signed"] for r in result] == [75]


def test_issued_and_weighted_average_do_not_establish_outstanding():
    rows = [
        fact("CommonStockSharesIssued", 100),
        fact("WeightedAverageNumberOfSharesOutstandingBasic", 80, start="2025-01-01"),
        fact("TreasuryStockCommonShares", 15, end="2025-09-30"),
    ]
    assert _share_contexts(rows, "", "2025-12-31") == []


def test_trust_stock_excluded_from_eps_does_not_reduce_valuation_shares():
    rows = [fact("CommonStockSharesIssued", 100), fact("CommonStockSharesHeldInEmployeeTrustShares", 25)]
    text = "Stock held by the trust is not considered outstanding in the computation of EPS."
    assert _share_contexts(rows, text, "2025-12-31") == []


def test_treasury_count_conflict_cannot_be_settled_by_the_equity_statement():
    rows = [
        fact("CommonStockSharesIssued", 100),
        fact("TreasuryStockCommonShares", 24),
        fact("TreasuryStockCommonShares", 25),
        fact(
            "TreasuryStockCommonShares",
            25,
            dimensions={"us-gaap:StatementEquityComponentsAxis": "us-gaap:TreasuryStockCommonMember"},
        ),
    ]
    assert _share_contexts(rows, "", "2025-12-31") == []


def test_equity_statement_issued_count_does_not_conflict_with_direct_outstanding():
    rows = [
        fact("CommonStockSharesIssued", 100),
        fact("CommonStockSharesOutstanding", 80, line="Common shares, 100 issued; 80 outstanding"),
        fact(
            "CommonStockSharesOutstanding",
            100,
            dimensions={"us-gaap:StatementEquityComponentsAxis": "us-gaap:CommonStockMember"},
            line="Balance at December 31, 2025 100",
        ),
    ]
    assert [r["signed"] for r in _share_contexts(rows, "", "2025-12-31")] == [80]


def test_explicit_net_equity_rollforward_takes_precedence_over_mistagged_issuance():
    rows = [
        fact("CommonStockSharesIssued", 100),
        fact("CommonStockSharesOutstanding", 100, line="Common stock, issued 100"),
        fact(
            "CommonStockSharesOutstanding",
            90,
            dimensions={"us-gaap:StatementEquityComponentsAxis": "us-gaap:CommonStockMember"},
            line="Balance at December 31, 2025 90",
        ),
    ]
    result = _share_contexts(rows, "Shares are net of treasury shares.", "2025-12-31")
    assert [r["signed"] for r in result] == [90]


def test_class_names_cover_the_wordings_companies_file():
    names = {
        "us-gaap:CommonClassAMember": "A",
        "co:CapitalClassCMember": "C",
        "co:CommonClassANonVotingMember": "A",
        "co:CommonClassBVotingMember": "B",
        "us-gaap:CommonStockMember": "common",
        "co:CommonStockNoParValueMember": "common",
        "co:CommonStockParValueMember": "common",
        "co:SeriesAPreferredStockMember": "co:SeriesAPreferredStockMember",
        "co:CommonClassAWarrantsMember": "co:CommonClassAWarrantsMember",
        "": "",
    }
    assert {member: class_name(member) for member in names} == names


def test_cover_listings_distinguish_common_class_from_preferred_and_debt():
    listing = common_listings(b"""
      <html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">
        <ix:nonNumeric contextRef="b" name="dei:Security12bTitle">Class B Common Stock</ix:nonNumeric>
        <ix:nonNumeric contextRef="b" name="dei:TradingSymbol">ABC</ix:nonNumeric>
        <ix:nonNumeric contextRef="p" name="dei:Security12bTitle">Depositary Shares of Preferred Stock</ix:nonNumeric>
        <ix:nonNumeric contextRef="p" name="dei:TradingSymbol">ABC-P</ix:nonNumeric>
        <ix:nonNumeric contextRef="d" name="dei:Security12bTitle">5% Senior Notes due 2031</ix:nonNumeric>
        <ix:nonNumeric contextRef="d" name="dei:TradingSymbol">ABCD</ix:nonNumeric>
      </html>
    """)
    assert listing_match("ABC", {"A", "B"}, listing)
    assert not listing_match("ABC", {"A"}, listing)
    assert not listing_match("ABC-P", {"A", "B"}, listing)
    assert not listing_match("ABCD", {"A", "B"}, listing)
    # Air Products and GoDaddy list one stock, called class A, and count all common shares together.
    assert listing_match("ABC", {"common"}, listing) and listing_match("ABC", set(), listing)
    second = [*listing, dict(listing[0], symbol="ABD", security_class="C")]
    assert not listing_match("ABC", {"common"}, second)


def test_direct_balance_and_later_cover_are_distinct_chemed_observations():
    dated = fact("CommonStockSharesOutstanding", 14_800_000, line="Common stock; 14,800,000 shares outstanding")
    cover = dict(fact("ignored", 14_700_000, end="2026-02-20"), definition="dei:EntityCommonStockSharesOutstanding")
    other = dict(cover, dimensions={"us-gaap:LegalEntityAxis": "che:SubsidiaryMember"})
    selected = _share_contexts([dated, cover, other], "", "2025-12-31")
    assert [(r["definition"], r["period_end"], r["signed"]) for r in selected] == [
        ("us-gaap:CommonStockSharesOutstanding", "2025-12-31", 14_800_000),
        ("dei:EntityCommonStockSharesOutstanding", "2026-02-20", 14_700_000),
    ]


def test_exact_zero_in_a_cover_class_is_kept_as_evidence():
    rows = [
        dict(
            fact("ignored", amount, dimensions={"us-gaap:StatementClassOfStockAxis": member}),
            definition="dei:EntityCommonStockSharesOutstanding",
        )
        for member, amount in (("us-gaap:CommonStockMember", 100), ("us-gaap:NonvotingCommonStockMember", 0))
    ]
    observed = _share_contexts(rows, "", "2025-12-31", cover_only=True)
    assert [row["signed"] for row in observed] == [100, 0]


def test_economic_balance_and_later_cover_are_distinct_dillards_observations():
    issued = fact("CommonStockSharesIssued", 100)
    treasury = fact("TreasuryStockCommonShares", 25)
    cover = dict(fact("ignored", 70, end="2026-01-29"), definition="dei:EntityCommonStockSharesOutstanding")
    selected = _share_contexts([issued, treasury, cover], "", "2025-12-31")
    assert [(r["period_end"], r["signed"]) for r in selected] == [("2025-12-31", 75), ("2026-01-29", 70)]
    assert selected[0]["share_components"]
    assert selected[1]["definition"].startswith("dei:")
