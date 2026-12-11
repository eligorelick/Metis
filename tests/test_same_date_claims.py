import hashlib
import json

import pytest
from test_scorecard import COMPANY, factors, fig

from metis_lite.binding import _bridge_amount
from metis_lite.figures import Calc
from metis_lite.filing_inputs import cache_path
from metis_lite.market_metrics import cost_of_capital
from metis_lite.same_date_claims import (
    BASES,
    _reported_interest,
    _statement_claims,
    apply_report,
    classify,
    debt_parts,
    finance_lease_scope,
    preferred_fact,
)
from metis_lite.scenario_model import _bridge
from metis_lite.scorecard import build
from metis_lite.sec import _write_index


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
    (claim,) = _reported_interest(InlineFiling(raw.encode(), 320187), source, 320187, "USD")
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
    _write_index(tmp_path, [source])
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
    assert classify("Long-term debt fair value", "LongTermDebtFairValue") is None
    assert classify("Marketable securities", "MarketableSecurities") == "investments"
    assert classify("Non-marketable equity investments", "NonmarketableEquitySecuritiesCarryingValue") is None


def test_debt_parts_require_a_current_side_and_never_add_short_to_current_total():
    assert debt_parts({"noncurrent": [30], "current_total": [8], "short": [3]}) == [30, 8]
    assert debt_parts({"noncurrent": [30], "maturity": [5], "short": [3]}) == [30, 5, 3]
    assert debt_parts({"noncurrent": [30], "short": [3]}) == []


def test_preferred_fact_uses_carrying_value_and_rejects_rounded_redemption_amount():
    assert preferred_fact("Preferred stock, $0.01 par value", "PreferredStockRedeemableAndNonRedeemableValue")
    assert preferred_fact("Preferred stock, Series A", "PreferredStockValue")
    assert not preferred_fact("Redeemable preferred stock", "TemporaryEquityCarryingAmount")
    assert not preferred_fact("Noncontrolling interest", "PreferredStockValue")


def test_finance_lease_scope_checks_combined_debt_and_avoids_a_second_deduction():
    debt = {
        "id": "debt",
        "metric": "statement_debt",
        "value": 225,
        "authority": {"accession": "filing"},
        "context": "c1 | LongTermDebtAndCapitalLeaseObligations | 200 USD | Debt\nc1 | DebtCurrent | 25 USD | Debt",
    }
    current = {"id": "lease", "value": 25, "authority": {"accession": "filing"}}
    assert finance_lease_scope([debt], {"finance_lease_current": current})[0] == "within debt"
    assert finance_lease_scope([debt], {"finance_lease_current": {**current, "value": 17}})[0] == "unknown"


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


def test_cash_paid_for_interest_does_not_establish_accrual_borrowing_cost():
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
    beta = {"raw": 1, "weeks": 52, "end": "2026-05-29"}
    got = cost_of_capital([debt, cash], None, cap.value, rf, beta, False)
    assert next(c for c in got if c.id == "cost_of_debt").formula.startswith("the cost of equity")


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
    beta = {"raw": 1, "weeks": 52, "end": "2026-07-24"}
    result = cost_of_capital(fs, None, cap.value, rf, beta, False)
    kd = next(c for c in result if c.id == "cost_of_debt")
    assert kd.inputs == ["fy", "cur", "prev", "debt"]
    assert kd.value == 464 / 33366 * 100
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
    assert kd.inputs == ["statement_fy", "statement_cur", "statement_prev", "debt"]


@pytest.mark.parametrize(
    ("fiscal", "anchor", "expense", "debt", "expected"),
    [
        # NKE FY2026 10-K 0000320187-26-000088 and 1Q 10-Q 0000320187-26-000193.
        ("2026-05-31", "2026-08-31", 228, 7942, 228 / 7942 * 100),
        # COST FY2026 10-K 0000909832-26-000093, a same-year control.
        ("2026-08-30", "2026-08-30", 145, 6162, 145 / 6162 * 100),
        # DIS FY2026 10-K 0001744489-26-000066, a dated gross-interest comparison.
        ("2026-10-03", "2026-10-03", 1906, 44473, 1906 / 44473 * 100),
    ],
)
def test_cost_of_debt_uses_latest_fiscal_closing_debt_as_quarter_fallback(fiscal, anchor, expense, debt, expected):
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
                            {"raw": 1, "weeks": 52, "end": anchor}, False, model_date=anchor)  # fmt: skip
    kd = next(c for c in calcs if c.id == "cost_of_debt")
    assert kd.value == pytest.approx(expected)
    rate = derived_rate(calcs, False)
    if anchor != fiscal:
        assert fiscal in rate["estimate"] and anchor in rate["estimate"]
        assert rate["uncertainty"] > 0
    elif expected < 4:  # COST's older fixed coupons sit below the 4% Treasury yield, so that range is tested.
        assert "below the risk-free rate of 4.00%" in rate["estimate"] and rate["uncertainty"] > 0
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
