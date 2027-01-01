"""Presentation-zero examples modeled on saved issuer filings."""

import pytest
from test_calc import a_beta
from test_scorecard import COMPANY, factors, fig

from metis_lite import scenario_model
from metis_lite.binding import authorities
from metis_lite.filing_inputs import cache_path
from metis_lite.input_confidence import CONFLICT, assess
from metis_lite.market_metrics import cost_of_capital
from metis_lite.same_date_claims import apply_report
from metis_lite.scorecard import build
from metis_lite.sec import _write_index
from metis_lite.verify import load_sources
from metis_lite.xbrl_facts import ROWS_FILE

END = "2026-09-30"
METRICS = {"statement_debt", "finance_lease_total", "minority_interest"}
SOURCE = {
    "id": "sources/sec/filing.txt",
    "period": END,
    "filed": "2026-11-09",
    "accession": "0000000001-26-000001",
    "url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/filing.htm",
    "form": "10-Q",
    "kind": "sec",
}


def fact(tag, amount, column="current"):
    return f'<ix:nonFraction contextRef="{column}" unitRef="usd" name="us-gaap:{tag}">{amount}</ix:nonFraction>'


def report(tmp_path, *, note="", hidden="", equity=600, assets=1000, debt=False,
           total_equity=None, extra_line="", liabilities_total=True, temporary=0, lease=None, structured=(),
           total_equity_label="Total equity", combined=False, extra_figures=(), other_liabilities=None,
           liability_lines=""):  # fmt: skip
    current = "LongTermDebtAndCapitalLeaseObligationsCurrent" if combined else "LongTermDebtCurrent"
    long_term = "LongTermDebtAndCapitalLeaseObligations" if combined else "LongTermDebt"
    rows = [
        ("Cash", "CashAndCashEquivalentsAtCarryingValue", 20),
        ("Assets", "Assets", assets),
        *([] if liabilities_total else [("Total current liabilities", "LiabilitiesCurrent", 300)]),
        ("Other liabilities", "OtherLiabilitiesNoncurrent", other_liabilities if other_liabilities is not None else 300 if debt else 400 if liabilities_total else 100),
        *([("Current portion of long-term debt", current, 20), ("Long-term debt", long_term, 80)] if debt else []),
        *([("Accounts payable", "AccountsPayableCurrent", 300 - other_liabilities)] if other_liabilities is not None and not liability_lines else []),
        *([("Total liabilities", "Liabilities", 400)] if liabilities_total else []),
        *([("Redeemable preferred shares", "TemporaryEquityCarryingAmount", temporary)] if temporary else []),
        ("Common stock", "CommonStockValue", 10 - temporary),
        ("Retained earnings", "RetainedEarningsAccumulatedDeficit", 690),
        ("Treasury stock", "TreasuryStockValue", 100),
        ("Total stockholders' equity", "StockholdersEquity", equity),
        *([(total_equity_label, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", total_equity)]
          if total_equity is not None else []),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 1000),
    ]  # fmt: skip
    face = "".join(f"<tr><td>{label}</td><td>{fact(tag, amount)}</td></tr>" for label, tag, amount in rows)
    face = face.replace("<tr><td>Total liabilities</td>", liability_lines + "<tr><td>Total liabilities</td>", 1)
    raw = f"""<html xmlns:ix="urn:ix" xmlns:x="urn:x">
    <x:context id="current"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:instant>{END}</x:instant></x:period></x:context>
    <x:context id="prior"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:instant>2025-12-31</x:instant></x:period></x:context>
    <x:context id="flow"><x:entity><x:identifier>1</x:identifier></x:entity>
    <x:period><x:startDate>2026-01-01</x:startDate><x:endDate>{END}</x:endDate></x:period></x:context>
    <x:unit id="usd"><x:measure>iso4217:USD</x:measure></x:unit>
    {hidden}<table>{extra_line}{face}</table><p>{note}</p></html>"""
    (tmp_path / "sources/sec").mkdir(parents=True)
    _write_index(tmp_path, [SOURCE])
    (tmp_path / SOURCE["id"]).write_text(note, encoding="utf8")
    cache_path(tmp_path, SOURCE["url"]).write_bytes(raw.encode())
    if structured:
        import json

        (tmp_path / ROWS_FILE).write_text(json.dumps({"rows": structured}), encoding="utf8")
    rows = [
        fig(metric, END, value, stock=True, filed=SOURCE["filed"], accession=SOURCE["accession"])
        for metric, value in [
            ("total_assets", assets),
            ("cash_and_equivalents", 20),
            ("short_term_investments", 0),
            ("preferred_equity", 0),
            *([("finance_lease_total", lease)] if lease is not None else []),
        ]
    ]
    rows.extend(extra_figures)
    company = {**COMPANY, "reporting_currency": "USD", "as_of": "2026-11-25"}
    apply_report(tmp_path, tmp_path, company, rows)
    sources = load_sources(tmp_path)
    recovered = [r for r in rows if r["id"].startswith("sec_data.bridge_")]
    assert {r["id"] for r in recovered} == set(authorities(recovered, sources, company))
    rows = [{**r, "value": r.get("number", r["value"]), "confidence": "Standard",
             "basis": r["authority"]["basis"]} for r in rows]  # fmt: skip
    return rows, scenario_model._bridge(rows, END), factors(build(company, rows, [], sources=sources))["balance_sheet"]


def test_manh_zero_flows_to_both_consumers(tmp_path):
    # MANH 10-Q filed 2026-10-30, September 30 balance sheet and wholly owned subsidiaries.
    rows, bridge, factor = report(tmp_path)
    assert {r["metric"] for r in rows if r["value"] == 0} & METRICS == METRICS - {"finance_lease_total"}
    assert bridge["value"] == 20
    assert factor["value"] == -2 and factor["score"] is None
    for name in ("carrying borrowings", "noncontrolling equity"):
        claim = bridge["claims"][name]
        assert claim["state"] == "established_zero"
        assert f"balance sheet for {END}" in claim["evidence"]
        assert claim["evidence"] in bridge["treatments"].values()


def test_mrtn_undrawn_facility_is_not_carrying_debt(tmp_path):
    # MRTN 10-Q 0001437749-26-035386 describes an undrawn revolving facility.
    note = (
        "The agreement provides for a $600.0 million senior secured revolving credit facility. "
        "At September 30, 2026, there were no amounts outstanding under the credit agreement."
    )
    _, bridge, _ = report(tmp_path, note=note, hidden=fact("LineOfCreditFacilityMaximumBorrowingCapacity", 600))
    assert bridge["claims"]["carrying borrowings"]["state"] == "established_zero"


def test_bgs_no_finance_lease_with_measured_borrowings(tmp_path):
    # BGS 10-Q filed 2026-11-10, debt and lease notes, scaled synthetic values and dates.
    note = (
        "As of September 30, 2026, we do not have any finance lease right-of-use assets or finance lease liabilities."
    )
    _, bridge, factor = report(tmp_path, debt=True, note=note, lease=0)
    assert bridge["claims"]["finance leases"]["state"] == "established_zero"
    assert bridge["claims"]["carrying borrowings"]["value"] == 100
    assert factor["value"] == 8


@pytest.mark.parametrize(
    ("changes", "unresolved"),
    [
        ({"assets": 999}, {"carrying borrowings", "finance leases", "noncontrolling equity"}),
        ({"equity": 590}, {"carrying borrowings", "finance leases", "noncontrolling equity"}),
        ({"note": "$25 million was outstanding under the revolving credit facility."}, {"carrying borrowings"}),
        ({"note": "The Company had drawn $25 million on its revolver."}, {"carrying borrowings"}),
        ({"note": "The Company had $25 million in borrowings under its revolver."}, {"carrying borrowings"}),
        ({"note": "The primary facility had no borrowings and $25 million was drawn on a separate loan."},
         {"carrying borrowings"}),
        ({"extra_line": "<tr><td>Notes payable</td><td>25</td></tr>"}, {"carrying borrowings"}),
    ],
)  # fmt: skip
def test_contrary_or_incomplete_evidence_withholds_valuation(tmp_path, changes, unresolved):
    _, bridge, _ = report(tmp_path, **changes)
    if unresolved == {"carrying borrowings"}:
        claim = bridge["claims"]["carrying borrowings"]
        assert claim["state"] == "bounded" and claim["upper"] == 400
        problems, _ = scenario_model._materiality(bridge, {"period_end": END}, 1000)
        assert any("carrying borrowings" in reason for reason in problems)
        return
    assert bridge["value"] is None
    assert {name for name, claim in bridge["claims"].items() if claim["state"] == "unresolved"} == unresolved


@pytest.mark.parametrize(("equity_value", "withheld"), [(10_000, False), (300, False), (200, True)])
def test_txrh_folded_finance_lease_stays_near_its_last_filed_amount(tmp_path, equity_value, withheld):
    rows, bridge, _ = report(tmp_path, debt=True, hidden=fact("FinanceLeaseLiability", 2.7, "prior"))
    assert "finance_lease_total" not in {row["metric"] for row in rows if row["period_end"] == END}
    lease = bridge["claims"]["finance leases"]
    assert lease["state"] == "estimated" and lease["upper"] == pytest.approx(2.7 + 10)  # and 1% of assets
    assert bridge["value"] == pytest.approx(20 - 100 - 2.7)
    issues, estimates = scenario_model._materiality(bridge, {"value": 100, "period_end": END}, equity_value)
    assert bool(issues) == withheld
    assert any("filed at 2025-12-31" in message for message in estimates)
    assert any("could move" in message for message in estimates) != withheld
    assert any("finance leases" in note.lower() and END in note for note in issues or estimates)


@pytest.mark.parametrize(
    "changes",
    [
        {"equity": 595, "temporary": 5},
        {"liabilities_total": False},
        {"total_equity": 600},
        {"total_equity": 600, "total_equity_label": "Total equity including noncontrolling interests"},
        {
            "hidden": fact(
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", 5
            )
        },
    ],
)
def test_balance_sheet_variants_reconcile(tmp_path, changes):
    _, bridge, _ = report(tmp_path, **changes)
    assert bridge["value"] == 20


@pytest.mark.parametrize(
    ("tag", "column", "state"),
    [
        # NKE 2026-08-31 pretax income, 0000320187-26-000193.
        ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
         "flow", "established_zero"),
        # COST 2023-09-03 comparative carries a historical MinorityInterest fact.
        ("MinorityInterest", "prior", "established_zero"),
        # DIS 2026-10-03 equity and temporary equity, 0001744489-26-000066.
        ("MinorityInterest", "current", "unresolved"),
        ("RedeemableNoncontrollingInterest", "current", "unresolved"),
        ("NetIncomeLossAttributableToNoncontrollingInterest", "current", "established_zero"),
    ],
)  # fmt: skip
def test_only_same_date_nci_balances_block_presentation_zero(tmp_path, tag, column, state):
    _, bridge, _ = report(tmp_path, hidden=fact(tag, 5, column))
    assert bridge["claims"]["noncontrolling equity"]["state"] == state


@pytest.mark.parametrize(
    ("prior_tag", "state"),
    [
        ("", "established_zero"),  # NKE 0000320187-26-000193 and ADBE 0000796343-26-000156.
        ("LongTermDebtAndCapitalLeaseObligations", "established_zero"),  # Generic debt tag in ADBE's saved facts.
        ("FinanceLeaseLiability", "bounded"),  # TXRH 0001104659-26-021292, earlier than the model balance sheet.
        ("FinanceLeaseRightOfUseAsset", "bounded"),
        ("FinanceLeaseInterestExpense", "bounded"),
        ("FinanceLeasePrincipalPayments", "bounded"),
        ("FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList", "bounded"),
    ],
)
def test_finance_lease_zero_requires_tagging_and_absence_across_saved_filings(tmp_path, prior_tag, state):
    rows = [dict(tag="OperatingLeaseLiabilityCurrent", kind="instant", end=END)]
    if prior_tag:
        rows.append(dict(tag=prior_tag, kind="instant", end="2025-12-31"))
    _, bridge, _ = report(tmp_path, debt=True, structured=rows)
    assert bridge["claims"]["finance leases"]["state"] == state


def test_earlier_archived_lease_placement_blocks_a_zero(tmp_path):
    # TXRH's later face merges leases into liabilities. A saved earlier filing can carry
    # a finance-family nonnumeric placement independently of its monetary tags.
    import hashlib
    import json

    inventory = tmp_path / "reader-inventory"
    inventory.mkdir()
    sid = "reader-inventory/0001104659-26-021292-annual.htm.txt"
    body = b'<html><nonNumeric name="us-gaap:FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList">OtherLiabilitiesCurrent</nonNumeric></html>'
    (tmp_path / (sid + ".html")).write_bytes(body)
    (inventory / "index.json").write_text(json.dumps({sid: {
        "url": "https://www.sec.gov/Archives/edgar/data/1/000110465926021292/annual.htm",
        "filed": "2026-02-27", "form": "10-K", "period": "2025-12-31", "cik": 1,
        "accession": "0001104659-26-021292", "raw_sha256": hashlib.sha256(body).hexdigest(),
    }}), encoding="utf8")  # fmt: skip
    _, bridge, _ = report(
        tmp_path, debt=True, structured=[dict(tag="OperatingLeaseLiability", kind="instant", end=END)]
    )
    assert bridge["claims"]["finance leases"]["state"] == "bounded"


@pytest.mark.parametrize(
    ("tag", "value", "state"),
    [
        ("LineOfCredit", 0, "established_zero"),  # MRTN 0001437749-26-035386 shows a zero draw.
        ("LongTermDebtNoncurrent", 40, "bounded"),  # COST 0000909832-26-000093 carries funded debt.
        (
            "FinanceLeaseLiability",
            18.7,
            "established_zero",
        ),  # DIS 0001744489-26-000066 carries separate finance leases.
    ],
)
def test_zero_revolver_with_prior_borrowing_family_facts(tmp_path, tag, value, state):
    rows = [dict(tag=tag, kind="instant", end="2025-12-31", val=value, unit="USD")]
    figures, bridge, _ = report(tmp_path, hidden=fact("LineOfCredit", 0), structured=rows)
    assert bridge["claims"]["carrying borrowings"]["state"] == state
    assert bridge["claims"]["finance leases"]["state"] == "bounded"
    rates = cost_of_capital(figures, None, 1000, {"date": END, "rate": 4}, a_beta(1, END), False)
    rate = next((r for r in rates if r.id == "cost_of_capital"), None)
    assert bool(rate) == (state == "established_zero")
    if rate:
        assert "require no interest expense" in rate.formula and END in rate.formula


def test_combined_debt_counts_leases_once_in_both_consumers(tmp_path):
    # UNP 2026-09-30 uses both combined US GAAP carrying concepts.
    _, bridge, factor = report(tmp_path, debt=True, combined=True, hidden=fact("FinanceLeaseLiability", 10, "prior"))
    assert bridge["claims"]["finance leases"]["state"] == "included"
    assert bridge["value"] == -80 and factor["value"] == 8


def test_annual_lease_estimate_carries_its_history_into_both_consumers(tmp_path):
    # META FY2025 0001628280-26-003942 has a separate tagged liability in other liabilities.
    history = [
        fig("finance_lease_total", day, amount, stock=True, basis="us-gaap:FinanceLeaseLiability")
        for day, amount in (("2024-12-31", 5), ("2025-12-31", 10))
    ]
    for row in history:
        row["authority"]["form"] = "10-K"
    _, bridge, factor = report(tmp_path, debt=True, extra_figures=history)
    assert bridge["claims"]["finance leases"]["state"] == "estimated"
    assert bridge["value"] == -90 and factor["value"] == 9
    assert factor["score"] == 70  # the letter holds from no leases to twice the amount and 1% of assets
    assert any("2025-12-31" in note for note in factor["notes"])


@pytest.mark.parametrize(
    ("bound", "tag", "scored"),
    [
        (15, "FinanceLeaseLiability", True),
        (300, "FinanceLeaseLiability", True),
        (300, "FinanceLeaseRightOfUseAsset", False),  # no liability was ever filed, so only the wide bound is left
    ],
)
def test_balance_sheet_tests_its_own_letter_at_the_filed_lease_bound(tmp_path, bound, tag, scored):
    # META FY2025 reports finance leases in other liabilities. Model narrow and broad bounds.
    _, _, factor = report(tmp_path, debt=True, other_liabilities=bound, hidden=fact(tag, 2.7, "prior"))
    assert bool(factor["grade"]["letter"]) == scored
    assert any("bound" in note or "filed at" in note for note in factor["notes"])


def test_separately_filed_carrying_observation_blocks_presentation_zero(tmp_path):
    rows, _, _ = report(tmp_path)
    later = fig("long_term_debt", END, 25, stock=True, filed="2026-11-10", accession="0000000001-26-000002")
    reviewed = assess([*rows, later], {**COMPANY, "as_of": "2026-11-25", "reporting_currency": "USD"})
    assert next(r for r in reviewed if r["metric"] == "statement_debt")["confidence_blocker"] == CONFLICT
    claim = scenario_model._bridge(reviewed, END)["claims"]["carrying borrowings"]
    assert claim["state"] == "bounded" and claim["upper"] >= later["value"]


@pytest.mark.parametrize("same_line", [True, False])
def test_temporary_equity_already_in_preferred_is_deducted_once(tmp_path, same_line):
    tag = "TemporaryEquityCarryingAmount" if same_line else "RedeemableNoncontrollingInterestEquityCarryingAmount"
    temporary = fig(
        "redeemable_minority",
        END,
        5,
        stock=True,
        basis="us-gaap:" + tag,
        filed=SOURCE["filed"],
        accession=SOURCE["accession"],
    )
    rows, _, _ = report(tmp_path, temporary=5, equity=595, extra_figures=[temporary])
    bridge = scenario_model._bridge([r for r in rows if r["metric"] != "preferred_equity"], END)
    assert bridge["value"] == (15 if same_line else 10)


def test_a_lease_only_in_notes_cannot_establish_placement_on_the_balance_sheet(tmp_path):
    # Xerox 2025 finance leases total 8, with 5 current and 3 long term. Location requires separate evidence.
    rows, _, _ = report(tmp_path, hidden=fact("FinanceLeaseLiability", 8))
    lease = next(r for r in rows if r["metric"] == "finance_lease_total")
    assert lease["value"] == 8
    assert not lease.get("lease_placement")
