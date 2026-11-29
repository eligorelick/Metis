from xml.etree import ElementTree as ET

import pytest

from metis_lite.same_date_claims import _filing_groups, _statement_claims

DATE = "2025-12-31"


def _statement(
    *,
    common=True,
    before_equity="",
    after_total="",
    after_closing="",
    extra="",
    total=100,
    temporary=0,
    stock="Common stock",
):
    label = "Common shareholders' equity" if common else "Shareholders' equity"

    def row(title, tag, val, context="parent"):
        return f"<tr><td>{title}</td><td>{fact(tag, val, context)}</td></tr>"

    def fact(tag, val, context="parent"):
        return f'<ix:nonFraction contextRef="{context}" name="us-gaap:{tag}" unitRef="USD" scale="6" decimals="-6">{val}</ix:nonFraction>'

    def context(ref, cik):
        return f'<context id="{ref}"><entity><identifier>{cik}</identifier></entity><period><instant>{DATE}</instant></period></context>'

    body = "".join(
        [
            row("Cash", "CashAndCashEquivalentsAtCarryingValue", 5),
            row("Total assets", "Assets", 130),
            row("Total liabilities", "Liabilities", 30),
            before_equity.format(fact=fact("TemporaryEquityCarryingAmountAttributableToParent", temporary)),
            f"<tr><td>{label}:</td></tr>",
            row(stock, "CommonStockValue", 10),
            row("Retained earnings", "RetainedEarningsAccumulatedDeficit", 90),
            row("Treasury stock", "TreasuryStockValue", 5),
            row("Paid-in surplus", "AdditionalPaidInCapital", 5),
            row(f"Total {label.lower()}", "StockholdersEquity", total),
            after_total.format(fact=fact("RedeemableNoncontrollingInterestEquityCarryingAmount", 2)),
            row(f"Total liabilities and {label.lower()}", "LiabilitiesAndStockholdersEquity", 130),
            after_closing,
        ]
    )
    extra = extra.format(
        parent=fact("TemporaryEquityCarryingAmountAttributableToParent", 1),
        shares=fact("PreferredStockSharesOutstanding", 1).replace('unitRef="USD"', 'unitRef="shares"'),
        votes=fact("NumberOfVotingRightsToEachPreferredShareholder", 1),
        affiliate=fact("RedeemableNoncontrollingInterestEquityCarryingAmount", 2, "affiliate"),
    )
    root = ET.fromstring(
        '<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
        + context("parent", 1)
        + context("affiliate", 2)
        + '<unit id="USD"><measure>iso4217:USD</measure></unit><unit id="shares"><measure>shares</measure></unit>'
        + '<unit id="par"><divide><unitNumerator><measure>iso4217:USD</measure></unitNumerator><unitDenominator>'
        + "<measure>shares</measure></unitDenominator></divide></unit>"
        + f"<table>{body}</table>{extra}</html>"
    )
    return ET.tostring(root)


def _group(**kwargs):
    return _filing_groups(_statement(**kwargs), 1, "USD", DATE).get(DATE, {})


def test_an_all_common_presentation_is_not_an_explicit_preferred_carrying_fact():
    assert not _group().get("preferred")


def test_preferred_equity_outside_permanent_equity_keeps_its_own_carrying_value():
    row = "<tr><td>Redeemable preferred stock</td><td>{fact}</td></tr>"
    assert _group(before_equity=row, temporary=7)["preferred"][0].value == 7_000_000


@pytest.mark.parametrize(
    ("stock", "common"),
    [("Common stock", True), ("Class A common stock", False), ("Common shares", False)],
    ids=["AMGN", "META", "UNP"],
)
def test_reconciling_equity_with_no_preferred_line_or_tag_establishes_zero(stock, common):
    source = {
        "id": "source",
        "filed": "2026-02-01",
        "accession": "0000000001-26-000001",
        "period": DATE,
        "path": "sources/sec/annual.txt",
        "form": "10-K",
    }
    rows = _statement_claims(_statement(stock=stock, common=common), source, 1, "USD", False, "")
    (preferred,) = [r for r in rows if r["metric"] == "statement_preferred"]
    assert preferred["authority"]["value"] == 0
    assert DATE in preferred["text"] and "establish zero preferred equity" in preferred["text"]


@pytest.mark.parametrize(
    ("extra", "total", "row"),
    [("{shares}", 100, ""), ("", 110, ""), ("", 100, "<tr><td>Preferred stock</td><td>1</td></tr>")],
    ids=["preferred-tag", "nonreconciling", "untagged-amount"],
)
def test_preferred_absence_requires_reconciliation_and_no_preferred_evidence(extra, total, row):
    raw = _statement(extra=extra, total=total, before_equity=row)
    assert not _filing_groups(raw, 1, "USD", DATE, "")[DATE].get("preferred")


def test_preferred_voting_rights_do_not_establish_issued_shares_or_carrying_equity():
    group = _filing_groups(_statement(extra="{votes}"), 1, "USD", DATE, "")[DATE]
    assert group["preferred"][0].value == 0


@pytest.mark.parametrize("printed", ["—", "–", "0"], ids=["EXPE", "KO", "MU"])
def test_displayed_preferred_zero_is_a_filed_zero(printed):
    row = f"<tr><td>Preferred stock</td><td>{printed}</td></tr>"
    (preferred,) = _filing_groups(_statement(before_equity=row), 1, "USD", DATE, "")[DATE]["preferred"]
    assert preferred.value == 0
