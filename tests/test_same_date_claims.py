import hashlib
import json

import pytest
from test_calc import a_beta
from test_scorecard import COMPANY, factors, fig

from metis_lite.binding import _bridge_amount
from metis_lite.figures import Calc
from metis_lite.filing_inputs import cache_path
from metis_lite.filing_recovery import reported_interest
from metis_lite.financial_history import dated_balance
from metis_lite.market_metrics import cost_of_capital
from metis_lite.same_date_claims import (
    BASES,
    _saved_statements,
    _statement_claims,
    apply_report,
    classify,
    debt_parts,
    finance_lease_scope,
)
from metis_lite.scenario_model import _bridge
from metis_lite.scorecard import build
from metis_lite.sec import _write_index


@pytest.mark.parametrize("form", ["10-Q", "10-K"])
def test_combined_statement_evidence_uses_the_filing_period_instead_of_a_section_title(tmp_path, form):
    source = dict(
        form=form,
        url="https://www.sec.gov/Archives/edgar/data/1/quarter.htm",
        accession="0000000001-26-000001",
        filed="2026-10-30",
        period="2026-09-30",
    )
    (tmp_path / "sources/sec").mkdir(parents=True)
    sections = []
    for index, name in enumerate(("Cover", "Statements", "Exhibits")):
        sid = f"sources/sec/part-{index}.txt"
        sections.append(dict(source, id=sid, title=f"Form {form}: {name}"))
        (tmp_path / sid).write_text(name, encoding="utf8")
    _write_index(tmp_path, sections)
    [(combined, text, _)] = _saved_statements(tmp_path, tmp_path, {"as_of": "2026-11-01"}, 1)
    assert combined["title"] == f"Form {form} for 2026-09-30"
    assert combined["filed"] == source["filed"] and combined["url"] == source["url"]
    assert text.splitlines() == ["Cover", "Statements", "Exhibits"]


def test_quarter_and_year_to_date_spending_ignore_rolling_twelve_month_columns(tmp_path):
    source = dict(
        id="sources/sec/quarter.txt",
        kind="sec",
        accession="0000000001-26-000001",
        form="10-Q",
        filed="2026-10-30",
        period="2026-09-30",
        url="https://www.sec.gov/Archives/edgar/data/1/quarter.htm",
    )
    (tmp_path / "sources/sec").mkdir(parents=True)
    _write_index(tmp_path, [source])
    rolling = dict(kind="fiscal_year", form="10-Q", tag="Revenues", end="2026-06-30")
    (tmp_path / "structured.json").write_text(json.dumps({"rows": [rolling], "fiscal_years": ["2025-12-31"]}))
    raw = '<html><unit id="u"><measure>USD</measure></unit>'
    for name, month in (("q", "07"), ("ytd", "01")):
        raw += (
            f'<context id="{name}"><identifier>1</identifier><startDate>2026-{month}-01</startDate>'
            "<endDate>2026-09-30</endDate></context>"
        )
    raw += "<table>"
    for tag in (
        "NetCashProvidedByUsedInOperatingActivities",
        "PaymentsToAcquireProductiveAssets",
        "NetCashProvidedByUsedInInvestingActivities",
    ):
        raw += f"<tr><td>{tag}</td>"
        for name, value in (("q", 77), ("ytd", 175)):
            raw += f'<td><nonFraction name="us-gaap:{tag}" contextRef="{name}" unitRef="u">{value}</nonFraction></td>'
        raw += "</tr>"
    cache_path(tmp_path, source["url"]).write_text(raw + "</table></html>")
    items = []
    apply_report(tmp_path, tmp_path, {**COMPANY, "reporting_currency": "USD", "as_of": "2026-11-11"}, items)
    spending = {f["period_type"]: f["number"] for f in items if f["metric"] == "capital_expenditures"}
    assert spending == {"quarter": 77, "year_to_date": 175}


def test_gross_interest_from_part_of_net_interest_disclosure():
    # NKE FY2026 10-K note 5 and income statement, 0000320187-26-000088.
    from metis_lite.meaning import InlineFiling

    end = "2026-05-31"
    source = dict(id="sources/sec/balance.txt", period=end, filed="2026-07-15", accession="0000320187-26-000088")
    raw = f"""<html><context id="p"><entity><identifier>320187</identifier></entity><period>
      <startDate>2025-06-01</startDate><endDate>{end}</endDate></period></context>
      <unit id="u"><measure>iso4217:USD</measure></unit><table>
      <tr><td>Interest (income) expense, net</td><td><nonFraction name="us-gaap:InterestIncomeExpenseNonoperatingNet"
       contextRef="p" unitRef="u">50</nonFraction></td></tr></table><p>Included in Interest (income) expense, net was
       interest income related to the Company's investment portfolio of $<nonFraction name="us-gaap:InvestmentIncomeInterest"
       contextRef="p" unitRef="u">278</nonFraction> million.</p></html>"""
    (claim,) = reported_interest(InlineFiling(raw.encode(), 320187), source, 320187, "USD")
    assert claim["number"] == 228
    assert "InvestmentIncomeInterest" in claim["context"]


@pytest.mark.parametrize(
    ("current", "noncurrent", "combined", "filing", "expected"),
    [
        ("OtherLiabilitiesCurrent", "OtherLiabilitiesNoncurrent", True, "", 320),
        ("LongTermDebtCurrent", "LongTermDebtNoncurrent", False, "", 300),
        ("", "", True, "", 300),
        ("", "", False, "", None),
        ("OtherLiabilitiesCurrent", "LongTermDebtNoncurrent", True, "", None),
        ("OtherLiabilitiesCurrent", "", True, "", None),
        ("", "", False, "Finance leases are included in current and long-term debt.", 300),
        (
            "",
            "",
            False,
            "Current maturities of finance lease liabilities | 4\n"
            "Finance lease liabilities, less current maturities | 16",
            320,
        ),
    ],
)
def test_scorecard_and_equity_bridge_use_the_same_filed_lease_placement(
    tmp_path, current, noncurrent, combined, filing, expected
):
    end = "2025-12-31"
    source = dict(
        id="sources/sec/balance.txt",
        period=end,
        filed="2026-02-01",
        accession="0001-26-001",
        url="https://www.sec.gov/Archives/edgar/data/1/000126001/balance.htm",
        form="10-K",
    )
    suffix = "StatementOfFinancialPositionExtensibleList"
    raw = f"""<html xmlns:ix="urn:ix" xmlns:x="urn:x">
    <x:context id="c"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:instant>{end}</x:instant></x:period></x:context>
    <x:context id="prior"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:instant>2024-12-31</x:instant></x:period></x:context>
    <x:unit id="usd"><x:measure>iso4217:USD</x:measure></x:unit>"""
    for term, line, context in (
        ("Current", current, "c"),
        ("Noncurrent", noncurrent, "c"),
        ("Noncurrent", "OtherLiabilitiesNoncurrent", "prior"),
    ):
        if line:
            raw += (
                f'<ix:nonNumeric contextRef="{context}" name="us-gaap:FinanceLeaseLiability{term}{suffix}">'
                f"http://fasb.org/us-gaap/2025#{line}</ix:nonNumeric>"
            )
    if combined:
        debt_tags = ("LongTermDebtAndCapitalLeaseObligationsCurrent", "LongTermDebtAndCapitalLeaseObligations")
    else:
        debt_tags = ("DebtCurrent", "LongTermDebtNoncurrent")
    rows = [("Assets", 1000), ("LiabilitiesAndStockholdersEquity", 1000), (debt_tags[0], 40), (debt_tags[1], 260)]
    table = "".join(
        f'<tr><td>{tag}</td><td><ix:nonFraction contextRef="c" unitRef="usd" name="us-gaap:{tag}">'
        f"{amount}</ix:nonFraction></td></tr>"
        for tag, amount in rows
    )
    (tmp_path / "sources/sec").mkdir(parents=True)
    # The note can precede signatures or other items from the same filing.
    last = {**source, "id": "sources/sec/signatures.txt"}
    _write_index(tmp_path, [source, last])
    (tmp_path / last["id"]).write_text("Signed by the CFO", encoding="utf8")
    (tmp_path / source["id"]).write_text(filing, encoding="utf8")
    raw = (raw + f"<table>{table}</table></html>").encode()
    if current == "OtherLiabilitiesCurrent":
        inventory = tmp_path / "reader-inventory"
        inventory.mkdir()
        sid = f"reader-inventory/{source['accession']}-balance.htm.txt"
        (tmp_path / (sid + ".html")).write_bytes(raw)
        (inventory / "index.json").write_text(
            json.dumps({sid: {"url": source["url"], "raw_sha256": hashlib.sha256(raw).hexdigest()}}), encoding="utf8"
        )
    else:
        cache_path(tmp_path, source["url"]).write_bytes(raw)
    inputs = [
        fig("total_assets", end, 1000, stock=True),
        fig("cash_and_equivalents", end, 20, stock=True),
        fig("short_term_investments", end, 0, stock=True),
        fig("preferred_equity", end, 0, stock=True),
        fig("minority_interest", end, 0, stock=True),
        fig("finance_lease_total", end, 20, stock=True),
    ]
    apply_report(tmp_path, tmp_path, {**COMPANY, "reporting_currency": "USD"}, inputs)
    for f in inputs:
        if "number" in f:
            f["value"] = f["number"]
    inputs = [{**f, "confidence": "Standard", "basis": f["authority"]["basis"]} for f in inputs]
    balance_sheet = factors(build(COMPANY, inputs, []))["balance_sheet"]
    if expected is None:
        assert balance_sheet["value"] == 28
        assert balance_sheet["confidence"] == "Estimated"
        bridge = _bridge(inputs, end)
        assert bridge["value"] == -280
        lease = bridge["claims"]["finance leases"]
        assert lease["state"] == "bounded" and lease["upper"] == 20
    else:
        assert balance_sheet["value"] == (expected - 20) / 10
        assert _bridge(inputs, end)["value"] == 20 - expected


@pytest.mark.parametrize(
    ("current", "label", "tag", "amount"),
    [
        (("Short-term investments", "AvailableForSaleSecuritiesDebtSecuritiesCurrent", 5070),
         "Long-term marketable investments", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent", 30019),
        # AAPL's FY2026 balance sheet: $80.2 billion of noncurrent marketable securities beside $56.7 billion current.
        (("Marketable securities", "MarketableSecuritiesCurrent", 5070),
         "Marketable securities", "MarketableSecuritiesNoncurrent", 80213),
        # Geron's September 2026 balance sheet uses the names that leave out accrued interest.
        (("Current marketable securities", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent", 5070),
         "Noncurrent marketable securities", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestNoncurrent", 51),
    ],
)  # fmt: skip
def test_filed_noncurrent_securities_are_separate_from_current_cash(current, label, tag, amount):
    end = "2026-09-03"
    lines = [
        ("Cash and cash equivalents", "CashAndCashEquivalentsAtCarryingValue", 38364),
        current,
        ("Total current assets", "AssetsCurrent", 51600),
        (label, tag, amount),
        ("Total assets", "Assets", 160000),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 160000),
    ]
    rows = "".join(
        f'<tr><td>{label}</td><td><ix:nonFraction contextRef="c" unitRef="usd" '
        f'name="us-gaap:{tag}" scale="6">{amount}</ix:nonFraction></td></tr>'
        for label, tag, amount in lines
    )
    raw = f"""<html xmlns:ix="urn:ix" xmlns:x="urn:x">
    <x:context id="c"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:instant>{end}</x:instant></x:period></x:context>
    <x:unit id="usd"><x:measure>iso4217:USD</x:measure></x:unit><table>{rows}</table></html>"""
    source = dict(id="sources/sec/balance.txt", period=end, filed="2026-10-09", accession="0000000001-26-000001")
    found = {r["metric"]: r for r in _statement_claims(raw.encode(), source, 1, "USD", False)}
    current = found["statement_cash"]
    assert current["number"] == 43_434e6
    long_term = found["statement_marketable_debt"]
    assert long_term["number"] == amount * 1e6
    assert tag not in current["context"]
    for claim in (current, long_term):
        saved = {**source, "bridge_table": True, "content": claim["passage"] + "\n" + claim["context"]}
        assert _bridge_amount(claim, claim["authority"], saved) == claim["number"]
    assert not any(
        r["metric"] == "statement_marketable_debt"
        for r in _statement_claims(
            raw.replace("us-gaap:AssetsCurrent", "us-gaap:OtherAssetsCurrent").encode(), source, 1, "USD", False
        )
    )


def test_explicit_zero_debt_is_evidence_for_separately_carried_leases():
    end = "2025-12-31"
    rows = [
        fig("total_assets", end, 1000, stock=True),
        fig("cash_and_equivalents", end, 20, stock=True),
        fig("short_term_investments", end, 0, stock=True),
        fig("preferred_equity", end, 0, stock=True),
        fig("minority_interest", end, 0, stock=True),
        fig("finance_lease_total", end, 30, stock=True),
    ]
    zero = fig("statement_debt", end, 0, stock=True)
    assert factors(build(COMPANY, rows, []))["balance_sheet"]["value"] is None
    assert factors(build(COMPANY, [*rows, zero], []))["balance_sheet"]["value"] == 1
    filed = [{**f, "confidence": "Standard", "basis": f["authority"]["basis"]} for f in [*rows, zero]]
    assert _bridge(filed, end)["value"] == -10


@pytest.mark.parametrize(
    ("payable", "value"),
    [
        ([("2025-12-31", 13)], 7),
        ([("2024-12-31", 13), ("2026-03-31", 9)], 20),
        ([("2025-12-31", 13), ("2025-12-31", 12)], None),
        ([], 20),
    ],
)
def test_a_declared_dividend_is_owed_until_it_is_paid(payable, value):
    """Costco's cash still held a special dividend of $30 a share that its later share price no longer carried."""
    end = "2025-12-31"
    rows = [fig(metric, end, 0, stock=True) for metric in ("statement_debt", "preferred_equity", "minority_interest")]
    rows += [fig("statement_cash", end, 20, stock=True), fig("finance_lease_total", end, 0, stock=True)]
    rows += [fig("dividends_payable", day, amount, stock=True, filed="2026-05-01") for day, amount in payable]
    bridge = _bridge([{**f, "confidence": "Standard", "basis": f["authority"]["basis"]} for f in rows], end)
    assert bridge["value"] == value


@pytest.mark.parametrize(
    ("redeemable", "problem"),
    [
        ([("2023-12-31", 9), ("2024-12-31", 0)], False),
        ([("2023-12-31", 0), ("2024-12-31", 9)], True),
        ([("2024-12-31", 0), ("2026-03-31", 9)], True),
        ([], False),
    ],
)
def test_redeemable_owners_last_filed_as_zero_need_no_adjustment(redeemable, problem):
    """Disney and Chevron bought out their redeemable owners, and later balance sheets no longer print the line."""
    end = "2025-12-31"
    rows = [fig(metric, end, 0, stock=True) for metric in ("statement_debt", "preferred_equity", "minority_interest")]
    rows += [fig("statement_cash", end, 20, stock=True), fig("finance_lease_total", end, 0, stock=True)]
    rows += [fig("redeemable_minority", day, value, stock=True, filed="2026-11-01") for day, value in redeemable]
    bridge = _bridge([{**f, "confidence": "Standard", "basis": f["authority"]["basis"]} for f in rows], end)
    assert (bridge["value"] is None) is problem
    assert ("redeemable minority equity" in " ".join(bridge["problems"])) is problem


@pytest.mark.parametrize(
    ("note", "face_debt", "facts", "expected"),
    [
        pytest.param(
            "The amounts outstanding under the Revolver and letter of credit commitments as of September 30, 2025 "
            "and March 31, 2025 were zero and $4.0 million, respectively.",
            None,
            [("FinanceLeaseLiability", 13), ("DebtInstrumentUnamortizedDiscount", 1)],
            0,
            id="BOOT",
        ),
        pytest.param(
            "At September 30, 2025 and March 31, 2025, there were no amounts outstanding under the Credit Agreement.",
            None,
            [],
            0,
            id="NTCT",
        ),
        pytest.param("", None, [("LineOfCredit", 0)], 0, id="MRTN"),
        pytest.param(
            "As of September 30, 2025, we had $50.0 million in outstanding borrowings under the credit facility.",
            50,
            [("LineOfCredit", 50)],
            50,
            id="TXRH",
        ),
        pytest.param("", None, [("LineOfCredit", 0), ("LongTermDebt", 50)], None, id="LECO-funded-veto"),
    ],
)
def test_dated_borrowings_from_reconciling_statement_and_debt_notes(note, face_debt, facts, expected):
    end = "2025-09-30"

    def node(tag, value):
        return f'<nonFraction name="us-gaap:{tag}" contextRef="c" unitRef="usd">{value}</nonFraction>'

    lines = [
        ("Cash", "CashAndCashEquivalentsAtCarryingValue", 50),
        ("Assets", "Assets", 500),
        ("Accounts payable", "AccountsPayableCurrent", 100),
        ("Other liabilities", "OtherLiabilitiesNoncurrent", 50),
        *([("Long-term debt", "LongTermDebtNoncurrent", face_debt)] if face_debt is not None else []),
        ("Total liabilities", "Liabilities", 150 + (face_debt or 0)),
        ("Common stock", "CommonStockValue", 350 - (face_debt or 0)),
        ("Total equity", "StockholdersEquity", 350 - (face_debt or 0)),
        ("Liabilities and equity", "LiabilitiesAndStockholdersEquity", 500),
    ]
    table = "".join(f"<tr><td>{label}</td><td>{node(tag, value)}</td></tr>" for label, tag, value in lines)
    tagged = "".join(node(tag, value) for tag, value in facts)
    raw = f"""<html><context id="c"><entity><identifier>1</identifier></entity>
    <period><instant>{end}</instant></period></context>
    <unit id="usd"><measure>iso4217:USD</measure></unit>
    <table>{table}</table><p>{note}{tagged}</p></html>"""
    source = dict(id="sources/sec/balance.txt", period=end, filed="2025-11-01", accession="0001-25-001")
    rows = {r["metric"]: r["number"] for r in _statement_claims(raw.encode(), source, 1, "USD", False, note)}
    assert rows.get("statement_debt") == expected


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("split-current", 100),
        ("consolidated-current", 100),
        ("conflicting-total", None),
        ("unconfirmed-short", None),
        ("split-noncurrent", 106),
        ("missing-side", None),
        ("unrelated-axis", None),
        ("duplicate-side", None),
        ("different-date", None),
    ],
)
def test_split_borrowings_need_complementary_parties_or_a_consolidated_line(case, expected):
    from metis_lite.figures import debt_total

    end = "2026-06-30"

    def context(key, member=""):
        segment = (
            '<segment><explicitMember dimension="us-gaap:RelatedPartyTransactionsByRelatedPartyAxis">'
            f"us-gaap:{member}Member</explicitMember></segment>"
            if member
            else ""
        )
        if case == "unrelated-axis":
            segment = segment.replace("RelatedPartyTransactionsByRelatedPartyAxis", "StatementBusinessSegmentsAxis")
        date = "2025-12-31" if key == "n" and case == "different-date" else end
        return (
            f'<context id="{key}"><entity><identifier>1</identifier>{segment}</entity>'
            f"<period><instant>{date}</instant></period></context>"
        )

    def row(tag, value, key="all", caption=""):
        concept = tag if ":" in tag else "us-gaap:" + tag
        return (
            f'<tr><td>{caption or tag}</td><td><nonFraction name="{concept}" contextRef="{key}" unitRef="usd">'
            f"{value}</nonFraction></td></tr>"
        )

    if case == "split-noncurrent":
        lines = (
            row("ShortTermBorrowings", 6)
            + row("LongTermDebtAndCapitalLeaseObligationsCurrent", 40)
            + row("LongTermDebtNoncurrent", 58, "n")
            + row("issuer:LongTermDebtToFinancingTrusts", 2, "r", "Long-term debt to financing trusts")
        )
    else:
        lines = row("LongTermDebtCurrent", 30, "r") + row("LongTermDebtNoncurrent", 60)
        if case != "missing-side":
            lines += row("LongTermDebtCurrent", 10, "n")
        if case in ("consolidated-current", "conflicting-total"):
            lines += row("LongTermDebtCurrent", 40 if case == "consolidated-current" else 45)
        if case == "unconfirmed-short":
            lines += row("ShortTermBorrowings", 5, "r")
    other = "RelatedParty" if case == "duplicate-side" else "NonrelatedParty"
    raw = f"""<html>{context("all")}{context("r", "RelatedParty")}{context("n", other)}
        <unit id="usd"><measure>iso4217:USD</measure></unit>
        <table>{row("Assets", 500)}{lines}{row("LiabilitiesAndStockholdersEquity", 500)}</table></html>"""
    source = dict(id="sources/sec/balance.txt", period=end, filed="2026-08-01", accession="0001-26-001")
    claims = _statement_claims(raw.encode(), source, 1, "USD", False)
    debt = [r for r in claims if r["metric"] == "statement_debt"]
    assert [r["number"] for r in debt] == ([] if expected is None else [expected])
    if case == "consolidated-current":
        assert debt[0]["context"].count("all | LongTermDebtCurrent | ") == 1
        assert len(debt[0]["context"].splitlines()) == 2
    if expected is None:
        # A separate consolidated filing fact can still establish debt without adding overlapping members.
        noncurrent = fig("long_term_debt", end, 60, stock=True, filed=source["filed"])
        total = fig("long_term_debt_total", end, 100, stock=True, filed=source["filed"])
        assert debt_total([noncurrent]) is None
        assert debt_total([noncurrent, total])["ids"] == [total["id"]]


@pytest.mark.parametrize(
    ("metric", "name", "values"),
    [
        # Saved carrying balances in millions. The fixture dates exercise the annual-to-quarter fallback.
        pytest.param("statement_debt", "carrying borrowings", (1251, 1294, 1150), id="LECO-borrowings"),
        pytest.param("statement_debt", "carrying borrowings", (2229, 2168, 2541), id="HEI-borrowings"),
        pytest.param("statement_debt", "carrying borrowings", (95, 87, 86), id="WDFC-borrowings"),
        pytest.param("minority_interest", "noncontrolling equity", (42, 47, 61), id="HEI-interest"),
        pytest.param("minority_interest", "noncontrolling equity", (15, 21, 20), id="TXRH-interest"),
        pytest.param("minority_interest", "noncontrolling equity", (1, 2, 3), id="LECO-missing-quarter"),
        pytest.param("finance_lease_total", "finance leases", (28, 28, 27), id="TXRH-leases"),
    ],
)
def test_dated_claim_estimate_uses_latest_balance_and_current_filed_bound(metric, name, values):
    end = "2026-09-30"
    history = [
        fig(
            metric,
            f"{year}-12-31",
            value,
            stock=True,
            filed=f"{year + 1}-02-01",
            basis="us-gaap:FinanceLeaseLiability" if metric == "finance_lease_total" else None,
        )
        for year, value in zip(range(2023, 2026), values, strict=True)
    ]
    for row in history:
        row["authority"]["form"] = "10-K"
    needed = {
        "statement_debt": 0,
        "finance_lease_total": 0,
        "minority_interest": 0,
        "statement_cash": 100,
        "preferred_equity": 0,
    }
    needed.pop(metric)
    current = [fig(key, end, value, stock=True, filed="2026-11-01") for key, value in needed.items()]
    current[0]["context"] = (
        f"[{name.capitalize().replace('Finance leases', 'Finance lease')} upper bound {max(values)} USD: filed carrying rows]"
    )
    bridge = _bridge(
        [{**row, "confidence": "Standard", "basis": row["authority"]["basis"]} for row in history + current], end
    )
    claim = bridge["claims"][name]
    assert (claim["state"], claim["value"], claim["upper"]) == (
        "estimated",
        values[-1],
        max(values[-1], max(values) - values[-1]),
    )
    assert "2025-12-31" in claim["evidence"]
    if metric != "finance_lease_total":
        component = next(row for row in bridge["components"] if row["name"] == name)
        assert component["period_end"] == "2025-12-31"


def test_classifies_only_carrying_debt_and_current_liquid_investments():
    assert classify("Debt due after one year (Note 14)", "LongTermDebtAndCapitalLeaseObligations") == "noncurrent"
    assert classify("Loans and notes payable", "NotesAndLoansPayable") == "short"
    assert classify("Convertible senior notes", "ConvertibleLongTermNotesPayable", "noncurrent") == "noncurrent"
    assert classify("Convertible notes, net", "ConvertibleLongTermNotesPayable", "noncurrent") == "noncurrent"
    assert classify("Fair value of convertible notes", "ConvertibleLongTermNotesPayable") is None
    assert classify("Convertible senior notes", "ConvertibleLongTermNotesPayableFairValue") is None
    assert classify("Long-term debt fair value", "LongTermDebtFairValue") is None
    assert classify("Marketable securities", "MarketableSecurities") == "investments"
    assert classify("Non-marketable equity investments", "NonmarketableEquitySecuritiesCarryingValue") is None


def test_debt_parts_require_a_current_side_and_never_add_short_to_current_total():
    assert debt_parts({"noncurrent": [30], "current_total": [8], "short": [3]}) == [30, 8]
    assert debt_parts({"noncurrent": [30], "maturity": [5], "short": [3]}) == [30, 5, 3]
    assert debt_parts({"noncurrent": [30], "short": [3]}) == []


def unclassified_statement(debt, *, total=150, extra=(), lease_total=24, finance=9, other_note=(), other_cell=""):
    def table(rows):
        return (
            "<table>"
            + "".join(
                f'<tr><td>{label}</td><td><nonFraction name="{tag}" contextRef="c" unitRef="usd">'
                f"{value}</nonFraction></td></tr>"
                for label, tag, value in rows
            )
            + "</table>"
        )

    balance = table(
        [
            ("Total assets", "us-gaap:Assets", 200),
            ("Accounts payable", "us-gaap:AccountsPayableCurrent", 26),
            ("Other liabilities", "us-gaap:OtherLiabilities", 24),
            *debt,
            *extra,
            ("Total liabilities", "us-gaap:Liabilities", total),
            ("Shareholders' equity", "us-gaap:StockholdersEquity", 200 - total),
            ("Liabilities and equity", "us-gaap:LiabilitiesAndStockholdersEquity", 200),
        ]
    )
    if other_cell:
        marker = "<tr><td>Total liabilities</td>"
        balance = balance.replace(marker, f"<tr><td>Subordinated loans</td><td>{other_cell}</td></tr>{marker}")
    leases = table(
        [
            ("Operating lease liabilities", "us-gaap:OperatingLeaseLiability", 24 - finance),
            ("Finance lease liabilities", "us-gaap:FinanceLeaseLiability", finance),
            ("Total other liabilities", "us-gaap:OtherLiabilities", lease_total),
        ]
    )
    end = "2025-09-30"
    xml = f"""<html><context id="c"><entity><identifier>1</identifier></entity>
    <period><instant>{end}</instant></period></context><unit id="usd"><measure>iso4217:USD</measure></unit>
    <context id="other"><entity><identifier>1</identifier></entity>
    <period><instant>{end}</instant></period></context>
    <context id="dim"><entity><identifier>1</identifier><segment>
    <explicitMember dimension="abc:RegionAxis">abc:USMember</explicitMember></segment></entity>
    <period><instant>{end}</instant></period></context>{balance}{leases}{table(other_note)}</html>"""
    if other_cell:
        xml = xml.replace("<nonFraction ", '<nonFraction decimals="0" ')
    source = dict(id="sources/sec/balance.txt", period=end, filed="2025-11-01", accession="0001-25-001")
    return {r["metric"]: r for r in _statement_claims(xml.encode(), source, 1, "USD", False, "")}


@pytest.mark.parametrize(
    ("label", "tag", "preferred"),
    [
        ("Preferred stock, $0.01 par value", "us-gaap:PreferredStockRedeemableAndNonRedeemableValue", True),
        ("Preferred stock, Series A", "us-gaap:PreferredStockValue", True),
        ("Redeemable preferred stock", "us-gaap:TemporaryEquityCarryingAmountAttributableToParent", True),
        ("Noncontrolling interest", "us-gaap:PreferredStockValue", False),
        ("Preferred stock", "abc:Other", False),
    ],
)
def test_preferred_stock_needs_both_its_caption_and_its_tag(label, tag, preferred):
    rows = unclassified_statement([], extra=[(label, tag, 7)])
    assert ("statement_preferred" in rows) is preferred


@pytest.mark.parametrize(
    "debt",
    [
        [("Notes payable, net", "us-gaap:NotesPayable", 85), ("Term loans", "us-gaap:LoansPayable", 15)],
        [
            ("Revolving credit facilities and commercial paper", "abc:RevolvingCreditFacilityAndCommercialPaper", 10),
            ("Term loans, net", "us-gaap:LoansPayable", 13),
            ("Mortgages payable, net", "us-gaap:SecuredDebt", 12),
            ("Notes payable, net", "us-gaap:NotesPayable", 65),
        ],
    ],
)
def test_unclassified_borrowings_and_finance_leases_must_reconcile_separately(debt):
    rows = unclassified_statement(debt)
    borrowing = rows["statement_debt"]
    assert borrowing["number"] == 100 and len(borrowing["context"].splitlines()) == len(debt)
    named = unclassified_statement(debt, extra=[("Subordinated borrowing", "abc:Funding", 8)], total=158)
    assert named["statement_debt"]["number"] == 108
    for broken in [
        dict(total=160),
        dict(extra=[("Term loans", "us-gaap:LoansPayable", 13)], total=163),
    ]:
        assert "statement_debt" not in unclassified_statement(debt, **broken)


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("2", None),
        ('<nonFraction name="us-gaap:LoansPayable" contextRef="dim" unitRef="usd">2</nonFraction>', None),
        ('<nonFraction name="us-gaap:LoansPayable" contextRef="other" unitRef="usd">2</nonFraction>', 102),
    ],
)
def test_rounding_cannot_hide_an_unclassified_liability(cell, expected):
    rows = unclassified_statement([("Notes payable", "us-gaap:NotesPayable", 100)], total=152, other_cell=cell)
    assert rows.get("statement_debt", {}).get("number") == expected


def test_instrument_borrowings_accept_a_company_tag_but_no_ambiguous_note():
    assert "statement_debt" not in unclassified_statement([], total=50)
    assert unclassified_statement([("Notes payable", "abc:NotesPayable", 100)])["statement_debt"]["number"] == 100
    debt = [("Notes payable", "us-gaap:NotesPayable", 100)]
    rows = unclassified_statement(debt, other_note=[("Finance leases", "us-gaap:FinanceLeaseLiability", 7)])
    assert finance_lease_scope([rows["statement_debt"]], {}) == "unknown"
    assert "finance_lease_total" not in rows


@pytest.mark.parametrize(
    ("day", "assets", "upper"),
    [
        pytest.param("2026-08-30", 88_000, 2_293, id="COST"),  # 1,413 may grow by itself and 1% of assets
        pytest.param("2025-08-31", 88_000, 25_968, id="more-than-a-year-old"),
        pytest.param("2026-08-30", None, 25_968, id="assets-unknown"),
        pytest.param("2026-08-30", 9_000_000, 25_968, id="never-above-the-filed-line"),
    ],
)
def test_leases_missing_from_a_quarterly_report_stay_near_their_last_filed_amount(day, assets, upper):
    end, lease = "2026-11-22", 1_413
    lines = {"statement_debt": 5_700, "statement_cash": 15_000, "total_assets": assets}
    current = [fig(k, end, v, stock=True, filed="2026-12-10") for k, v in lines.items() if v is not None]
    current[0]["context"] = f"[Finance lease upper bound {lease + 25_968} USD: other liabilities]"
    filed = fig(
        "finance_lease_total", day, lease, stock=True, filed="2026-10-08", basis="us-gaap:FinanceLeaseLiability"
    )
    rows = [{**r, "confidence": "Standard", "basis": r["authority"]["basis"]} for r in [filed, *current]]
    claim = dated_balance(rows, "finance_lease_total", "finance leases", end)
    assert (claim["state"], claim["value"], claim["low"], claim["high"]) == ("estimated", lease, -lease, upper)


@pytest.mark.parametrize(
    ("day", "assets", "state"),
    [
        pytest.param("2026-01-31", 17_485, "estimated", id="M"),  # 13 may grow by itself and 1% of assets
        pytest.param("2025-02-01", 17_485, "unresolved", id="more-than-a-year-old"),
        pytest.param("2026-01-31", None, "unresolved", id="assets-unknown"),
    ],
)
def test_last_filed_leases_are_enough_when_the_balance_sheet_gives_no_upper_bound(day, assets, state):
    """Macy's prints its equity in one line, so its quarterly balance sheet can't show what else holds leases."""
    end = "2026-10-31"
    filed = fig("finance_lease_total", day, 13, stock=True, filed="2026-03-27", basis="us-gaap:FinanceLeaseLiability")
    rows = [filed, fig("statement_cash", end, 1_216, stock=True, filed="2026-12-02")]
    rows += [fig("total_assets", end, assets, stock=True, filed="2026-12-02")] if assets else []
    rows = [{**r, "confidence": "Standard", "basis": r["authority"]["basis"]} for r in rows]
    claim = dated_balance(rows, "finance_lease_total", "finance leases", end)
    assert claim["state"] == state
    if state == "estimated":
        assert (claim["value"], claim["low"], claim["high"]) == (13, -13, pytest.approx(13 + 174.85))
        for metric, blocker in (("finance_lease_noncurrent", None), ("finance_lease_total", "Two amounts.")):
            own = fig(metric, end, 500, stock=True, filed="2026-12-02", basis="us-gaap:FinanceLeaseLiability")
            own = {**own, "confidence": "Standard", "basis": own["authority"]["basis"], "confidence_blocker": blocker}
            newer = dated_balance([*rows, own], "finance_lease_total", "finance leases", end)
            assert newer["state"] == "unresolved"  # this quarter files more than the old amount allows
            small = dated_balance([*rows, {**own, "value": 12}], "finance_lease_total", "finance leases", end)
            assert (small["state"], small["high"]) == ("estimated", claim["high"])


def test_the_current_part_of_the_finance_leases_does_not_limit_the_whole():
    day, end = "2025-12-31", "2026-03-31"
    part = fig(
        "finance_lease_current", day, 10, stock=True, filed="2026-02-20", basis="us-gaap:FinanceLeaseLiabilityCurrent"
    )
    rows = [{**part, "id": "sec_data.bridge_part", "context": "[Finance lease upper bound 610 USD: other liabilities]"}]
    now = [fig(k, end, v, stock=True, filed="2026-04-20") for k, v in (("statement_cash", 1), ("total_assets", 2000))]
    now[0]["context"] = "[Finance lease upper bound 650 USD: other liabilities]"
    rows = [{**r, "confidence": "Standard", "basis": r["authority"]["basis"]} for r in [*rows, *now]]
    assert dated_balance(rows, "finance_lease_total", "finance leases", day)["state"] == "estimated"  # at least 10
    claim = dated_balance(rows, "finance_lease_total", "finance leases", end)
    assert (claim["value"], claim["high"]) == (10, 640)


def test_equity_bridge_bounds_conflicting_lease_placement_in_a_reconciled_note():
    rows = unclassified_statement([("Notes payable", "us-gaap:NotesPayable", 100)])
    rows["statement_debt"]["lease_placement"] = [("outside debt", "Other liabilities")]
    for row in rows.values():
        row.update(value=row["number"], confidence="Standard", basis=row["authority"]["basis"])
    end = "2025-09-30"
    claims = _bridge(list(rows.values()), end)["claims"]
    assert claims["finance leases"]["value"] == 9
    assert claims["finance leases"]["cik"] == "1" and claims["finance leases"]["currency"] == "USD"
    assert claims["finance leases"]["inputs"] == [rows["finance_lease_total"]["id"]]
    rows["finance_lease_total"]["lease_placement"] = [("Current", "NotesPayable"), ("Noncurrent", "NotesPayable")]
    adjustment = _bridge(list(rows.values()), end)["claims"]["finance leases"]
    assert adjustment["state"] == "bounded" and adjustment["value"] == 0 and adjustment["upper"] == 9


@pytest.mark.parametrize("duplicate_id", ["a", "z"])
def test_agreeing_lease_amounts_cannot_hide_opposing_placement_evidence(duplicate_id):
    from metis_lite.financial_history import debt_and_leases
    from metis_lite.input_confidence import standard_balance

    claims = unclassified_statement([("Notes payable", "us-gaap:NotesPayable", 100)])
    claims["statement_debt"]["lease_placement"] = [("outside debt", "Other liabilities")]
    for row in claims.values():
        row.update(value=row["number"], confidence="Standard", basis=row["authority"]["basis"])
    end = "2025-09-30"
    location = [("Current", "NotesPayable"), ("Noncurrent", "NotesPayable")]
    duplicate = dict(claims["finance_lease_total"], id=duplicate_id, lease_placement=location)
    rows = [*claims.values(), duplicate]
    for ordered in (rows, rows[::-1]):
        debt = standard_balance(ordered, "statement_debt", end)
        leases, adjusted = debt_and_leases(ordered, end, debt)
        assert leases["finance_lease_total"].value == 9 and adjusted is None
        claim = _bridge(ordered, end)["claims"]["finance leases"]
        assert claim["state"] == "bounded" and claim["value"] == 0 and claim["upper"] == 9


@pytest.mark.parametrize(
    "variation,expected",
    [
        ("combined", "included"),
        ("narrow-current", "bounded"),
        ("other-debt", "bounded"),
        ("issuer-tag", "bounded"),
        ("separate", "bounded"),
        ("different-column", "bounded"),
        ("excluded", "bounded"),
        ("separate-line", "bounded"),
    ],
)
def test_joint_current_and_noncurrent_lease_tags_require_matching_face_rows(variation, expected):
    from metis_lite.financial_history import dated_balance, history

    end = "2026-09-30"
    source = dict(id="sources/sec/q.txt", period=end, filed="2026-10-29", accession="0000000001-26-000279")
    caption = (
        "Notes and loans payable"
        if variation == "narrow-current"
        else "Current portion of long-term debt and short-term borrowings (Note 6)"
    )
    if variation == "excluded":
        caption += ", excluding leases"
    long = "LongTermDebtNoncurrent" if variation == "other-debt" else "LongTermDebtAndCapitalLeaseObligations"
    rows = [
        ("Cash", "CashAndCashEquivalentsAtCarryingValue", 2537),
        ("Total assets", "Assets", 34126),
        (caption, "DebtCurrent", 933),
        ("Accounts payable", "AccountsPayableCurrent", 2492),
        ("Other accrued liabilities", "OtherLiabilitiesCurrent", 3160),
        ("Total current liabilities", "LiabilitiesCurrent", 6585),
        ("Long-term debt", long, 7267),
        ("Other liabilities", "OtherLiabilitiesNoncurrent", 5986),
        ("Total liabilities", "Liabilities", 19838),
        ("Common stock", "CommonStockValue", 14288),
        ("Equity", "StockholdersEquity", 14288),
        ("Liabilities and equity", "LiabilitiesAndStockholdersEquity", 34126),
    ]
    table = ""
    if variation == "separate-line":
        rows.insert(4, ("Current finance lease liabilities", "LeaseObligationDue", 200))
    for label, tag, value in rows:
        prefix = "issuer" if variation == "issuer-tag" and tag == "DebtCurrent" else "us-gaap"
        column = "other" if variation == "different-column" and tag == long else "c"
        table += f'<tr><td>{label}</td><td><nonFraction contextRef="{column}" unitRef="usd" name="{prefix}:{tag}" scale="6">{value}</nonFraction></td></tr>'
    contexts = "".join(
        f'<context id="{key}"><identifier>1</identifier><instant>{end}</instant></context>' for key in ("c", "other")
    )
    xml = f'<html>{contexts}<unit id="usd"><measure>USD</measure></unit><table>{table}</table></html>'
    claims = _statement_claims(xml.encode(), source, 1, "USD", False, "")
    inputs = [{**c, "value": c["number"], "confidence": "Standard", "basis": c["definition"]} for c in claims]
    debt = next(c for c in inputs if c["metric"] == "statement_debt")
    if variation == "separate":
        debt["lease_placement"] = [("Current", "OtherLiabilitiesCurrent"), ("Noncurrent", "OtherLiabilitiesNoncurrent")]
    lease = dated_balance(inputs, "finance_lease_total", "finance leases", end)
    assert lease["state"] == expected
    if expected == "included":
        assert lease["value"] == 0
        net = next(c for c in history(inputs, False) if c.id == "net_debt")
        assert net.value == 5663e6
    else:
        assert lease["upper"] > 0


def test_bridge_binding_recomputes_parts_and_accepts_windows_newlines():
    basis = BASES["statement_debt"]
    context = (
        "current | DebtCurrent | 25 USD | Current debt\nnoncurrent | LongTermDebtNoncurrent | 70 USD | Long-term debt"
    )
    authority = dict(
        metric="statement_debt",
        basis=basis,
        start="",
        end="2025-12-31",
        filed="2026-02-10",
        accession="0000000001-26-000001",
        unit="USD",
        scale="units",
    )
    prefix = f"{basis} | 2025-12-31"
    for value, expected in [(95, 95), (100, None)]:
        passage = f"{prefix} | {value} | USD | 2026-02-10 0000000001-26-000001"
        source = dict(period="2025-12-31", bridge_table=True, content=(passage + "\n" + context).replace("\n", "\r\n"))
        assert _bridge_amount(dict(context=context), {**authority, "passage": passage}, source) == expected


def test_cash_paid_for_interest_sets_the_cost_of_debt_only_without_a_filed_expense():
    debt = dict(
        id="debt",
        metric="statement_debt",
        value=7942,
        period_end="2026-05-31",
        period_type="balance_sheet_date",
        authority={"cik": "1", "currency": "USD"},
        confidence="Standard",
        basis="primary statement carrying borrowings",
        unit="USD",
        currency="USD",
    )
    cash = dict(
        id="interest_cash",
        metric="statement_cash_interest",
        value=323,
        period_end="2026-05-31",
        period_type="fiscal_year",
    )
    cap = Calc("market_value", "Market equity", 100_000, "usd", "", [])
    rf = {"date": "2026-05-29", "rate": 4.3}
    beta = a_beta(1, "2026-05-29")
    got = cost_of_capital([debt, cash], None, cap.value, rf, beta, False)
    kd = next(c for c in got if c.id == "cost_of_debt")
    # 323 paid on 7,942 owed is 4.07%, below the 4.3% yield, which is still nearer than the cost of equity.
    assert kd.value == 4.3 and "4.07%" in kd.estimate and "cash interest paid" in kd.formula
    expense = {**cash, "id": "interest", "metric": "interest_expense", "value": 400}
    got = cost_of_capital([debt, cash, expense], None, cap.value, rf, beta, False)
    assert next(c for c in got if c.id == "cost_of_debt").value == 400 / 7942 * 100


def test_capital_cost_uses_comparable_trailing_interest_at_quarter():
    def interest(row_id, start, end, kind, amount, definition="InterestExpenseNonoperating"):
        return dict(
            id=row_id,
            metric="interest_expense",
            value=amount,
            period_start=start,
            period_end=end,
            period_type=kind,
            issuer="1",
            unit="USD",
            definition=definition,
        )

    fs = [
        interest("fy", "2025-01-27", "2026-01-25", "fiscal_year", 259),
        interest("cur", "2026-01-26", "2026-07-26", "year_to_date", 329),
        interest("prev", "2025-01-27", "2025-07-27", "year_to_date", 124),
        dict(
            id="debt",
            metric="statement_debt",
            value=33366,
            period_end="2026-07-26",
            period_type="balance_sheet_date",
            authority={"cik": "1", "currency": "USD"},
            confidence="Standard",
            basis="primary statement carrying borrowings",
            unit="USD",
            currency="USD",
        ),
    ]
    cap = Calc("market_value", "Market equity", 1000, "usd", "", [])
    rf = {"date": "2026-07-24", "rate": 4.3}
    beta = a_beta(1, "2026-07-24")
    result = cost_of_capital(fs, None, cap.value, rf, beta, False)
    kd = next(c for c in result if c.id == "cost_of_debt")
    assert kd.inputs == ["calc:risk_free_rate", "fy", "cur", "prev", "debt"]
    assert kd.value == 4.3 and f"{464 / 33366 * 100:.2f}%" in kd.estimate
    fs[2]["definition"] = "FinancingInterestExpense"
    financing = next(c for c in cost_of_capital(fs, None, cap.value, rf, beta, False) if c.id == "cost_of_debt")
    assert financing.formula.startswith("the cost of equity")
    statement = [
        {
            **f,
            "metric": "statement_interest",
            "definition": "primary income statement interest expense",
            "id": f"statement_{f['id']}",
        }
        for f in fs[:3]
    ]
    result = cost_of_capital(fs + statement, None, cap.value, rf, beta, False)
    kd = next(c for c in result if c.id == "cost_of_debt")
    assert kd.inputs == ["calc:risk_free_rate", "statement_fy", "statement_cur", "statement_prev", "debt"]


@pytest.mark.parametrize(
    ("fiscal", "anchor", "expense", "debt", "expected"),
    [
        # NKE FY2026 10-K 0000320187-26-000088 and 1Q 10-Q 0000320187-26-000193.
        ("2026-05-31", "2026-08-31", 228, 7942, 228 / ((7961 + 7942) / 2) * 100),
        # COST FY2026 10-K 0000909832-26-000093, a same-year control.
        ("2026-08-30", "2026-08-30", 145, 6162, 145 / 6162 * 100),
        # DIS FY2026 10-K 0001744489-26-000066, a dated gross-interest comparison.
        ("2026-10-03", "2026-10-03", 1906, 44473, 1906 / 44473 * 100),
    ],
)
def test_cost_of_debt_uses_the_borrowings_of_the_latest_fiscal_year_as_quarter_fallback(
    fiscal, anchor, expense, debt, expected
):
    from test_calc import fig as calc_fig

    from metis_lite.market_metrics import derived_rate

    figs = [
        calc_fig("statement_debt", fiscal, debt, "balance_sheet_date"),
        calc_fig("interest_expense", fiscal, expense),
    ]
    if anchor != fiscal:
        opening = calc_fig("statement_debt", "2025-05-31", 7961, "balance_sheet_date")
        figs[1]["period_start"] = "2025-06-01"
        figs.extend([opening, calc_fig("statement_debt", anchor, 7893, "balance_sheet_date")])
    calcs = cost_of_capital(figs, None, 100_000, {"date": anchor, "rate": 4},
                            a_beta(1, anchor), False, model_date=anchor)  # fmt: skip
    kd = next(c for c in calcs if c.id == "cost_of_debt")
    assert kd.value == pytest.approx(max(expected, 4))
    rate = derived_rate(calcs, False)
    assert fiscal in kd.formula
    if expected < 4:  # older fixed coupons sit below the 4% Treasury yield
        assert f"{expected:.2f}%" in rate["estimate"] and rate["uncertainty"] > 0
    else:
        assert "estimate" not in rate


def test_current_marketable_equity_is_outside_the_cash_subtotal_and_never_added_twice():
    from metis_lite.input_confidence import assess, standard_balance

    source = dict(id="statement", filed="2026-08-26", period="2026-07-26", accession="0000000001-26-000123")
    day = source["period"]
    lines = [
        ("Cash and cash equivalents", "CashAndCashEquivalentsAtCarryingValue", 22443),
        ("Marketable debt securities", "DebtSecuritiesCurrent", 34143),
        ("Marketable equity securities", "EquitySecuritiesFvNi", 42783),
        ("Total current assets", "AssetsCurrent", 120000),
        ("Restricted equity securities", "EquitySecuritiesFvNi", 4957),
        ("Non-marketable securities", "OtherAssetsNoncurrent", 51157),
        ("Total assets", "Assets", 200000),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 200000),
    ]
    cells = "".join(
        f'<tr><td>{label}</td><td><nonFraction name="us-gaap:{tag}" contextRef="p" unitRef="u">{v}</nonFraction></td></tr>'
        for label, tag, v in lines
    )
    raw = (
        f'<html><context id="p"><entity><identifier>1</identifier></entity><period><instant>{day}</instant></period></context>'
        f'<unit id="u"><measure>iso4217:USD</measure></unit><table>{cells}</table></html>'
    )
    company = {"cik": 1, "as_of": source["filed"]}
    rows = assess(_statement_claims(raw.encode(), source, 1, "USD", False), company)
    assert standard_balance(rows, "cash", day)["value"] == 56586
    assert standard_balance(rows, "statement_marketable_equity", day)["value"] == 42783
    assert (
        standard_balance([r for r in rows if r["metric"] != "statement_cash"], "statement_marketable_equity", day)
        is None
    )
    for changed in (
        raw.replace("Total current assets", "Other assets").replace(
            "us-gaap:AssetsCurrent", "us-gaap:OtherAssetsCurrent"
        ),
        raw.replace("Marketable equity securities", "Restricted marketable equity securities"),
        raw.replace("DebtSecuritiesCurrent", "MarketableSecuritiesCurrent"),
    ):
        assert not any(
            r["metric"] == "statement_marketable_equity"
            for r in _statement_claims(changed.encode(), source, 1, "USD", False)
        )
