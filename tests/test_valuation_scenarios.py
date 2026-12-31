from itertools import pairwise
from pathlib import Path

import pytest

from metis_lite import agents, pipeline, scenario_drivers, scenario_model, scorecard, writer, xbrl_facts
from metis_lite.assumptions import DRIVERS, LONG_RUN, REINVESTMENT, SCENARIOS, parameter
from metis_lite.figures import fmt
from metis_lite.financial_history import dated_balance
from metis_lite.scenario_records import DriverEvidence
from metis_lite.valuation import bank_rows, dcf_rows, present_value


def test_dated_balance_requires_a_current_filed_bound():
    dates = "2025-12-31", "2026-03-31", "2026-06-30"
    rows = [
        dict(
            id=day,
            metric="statement_cash",
            period_end=day,
            period_type="balance_sheet_date",
            confidence="Standard",
            currency="USD",
            unit="USD",
            value=value,
            authority=dict(cik="123", accession=day, unit="USD"),
        )
        for day, value in zip(dates, (100, 105, 110), strict=True)
    ]
    end = "2026-09-30"
    assert dated_balance(rows, "cash", "cash and current liquid investments", end)["state"] == "unresolved"
    rows.append(
        {
            **rows[-1],
            "id": "face",
            "period_end": end,
            "metric": "total_assets",
            "context": "[Cash and current liquid investments upper bound 115 USD: filed carrying rows]",
        }
    )
    cash = dated_balance(rows, "cash", "cash and current liquid investments", end)
    assert (cash["value"], cash["period_end"], cash["confidence"], cash["upper"]) == (110, dates[-1], "Estimated", 110)
    bridge = {"period_end": end, "claims": {"cash": cash}}
    shares = {"period_end": end}
    assert not scenario_model._materiality(bridge, shares, 2200)[0]
    assert scenario_model._materiality(bridge, shares, 2199)[0]


def bank_value(book, assumptions):
    rows = bank_rows(book, assumptions)
    return book + sum(
        present_value(rows, assumptions["cost_of_equity"], assumptions["long_term_growth"], "residual_income")
    )


def enterprise_value(sales, margin, assumptions):
    rows = dcf_rows(sales, margin, assumptions)
    return sum(present_value(rows, assumptions["discount_rate"], assumptions["terminal_growth"], "fcff"))


RATE = dict(name="discount_rate", base=10.0, derived=True, evidence=["calc:rate"], reason="market",
            risk_free=dict(rate=4.0, date="2025-12-31"))  # fmt: skip


def year(value, end, amount=None, name="x"):
    row = dict(value=value, inputs=[f"{name}{end}"], formula="annual", end=end)
    return row if amount is None else {**row, "amount": amount}


@pytest.mark.parametrize(
    ("sample", "cases"),
    [
        pytest.param((-50, 49, 61, 210), (20, 20, 20), id="memory-chip peak"),
        pytest.param((5, 7, 8, 10), (7, 8, 10), id="steady"),
        pytest.param((-1, 15.8, 21.9, 22.2), (15.8, 20, 20), id="fast"),
        pytest.param((-40, -30, -20, -10), (-20, -20, -10), id="contraction"),
        pytest.param((6.0,), (6.0, 6.0, 6.0), id="newly listed"),
    ],
)
def test_growth_cases_take_the_latest_three_years_and_fade_to_the_treasury_yield(sample, cases):
    history = {"revenue_growth": [year(v, f"{2026 - len(sample) + i}-12-31") for i, v in enumerate(sample)]}
    assumptions = scenario_drivers.scenario_assumptions(history, False, "2027-01-01", RATE)
    growth, long_run = assumptions["revenue_growth"], assumptions["terminal_growth"]
    assert (growth["lower"], growth["base"], growth["upper"]) == pytest.approx(cases)
    assert "Growth beyond 20% either way is held at 20%" in growth["reason"]
    assert [row["value"] for row in growth["observations"]] == list(sample[-3:])
    # The long-run rate is the dated Treasury yield, or a slower case's own rate: no case is assumed to speed up.
    assert [long_run[case] for case in SCENARIOS] == [min(4.0, value) for value in cases]
    assert long_run["cases"]["base"]["source_type"] == "market" and "calc:risk_free_rate" in long_run["evidence"]
    for case in SCENARIOS:
        inputs = {**OTHER_DRIVERS, "revenue_growth": growth[case], "terminal_growth": long_run[case]}
        rows = dcf_rows(1000, 0.10, inputs)
        start, end = growth[case], long_run[case]
        expected = [start + (end - start) * min(k / 9, 1) for k in range(11)]
        assert [row["growth"] for row in rows] == pytest.approx(expected)


@pytest.mark.parametrize("growth", [20.0, 12.0, 5.0, -8.0])
def test_the_value_does_not_depend_on_how_far_the_fiscal_year_has_run(growth):
    # Two companies with the same trailing sales and the same prospects are worth the same today, whether the next
    # fiscal year end is a year or a quarter away. At 20% growth a fade by row number took 9% off the second one.
    inputs = {**OTHER_DRIVERS, "revenue_growth": growth, "terminal_growth": min(4.0, growth)}

    def value(fraction):
        rows = dcf_rows(1000, 0.10, inputs, fraction)
        return sum(present_value(rows, inputs["discount_rate"], inputs["terminal_growth"], "fcff"))

    for fraction in (0.75, 0.5, 0.25):
        assert value(fraction) == pytest.approx(value(1), rel=0.003 if growth < 0 else 0.001)


def test_ntct_out_of_range_cash_years_do_not_establish_a_tax_basis():
    # holdout-run-d43dfdf/NTCT/report/valuation.json, history.cash_paid and history.accrual.
    saved = (
        ("2022-03-31", 73.91121887531474, 16.36202555255059),
        ("2023-03-31", 81.74230797339764, 12.814441277497624),
        ("2026-03-31", 36.05073075235427, 19.388564485098055),
    )
    rows = [
        dict(
            id=f"{metric}:{end}",
            metric=metric,
            value=value,
            unit="USD",
            period_start=f"{int(end[:4]) - 1}-04-01",
            period_end=end,
            period_type="fiscal_year",
        )
        for end, cash, accrual in saved
        for metric, value in (
            ("revenue", 500),
            ("pretax_income", 100),
            ("cash_taxes_paid", cash),
            ("income_tax_expense", accrual),
        )
    ]
    history = scenario_drivers.observations(rows, saved[-1][0], False)
    current = scenario_drivers.scenario_assumptions(history, False, saved[-1][0], None)
    tax = current["tax_rate"]
    assert tax["base"] == pytest.approx(16.36202555255059)
    assert [round(row["value"], 1) for row in tax["rejected_observations"]] == [73.9, 81.7]
    assert all("0% to 40%" in row["rejection"] for row in tax["rejected_observations"])
    assert REINVESTMENT not in current  # no capital spending was filed, so nothing supports it


@pytest.mark.parametrize(
    ("margins", "cases"),
    [
        pytest.param((30.0, 32.0, 31.0, 33.0, 13.1), (13.1, 31.0, 33.0), id="one weak latest year"),
        pytest.param((10.0, 12.0, 11.0, 14.0, 55.0), (11.0, 14.0, 55.0), id="one peak year"),
        pytest.param((2.4, 6.4, 10.8, 11.2, 13.1), (10.8, 11.2, 13.1), id="rising margin"),
        pytest.param((8.0, -5.0, 9.0), (-5.0, 8.0, 9.0), id="a loss year"),
    ],
)
def test_margin_cases_take_the_latest_three_years_so_one_year_cannot_set_the_base(margins, cases):
    history = {"operating_margin": [year(v, f"{2020 + i}-12-31") for i, v in enumerate(margins)]}
    margin = scenario_drivers.scenario_assumptions(history, False, "2027-01-01", None)["operating_margin"]
    assert (margin["lower"], margin["base"], margin["upper"]) == pytest.approx(cases)
    rows = dcf_rows(1000, margins[-1] / 100, {**OTHER_DRIVERS, "operating_margin": margin["base"]})
    assert rows[0]["operating_margin"] == pytest.approx(margins[-1] + (margin["base"] - margins[-1]) / 5)
    assert rows[4]["operating_margin"] == pytest.approx(margin["base"])
    assert rows[-1]["operating_margin"] == pytest.approx(margin["base"])


def reinvestment_history(added, invested):
    ends = [f"{2023 + i}-12-31" for i in range(len(added))]
    return {
        "revenue_growth": [year(5.0, end, amount, "sales") for end, amount in zip(ends, added, strict=True)],
        "new_capital": [year(amount, end, name="capex") for end, amount in zip(ends, invested, strict=True)],
        "operating_margin": [year(m, end) for m, end in zip((10.0, 12.0, 14.0), ends, strict=False)],
        "tax_rate": [year(20.0, end) for end in ends],
    }


@pytest.mark.parametrize(
    ("added", "invested", "ten_years", "long_run", "source"),
    [
        # Amazon 2023 to 2025 in $ billions: a capital surge is measured against the sales it added.
        pytest.param((60.8, 63.2, 79.0), (15.6, 45.7, 85.9), (72.51,) * 3, (80, 72.51, 72.51), "company", id="surge"),
        # A subscription business whose working capital funds its growth needs no net new capital.
        pytest.param((1.0, 1.2, 1.4), (0.0, 0.0, 0.0), (0.0,) * 3, (80, 0, 0), "company", id="capital-light"),
        # A record below the cost of capital: the bear case keeps it, base and bull earn the cost of capital.
        pytest.param((1.0, 1.0, 1.0), (3.0, 3.0, 3.0), (300.0,) * 3, (300, 96, 112), "company", id="low return"),
        # Only the year sales grew measures the capital growth needs; the years they fell are left out.
        pytest.param((-8.4, 6.2, -1.2), (0.0, 0.0, 1.6), (0.0,) * 3, (80, 0, 0), "company", id="cyclical"),
        # Net added sales of 1 over three years would make 75 of capital 7,500% of them: the growth years give 108%.
        pytest.param((-50, 28.5, 22.5), (20, 30, 25), (107.84,) * 3, (107.84, 96, 107.84), "company", id="dip"),
        # Sales fell every year, so capital per added sales cannot be measured: new capital earns the cost of capital.
        pytest.param((-8.4, -6.2, -1.2), (0.0, 0.0, 1.6), (80, 96, 112), (80, 96, 112), "market", id="shrinking"),
    ],
)
def test_reinvestment_is_capital_per_added_sales_from_the_company_record(added, invested, ten_years, long_run, source):
    history = reinvestment_history(added, invested)
    assumptions = scenario_drivers.scenario_assumptions(history, False, "2027-01-01", RATE)
    record, later = assumptions[REINVESTMENT], assumptions[LONG_RUN]
    if source == "company":
        grew = [f"{2023 + i}-12-31" for i, sales in enumerate(added) if sales > 0]
        assert f"over the periods in which sales grew, ended {scenario_drivers._listed(grew)}" in record["reason"]
        assert ("sales did not grow in the period" in record["reason"]) is (len(grew) < len(added))
    assert [record[case] for case in SCENARIOS] == pytest.approx(ten_years, abs=0.01)
    assert [later[case] for case in SCENARIOS] == pytest.approx(long_run, abs=0.01)
    assert record["cases"]["base"]["source_type"] == source
    inputs = {**OTHER_DRIVERS, REINVESTMENT: record["base"], LONG_RUN: later["base"], "terminal_growth": 4.0}
    rows = dcf_rows(1000, 0.10, inputs)
    # Through year ten capital follows that year's added sales; from year eleven, the next year's.
    added_sales = [rows[0]["revenue"] - 1000, *(b["revenue"] - a["revenue"] for a, b in pairwise(rows[:-1]))]
    added_sales.append(rows[-1]["revenue"] * 0.04)
    for row, sales, rate in zip(rows, added_sales, [record["base"]] * 10 + [later["base"]], strict=True):
        assert row["reinvestment"] == pytest.approx(max(rate / 100 * sales, 0))


def test_reinvestment_without_a_matched_year_is_not_available():
    history = reinvestment_history((1.0,), (0.5,))
    history["new_capital"][0]["end"] = "2020-12-31"  # capital spending from a year with no growth record
    assumptions = scenario_drivers.scenario_assumptions(history, False, "2027-01-01", RATE)
    assert REINVESTMENT not in assumptions and LONG_RUN not in assumptions


def test_a_bank_pays_out_the_same_share_in_every_case_so_the_cases_run_from_bear_to_bull():
    # JPM, December 2026: the bear case took the lowest payout, kept the most equity compounding above the cost of
    # equity, and came out above the bull case, so the report had no valuation at all.
    years = [dict(value=v, inputs=["x"], formula="payout", end=f"{y}-12-31") for y, v in ((2022, 41.9), (2025, 85.6))]
    (bear, base, bull), rule = scenario_drivers._company_cases("payout_rate", years)  # type: ignore[arg-type]
    assert bear == base == bull == pytest.approx(63.75) and rule.startswith("All three cases take the median")
    values = []
    for roe in (17.15, 18.03, 18.93):
        a = dict(return_on_equity=roe, cost_of_equity=10.3, long_term_growth=5.29, payout_rate=base, starting_roe=17.15)
        values.append(351.3 + sum(present_value(bank_rows(351.3, a), 10.3, 5.29, "residual_income")))
    assert values == sorted(values) and values[0] < values[2]


@pytest.mark.parametrize(
    ("bank", "years", "problem"),
    [
        (False, 3, None),
        (False, 1, None),
        (False, 0, "Métis could not establish the operating margin. It needs a year of filed operating profit"),
        (True, 2, None),
        (True, 0, "Métis could not establish the payout rate. It needs a year of filed common distributions"),
    ],
)
def test_a_driver_without_evidence_leaves_the_valuation_unavailable(monkeypatch, bank, years, problem):
    names = ("return_on_equity", "payout_rate") if bank else GROWTH_MARGIN_TAX_REINVESTMENT
    thin = names[-1] if bank else "operating_margin"
    history = {
        name: [dict(value=10.0 + i, inputs=[f"{name}{i}"], formula="annual", end=f"{2023 + i}-12-31", amount=1.0)
               for i in range(years if name == thin else 3)]
        for name in names
    }  # fmt: skip
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(RATE, name="cost_of_equity" if bank else "discount_rate", base=9.0)
    header = dict(ticker="EX", valuation_date="2026-01-01", knowledge_cutoff="2026-01-01", problems=[])
    company = {"ticker": "EX", "as_of": "2026-01-01", **({"sic": "6022", "bank": True} if bank else {})}
    monkeypatch.setattr(scenario_model, "bank_method", lambda _company: bank)
    result = scenario_model.build(scenario_model.ModelBasis([], header), company, rate)
    assert bool(result["problems"]) is bool(problem)
    assert not problem or problem in result["problems"][0]
    assert (thin in result["assumptions"]) is not problem
    if years in (1, 2):
        driver = result["assumptions"][thin]
        assert driver["cases"]["base"]["source_type"] == "company"
        assert f"latest {years} usable year{'s' if years > 1 else ''} (ended 2023-12-31" in driver["reason"]
        assert driver["base"] == pytest.approx(10.0 + (years - 1) / 2)
        assert (driver["lower"] == driver["upper"]) is (years == 1 or bank)  # a bank's payout is one rate


def test_end_to_end_valuation_matches_a_hand_computed_forecast(monkeypatch):
    ends = ("2023-12-31", "2024-12-31", "2025-12-31")
    history = {
        "revenue_growth": [year(g, end, added) for g, end, added in zip((6.0, 8.0, 10.0), ends, (60, 85, 115), strict=True)],
        "operating_margin": [year(m, end) for m, end in zip((10.0, 11.0, 12.0), ends, strict=True)],
        "tax_rate": [year(t, end) for t, end in zip((20.0, 21.0, 22.0), ends, strict=True)],
        "new_capital": [year(capital, end) for end, capital in zip(ends, (30, 34, 46), strict=True)],
    }  # fmt: skip
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    periods, fraction = scenario_model.fiscal_periods(ends[-1], ends[-1], [])
    start = dict(revenue=1000.0, margin=0.12, inputs=["sales"], period="fiscal 2025", end=ends[-1])
    shares = dict(value=10.0, inputs=["shares"], period_end=ends[-1])
    opening = scenario_model.OpeningModel(False, periods, fraction, shares, start, dict(value=50.0, inputs=[],
                                                                                         treatments={}))  # fmt: skip
    header = dict(ticker="EX", valuation_date=ends[-1], knowledge_cutoff=ends[-1], problems=[], shares=shares)
    rate = dict(RATE, base=9.0)
    result = scenario_model.build(scenario_model.ModelBasis([], header, opening), {"ticker": "EX", "as_of": ends[-1]},
                                  rate)  # fmt: skip
    assert not result["problems"]

    def by_hand(growth, margin, tax, long_run):
        sales, value = 1000.0, 50.0  # the bridge adds 50
        for k in range(11):
            grown = sales * (1 + (growth + (4 - growth) * min(k / 9, 1)) / 100)
            profit = grown * (12 + (margin - 12) * min((k + 1) / 5, 1)) / 100 * (1 - tax / 100)
            capital = 110 / 260 * (grown - sales) if k < 10 else long_run / 100 * grown * 0.04
            # Mid-year: each year's flow from its middle, and the perpetuity from half a year before year ten ends.
            value += (profit - capital) / 1.09 ** (min(k + 1, 10) - 0.5) / (1 if k < 10 else 0.09 - 0.04)
            sales = grown
        return value / 10

    fair_bear = 10 * (100 - 22) / 9  # the bear's after-tax margin earns exactly 9% on this capital per added sales
    expected = {"lower": by_hand(6, 10, 22, fair_bear), "base": by_hand(8, 11, 21, 11000 / 260),
                "upper": by_hand(10, 12, 20, 11000 / 260)}  # fmt: skip
    assert result["range"] == pytest.approx(expected)
    assert expected["lower"] < expected["base"] < expected["upper"]


def opening_model(ends, revenue=1000.0, margin=0.12):
    periods, fraction = scenario_model.fiscal_periods(ends[-1], ends[-1], [])
    start = dict(revenue=revenue, margin=margin, inputs=["sales"], period="fiscal", start="2025-01-01", end=ends[-1])
    shares = dict(value=10.0, inputs=["shares"], period_end=ends[-1])
    bridge = dict(value=50.0, inputs=[], treatments={})
    header = dict(ticker="EX", valuation_date=ends[-1], knowledge_cutoff=ends[-1], problems=[], shares=shares,
                  equity_bridge=bridge)  # fmt: skip
    return scenario_model.ModelBasis([], header, scenario_model.OpeningModel(False, periods, fraction, shares, start,
                                                                             bridge))  # fmt: skip


def test_cases_out_of_bear_to_bull_order_leave_the_valuation_unavailable(monkeypatch):
    # Capital of 180% of added sales against a 10% margin and a 9% rate: each faster-growing case is worth less.
    ends = ("2023-12-31", "2024-12-31", "2025-12-31")
    history = {
        "revenue_growth": [year(g, end, added) for g, end, added in zip((3.0, 8.0, 15.0), ends, (30, 80, 162), strict=True)],
        "operating_margin": [year(m, end) for m, end in zip((9.0, 10.0, 11.0), ends, strict=True)],
        "tax_rate": [year(21.0, end) for end in ends],
        "new_capital": [year(capital, end) for end, capital in zip(ends, (54, 144, 291.6), strict=True)],
    }  # fmt: skip
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(RATE, base=9.0, risk_free=dict(rate=4.5, date="2025-12-30"))
    result = scenario_model.build(opening_model(ends, 1242.0, 0.11), {"ticker": "EX", "as_of": ends[-1]}, rate)
    assert result["problems"] == [scenario_model.UNPAID_SPENDING]
    # No case value reaches the letter, the report or the writer.
    assert not result["scenarios"] and "range" not in result and not result["calcs"]
    graded = scorecard._market_score({"as_of": ends[-1], "ticker": "EX"}, result, {"price": 60.0}, [], "general", set())
    assert graded["valuation"]["letter"] is None
    assert scenario_model.UNPAID_SPENDING in graded["valuation"]["unavailable"]


@pytest.mark.parametrize(
    ("growths", "margins", "share", "reason"),
    [
        # AMZN, 2026-12-29: capital of 122% of added sales for ten years at a 7.5% return against an 11.6% cost gave
        # $0, $40 and $72 a share beside a price of $274. Only the wider margins kept the cases in order.
        ((7.0, 8.0, 9.0), (6.0, 10.0, 14.0), 0.95, "UNPAID_SPENDING"),  # new capital earns its cost at 87.8%
        ((7.0, 8.0, 9.0), (6.0, 10.0, 14.0), 0.85, ""),
        ((-4.0, -2.0, 3.0), (7.0, 10.0, 14.0), 1.10, ""),  # sales shrink in the base case, so nothing is invested
        ((1.0, 8.0, 25.0), (1.0, 1.0, -40.0), 0.0, "OUT_OF_ORDER"),  # losses on faster growth, and no new capital
        # Chevron, 2026-12-24: one spring of high oil prices and no net new capital gave $36, $99 and $865 a share.
        ((-7.0, 1.0, 20.0), (5.0, 6.0, 14.0), 0.0, "wide_cases"),
        ((-7.0, 1.0, 8.0), (5.0, 6.0, 14.0), 0.0, ""),
        # Air Products, 2026-12-30: two years of write-offs gave a base value of $0 beside a bull value of $331.
        ((-7.0, 1.0, 8.0), (-3.0, 0.1, 14.0), 0.0, "wide_cases"),
    ],
)
def test_a_spending_boom_that_would_never_pay_off_leaves_the_valuation_unavailable(
    monkeypatch, growths, margins, share, reason
):
    ends = ("2023-12-31", "2024-12-31", "2025-12-31")
    added = [10 * growth for growth in growths]
    history = {
        "revenue_growth": [year(g, end, sales) for g, end, sales in zip(growths, ends, added, strict=True)],
        "operating_margin": [year(m, end) for m, end in zip(margins, ends, strict=True)],
        "tax_rate": [year(21.0, end) for end in ends],
        "new_capital": [year(share * abs(sales), end) for end, sales in zip(ends, added, strict=True)],
    }
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(RATE, base=9.0, risk_free=dict(rate=4.5, date="2025-12-30"))
    opening = opening_model(ends, 1242.0, margins[-1] / 100)
    if reason == "OUT_OF_ORDER":
        opening.opening.bridge["value"] = 5000.0
    elif margins[0] < 0:
        opening.opening.bridge["value"] = -200.0
    result = scenario_model.build(opening, {"ticker": "EX", "as_of": ends[-1]}, rate)
    stated = scenario_model.NOTES.get(reason) or getattr(scenario_model, reason, "")
    assert result["problems"] == ([stated] if reason else [])
    assert bool(result["scenarios"]) == (not reason)


def test_a_company_that_only_lost_money_is_told_so(monkeypatch):
    """Cleveland-Cliffs lost money on falling sales. Its blank blamed the reinvestment, a figure nobody had filed."""
    ends = ("2023-12-31", "2024-12-31", "2025-12-31")
    history = {
        "revenue_growth": [year(g, end, 10 * g) for g, end in zip((-13.0, -4.0, -3.0), ends, strict=True)],
        "operating_margin": [year(m, end) for m, end in zip((-8.5, -4.0, -1.4), ends, strict=True)],
        "tax_rate": [year(21.0, end) for end in ends],
        "new_capital": [year(5.0, end) for end in ends],
    }
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(RATE, base=9.0, risk_free=dict(rate=4.5, date="2025-12-30"))
    result = scenario_model.build(opening_model(ends, 1242.0, -0.014), {"ticker": "EX", "as_of": ends[-1]}, rate)
    assert result["problems"][0].startswith("Base case unavailable. The case operating margin is -4.00%.")


def test_each_case_states_what_every_changed_input_alone_does_to_the_base_value(monkeypatch, tmp_path):
    ends = ("2023-12-31", "2024-12-31", "2025-12-31")
    history = {
        "revenue_growth": [year(g, end, added) for g, end, added in zip((3.0, 8.0, 15.0), ends, (30, 80, 162), strict=True)],
        "operating_margin": [year(m, end) for m, end in zip((9.0, 10.0, 11.0), ends, strict=True)],
        "tax_rate": [year(21.0, end) for end in ends],
        "new_capital": [year(capital, end) for end, capital in zip(ends, (6, 16, 32.4), strict=True)],
    }  # fmt: skip
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(RATE, base=9.0, risk_free=dict(rate=4.5, date="2025-12-30"))
    company = {"ticker": "EX", "as_of": ends[-1]}
    val = scenario_model.build(opening_model(ends, 1242.0, 0.11), company, rate)
    base, lower = (val["scenarios"][case] for case in ("base", "lower"))
    assert base["value_effects"] == {}
    assert "tax_rate" not in lower["value_effects"]  # the same in both cases
    alone = scenario_model.case_price(val, "base", revenue_growth=lower["drivers"]["revenue_growth"])
    assert lower["value_effects"]["revenue_growth"] == pytest.approx(alone - base["per_share"])
    assert lower["value_effects"]["revenue_growth"] < 0 and lower["value_effects"]["operating_margin"] < 0
    for name in (scenario_model.REINVESTMENT, scenario_model.LONG_RUN):  # often the largest part of the bear case
        if lower["drivers"][name] != base["drivers"][name]:
            alone = scenario_model.case_price(val, "base", **{name: lower["drivers"][name]})
            assert lower["value_effects"][name] == pytest.approx(alone - base["per_share"])
    assert lower["value_effects"][scenario_model.LONG_RUN] < 0

    score = {"status": "calculated", "factors": [], "business": {}, "fundamentals": {}, "market": {}}
    shown = {**score, "market": {"valuation": {"status": "graded"}}}
    assert "scenario:lower" not in writer.judgment_context(
        tmp_path, company, val, score=score
    )  # the letter is withheld
    told = writer.judgment_context(tmp_path, company, val, score=shown)["scenario:lower"]
    amount = fmt(-lower["value_effects"]["operating_margin"], "usd_per_share") + " per share"
    each = told["record"]["each_input_alone_against_the_base_value"]
    assert each["operating_margin"] == "removes " + amount
    sentence = {"text": f"In the bear case, the thinner operating margin alone removes {amount} from the base value.",
                "cites": ["scenario:lower"]}  # fmt: skip
    evidence = {"scenario:lower": told}
    assert not writer.check_sentence(sentence, evidence)
    assert writer.check_sentence({**sentence, "text": sentence["text"].replace("$", "$9")}, evidence)


def test_a_discount_rate_within_one_point_of_long_run_growth_has_no_stable_value():
    inputs = {**OTHER_DRIVERS, "discount_rate": 5.0}
    assert enterprise_value(1000, 0.10, {**inputs, "terminal_growth": 4.0}) > 0  # exactly one point is enough
    for growth in (4.2, 4.9):  # a few tenths of a point would make the perpetuity hundreds of years of cash flow
        with pytest.raises(ValueError, match="within one point of long-run growth, so no stable value exists"):
            dcf_rows(1000, 0.10, {**inputs, "terminal_growth": growth})
    bank = dict(return_on_equity=10.0, payout_rate=60.0, cost_of_equity=5.0, long_term_growth=4.5)
    with pytest.raises(ValueError, match="within one point of long-run growth"):
        bank_rows(100, bank)
    assert bank_value(100, {**bank, "long_term_growth": 4.0}) > 0


def test_the_trailing_year_replaces_the_fiscal_year_it_overlaps():
    # Ollie's: fiscal years ended 2024-02-03, 2025-02-01 and 2026-01-31, and the twelve months ended 2026-08-01.
    ends = ("2023-01-28", "2024-02-03", "2025-02-01", "2026-01-31")
    history = {"operating_margin": [year(m, end) for m, end in zip((9.0, 10.0, 11.0, 12.0), ends, strict=True)]}
    model = opening_model([*ends, "2026-08-01"], margin=0.123).opening
    assert model is not None
    model.start["start"] = "2025-08-03"
    margins = scenario_model._with_trailing_year(history, model, [])["operating_margin"]
    assert [o["end"] for o in margins] == [*ends[:3], "2026-08-01"]  # the fiscal year ended 2026-01-31 is replaced
    margin = scenario_drivers.scenario_assumptions({"operating_margin": margins}, False, "2026-09-01", None)
    assert [margin["operating_margin"][case] for case in SCENARIOS] == pytest.approx([10.0, 11.0, 12.3])
    assert ("latest 3 usable periods (ended 2024-02-03, 2025-02-01 and 2026-08-01 (trailing twelve months))"
            in margin["operating_margin"]["reason"])  # fmt: skip
    # Amazon: the twelve months ended 2026-09-30 share only three months with fiscal 2025, so they are the newest year.
    model.start.update(start="2025-11-01", end="2026-10-31")
    margins = scenario_model._with_trailing_year(history, model, [])["operating_margin"]
    assert [o["end"] for o in margins] == [*ends, "2026-10-31"]
    margin = scenario_drivers.scenario_assumptions({"operating_margin": margins}, False, "2026-11-30", None)
    assert [margin["operating_margin"][case] for case in SCENARIOS] == pytest.approx([11.0, 12.0, 12.3])


def test_thin_tax_evidence_prefers_the_basis_with_more_years_then_the_filed_effective_rate():
    rows = [
        dict(id=f"{metric}:{year}", metric=metric, value=value, unit="USD", period_start=f"{year}-01-01",
             period_end=f"{year}-12-31", period_type="fiscal_year")
        for year in (2024, 2025)
        for metric, value in (("revenue", 500), ("pretax_income", 100), ("income_tax_expense", 12),
                              ("cash_taxes", 1 if year == 2025 else None))
        if value is not None
    ]  # fmt: skip
    history = scenario_drivers.observations(rows, "2025-12-31", False)
    assert [row["value"] for row in history["tax_rate"]] == [12.0, 12.0]  # two accrual years beat one cash year
    rows = [row for row in rows if row["period_end"] == "2025-12-31"]
    tax = scenario_drivers.observations(rows, "2025-12-31", False)["tax_rate"]
    assert [row["value"] for row in tax] == [12.0]  # one year each: the filed effective rate, not a 1% payment


GROWTH_MARGIN_TAX_REINVESTMENT = ("revenue_growth", "operating_margin", "tax_rate", "new_capital")
OTHER_DRIVERS = {"revenue_growth": 3.0, "operating_margin": 10.0, "tax_rate": 25.0, REINVESTMENT: 30.0, LONG_RUN: 30.0,
                 "discount_rate": 10.0, "terminal_growth": 2.0}  # fmt: skip


def test_value_is_continuous_across_zero_growth() -> None:
    low = enterprise_value(1000, 0.10, {**OTHER_DRIVERS, "revenue_growth": -1e-8})
    high = enterprise_value(1000, 0.10, {**OTHER_DRIVERS, "revenue_growth": 1e-8})
    assert low == pytest.approx(high, abs=1e-4, rel=0)


def test_bank_book_identity() -> None:
    a = dict(return_on_equity=10.0, payout_rate=60.0, cost_of_equity=10.0, long_term_growth=4.0)
    assert bank_value(100, a) == pytest.approx(100)


def test_a_missing_discount_rate_names_everything_it_needs() -> None:
    header = dict(ticker="EX", valuation_date="2026-01-01", knowledge_cutoff="2026-01-01", problems=[])
    company = {"ticker": "EX", "as_of": "2026-01-01"}
    problems = scenario_model.build(scenario_model.ModelBasis([], header), company, None)["problems"]
    # A company with a price, beta and Treasury yield can still lack a filed debt balance.
    assert any("the discount rate. It needs" in p and "filed borrowing balance" in p for p in problems)
    assert any("the terminal growth. It needs the discount rate" in p for p in problems)


def test_normal_estimate_selects_and_labels_numeric_assumptions_in_code(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(agents, "run_stage", lambda *args, **kwargs: pytest.fail("model selects numbers"))
    result = pipeline.estimate(
        tmp_path,
        {"ticker": "X", "cik": 1, "as_of": "2026-01-01"},
        [],
        [],
        [],
        {},
    )
    assert "revenue_growth" not in result["assumptions"] and not result["scenarios"]
    assert any(
        "Métis could not establish the revenue growth. It needs two consecutive" in p for p in result["problems"]
    )


def test_reviewed_general_fixture_and_year_eleven_capital() -> None:
    inputs = {**OTHER_DRIVERS, "revenue_growth": 0.0, "tax_rate": 20.0, REINVESTMENT: 0.0, "terminal_growth": 0.0}
    # 80 a year forever at 10%, arriving through each year: 800 at the year's start, carried half a year.
    assert (enterprise_value(1000, 0.10, inputs) + 30 - 50) / 10 == pytest.approx((800 * 1.1**0.5 + 30 - 50) / 10)
    # From year eleven new capital per added sales takes its long-run value. A 10% margin, 20% tax and a 10% discount
    # rate mean capital of 80% of added sales earns exactly the cost of capital, so growth then adds no value.
    fair = {**inputs, LONG_RUN: 80.0}
    for growth in (2.0, 4.0):
        rows = dcf_rows(1000, 0.10, {**fair, "terminal_growth": growth})
        assert rows[-1]["reinvestment"] == pytest.approx(0.8 * rows[-1]["revenue"] * growth / 100)
        terminal = present_value(rows, 10.0, growth, "fcff")[1] * 1.1 ** (rows[-2]["time"] - 0.5)
        assert terminal == pytest.approx(rows[-1]["operating_profit"] * 0.8 / 0.10)  # after-tax profit / rate
    stub = dcf_rows(1000, 0.1, inputs, 0.5)[0]
    assert stub["fcff"] == pytest.approx(40)
    assert stub["present_value"] == pytest.approx(40 / 1.1**0.25)  # a half-year stub's flow arrives over the stub
    loss = dcf_rows(1000, -0.1, {**inputs, "revenue_growth": 5.0, REINVESTMENT: 20.0})[0]
    assert loss["cash_tax"] == 0
    assert loss["reinvestment"] == pytest.approx(0.2 * 50)
    for changed in ({"terminal_growth": 10.0}, {LONG_RUN: -1.0}, {"discount_rate": float("nan")}):
        with pytest.raises(ValueError):
            dcf_rows(1000, 0.1, {**inputs, **changed})


def test_bank_returns_fade_to_the_cost_of_equity() -> None:
    a = dict(return_on_equity=10.0, cost_of_equity=10.0, long_term_growth=0.0, payout_rate=100.0)
    for excess in (-2.0, 0.0, 2.0):
        rows = bank_rows(100, {**a, "return_on_equity": 10 + excess})
        pv, terminal = present_value(rows, 10.0, 0.0, "residual_income")
        assert rows[0]["common_equity"] == 100
        assert rows[0]["residual_income"] == pytest.approx(excess)
        assert rows[-1]["residual_income"] == pytest.approx(0)
        assert terminal == pytest.approx(0)
        assert pv == pytest.approx(0, abs=1e-9) if not excess else (pv > 0) == (excess > 0)


def test_research_only_blocks_the_estimate_before_any_market_call(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.market, "scorecard_price", lambda *args: pytest.fail("market call on research-only route")
    )
    for route in ({"annual_form": "20-F"}, {"sic": "6798"}, {"sic": "6211"}, {"sic": "6311"}):
        val = pipeline.estimate(tmp_path, route, [], [], [], {})
        assert val
        assert val["research_only"]
        assert val["calcs"] == []
        assert not val.get("scenarios") and not val.get("sensitivity")


def test_estimate_publishes_dated_cases_and_bound_driver_evidence(tmp_path: Path, monkeypatch) -> None:

    from test_calc import fig

    from metis_lite import binding
    from metis_lite.figures import filed_authority

    figs = []
    for year, sales, profit in [(2023, 1500, 150), (2024, 1520, 165), (2025, 1550, 180), (2026, 1600, 200)]:
        end = f"{year}-12-31"
        for metric, value in (("revenue", sales), ("operating_income", profit)):
            row = fig(metric, end, value)
            row["authority"] = filed_authority(
                cik="1",
                metric=metric,
                basis=metric,
                start=f"{year}-01-01",
                end=end,
                filed=f"{year + 1}-02-01",
                accession=f"0000000001-{(year + 1) % 100:02d}-000001",
                unit="USD",
                scale="units",
                value=value,
                source="filing",
                passage=f"{metric} {value}",
            )
            figs.append(row)
    for name, amount in (
        ("cash_and_equivalents", 30),
        ("short_term_investments", 0),
        ("current_debt", 5),
        ("long_term_debt", 45),
        ("preferred_equity", 0),
        ("minority_interest", 0),
        ("finance_lease_total", 0),
        ("common_shares_outstanding", 10),
    ):
        figs.append(fig(name, "2026-12-31", amount, "balance_sheet_date"))
    sources = {
        "statements": dict(
            filed="2027-02-01",
            period="2026-12-31",
            accession="0000000001-27-000001",
            url="https://www.sec.gov/Archives/edgar/data/1/000000000127000001/report.htm",
            form="10-K",
            kind="sec",
            content="Notes to Consolidated Financial Statements\nNote 1. Basis of Presentation",
        ),
    }
    company = dict(cik=1, as_of="2027-03-01", ticker="EX")
    monkeypatch.setattr(
        pipeline.market,
        "scorecard_price",
        lambda _run, company, model: dict(
            ticker=company["ticker"],
            instrument="XNYS:EX",
            date=company["as_of"],
            price=10,
            source="Exchange",
            equivalence_source="Listing",
            basis="as_traded_close",
            currency="USD",
            security_type="common_share",
            share_basis=model["share_basis"],
        ),
        raising=False,
    )
    for f in figs:
        f.update(
            unit=f["authority"]["unit"],
            currency=f["authority"]["currency"],
            period_start=f["authority"]["start"],
            definition=f["authority"]["basis"],
        )
    figs = pipeline.input_confidence.assess(figs, company)
    chosen = scenario_model.drivers.scenario_assumptions
    evidence = [DriverEvidence(inputs=[figs[-9]["id"]], value=1.0, end="2026-12-31")]  # a filed 2026 figure

    def supported(history, bank, as_of, rate):  # the fixture files no taxes, capital spending or market rate
        found = chosen(history, bank, as_of, rate)
        fixed = {"tax_rate": 25.0, REINVESTMENT: 30.0, LONG_RUN: 30.0, "discount_rate": 10.0, "terminal_growth": 3.0}
        return {n: found.get(n) or parameter(n, (fixed[n],) * 3, "company", "fixture", as_of, evidence)
                for n in DRIVERS[False]}  # fmt: skip

    monkeypatch.setattr(scenario_model.drivers, "scenario_assumptions", supported)
    val = pipeline.estimate(tmp_path, {**company, "market_source": "filing-only"}, figs, [], [], sources)
    assert val["market_status"] == "unavailable"
    assert "market_relative" not in val
    assert val["valuation_date"] == "2026-12-31"
    assert val["report_date"] == val["knowledge_cutoff"] == "2027-03-01"
    assert val["assumptions"]["revenue_growth"]["cases"]["base"]["source_type"] == "company"
    assert {spec["source_type"] for a in val["assumptions"].values() for spec in a["cases"].values()} == {"company"}
    assert len(val["scenarios"]) == 3
    assert all(len(case["rows"]) == 11 for case in val["scenarios"].values())
    assert val["sensitivity"]["per_share"][2][1] == pytest.approx(val["range"]["base"])
    facts = {f["id"]: {**f["authority"], "period_type": f["period_type"]} for f in figs}
    assert len(binding.calc_authorities(val["calcs"], facts)) == 3
    missing_period = {fid: {k: v for k, v in fact.items() if k != "period_type"} for fid, fact in facts.items()}
    assert not binding.calc_authorities(val["calcs"], missing_period)
    record = next(c for c in val["calcs"] if c["id"] == "value_per_share_base")
    record["model"]["parameters"]["terminal_growth"]["source_type"] = "default"  # a number without evidence
    assert "calc:value_per_share_base" not in binding.calc_authorities(val["calcs"], facts)


def test_bank_sensitivity_leaves_invalid_rate_growth_cell_unavailable() -> None:
    from metis_lite.valuation import sensitivity

    a = dict(return_on_equity=10.0, terminal_roe=10.0, cost_of_equity=3.0, long_term_growth=2.0, payout_rate=60.0)
    grid = sensitivity(lambda vals: bank_value(100.0, vals), a, "cost_of_equity", "long_term_growth", 10.0)
    assert grid["per_share"][0][0] is grid["per_share"][0][1] is None  # within one point of long-run growth
    assert grid["per_share"][4][0] > 0
    assert grid["per_share"][2][1] == pytest.approx(bank_value(100.0, a) / 10.0)


def test_implied_driver_requires_equivalent_as_traded_usd_common_share() -> None:
    from copy import deepcopy

    from metis_lite.scenario_model import add_market_cross_checks

    drivers = dict(
        return_on_equity=10.0, terminal_roe=10.0, cost_of_equity=10.0, long_term_growth=2.0, payout_rate=60.0
    )
    intrinsic = {
        "valuation_date": "2026-12-31",
        "report_date": "2027-03-01",
        "ticker": "EX",
        "currency": "USD",
        "share_basis": "EX:economic-common:2026-12-31",
        "shares": {"value": 10},
        "starting_state": {"value": 100},
        "market_status": "unavailable",
        "calcs": [],
        "scenarios": {"base": {"common_equity": 100, "drivers": drivers, "per_share": 10, "rows": [{"duration": 1.0}]}},
    }
    price = dict(
        ticker="EX",
        instrument="XNYS:EX",
        date="2026-12-31",
        price=10.0,
        source="Exchange",
        equivalence_source="Issuer listing information",
        basis="as_traded_close",
        currency="USD",
        security_type="common_share",
        share_basis=intrinsic["share_basis"],
    )
    for invalid in (
        {"price": 10, "date": "2026-12-31", "source": "Financial Modeling Prep (as-traded close)"},
        {**price, "currency": "CAD"},
        {**price, "security_type": "ADR"},
        {**price, "share_basis": "EX:economic-common:2026-12-30"},
        {**price, "equivalence_source": ""},
        {**price, "instrument": "XNYS:ALT"},
        {**price, "date": "2027-03-01"},
    ):
        record = deepcopy(intrinsic)
        add_market_cross_checks(record, invalid, [])
        assert record["scenarios"] == intrinsic["scenarios"]
        assert "market_relative" not in record
        assert not record["calcs"]
    add_market_cross_checks(intrinsic, price, [])
    assert intrinsic["market_relative"]["base_to_price"] == 0
    assert intrinsic["calcs"][1]["id"] == "implied_return_on_equity"
    assert intrinsic["calcs"][1]["value"] == pytest.approx(10)


def test_embedded_filing_leaves_reconcile_derived_preferred_equity() -> None:
    from copy import deepcopy

    from metis_lite import binding, scenario_drivers

    # Mirrors AMGN's figures.json. Embedded leaves supply id and authority only.
    authority = dict(
        cik="318154",
        metric="PreferredStockSharesOutstanding",
        basis="us-gaap:PreferredStockSharesOutstanding",
        start="",
        end="2024-12-31",
        filed="2025-02-14",
        accession="0000318154-25-000010",
        currency="",
        unit="shares",
        scale="units",
        value=0,
        source=xbrl_facts.SOURCE_ID,
        passage="Preferred shares outstanding | us-gaap:PreferredStockSharesOutstanding | at 2024-12-31"
        " | 0 | shares | 10-K filed 2025-02-14 0000318154-25-000010",
    )
    row = dict(
        id="derived-pref",
        type="figure",
        status="kept",
        issuer="318154",
        metric="preferred_equity",
        period_type="balance_sheet_date",
        period_start="",
        period_end=authority["end"],
        value=0.0,
        number=0.0,
        currency="USD",
        unit="USD",
        source=authority["source"],
        definition="NoPreferredSharesOutstanding",
        filing=authority["accession"],
        sign_convention="as filed",
        scale="units",
        passage="Preferred equity (zero preferred shares outstanding) | NoPreferredSharesOutstanding"
        " | at 2024-12-31 | 0 | US dollars | 10-K filed 2025-02-14; from zero shares under "
        "us-gaap:PreferredStockSharesOutstanding",
        derivation=dict(
            formula="zero outstanding preferred shares imply zero preferred equity",
            inputs=["preferred-shares"],
            figures=[dict(id="preferred-shares", authority=authority)],
        ),
    )
    sources = {
        authority["source"]: dict(
            kind="sec", structured=True, cik="318154", content=authority["passage"] + "\n" + row["passage"]
        )
    }
    company = dict(cik=318154, as_of="2025-02-15")
    assert scenario_drivers.eligible([row], company) == [row]
    assert scenario_drivers.eligible([row], {**company, "cik": "CIK0000318154"}) == [row]
    assert binding.authorities([row], sources, company)["derived-pref"]["value"] == 0
    for key, value in (
        ("cik", "1"),
        ("currency", "CAD"),
        ("end", "2023-12-31"),
        ("filed", "2025-02-16"),
        ("value", 1),
        ("unit", "USD"),
        ("accession", ""),
        ("passage", ""),
    ):
        bad = deepcopy(row)
        bad["derivation"]["figures"][0]["authority"][key] = value
        assert scenario_drivers.eligible([bad], company) == []
        assert binding.authorities([bad], sources, company) == {}
    for invalid in ({}, {"inputs": ["dangling"]}, {"figures": [{}]}, {"formula": "invented"}):
        bad = {**row, "derivation": {**row["derivation"], **invalid}} if invalid else {**row, "derivation": None}
        assert scenario_drivers.eligible([bad], company) == []
        assert binding.authorities([bad], sources, company) == {}
    for invalid in (
        {"period_type": []},
        {"scale": "invented"},
        {"issuer": "1"},
        {"currency": "CAD"},
        {"number": 7},
        {"unit": "shares"},
        {"period_end": None},
    ):
        bad = {**row, **invalid}
        assert scenario_drivers.eligible([bad], company) == []
        assert binding.authorities([bad], sources, company) == {}
    for key in (authority["accession"], authority["accession"].replace("-", "")):
        restricted = {**company, "excluded_accessions": [key]}
        assert scenario_drivers.eligible([row], restricted) == []
        assert binding.authorities([row], sources, restricted) == {}
    assert (
        binding.authorities(
            [row], {authority["source"]: {**sources[authority["source"]], "content": row["passage"]}}, company
        )
        == {}
    )
