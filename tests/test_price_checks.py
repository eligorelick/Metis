"""Repricing checks use the verified model, dated common-share price and full precision."""

from copy import deepcopy

import pytest

from metis_lite import report, report_presentation, report_valuation, scenario_model, valuation
from metis_lite.assumptions import LONG_RUN, REINVESTMENT

DISCOUNT_DATE = "2025-09-30"
CLOSE_DATE = "2025-11-14"


def model(*, bank=False, bridge=-15.0, initial=-10.0, sales=None):
    periods, fraction = scenario_model.fiscal_periods(DISCOUNT_DATE, "2024-12-31", [])
    start = dict(period="trailing year", margin=0.13, end=DISCOUNT_DATE)
    start.update(sales or dict(inputs=["start"], revenue=100.0, revenue_ytd=68.0))
    if bank:
        start = dict(period="common book", inputs=["book"], value=90.0)
        drivers = dict(
            starting_roe=8.0, return_on_equity=12.0, payout_rate=55.0, cost_of_equity=10.0, long_term_growth=3.0
        )
    else:
        drivers = dict(revenue_growth=5.0, terminal_growth=3.0, operating_margin=12.0, tax_rate=20.0, discount_rate=9.0)
        drivers.update({REINVESTMENT: 35.0, LONG_RUN: 40.0})
    shares = dict(value=10.0, period_end=DISCOUNT_DATE, inputs=["shares"])
    opening = scenario_model.OpeningModel(bank, periods, fraction, shares, start, {"value": bridge})
    cases = {"base": scenario_model._run_case(opening, drivers)}
    if not bank:
        cases["lower"] = scenario_model._run_case(
            opening, dict(drivers, revenue_growth=initial, terminal_growth=initial)
        )
    return dict(
        ticker="EX",
        currency="USD",
        share_basis="EX:common",
        valuation_date=DISCOUNT_DATE,
        knowledge_cutoff=CLOSE_DATE,
        fiscal_anchor="2024-12-31",
        starting_state=start,
        shares=shares,
        method="residual income" if bank else "discounted cash flow to the firm",
        scenarios=cases,
        assumptions={},
        calcs=[],
        **({} if bank else {"equity_bridge": opening.bridge}),
    )


def quote(price, day=CLOSE_DATE):
    return dict(
        date=day,
        price=price,
        ticker="EX",
        share_basis="EX:common",
        currency="USD",
        instrument="XNYS:EX",
        basis="as_traded_close",
        security_type="common_share",
        source="Dated tape",
        equivalence_source="Issuer listing",
        as_of=day,
    )


def implied(val, close):
    """Solve the driver the report shows and return only the match."""
    return scenario_model.price_match(val, close, *scenario_model.price_driver(val["scenarios"]["base"]))[0]


def evidence():
    return {key: {} for key in ("calc:value_per_share_base", "calc:value_per_share_lower", "calc:fiscal_close_price")}


@pytest.mark.parametrize(("bank", "target"), [(False, -24.5), (False, 0.0), (False, 33.12), (True, 17.75)])
def test_implied_driver_reproduces_a_dated_stub_price_without_mutating_the_model(bank, target):
    val = model(bank=bank)
    saved = deepcopy(val)
    drivers = val["scenarios"]["base"]["drivers"]
    fraction = 92 / 365
    if bank:
        rows = valuation.bank_rows(90, dict(drivers, return_on_equity=target), fraction)
        total = 90 + sum(valuation.present_value(rows, 10, 3, "residual_income"))
    else:
        rows = valuation.dcf_rows(100, 0.13, dict(drivers, revenue_growth=target), fraction, revenue_ytd=68)
        total = sum(valuation.present_value(rows, 9, 3, "fcff")) - 15
    assert total > 0
    assert implied(val, total / 10) == pytest.approx(target, abs=1e-8)
    assert val == saved


@pytest.mark.parametrize("price", [0, -1, float("inf"), float("nan"), 1e12])
def test_an_unusable_or_unreachable_price_has_no_implied_driver(price):
    assert implied(model(), price) is None


def test_ambiguous_price_has_no_single_implied_driver(monkeypatch):
    def two_solutions(val, case, **changes):
        return 1 + changes["revenue_growth"] ** 2

    monkeypatch.setattr(scenario_model, "case_price", two_solutions)
    match, relation = scenario_model.price_match(model(), 5, "revenue_growth", -30.0, 60.0)
    assert match is None and relation == "matched by no single value"


def test_solver_rejects_discontinuities_and_accepts_endpoints():
    assert valuation.solve(lambda x: 1 if x > 0 else -1, -1, 1) is None
    assert valuation.solve(lambda x: float("nan"), -1, 1) is None
    assert valuation.solve(lambda x: -x, 0, 1) == 0
    assert valuation.solve(lambda x: x - 1, 0, 1) == 1


def comparison(bank=False, latest_day=CLOSE_DATE):
    val = model(bank=bank)
    price = val["scenarios"]["base"]["per_share"]
    old = quote(price, DISCOUNT_DATE)
    val["market_rate"] = {"treasury": {"rate": 5.0}}
    scenario_model.add_market_cross_checks(val, old, [])
    recent = quote(price if latest_day == DISCOUNT_DATE else 1.4 * price, latest_day)
    grade = dict(status="graded", inputs=[{"price": recent}], price_date=latest_day)
    return val, grade


@pytest.mark.parametrize("bank", [False, True])
def test_price_comparison_uses_the_grade_close_and_dates_each_solution(bank):
    val, grade = comparison(bank)
    ev = evidence()
    key = "return_on_equity" if bank else "revenue_growth"
    ev["calc:implied_" + key] = val["calcs"][-1]
    page = report_valuation.market_block(val, grade, ev)
    assert DISCOUNT_DATE in page and CLOSE_DATE in page
    assert "Valuation grade" in page and "Model inputs" in page
    assert ("annualized" in page) != bank
    assert ("return on common equity" in page) == bank
    assert "consensus" in page and "closing price assumes" not in page
    price = grade["inputs"][0]["price"]["price"]
    assert ev["market:valuation_close"]["display"] == f"${price:.2f}"
    record = ev["calc:grade_implied"]
    assert set(record["inputs"]) == {"calc:value_per_share_base", "market:valuation_close"}
    assert scenario_model.case_price(val, "base", **{key: record["value"]}) == pytest.approx(price)
    assert record["value"] != pytest.approx(val["calcs"][-1]["value"])
    assert f'data-c="calc:implied_{key}"' in page


def test_price_comparison_discloses_an_earlier_discount_anchor_on_unaligned_financials():
    val, grade = comparison()
    val["discount_anchor"] = "2024-12-31"
    grade["value"] = 1.4
    cover = report._cover_data({"status": "withheld", "market": {"valuation": grade}}, val)
    for html in (cover, report_valuation.market_block(val, grade, evidence())):
        assert "2024-12-31" in html and DISCOUNT_DATE in html
        assert "discount" in html.lower()


def test_the_full_fiscal_year_adds_only_reported_ytd_sales_to_the_forecast_stub():
    val, figures, refs = nine_month_sales(68)
    html = report_presentation._annual_forecast(val, {}, {}, refs, figures)
    first = val["scenarios"]["base"]["rows"][0]
    end = first["end"]
    assert "full fiscal year" in html and "already reported" in html and end in html
    total = refs[f"forecast:full_year_revenue:{end}"]
    assert total["value"] == pytest.approx(68 + first["revenue"])
    assert total["value"] == pytest.approx(93 * 1.05 ** (92 / 365))
    assert f"forecast:revenue:{end}" in total["inputs"] and "68" in total["formula"]
    assert "reinvestment" in refs[f"forecast:fcff:{end}"]["formula"]
    assert "full fiscal year" not in report_presentation._annual_forecast(val, {}, {}, {}, figures)
    del val["starting_state"]["revenue_ytd"]
    assert "full fiscal year" not in report_presentation._annual_forecast(val, {}, {}, refs, figures)


def nine_month_sales(current=82.5):
    history = [
        ("prior", "year_to_date", "2024-01-01", "2024-09-30", 75),
        ("annual", "fiscal_year", "2024-01-01", "2024-12-31", 100),
        ("current", "year_to_date", "2025-01-01", DISCOUNT_DATE, current),
    ]
    figures = [
        dict(
            id=ref,
            metric="revenue",
            period_type=kind,
            period_start=start,
            period_end=end,
            value=value,
            currency="USD",
            unit="USD",
            definition="Revenues",
            issuer="123",
        )
        for ref, kind, start, end, value in history
    ]
    val = model(sales=dict(inputs=["annual", "current", "prior"], revenue_ytd=current, revenue=current + 25))
    return val, figures, {**evidence(), **{f["id"]: {} for f in figures}}


@pytest.mark.parametrize(("current", "rate"), [(82.5, 10), (75, 0), (120, 20), (30, -20)])
def test_final_quarter_sales_check_uses_last_years_same_quarter_and_the_existing_growth_cap(current, rate):
    val, figures, ev = nine_month_sales(current)
    before = deepcopy(val)
    html = report_presentation.analyst_tables(val, figures, [], ev)
    check = ev["forecast:seasonal_sales"]
    assert set(check["inputs"]) == {"current", "prior", "annual"}
    end = val["scenarios"]["base"]["rows"][0]["end"]
    assert ev[f"forecast:full_year_revenue:{end}"]["value"] == pytest.approx((current + 25) * 1.05 ** (92 / 365))
    assert check["value"] == pytest.approx(current + 25 * (1 + rate / 100))
    full = ev[f"forecast:full_year_revenue:{end}"]
    assert set(full["inputs"]) == {"current", f"forecast:revenue:{end}"}
    assert f'data-c="current">{report_presentation.amount(current, "USD")}</span> already reported' in html
    assert "final quarter" in html and "±20%" in html
    assert "2024-09-30" in check["formula"] and "2025-09-30" in check["formula"]
    assert val == before


@pytest.mark.parametrize(
    "bad", ["missing", "mismatch", "nonpositive", "stub", "ambiguous", "stale", "other", "half", "without_model"]
)
def test_seasonal_check_requires_positive_aligned_and_bound_filing_periods(bad):
    val, figures, ev = nine_month_sales()
    if bad == "missing":
        del ev["prior"]
    elif bad == "mismatch":
        figures[0]["issuer"] = "456"
    elif bad == "nonpositive":
        figures[0]["value"] = 0
    elif bad == "stub":
        val["scenarios"]["base"]["rows"][0]["end"] = "2026-01-10"
    elif bad == "ambiguous":
        figures[0]["confidence_blocker"] = True
    elif bad == "stale":
        val["starting_state"]["revenue_ytd"] = 50
    elif bad == "other":
        figures[0]["id"] = "another_filing"
        ev["another_filing"] = {}
    elif bad == "half":
        for f in (figures[0], figures[2]):
            f["period_end"] = f["period_end"][:4] + "-06-30"
        val["starting_state"]["end"] = "2025-06-30"
    else:
        del ev["calc:value_per_share_base"]
    report_presentation.analyst_tables(val, figures, [], ev)
    assert "forecast:seasonal_sales" not in ev


@pytest.mark.parametrize(
    ("prior_start", "prior_end", "last", "start", "end", "close", "old", "current"),
    [
        ("2021-09-26", "2022-06-25", "2022-09-24", "2022-09-25", "2023-07-01", "2023-09-30", 390, 400),
        ("2022-09-25", "2023-07-01", "2023-09-30", "2023-10-01", "2024-06-29", "2024-09-28", 400, 390),
        ("2023-10-01", "2024-06-29", "2024-09-28", "2024-09-29", "2025-06-28", "2025-09-27", 390, 390),
    ],
)
def test_seasonal_check_omits_an_extra_week_before_the_last_quarter(
    prior_start, prior_end, last, start, end, close, old, current
):
    val, figures, refs = nine_month_sales()
    figures[0].update(period_start=prior_start, period_end=prior_end, value=old)
    figures[1].update(period_start=prior_start, period_end=last, value=old + 130)
    figures[2].update(period_start=start, period_end=end, value=current)
    val["starting_state"].update(end=end, revenue_ytd=current, revenue=current + 130)
    first = val["scenarios"]["base"]["rows"][0]
    first.update(end=close, revenue=130)
    report_presentation.analyst_tables(val, figures, [], refs)
    assert refs[f"forecast:full_year_revenue:{close}"]["value"] == current + 130
    if old == current:
        assert refs["forecast:seasonal_sales"]["value"] == 520
    else:
        assert "forecast:seasonal_sales" not in refs


def test_legacy_opening_without_filing_inputs_still_renders_the_verified_forecast():
    val, figures, refs = nine_month_sales()
    del val["starting_state"]["inputs"]
    html = report_presentation.analyst_tables(val, figures, [], refs)
    assert "Base-case forecast" in html
    assert "full fiscal year" not in html and "forecast:seasonal_sales" not in refs


def test_the_annual_table_identifies_an_annualized_bank_return_during_a_stub():
    refs = evidence()
    html = report_presentation._annual_forecast(model(bank=True), {}, {}, refs)
    assert "Return on opening equity (annualized)" in html
    assert "full fiscal year" not in html
    assert "capital charge" in refs["forecast:residual_income:2025-12-31"]["formula"]


def test_report_says_the_code_worked_out_the_assumptions():
    from metis_lite.assumptions import parameter

    val = model()
    val["assumptions"] = {
        "sales": parameter("sales", (2, 4, 5), "company", "Three comparable years", DISCOUNT_DATE, []),
        "rate": parameter("rate", (10, 10, 10), "market", "Dated rate", DISCOUNT_DATE, []),
    }
    ev = report._panel_evidence([], {}, {}, [], val)
    assert ev["assumption:sales"]["reason"] == "Three comparable years"
    assert "Assumption (worked out by code)" in report.JS and "valuation agent" not in report.JS


def test_the_historical_price_reuses_the_verified_solution(monkeypatch):
    val, grade = comparison()
    ev = evidence()
    ev["calc:implied_revenue_growth"] = val["calcs"][-1]
    real = scenario_model.price_match

    def check(model, price, *tested):
        assert price == grade["inputs"][0]["price"]["price"]
        return real(model, price, *tested)

    monkeypatch.setattr(scenario_model, "price_match", check)
    assert 'data-c="calc:implied_revenue_growth"' in report_valuation.market_block(val, grade, ev)


def test_duplicate_close_is_shown_once_and_missing_history_does_not_block_the_grade_price():
    val, grade = comparison(latest_day=DISCOUNT_DATE)
    ev = evidence()
    assert "Valuation grade" in report_valuation.market_block(val, grade, ev)
    assert "calc:grade_implied" in ev and "calc:model_implied" not in ev


@pytest.mark.parametrize(
    ("growth", "expected"),
    [(-24.0, "outside"), (22.5, "outside"), (8.0, ""), (72.0, "above every value from -30% to 60%")],
)
def test_price_comparison_labels_extrapolation_and_does_not_invent_a_solution(growth, expected):
    val, grade = comparison()
    grade["inputs"][0]["price"]["price"] = scenario_model.case_price(val, "base", revenue_growth=growth)
    ev = evidence()
    page = report_valuation.market_block(val, grade, ev)
    assert expected in page
    assert ("outside" in page) == (expected == "outside")
    assert ("calc:grade_implied" in ev) == (growth <= 60)
    assert "assumes wider margins" not in page


def base_payments_worth(val, bank, rate, growth):
    """The value per share of the base case's saved payments at another yearly return."""
    base, r = val["scenarios"]["base"], 1 + rate / 100
    *years, after = base["rows"]
    if bank:
        owned = [(row["common_distributions"], row["time"]) for row in years]
        later, last, claims = after["common_distributions"], years[-1]["time"], 0
    else:
        owned = [(row["fcff"], row["time"] - row["duration"] / 2) for row in years]
        later, last, claims = after["fcff"], years[-1]["time"] - 0.5, val["equity_bridge"]["value"]
    worth = sum(paid / r**time for paid, time in owned) + later / (r - 1 - growth / 100) / r**last
    return (worth + claims) / val["shares"]["value"]


@pytest.mark.parametrize("bank", [False, True])
@pytest.mark.parametrize(
    ("rate", "expected"),
    [(12.0, ""), (4.5, "assumes more than the base case"), (3.9, "above every value"), (55.0, "below every value")],
)
def test_the_required_return_stands_beside_the_one_the_price_implies(bank, rate, expected):
    # A bank's own payments stay those of the base case, whose returns end at the cost of equity the model requires.
    val, grade = comparison(bank)
    growth, required = ("long_term_growth", 10) if bank else ("terminal_growth", 9)
    drivers = val["scenarios"]["base"]["drivers"]
    assert base_payments_worth(val, bank, required, drivers[growth]) == pytest.approx(
        val["scenarios"]["base"]["per_share"]
    )
    # Within one point of 3% long-run growth no value exists, so ask for more than the 4% value.
    price = base_payments_worth(val, bank, max(rate, 4.0), drivers[growth]) * (2 if rate < 4 else 1)
    grade["inputs"][0]["price"]["price"] = price
    ev = evidence()
    page = report_valuation.market_block(val, grade, ev)
    assert f"The model requires {required}.0%" in page and expected in page
    assert ("on the shares" in page) == bank and ("on the whole business" in page) != bank
    if 4 <= rate <= 50:
        assert ev["calc:grade_return"]["value"] == pytest.approx(rate) and f"{rate:.1f}%" in page
    else:
        assert "calc:grade_return" not in ev
    assert ("more than the base case" in page) == (rate < 5)


def test_unbound_or_withheld_data_never_yield_a_price_test():
    val, grade = comparison()
    ev = evidence()
    assert report_valuation.market_block(dict(val, scenarios={}), grade, ev) == ""
    assert report_valuation.market_block(val, dict(grade, status="unavailable"), ev) == ""
    assert report_valuation.market_block(val, grade, {}) == ""
    for field, bad in [("ticker", "WRONG"), ("currency", "EUR"), ("date", "2026-01-01"), ("share_basis", "other")]:
        invalid = deepcopy(grade)
        invalid["inputs"][0]["price"][field] = bad
        assert "Valuation grade" not in report_valuation.market_block(val, invalid, ev)
        assert "calc:grade_implied" not in ev


def test_operating_cases_show_terminal_dependence_and_isolate_one_change_at_a_time():
    val = model(bridge=-55)
    before = deepcopy(val)
    ev = evidence()
    page = report_presentation.case_block(val, ev)
    assert "after the forecast" in page and "cost of capital" in page
    assert "zero by the tenth year" in page
    assert "probabilities" in page
    base, bear = (val["scenarios"][name] for name in ("base", "lower"))
    assert bear["per_share"] == 0
    assert ev["calc:terminal_share_base"]["value"] == pytest.approx(
        100 * base["pv_terminal"] / base["enterprise_value"]
    )
    # Removing excess returns makes terminal value equal to next year's NOPAT / WACC.
    terminal = base["rows"][-1]["revenue"] * 0.12 * 0.8 / 0.09 / 1.09 ** (9 + 92 / 365 - 0.5)
    check = ev["calc:competitive_base"]
    assert check["value"] == pytest.approx((base["pv_cash_flows"] + terminal - 55) / 10)
    assert "calc:value_per_share_base" in check["inputs"]
    recovery = ev["calc:stable_lower"]
    assert recovery["value"] == pytest.approx(scenario_model.case_price(val, "lower", terminal_growth=0))
    assert "calc:value_per_share_lower" in recovery["inputs"]
    assert recovery["value"] > 0
    assert val == before


def test_a_share_above_all_of_the_operating_value_is_said_in_words():
    val, ev = model(bridge=-55), evidence()
    row = val["scenarios"]["base"]
    row.update(pv_terminal=2769.6, pv_cash_flows=-2669.6, enterprise_value=100.0)
    page = report_presentation.case_block(val, ev)
    assert "2769.6%" not in page and "calc:terminal_share_base" not in ev
    assert "All of the operating value comes from cash flows after the forecast" in page


@pytest.mark.parametrize(
    ("close", "expected"),
    [
        (100.25, "$0.136 above"),
        (100.127561719, "$0.014 above"),
        (100.115, "less than $0.01 above"),
        (100.11, "less than $0.01 below"),
    ],
)
def test_display_rounding_does_not_change_the_side_of_the_grade_boundary(close, expected):
    info = dict(price={"price": close}, bear=0, per_share=34, bull=100.113561719)
    assert expected in report_presentation._case_comparison(info)


def test_diagnostics_do_not_claim_an_operating_sensitivity_for_banks_missing_evidence_or_flat_sales():
    for val, ev in [(model(bank=True), evidence()), (model(), {}), (model(initial=0), evidence())]:
        page = report_presentation.case_block(val, ev)
        assert "zero by the tenth year" not in page
        assert "calc:stable_lower" not in ev
        if "equity_bridge" not in val:
            assert "calc:terminal_share_base" not in ev and "calc:competitive_base" not in ev
