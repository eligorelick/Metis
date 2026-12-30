import pytest

from metis_lite import scenario_drivers as drivers
from metis_lite import scenario_model, structured


def annual(metric, value, year, *, start=None, basis=None):
    return {
        "id": f"{metric}-{year}",
        "metric": metric,
        "value": value,
        "period_type": "fiscal_year",
        "period_end": f"{year}-12-31",
        "authority": {"start": start or f"{year}-01-01", "basis": basis or metric, "unit": "USD"},
    }


def test_filed_total_revenue_and_its_sales_component_do_not_conflict_in_model_inputs():
    sales = dict(
        annual("revenue", 950, 2025, basis="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"),
        id="sec_data.primary_sales",
    )
    total = dict(annual("revenue", 1000, 2025, basis="us-gaap:Revenues"), id="sec_data.primary_total")
    rows = [sales, total] + [
        annual(metric, value, 2025)
        for metric, value in dict(
            operating_income=200,
            pretax_income=180,
            income_tax_expense=36,
            capital_expenditures=55,
            depreciation_amortization=35,
            working_capital_investment=4,
        ).items()
    ]
    end = "2025-12-31"
    assert drivers.at(rows, "revenue", end, "fiscal_year") == total
    history = drivers.observations(rows, end, False)
    assert history["operating_margin"][0]["value"] == 20
    assert history["operating_margin"][0]["inputs"] == [total["id"], "operating_income-2025"]
    assert history["tax_rate"][0]["value"] == 20
    assert history["new_capital"][0]["value"] == 24

    rows.append(dict(total, id="sec_data.primary_conflicting_total", value=1100))
    assert drivers.at(rows, "revenue", end, "fiscal_year") is None
    assert not drivers.observations(rows, end, False)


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
    assert rate["cases"]["base"]["source_type"] == "company" and rate["base"] == 21  # the two clean years only
    assert "latest 2 usable years (ended 2023-12-31 and 2024-12-31)" in rate["reason"]


def _reinvestment(change, *, spending=80, derived=()):
    figures = []
    for year in (2023, 2024, 2025):
        flows = dict(revenue=1000, operating_income=200, capital_expenditures=spending, depreciation_amortization=50,
                     pretax_income=190, income_tax_expense=38, working_capital_investment=change)  # fmt: skip
        figures += [annual(metric, value, year) for metric, value in flows.items() if value is not None]
        for row in figures[-len(flows) :]:  # A figure worked out by code has a derivation, not a filed authority.
            if row["metric"] in derived and "authority" in row:
                row.update(period_start=row.pop("authority")["start"], unit="USD")
    return drivers.observations(figures, "2025-12-31", False).get("new_capital", [])


def test_reinvestment_is_spending_above_depreciation_plus_the_capital_tied_up():
    observed = _reinvestment(-5)
    assert [row["value"] for row in observed] == [80 - 50 - 5] * 3
    assert "working_capital_investment-2025" in observed[-1]["inputs"]
    worked_out = ("operating_income", "pretax_income", "depreciation_amortization", "working_capital_investment")
    assert _reinvestment(-5, derived=worked_out) == observed


def test_a_year_of_net_capital_release_counts_as_no_reinvestment():
    # Depreciation of 50 and 65 of released operating capital exceed capital spending of 80.
    observed = _reinvestment(-65)
    assert [row["value"] for row in observed] == [0.0] * 3
    assert "not below zero" in observed[-1]["formula"]


def test_reinvestment_is_unobserved_without_the_change_in_operating_capital():
    assert _reinvestment(None) == _reinvestment(-5, spending=None) == []


def test_valuation_opens_from_operating_income_worked_out_by_code():
    sales, profit = annual("revenue", 1000, 2025), annual("operating_income", 200, 2025)
    assert scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31")["margin"] == 0.2
    profit.update(period_start=profit.pop("authority")["start"], unit="USD")
    start = scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31")
    assert start["margin"] == 0.2 and start["inputs"] == ["revenue-2025", "operating_income-2025"]
    profit["period_start"] = "2025-01-02"
    assert scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31") is None


def test_costco_style_tax_conflicting_fiscal_starts_are_not_silently_ranked():
    tag = "IncomeTaxExpenseBenefit"
    rows = [
        dict(tag=tag, kind="fiscal_year", start=start, end="2025-08-31", days=days, val=21)
        for start, days in (("2024-09-02", 363), ("2024-09-03", 362))
    ]
    assert structured._Rows({"rows": rows}).one([tag], "fiscal_year", "2025-08-31") is None


def test_amazon_style_rounded_repeat_of_a_tax_fact_keeps_the_exact_amount():
    # Amazon's 2025 10-K tags cash taxes of $11,179 million in the statement and "$11.2 billion" in the text.
    exact = dict(tag="IncomeTaxesPaidNet", kind="fiscal_year", start="2023-01-01", end="2023-12-31", days=364,
                 val=11_179e6, decimals="-6", filed="2026-02-06")  # fmt: skip
    rounded = dict(exact, val=11_200e6, decimals="-8")
    rows = structured._Rows({"rows": [rounded, exact]})
    assert rows.one([exact["tag"]], "fiscal_year", exact["end"]) == exact
    other = dict(exact, val=11_500e6)  # beyond the stated precision, so the filing conflicts with itself
    assert structured._Rows({"rows": [rounded, exact, other]}).one([exact["tag"]], "fiscal_year", "2023-12-31") is None


def test_deere_style_same_period_segment_amount_does_not_replace_total():
    row = dict(tag="OperatingIncomeLoss", kind="fiscal_year", start="2024-10-28", end="2025-11-02", days=370, val=21)
    segment = dict(row, val=7, dimensions={"StatementBusinessSegmentsAxis": "de:FinancialServicesMember"})
    assert structured._Rows({"rows": [row, segment]}).one([row["tag"]], "fiscal_year", row["end"]) is None


@pytest.mark.parametrize(
    "interim,days,expected_rows",
    [("2025-05-11", 251, 2), ("2025-08-17", 349, 1)],  # 350 inclusive days fall in the fiscal-year window.
)
def test_interim_starts_at_the_fiscal_opening_and_stays_below_a_full_year(interim, days, expected_rows):
    fiscal = "2024-09-01"
    annual = dict(tag="Revenues", kind="fiscal_year", start="2023-09-04", end=fiscal, days=363, val=400)
    wanted = [("revenue", "fiscal_year", fiscal), ("revenue", "year_to_date", interim)]
    for start, expected in (("2024-09-02", expected_rows), ("2024-09-03", 1)):
        partial = dict(annual, kind="part_year", start=start, end=interim, days=days, val=300)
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
    assert (second["start"], second["end"]) == ("2022-08-29", "2024-09-01")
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
