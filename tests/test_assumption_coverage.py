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
    assert "latest 2 years (ended 2023-12-31 and 2024-12-31)" in rate["reason"]


CASH_FLOW = """CONSOLIDATED STATEMENTS OF CASH FLOWS
(In millions)
Year Ended
December 31, 2025 | December 31, 2024 | December 31, 2023
Operating Activities:
Net income from continuing operations | $ 500 | $ 450 | $ 400
Adjustments to reconcile net income to net cash provided by operating activities:
Depreciation and amortization | 50 | 50 | 50
Changes in assets and liabilities:
Accounts receivable, net | 20 | (10) | —
Inventories | (30) | (30) | (30)
Trade accounts payable | 15 | 15 | 15
Net cash used by operating activities from discontinued operations | — | — | (5)
Net cash provided by operating activities | 555 | 475 | 430
Investing Activities:
"""
ACCESSION = "0000000001-26-000001"
CHANGES = {
    "IncreaseDecreaseInAccountsReceivable": -20e6,
    "IncreaseDecreaseInInventories": 30e6,
    "IncreaseDecreaseInAccountsPayableTrade": 15e6,
}


def test_operating_capital_blocks_end_at_the_printed_operating_cash_flow():
    (block,) = structured.operating_capital_blocks(CASH_FLOW)
    assert [cells for _, cells in block] == [[20, -10, 0], [-30, -30, -30], [15, 15, 15], [0, 0, -5], [555, 475, 430]]
    assert structured._changes(block, 555e6) == [-30e6, 15e6, 20e6]
    # A zero line is left out, and so is the discontinued-operations line printed below the changes.
    assert structured._changes(block, 430e6) == [-30e6, 15e6]
    assert structured._changes(block, 565e6) == []
    for heading in ("Changes in current assets and liabilities:", "Other changes in assets and liabilities, net:"):
        other = CASH_FLOW.replace("Changes in assets and liabilities:", heading)
        assert structured.operating_capital_blocks(other) == [block]
    assert structured.operating_capital_blocks(CASH_FLOW.replace("Changes in assets and liabilities:\n", "")) == []
    ragged = CASH_FLOW.replace("Inventories | (30) | (30) | (30)", "Inventories | (30) | (30)")
    assert structured._changes(structured.operating_capital_blocks(ragged)[0], 555e6) == []


def _cash_flow_run(tmp_path, changes, text=CASH_FLOW, **extra):
    source = "sources/sec/10-K_2026-02-01_item-8.txt"
    (tmp_path / source).parent.mkdir(parents=True)
    (tmp_path / source).write_text(text, encoding="utf-8")
    index = [{"id": source, "form": "10-K", "accession": ACCESSION}]
    (tmp_path / "sources/sec_index.json").write_text(structured.json.dumps(index), encoding="utf-8")
    facts = {"NetCashProvidedByUsedInOperatingActivities": 555e6, **changes, **extra}
    rows = [
        dict(tag=tag, kind="fiscal_year", start="2025-01-01", end="2025-12-31", days=364, val=val, unit="USD",
             accession=ACCESSION, filed="2026-02-01")
        for tag, val in facts.items()
    ]  # fmt: skip
    return structured._operating_capital_rows(
        tmp_path, structured._Rows({"rows": rows}), [("fiscal_year", "2025-12-31")]
    )


def test_interim_working_capital_reconciles_to_the_quarterly_statement(tmp_path):
    source = "sources/sec/10-Q_2025-10-30_part-i-item-1.txt"
    (tmp_path / source).parent.mkdir(parents=True)
    text = CASH_FLOW.replace("Year Ended\nDecember 31, 2025 | December 31, 2024 | December 31, 2023",
                             "Nine Months Ended\nSeptember 30, 2025 | September 30, 2024 | September 30, 2023")  # fmt: skip
    (tmp_path / source).write_text(text, encoding="utf-8")
    index = [{"id": source, "form": "10-Q", "accession": ACCESSION}]
    (tmp_path / "sources/sec_index.json").write_text(structured.json.dumps(index), encoding="utf-8")
    rows = [
        dict(tag=tag, kind="part_year", start="2025-01-01", end="2025-09-30", days=272, val=val, unit="USD",
             accession=ACCESSION, filed="2025-10-30")
        for tag, val in {"NetCashProvidedByUsedInOperatingActivities": 555e6, **CHANGES}.items()
    ]  # fmt: skip
    selected = structured._operating_capital_rows(
        tmp_path, structured._Rows({"rows": rows}), [("year_to_date", "2025-09-30")]
    )
    assert [(kind, row["tag"], row["components"]) for _, kind, row in selected] == [
        ("year_to_date", tag, 3) for tag in CHANGES
    ]


@pytest.mark.parametrize("case", ["spacers", "final-subtotal", "royalties", "fractional-millions"])
def test_working_capital_reconciles_to_the_exact_printed_cash_flow_column(tmp_path, case):
    text = CASH_FLOW
    changes = dict(CHANGES)
    cash = 555e6
    if case == "spacers":
        text = text.replace("liabilities:", "liabilities: | \u200b").replace(" | ", " | \u200b | ")
        text = text.replace("Trade accounts", "\u200b | \u200b\nTrade accounts")
    elif case == "final-subtotal":
        text = text.replace(
            "Net cash used by operating activities from discontinued operations | — | — | (5)",
            "Total adjustments | 55 | 25 | 30",
        )
    elif case == "royalties":
        text = text.replace("Trade accounts payable", "Contributor royalties payable")
        changes["IncreaseDecreaseInRoyaltiesPayable"] = changes.pop("IncreaseDecreaseInAccountsPayableTrade")
    else:
        text = text.replace("555", "1,500.1")
        cash = 1_500_100_000
    rows = _cash_flow_run(tmp_path, changes, text, NetCashProvidedByUsedInOperatingActivities=cash)
    assert {f["tag"]: f["val"] for _, _, f in rows} == changes


@pytest.mark.parametrize("caption", ["Total adjustments", "Net cash settlement", "Other adjustments"])
def test_an_intermediate_label_cannot_hide_an_unreconciled_change(tmp_path, caption):
    text = CASH_FLOW.replace("Net cash used", f"{caption} | 2 | 1 | 2\nOther assets | 4 | 5 | 6\nNet cash used")
    assert not _cash_flow_run(tmp_path, CHANGES, text)


def test_working_capital_uses_every_tagged_line_of_the_footed_statement(tmp_path):
    selected = _cash_flow_run(tmp_path, CHANGES)
    assert {(metric, kind) for metric, kind, _ in selected} == {("operating_capital_change", "fiscal_year")}
    assert {row["tag"]: (row["val"], row["components"]) for _, _, row in selected} == {
        tag: (val, 3) for tag, val in CHANGES.items()
    }


@pytest.mark.parametrize(
    "changes",
    [
        {k: v for k, v in CHANGES.items() if "Inventories" not in k},
        {**CHANGES, "IncreaseDecreaseInInventories": -30e6},
        {**CHANGES, "IncreaseDecreaseInOtherOperatingLiabilities": 4e6},
        {**CHANGES, "IncreaseDecreaseInOperatingCapital": 5e6},
    ],
    ids=["untagged-line", "wrong-direction", "line-absent-from-statement", "filed-subtotal"],
)
def test_working_capital_is_left_out_unless_tags_and_statement_agree(tmp_path, changes):
    assert _cash_flow_run(tmp_path, changes) == []


def test_working_capital_requires_the_statement_total_to_be_the_filed_cash_flow(tmp_path):
    assert _cash_flow_run(tmp_path, CHANGES, NetCashProvidedByUsedInOperatingActivities=475e6) == []


def test_working_capital_does_not_depend_on_how_the_statement_words_its_section_or_total(tmp_path):
    # Microsoft prints "Operations" and "Net cash from operations"; Pfizer prints a subtotal above its adjustments.
    text = CASH_FLOW.replace("Operating Activities:", "Operations").replace(
        "Net cash provided by operating", "Cash from"
    )
    text = text.replace("Adjustments to", "Net income before discontinued operations | 495 | 445 | 395\nAdjustments to")
    assert len(_cash_flow_run(tmp_path, CHANGES, text)) == 3


MICRON_STYLE = CASH_FLOW.replace("Changes in assets and liabilities:", "Change in operating assets and liabilities:")


def test_a_singular_change_in_heading_is_read(tmp_path):
    # Micron prints "Change in operating assets and liabilities:"
    assert structured.operating_capital_blocks(MICRON_STYLE) == structured.operating_capital_blocks(CASH_FLOW)
    assert len(_cash_flow_run(tmp_path, CHANGES, MICRON_STYLE)) == 3


def _with_other(amount):
    return CASH_FLOW.replace("Trade accounts payable | 15 | 15 | 15\n",
                             f"Trade accounts payable | 15 | 15 | 15\nOther | {amount} | 1 | 1\n").replace(
        "| 555 |", f"| {555 + amount} |")  # fmt: skip


def test_an_other_line_printed_with_the_changes_counts_when_its_fact_matches(tmp_path):
    cash = {"NetCashProvidedByUsedInOperatingActivities": 559e6}
    selected = _cash_flow_run(tmp_path, CHANGES, _with_other(4), OtherOperatingActivitiesCashFlowStatement=4e6, **cash)
    tags = {row["tag"]: row["components"] for _, _, row in selected}
    assert tags == {**dict.fromkeys(CHANGES, 4), "OtherOperatingActivitiesCashFlowStatement": 4}
    assert (
        drivers._capital_effect({"value": 4e6, "authority": {"basis": "OtherOperatingActivitiesCashFlowStatement"}})
        == 4e6
    )


@pytest.mark.parametrize("amount, fact", [(4, None), (4, 5e6), (40, 40e6)], ids=["no-fact", "wrong-fact", "too-large"])
def test_an_other_line_is_left_out_unless_it_is_a_small_matching_residual(tmp_path, amount, fact):
    extra = {"OtherOperatingActivitiesCashFlowStatement": fact} if fact else {}
    cash = {"NetCashProvidedByUsedInOperatingActivities": (555 + amount) * 1e6}
    assert _cash_flow_run(tmp_path, CHANGES, _with_other(amount), **extra, **cash) == []


def test_an_other_non_cash_adjustment_is_not_a_working_capital_change(tmp_path):
    # Most filers print "Other" among the non-cash adjustments, above the changes heading: it stays out.
    text = CASH_FLOW.replace("Depreciation and amortization | 50 | 50 | 50\n",
                             "Depreciation and amortization | 50 | 50 | 50\nOther | 4 | 1 | 1\n")  # fmt: skip
    selected = _cash_flow_run(tmp_path, CHANGES, text, OtherOperatingActivitiesCashFlowStatement=4e6)
    assert {row["tag"] for _, _, row in selected} == set(CHANGES)


def test_other_above_changes_must_not_match_a_different_line_of_the_same_amount(tmp_path):
    text = (
        _with_other(4)
        .replace("Other | 4", "Lease recovery | 4")
        .replace("Changes in assets", "Other | 4 | 1 | 1\nChanges in assets")
    )
    cash = {"NetCashProvidedByUsedInOperatingActivities": 559e6}
    assert not _cash_flow_run(tmp_path, CHANGES, text, OtherOperatingActivitiesCashFlowStatement=4e6, **cash)


def test_an_intermediate_amount_cannot_impersonate_the_operating_cash_total(tmp_path):
    # A change happens to equal the cash flow fact, but the printed subtotal contradicts it.
    text = CASH_FLOW.replace("Net cash used by", "Advances | 555 | 4 | 2\nNet cash used by").replace(
        "activities | 555", "activities | 998"
    )
    assert not _cash_flow_run(tmp_path, CHANGES, text)


def _reinvestment(changes, components=3, *, derived=False):
    figures = []
    for year in (2023, 2024, 2025):
        flows = dict(revenue=1000, operating_income=200, capital_expenditures=80, depreciation_amortization=50,
                     pretax_income=190, income_tax_expense=38)  # fmt: skip
        figures += [annual(metric, value, year) for metric, value in flows.items()]
        if derived:  # Operating income worked out by code has a derivation in place of a filed authority.
            income = next(row for row in figures[::-1] if row["metric"] == "operating_income")
            income.update(period_start=income.pop("authority")["start"], unit="USD")
        figures += [
            {**annual("operating_capital_change", value / 1e6, year, basis=f"us-gaap:{tag}"), "id": f"{tag}-{year}",
             "components": components}
            for tag, value in changes.items()
        ]  # fmt: skip
    return drivers.observations(figures, "2025-12-31", False).get("new_capital", [])


def test_reinvestment_counts_asset_increases_less_liability_increases():
    observed = _reinvestment(CHANGES)
    # Receivables fell 20 and payables rose 15, both releasing cash; inventories absorbed 30.
    assert [row["value"] for row in observed] == [80 - 50 - 20 + 30 - 15] * 3
    assert "IncreaseDecreaseInInventories-2025" in observed[-1]["inputs"]
    assert "increases in operating assets less increases in operating liabilities" in observed[-1]["formula"]
    assert [row["value"] for row in _reinvestment(CHANGES, derived=True)] == [row["value"] for row in observed]


def test_a_year_of_net_capital_release_counts_as_no_reinvestment():
    # Depreciation of 50 and 65 of released operating capital exceed capital spending of 80.
    observed = _reinvestment({**CHANGES, "IncreaseDecreaseInAccountsReceivable": -80e6})
    assert [row["value"] for row in observed] == [0.0] * 3
    assert "not below zero" in observed[-1]["formula"]


def test_valuation_opens_from_operating_income_worked_out_by_code():
    sales, profit = annual("revenue", 1000, 2025), annual("operating_income", 200, 2025)
    assert scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31")["margin"] == 0.2
    profit.update(period_start=profit.pop("authority")["start"], unit="USD")
    start = scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31")
    assert start["margin"] == 0.2 and start["inputs"] == ["revenue-2025", "operating_income-2025"]
    profit["period_start"] = "2025-01-02"
    assert scenario_model._start_general([sales, profit], "2025-12-31", "2025-12-31") is None


def test_reinvestment_is_unobserved_when_a_working_capital_line_is_missing_or_unknown():
    assert _reinvestment(CHANGES, components=4) == []
    assert _reinvestment({**CHANGES, "IncreaseDecreaseInUnrecognizedThing": 1}, components=4) == []
    assert _reinvestment({}) == []
    unfiled = annual("operating_capital_change", 1, 2025)
    assert (
        drivers._operating_capital({"operating_capital_change": [{**unfiled, "authority": None}]}, "2025-01-01") == []
    )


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


def test_the_other_residual_binds_to_its_filed_line_as_an_operating_capital_change():
    from metis_lite import binding, xbrl_facts
    from metis_lite.filing_types import row_authority

    def authority(tag, val):
        row = dict(tag=tag, start="2025-01-01", end="2025-12-31", val=val, unit="USD", issuer="1", filed="2026-02-01",
                   accession=ACCESSION, form="10-K", kind="fiscal_year")  # fmt: skip
        row["value"], row["scale"] = xbrl_facts.value_text(val, "USD")
        row["line"] = xbrl_facts._line("Other", "us-gaap:" + tag, row, f"10-K filed 2026-02-01 {ACCESSION}")
        return row_authority(row, "operating_capital_change", structured.SOURCE_ID)

    source = {"structured": True}
    residual = authority("OtherOperatingActivitiesCashFlowStatement", 4e6)
    assert binding._printed_value_matches(residual, source, "operating_capital_change", "fiscal_year", 4e6)
    unrelated = authority("OtherNoncashIncomeExpense", 4e6)
    assert not binding._printed_value_matches(unrelated, source, "operating_capital_change", "fiscal_year", 4e6)
