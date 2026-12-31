"""Regressions from the sealed practice reports and their SEC filing inventories."""

from decimal import Decimal

import pytest

from metis_lite import reader_acceptance, reader_provider, reader_statements


@pytest.mark.parametrize(
    "start,quarter,end",
    [
        ("2025-11-01", "2026-05-01", "2026-07-31"),  # HEI, 10-Q cash flows, fiscal Q3.
        ("2025-09-01", "2026-03-01", "2026-05-31"),  # WDFC, 10-Q cash flows, fiscal Q3.
        ("2026-03-29", "2026-06-28", "2026-09-26"),  # BOOT, 10-Q cash flows, fiscal Q2.
        ("2026-06-01", "2026-06-01", "2026-08-31"),  # NKE, 10-Q cash flows, fiscal Q1.
    ],
    ids=["HEI", "WDFC", "BOOT", "NKE"],
)
def test_cash_flow_requests_follow_the_fiscal_start(start, quarter, end):
    rows = [
        {"tag": "NetCashProvidedByUsedInOperatingActivities", "start": start, "end": end},
        {"tag": "NetIncomeLoss", "start": quarter, "end": end},
    ]
    source = {"form": "10-Q", "period": end}
    requests = list(reader_statements._requests(source, {"cik": 123}, {"rows": rows}, [], False))
    cash = [q for q in requests if q["metric"] == "capital_expenditures"]
    assert [(q["period_type"], q["start"]) for q in cash] == [("year_to_date", start)]
    assert any(q["metric"] == "net_income" and q["period_type"] == "quarter" for q in requests)


@pytest.mark.parametrize(
    "end,other,label,header,values",
    [
        # BOOT 10-K, 0001558370-24-008176, balance sheet, line 1203.
        ("2024-03-30", "2023-04-01", "Line of credit", "March 30, | | April 1,\n | 2024 | 2023", "— | 66,043"),
        # LECO 10-Q, 0000059527-26-000027, Note 10, line 817.
        ("2026-09-30", "2025-12-31", "Total short-term debt", "September 30, 2026 | December 31, 2025", "– | 143,780"),
        # NKE 10-K, 0000320187-26-000088, balance sheet, line 1146.
        ("2025-05-31", "2026-05-31", "Current portion of long-term debt", "MAY 31,\n | 2026 | 2025", "2,000 | -"),
    ],
    ids=["BOOT", "LECO", "NKE"],
)
def test_dash_zero_binds_the_exact_row_and_period(end, other, label, header, values):
    q = {"metric": "current_borrowings", "unit": "USD", "start": "", "end": end}
    text = [f"In thousands\n[table]\n{header}\n{label} | {values}\n[/table]"]
    vote = dict(status="located", start="", end=end, quote=label, scale="thousands", value="0")
    assert reader_acceptance.evaluate(q, [vote, vote], text).value == 0
    assert reader_acceptance.evaluate({**q, "end": other}, [{**vote, "end": other}] * 2, text).value is None
    assert reader_acceptance.evaluate(q, [vote, {**vote, "quote": label.split()[0]}], text).value == 0


@pytest.mark.parametrize(
    "metric,claim_line",
    [
        ("current_borrowings", "Line of credit | 10 | 21"),
        ("long_term_debt", "Long-term debt | 20 | 22"),
        ("minority_interest", "Noncontrolling interests | 30 | 23"),
        ("preferred_equity", "Preferred stock | 30 | 23"),
        ("short_term_investments", "Marketable securities | 100 | 99"),
    ],
)
def test_balance_zero_requires_complete_footing_and_no_existing_claim(metric, claim_line):
    text = """Consolidated Balance Sheets (in millions)
[table]
 | September 30, 2026 | March 31, 2026
Cash | 100 | 99
Total current assets | 100 | 99
Property and equipment | 20 | 19
Total assets | 120 | 118
Payables | 10 | 21
Total current liabilities | 10 | 21
Deferred tax liabilities | 20 | 22
Total liabilities | 30 | 43
Common stock | 30 | 23
Retained earnings | 60 | 52
Total stockholders' equity | 90 | 75
Total liabilities and stockholders' equity | 120 | 118
[/table]"""
    request = dict(metric=metric, start="", end="2026-09-30")
    result = reader_acceptance.balance_zero(request, [text], [])
    assert result.value == 0
    assert result.passage.startswith("Total liabilities and stockholders' equity")
    assert reader_acceptance.balance_zero(request, [text.replace("Cash | 100", "Cash | 95")], []).value is None
    conflicting = [(Decimal(10), Decimal(1))]
    assert reader_acceptance.balance_zero(request, [text], conflicting).value is None
    original = next(line for line in text.splitlines() if line.partition(" | ")[2] == claim_line.partition(" | ")[2])
    assert reader_acceptance.balance_zero(request, [text.replace(original, claim_line)], []).value is None
    assert "none reported" not in reader_provider.SYSTEM
    statuses = reader_provider.SCHEMA["properties"]["answers"]["items"]["properties"]["status"]["enum"]
    assert statuses == ["located", "missing"]


@pytest.mark.parametrize(
    "metric,disclosure,accepted",
    [
        # META 0001326801-24-000012 L1409, FY2022 column of the supplemental cash-flow disclosure.
        (
            "current_borrowings",
            "Other current assets through financing arrangement in accrued expenses and other current liabilities | $ | 15 | $ | 16 | $ | 508",
            False,
        ),
        ("current_borrowings", "Borrowings are included in other current liabilities.", False),
        (
            "long_term_debt",
            "Other current assets through financing arrangement in accrued expenses and other current liabilities | $ | 15 | $ | 16 | $ | 508",
            True,
        ),
        # BKE 0000885245-26-000012 L811 confirms dated bank borrowings are zero.
        ("long_term_debt", "There were no bank borrowings as of January 31, 2026 or February 1, 2025.", True),
        # NTCT 0001078075-26-000157 L1201 confirms its revolver was undrawn.
        ("current_borrowings", "We had no outstanding borrowings under the facility at September 30, 2026.", True),
        # NTCT's prepaid debt issuance costs are assets, not carrying borrowings (same filing).
        ("current_borrowings", "Unamortized debt issuance costs are included in other current assets.", True),
        # COST 0000909832-26-000051 L379 and L383, with the current portion shown as a dash.
        (
            "current_borrowings",
            "Net of unamortized debt discounts and issuance costs and included in other current liabilities.",
            True,
        ),
        (
            "current_borrowings",
            "There were no borrowings outstanding under the bank credit facilities, which are included in other current liabilities.",
            True,
        ),
        # COST same filing L722 discloses a positive closing balance under bank credit facilities.
        (
            "current_borrowings",
            "Short-term borrowings outstanding under the bank credit facilities, which are included in other current liabilities, were $96 at quarter end.",
            False,
        ),
        # TXRH reports equity-method restaurant holdings in other assets.
        ("short_term_investments", "Our investments in unconsolidated affiliates are included in other assets.", True),
        ("short_term_investments", "Short-term investments are included in other current assets.", False),
        # CAT 10-K for 2025: the caption comes after the claim.
        (
            "short_term_investments",
            "We include restricted cash and short-term investments in Prepaid expenses and other current assets in the statement.",
            False,
        ),
        (
            "short_term_investments",
            "Short-term investments are included in prepaid expenses and other current assets.",
            False,
        ),
        ("short_term_investments", "We do not include short-term investments in other current assets.", True),
        ("current_borrowings", "We include accrued interest on our debt in accrued expenses.", True),
        # LLY 0000059478-26-000013 L385: only the note still shows them, under a line with the date.
        ("short_term_investments", "[table]\nDecember 31, 2022\nShort-term investments | $ 105\n[/table]", False),
        (
            "short_term_investments",
            "[table]\n | December 31, 2022 | December 31, 2021\nShort-term investments | $ — | $ 155\n[/table]",
            True,
        ),
        ("short_term_investments", "[table]\nPurchases of short-term investments | (105)\n[/table]", True),
        (
            "current_borrowings",
            "Severance and other personnel liabilities are included within accrued expenses and other current liabilities.",
            True,
        ),
    ],
)
def test_zero_withholds_only_the_claim_in_an_unresolved_aggregate_caption(metric, disclosure, accepted):
    q = dict(metric=metric, start="", end="2022-12-31")
    sheet = "\n".join(
        (
            "[table]",
            " | December 31, 2022",
            "Cash | 100",
            "Total assets | 100",
            "Payables | 20",
            "Total current liabilities | 20",
            "Common stock | 80",
            "Total liabilities and stockholders' equity | 100",
            "[/table]",
        )
    )
    result = reader_acceptance.balance_zero(q, [sheet, disclosure], [])
    assert (result.value == 0) is accepted


@pytest.mark.parametrize("heading", ["8Borrowings", "NOTE 5 - SEGMENT INFORMATION", "Note 6 - Long-Term Debt"])
def test_prompt_retains_supplemental_interest_tables(heading):
    # DIS FY2026, LECO Q3 FY2026 and NKE FY2026 notes use these heading forms.
    text = f"Table of Contents\n{heading}\n[table]\nInterest expense | (1,906)\n[/table]\nNote 10 - Income Taxes"
    assert any("Interest expense | (1,906)" in section for section in reader_statements.sections(text, False))
