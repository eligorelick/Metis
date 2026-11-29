import pytest

from metis_lite import scenario_drivers as drivers
from metis_lite import structured


def annual(metric, value, year, *, start=None, basis=None):
    return {
        "id": f"{metric}-{year}",
        "metric": metric,
        "value": value,
        "period_type": "fiscal_year",
        "period_end": f"{year}-12-31",
        "authority": {"start": start or f"{year}-01-01", "basis": basis or metric, "unit": "USD"},
    }


def test_effective_tax_proxy_uses_a_separate_comparable_series():
    figures = [
        annual(metric, value, year)
        for year in (2023, 2024, 2025)
        for metric, value in (("revenue", 200), ("pretax_income", 100), ("income_tax_expense", 21))
    ]
    figures += [annual("cash_taxes", 11, 2025)]
    history = drivers.observations(figures, "2025-12-31", False)
    rate = drivers.scenario_assumptions(history, False, "2026-01-20", None)["tax_rate"]
    assert {row["source_type"] for row in rate["cases"].values()} == {"company"}
    assert [row["value"] for row in rate["cases"].values()] == [21, 21, 21]
    assert "accrual" in rate["reason"]
    assert set(rate["evidence"]) == {
        f"{metric}-{year}" for metric in ("pretax_income", "income_tax_expense") for year in (2023, 2024, 2025)
    }


def test_effective_tax_proxy_rejects_a_conflicting_period():
    figures = [
        annual(metric, value, year)
        for year in (2023, 2024, 2025)
        for metric, value in (("revenue", 200), ("pretax_income", 100), ("income_tax_expense", 21))
    ]
    figures.append(annual("income_tax_expense", 21, 2025, start="2025-01-02"))
    history = drivers.observations(figures, "2025-12-31", False)
    rate = drivers.scenario_assumptions(history, False, "2026-01-20", None)["tax_rate"]
    assert rate["cases"]["base"]["source_type"] == "default"
    assert [row["end"] for row in rate["candidate_observations"]["accrual"]] == ["2023-12-31", "2024-12-31"]


CASH_FLOW = """CONSOLIDATED STATEMENTS OF CASH FLOWS
(amounts in millions)
52 Weeks Ended
December 31, 2025 | December 31, 2024 | December 31, 2023
CASH FLOWS FROM OPERATING ACTIVITIES
Net income | 500 | 450 | 400
Adjustments to reconcile net income to net cash provided by operating activities:
Depreciation and amortization | 50 | 50 | 50
Changes in operating assets and liabilities:
Merchandise inventories | (30) | (30) | (30)
Accounts payable | 15 | 15 | 15
Other operating assets and liabilities, net | (5) | (5) | (5)
Net cash provided by operating activities | 530 | 480 | 430
CASH FLOWS FROM INVESTING ACTIVITIES
"""


def test_working_capital_section_is_complete_and_reconciles():
    sections = structured.operating_capital_columns(CASH_FLOW)
    assert sections["2025-12-31"] == (30_000_000, 15_000_000, 5_000_000)
    reordered = CASH_FLOW.replace(
        "Merchandise inventories | (30) | (30) | (30)\nAccounts payable | 15 | 15 | 15",
        "Accounts payable | 15 | 15 | 15\nMerchandise inventories | (30) | (30) | (30)",
    )
    assert structured.operating_capital_columns(reordered.replace("millions", "thousands"))["2025-12-31"] == (
        30_000,
        15_000,
        5_000,
    )
    for broken in (
        CASH_FLOW.replace("Accounts payable | 15 | 15 | 15\n", ""),
        CASH_FLOW.replace(
            "Net cash provided by operating activities |",
            "Income taxes payable | 5 | 5 | 5\nNet cash provided by operating activities |",
        ),
        CASH_FLOW.replace("530", "540"),
    ):
        assert "2025-12-31" not in structured.operating_capital_columns(broken)


def test_costco_style_tax_conflicting_fiscal_starts_are_not_silently_ranked():
    tag = "IncomeTaxExpenseBenefit"
    rows = [
        dict(tag=tag, kind="fiscal_year", start=start, end="2025-08-31", days=days, val=21)
        for start, days in (("2024-09-02", 363), ("2024-09-03", 362))
    ]
    assert structured._Rows({"rows": rows}).one([tag], "fiscal_year", "2025-08-31") is None


def test_deere_style_same_period_segment_amount_does_not_replace_total():
    row = dict(tag="OperatingIncomeLoss", kind="fiscal_year", start="2024-10-28", end="2025-11-02", days=370, val=21)
    segment = dict(row, val=7, dimensions={"StatementBusinessSegmentsAxis": "de:FinancialServicesMember"})
    assert structured._Rows({"rows": [row, segment]}).one([row["tag"]], "fiscal_year", row["end"]) is None


def test_costco_style_interim_must_share_the_fiscal_opening():
    fiscal, interim = "2024-09-01", "2025-05-11"
    annual = dict(tag="Revenues", kind="fiscal_year", start="2023-09-04", end=fiscal, days=363, val=400)
    wanted = [("revenue", "fiscal_year", fiscal), ("revenue", "year_to_date", interim)]
    for start, expected in (("2024-09-02", 2), ("2024-09-03", 1)):
        partial = dict(annual, kind="part_year", start=start, end=interim, days=251, val=300)
        selected = structured._select_rows(
            structured._Rows({"rows": [annual, partial]}), wanted, [fiscal], interim, None
        )
        assert len(selected) == expected


def revenue(ident, start, end, value, *, basis="Revenues", filing="0000000001-26-000001", filed="2026-10-07"):
    return dict(
        id=ident,
        metric="revenue",
        period_start=start,
        period_end=end,
        period_type="fiscal_year",
        value=value,
        unit="USD",
        currency="USD",
        authority=dict(
            cik="1",
            metric="revenue",
            basis=f"us-gaap:{basis}",
            start=start,
            end=end,
            unit="USD",
            currency="USD",
            filed=filed,
            accession=filing,
            scale="units",
            value=value,
            source="fixture",
            passage="filed revenue",
        ),
    )


def growth(rows, as_of="2026-11-17"):
    company = {"cik": "1", "as_of": as_of}
    eligible = drivers.eligible(rows, company)
    return drivers.observations(eligible, "2026-08-30", False, company).get("revenue_growth", [])


def test_growth_uses_exact_same_filing_comparatives_when_primary_tag_changes():
    prior = revenue("a-prior", "2024-09-02", "2025-08-31", 275_235, filing="0000000001-25-000001", filed="2025-10-08")
    comparator = revenue(
        "b-comparative",
        "2024-09-02",
        "2025-08-31",
        275_235,
        basis="RevenueFromContractWithCustomerExcludingAssessedTax",
    )
    latest = revenue(
        "c-current", "2025-09-01", "2026-08-30", 303_154, basis="RevenueFromContractWithCustomerExcludingAssessedTax"
    )
    [point] = growth([prior, comparator, latest])
    assert point["value"] == pytest.approx(100 * (303_154 / 275_235 - 1))
    assert point["inputs"] == ["b-comparative", "c-current"]
    assert growth([prior, latest])[0]["inputs"] == ["a-prior", "c-current"]
    assert not growth([prior, comparator, latest], "2026-10-06")
    assert not growth([prior, {**comparator, "value": 275_236}, latest])
    with_late_comparative = [
        prior,
        {**comparator, "authority": {**comparator["authority"], "filed": "2026-11-18"}},
        latest,
    ]
    assert growth(with_late_comparative)[0]["inputs"] == ["a-prior", "c-current"]
    segment = {**comparator, "authority": {**comparator["authority"], "dimensions": {"segment": "division"}}}
    assert growth([prior, segment, latest])[0]["inputs"] == ["a-prior", "c-current"]
    assert growth(
        [prior, comparator, latest, revenue("d-division", "2024-09-02", "2025-08-31", 275_235, basis="SalesRevenueNet")]
    ) == [point]


def test_growth_normalizes_52_and_53_weeks_but_keeps_filed_amounts():
    rows = [
        revenue("52a", "2021-08-30", "2022-08-28", 226_954, filed="2025-10-08"),
        revenue("53", "2022-08-29", "2023-09-03", 242_290, filed="2025-10-08"),
        revenue("52b", "2023-09-04", "2024-09-01", 254_453, filed="2025-10-08"),
    ]
    first, second = growth(rows)
    assert first["value"] == pytest.approx(100 * ((242_290 / 53) / (226_954 / 52) - 1))
    assert second["value"] == pytest.approx(100 * ((254_453 / 52) / (242_290 / 53) - 1))
    assert second["inputs"] == ["53", "52b"]
    assert second["periods"] == [
        {"start": "2022-08-29", "end": "2023-09-03", "days": 371},
        {"start": "2023-09-04", "end": "2024-09-01", "days": 364},
    ]
    assert "per week" in second["formula"]
    assert [row["value"] for row in rows] == [226_954, 242_290, 254_453]


def test_growth_keeps_calendar_totals_across_leap_year_and_requires_contiguous_dates():
    last = revenue("leap", "2024-01-01", "2024-12-31", 110)
    [point] = growth([revenue("regular", "2023-01-01", "2023-12-31", 100), last])
    assert point["value"] == pytest.approx(10)
    assert "per week" not in point["formula"]
    assert not growth([revenue("gap", "2022-12-31", "2023-12-30", 100), last])


@pytest.mark.parametrize(
    ("basis", "values"),
    [
        pytest.param("Revenues", (2208, 2968, 3858, 4485), id="HEI"),
        pytest.param("RevenueFromContractWithCustomerExcludingAssessedTax", (915, 829, 823, 859), id="NTCT"),
        pytest.param("RevenueFromContractWithCustomerExcludingAssessedTax", (1317, 1488, 1698, 1911), id="BOOT"),
    ],
)
def test_growth_uses_the_scorecard_series_with_matching_verified_reader_totals(basis, values):
    from metis_lite.financial_factors import Facts

    rows = []
    for year, amount in zip(range(2022, 2026), values, strict=True):
        row = revenue(f"tag-{year}", f"{year}-01-01", f"{year}-12-31", amount, basis=basis)
        rows.extend((row, {**row, "id": f"reader-{year}", "authority": {**row["authority"], "basis": "revenue"}}))
    rows = [{**row, "unit": "USD", "currency": "USD"} for row in rows]
    facts = Facts(dict(cik=1, as_of="2026-11-17"), rows, [], {})
    booked = facts.comparable_revenue(facts.dates(4))
    expected = [row["id"] for row in booked]
    assert [r["inputs"] for r in growth(rows)] == [expected[i : i + 2] for i in range(3)]
