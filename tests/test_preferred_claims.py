from xml.etree import ElementTree as ET

import pytest

from metis_lite.financial_history import dated_balance
from metis_lite.same_date_claims import _filing_groups, _statement_claims

DATE = "2025-12-31"
SOURCE = dict(id="sources/sec/balance.txt", period=DATE, filed="2026-02-01", accession="0000000001-26-000001")


def _statement(
    *,
    common=True,
    before_equity="",
    after_total="",
    after_closing="",
    extra="",
    total=100,
    retained=90,
    temporary=0,
    stock="Common stock",
    liabilities=None,
    contra="TreasuryStockValue",
    surplus="AdditionalPaidInCapital",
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
            "".join(row(*line) for line in (liabilities or [("Total liabilities", "Liabilities", 30)])),
            before_equity.format(fact=fact("TemporaryEquityCarryingAmountAttributableToParent", temporary)),
            f"<tr><td>{label}:</td></tr>",
            row(stock, "CommonStockValue", 10),
            row("Retained earnings", "RetainedEarningsAccumulatedDeficit", retained),
            row("Treasury stock" if contra == "TreasuryStockValue" else "Employee benefit trust", contra, 5),
            row("Paid-in surplus" if surplus == "AdditionalPaidInCapital" else "Other equity", surplus, 5),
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
        + context("segment", 1).replace(
            "</entity>",
            '<segment><explicitMember dimension="abc:UnitAxis">abc:ConsumerMember</explicitMember></segment></entity>',
        )
        + '<unit id="USD"><measure>iso4217:USD</measure></unit><unit id="shares"><measure>shares</measure></unit>'
        + '<unit id="par"><divide><unitNumerator><measure>iso4217:USD</measure></unitNumerator><unitDenominator>'
        + "<measure>shares</measure></unitDenominator></divide></unit>"
        + f"<table>{body}</table>{extra}</html>"
    )
    return ET.tostring(root)


def _group(**kwargs):
    return _filing_groups(_statement(**kwargs), 1, "USD", DATE).get(DATE, {})


@pytest.mark.parametrize(
    ("header", "reference", "amount", "valid"),
    [
        ("Note Reference Number", "7", "", True),
        ("Notes", "7", "2", False),
        ("2025", "7", "", False),
        ("Notes", "7.5", "", False),
    ],
)
def test_only_a_declared_note_reference_can_be_ignored(header, reference, amount, valid):
    line = f"<tr><td>Commitments</td><td>{reference}</td><td>{amount}</td></tr>"
    layout = f"<table><tr><td>Item</td><td>{header}</td><td>2025</td></tr>"
    raw = _statement(before_equity=line).replace(b"<table>", layout.encode())
    at = _filing_groups(raw, 1, "USD", DATE, "")[DATE]
    assert bool(at.get("preferred")) is valid


def test_two_liability_subtotals_do_not_double_count_their_details():
    lines = [
        ("Accounts payable", "AccountsPayableCurrent", 10),
        ("Total current liabilities", "LiabilitiesCurrent", 10),
        ("Other liabilities", "OtherLiabilitiesNoncurrent", 20),
        ("Total noncurrent liabilities", "LiabilitiesNoncurrent", 20),
    ]
    for amount, valid in [(20, True), (30, False)]:
        lines[-1] = ("Total noncurrent liabilities", "LiabilitiesNoncurrent", amount)
        at = _filing_groups(_statement(liabilities=lines), 1, "USD", DATE, "")[DATE]
        assert bool(at.get("preferred")) is valid


def test_employee_trust_is_contra_equity_but_other_equity_can_include_minorities():
    trust = "CommonStockSharesHeldInEmployeeTrust"
    at = _filing_groups(_statement(contra=trust, surplus="OtherAdditionalCapital"), 1, "USD", DATE, "")[DATE]
    assert at["preferred"][0].value == 0 and "minority_interest" not in at
    assert "Employee benefit trust" in at["preferred"][0].row
    other = _filing_groups(_statement(surplus="OtherAdditionalCapital"), 1, "USD", DATE, "")[DATE]
    assert "minority_interest" not in other


def test_the_difference_between_two_printed_equity_totals_belongs_to_outside_owners():
    """Hewlett Packard Enterprise prints both totals, with the line between them under a tag few companies use."""
    line = "<tr><td>{}</td><td><ix:nonFraction contextRef='parent' name='us-gaap:{}' unitRef='USD' scale='6' decimals='-6'>{}</ix:nonFraction></td></tr>"
    tags = ("StockholdersEquityAttributableToNoncontrollingInterestContinuingOperations",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")  # fmt: skip
    for outside, whole, valid in ((7, 100, True), (17, 110, False)):  # the second does not add up to the total assets
        both = line.format("Non-controlling interests", tags[0], outside) + line.format("Total equity", tags[1], whole)
        raw = _statement(retained=83, total=93, after_total=both)
        claims = {c["metric"]: c["number"] for c in _statement_claims(raw, SOURCE, 1, "USD", False, "")}
        assert claims.get("minority_interest") == (7e6 if valid else None)
    # Bunge prints "Registered shares" of $2 million under its own tag. They are within rounding, and its own holders'.
    both = line.format("Non-controlling interests", tags[0], 7) + line.format("Total equity", tags[1], 100)
    raw = _statement(retained=86, total=93, after_total=both, surplus="OtherAdditionalCapital")
    raw = b">2<".join(raw.rsplit(b">5<", 1))
    claims = {c["metric"]: c["number"] for c in _statement_claims(raw, SOURCE, 1, "USD", False, "")}
    assert claims["minority_interest"] == 7e6


def test_an_equity_line_that_may_hold_outside_owners_is_the_most_they_can_own():
    """Eli Lilly prints other equity of $22 million. That line alone kept the whole valuation blank."""
    rows = _statement_claims(_statement(surplus="OtherAdditionalCapital"), SOURCE, 1, "USD", False, "")
    assert not [r for r in rows if r["metric"] == "minority_interest"]
    claim = dated_balance(
        [{**r, "value": r["number"]} for r in rows], "minority_interest", "noncontrolling equity", DATE
    )
    assert (claim["state"], claim["value"]) == ("bounded", 0) and 5e6 <= claim["upper"] <= 6e6


def test_common_stock_printed_by_class_belongs_to_the_equity_that_adds_up():
    """Globus Medical prints class A and class B stock, and no preferred stock line above them."""
    classes = _statement().replace(b"UnitAxis", b"ClassAxis")
    line = classes.partition(b"<tr><td>Common stock</td>")[2].partition(b"</tr>")[0]
    raw = classes.replace(line, line.replace(b'contextRef="parent"', b'contextRef="segment"'))
    assert raw != classes
    assert _filing_groups(raw, 1, "USD", DATE, "")[DATE]["preferred"][0].value == 0


@pytest.mark.parametrize(
    ("label", "tag"),
    [
        ("Commitments and contingencies", "CommitmentsAndContingencies"),
        ("Preferred stock", "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue"),
    ],
)
def test_zero_nonminority_lines_leave_the_parent_equity_reconciliation_intact(label, tag):
    line = f'<ix:nonFraction contextRef="parent" name="us-gaap:{tag}" unitRef="USD">0</ix:nonFraction>'
    raw = _statement(before_equity=f"<tr><td>{label}</td><td>{line}</td></tr>")
    at = _filing_groups(raw, 1, "USD", DATE, "")[DATE]
    assert at["minority_interest"][0].value == 0


def test_convertible_preferred_carrying_amount_uses_the_filed_value():
    tag = "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue"
    fact = f'<ix:nonFraction contextRef="parent" name="us-gaap:{tag}" unitRef="USD" scale="6">3</ix:nonFraction>'
    line = f"<tr><td>Convertible preferred stock</td><td>{fact}</td></tr>"
    raw = _statement(before_equity=line, retained=87)
    at = _filing_groups(raw, 1, "USD", DATE, "")[DATE]
    assert at["preferred"][0].value == 3_000_000


def test_hidden_convertible_preferred_fact_blocks_an_absence_claim():
    tag = "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue"
    raw = _statement(extra=f'<ix:nonFraction contextRef="parent" name="us-gaap:{tag}" unitRef="USD">3</ix:nonFraction>')
    assert not _filing_groups(raw, 1, "USD", DATE, "")[DATE].get("preferred")


@pytest.mark.parametrize(
    ("tag", "amount", "none_outstanding"),
    [
        ("us-gaap:PreferredStockSharesAuthorized", 5, True),
        ("us-gaap:PreferredStockParOrStatedValuePerShare", 1, True),
        ("us-gaap:PreferredStockSharesIssued", 0, True),
        ("us-gaap:PreferredStockSharesIssued", 5, False),
        ("us-gaap:PreferredStockLiquidationPreferenceValue", 5, False),
        ("abc:SpinOffPreferredStockNumberOfSharesIssued", 5, False),
    ],
)
def test_preferred_shares_that_are_only_authorized_are_not_outstanding(tag, amount, none_outstanding):
    raw = _statement(
        extra=f'<ix:nonFraction contextRef="parent" name="{tag}" unitRef="shares">{amount}</ix:nonFraction>'
    )
    assert bool(_filing_groups(raw, 1, "USD", DATE, "")[DATE].get("preferred")) is none_outstanding


@pytest.mark.parametrize(("current", "read"), [("—", True), ("4", False)])
def test_a_line_with_an_amount_only_in_an_older_column_does_not_hide_anything(current, read):
    """Kohl's prints its credit line because it borrowed a year earlier; an untagged amount for this date still counts."""
    older = '<ix:nonFraction contextRef="older" name="us-gaap:LineOfCredit" unitRef="USD" scale="6">45</ix:nonFraction>'
    line = f"<tr><td>Borrowings under credit facility</td><td>{current}</td><td>{older}</td></tr>"
    context = (
        '<context id="older"><entity><identifier>1</identifier></entity>'
        "<period><instant>2024-12-31</instant></period></context>"
    )
    raw = _statement(extra=context, before_equity=line)
    assert bool(_filing_groups(raw, 1, "USD", DATE, "")[DATE].get("preferred")) is read


_EMPTY = "Long-term debt, less current maturities</td><td>—"


@pytest.mark.parametrize(
    ("maturity", "other", "empty", "borrowed"),
    [
        ("Current maturities of long-term debt", ("Accounts payable", "AccountsPayableCurrent", 10), _EMPTY, 20),
        ("Current maturities of long-term debt", ("Accrued salaries", "x:AccruedSalariesCurrent", 10), _EMPTY, 20),
        ("Current maturities of long-term debt", ("Notes payable to banks", "NotesPayable", 10), _EMPTY, 30),
        # A line of the liabilities was not read, or can hold the rest of the debt.
        ("Current maturities of long-term debt", ("Accounts payable", "AccountsPayableCurrent", 5), _EMPTY, None),
        ("Current maturities of long-term debt", ("Secured obligations", "x:SecuredObligations", 10), _EMPTY, None),
        ("Current maturities of long-term debt", ("Mortgages payable", "x:MortgagesPayableNonCurrent", 10), _EMPTY, None),
        ("Current maturities of long-term debt", ("Liabilities subject to compromise", "LiabilitiesSubjectToCompromise", 10), _EMPTY, None),
        # No line for all long-term debt is empty.
        ("Current portion of long-term debt – net", ("Other liabilities", "OtherLiabilitiesNoncurrent", 10), "Other", None),
        ("Current maturities of long-term debt", ("Other liabilities", "OtherLiabilitiesNoncurrent", 10), "Notes receivable, net of current portion</td><td>—", None),
        ("Current maturities of long-term debt", ("Other liabilities", "OtherLiabilitiesNoncurrent", 10), "Long-term debt - related party</td><td>—", None),
    ],
)  # fmt: skip
def test_debt_that_is_all_due_within_a_year_needs_an_empty_long_term_line(maturity, other, empty, borrowed):
    """Rite Aid moved all its debt into current maturities in 2023 and printed a dash for long-term debt."""
    lines = [(maturity, "LongTermDebtCurrent", 20), other, ("Total liabilities", "Liabilities", 30)]
    source = dict(id="sources/sec/balance.txt", period=DATE, filed="2026-02-01", accession="0000000001-26-000001")
    raw = _statement(liabilities=lines, before_equity=f"<tr><td>{empty}</td></tr>").replace(b"us-gaap:x:", b"x:")
    found = {r["metric"]: r for r in _statement_claims(raw, source, 1, "USD", False, "")}
    assert found.get("statement_debt", {}).get("number") == (borrowed and borrowed * 1e6)


def test_dimensioned_payables_do_not_block_equity_or_masquerade_as_debt():
    lines = [
        ("Accounts payable to related parties", "AccountsPayableCurrent", 20, "segment"),
        ("Accrued taxes", "AccruedIncomeTaxesCurrent", 10),
        ("Total liabilities", "Liabilities", 30),
    ]
    at = _filing_groups(_statement(liabilities=lines), 1, "USD", DATE, "")[DATE]
    assert at["preferred"][0].value == at["minority_interest"][0].value == 0
    assert not at.get("statement_debt") or at["statement_debt"][0].value == 0


def test_a_line_owed_to_related_parties_is_one_of_the_liabilities_that_add_up():
    """Atlas Energy Solutions prints its payables to related parties under a tag that others use for a detail."""
    lines = [
        ("Accounts payable", "AccountsPayableCurrent", 26),
        ("Accounts payable - related parties", "AccountsPayableOtherCurrent", 4, "segment"),
        ("Total liabilities", "Liabilities", 30),
    ]
    raw = _statement(liabilities=lines)
    assert not _filing_groups(raw, 1, "USD", DATE, "")[DATE].get("minority_interest")
    raw = raw.replace(b"abc:UnitAxis", b"us-gaap:RelatedPartyTransactionsByRelatedPartyAxis")
    raw = raw.replace(b"abc:ConsumerMember", b"us-gaap:RelatedPartyMember")
    assert _filing_groups(raw, 1, "USD", DATE, "")[DATE]["minority_interest"][0].value == 0


@pytest.mark.parametrize("tag", ["LongTermDebtNoncurrent", "OtherLiabilitiesNoncurrent"])
def test_segment_detail_below_a_filed_liability_total_does_not_establish_consolidated_debt(tag):
    lines = [
        ("Accounts payable", "AccountsPayableCurrent", 10),
        ("Consumer division", tag, 20, "segment"),
        ("Total liabilities", "Liabilities", 30),
    ]
    for total, valid in [(30, True), (45, False)]:
        lines[-1] = ("Total liabilities", "Liabilities", total)
        at = _filing_groups(_statement(liabilities=lines), 1, "USD", DATE, "")[DATE]
        assert bool(at.get("preferred")) is valid
        assert not at.get("statement_debt")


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
