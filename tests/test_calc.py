import pytest

from metis_lite import calc


def fig(metric: str, end: str, value: float, ptype: str = "fiscal_year") -> dict[str, object]:
    return {
        "id": f"{metric}-{end}",
        "metric": metric,
        "period_type": ptype,
        "period_end": end,
        "value": value,
    }


FIGS = [
    fig("revenue", "2024-12-31", 100.0), fig("revenue", "2025-12-31", 110.0),
    fig("operating_income", "2025-12-31", 22.0), fig("net_income", "2025-12-31", 11.0),
    fig("operating_cash_flow", "2025-12-31", 30.0), fig("capital_expenditures", "2025-12-31", -5.0),
    fig("cash_and_equivalents", "2025-12-31", 30.0, "balance_sheet_date"),
    fig("short_term_investments", "2025-12-31", 10.0, "balance_sheet_date"),
    fig("long_term_debt", "2025-12-31", 15.0, "balance_sheet_date"),
    fig("total_equity", "2025-12-31", 50.0, "balance_sheet_date"),
    fig("diluted_shares", "2025-12-31", 10.0),
    fig("revenue", "2025-09-30", 80.0, "year_to_date"), fig("revenue", "2026-09-30", 96.0, "year_to_date"),
]  # fmt: skip


def by_id(calcs: list[calc.Calc]) -> dict[str, float]:
    return {c.id: c.value for c in calcs}


def test_scaling_and_parsing() -> None:
    assert calc.figure_value("23,769", "millions") == 23_769e6
    assert calc.figure_value("(1.5)", "billions") == -1.5e9
    assert calc.figure_value("n/a", "units") is None
    assert calc.figure_value("10", "unspecified") is None
    assert calc.figure_value("nan", "units") is None


def test_history_growth_margins_and_cash() -> None:
    v = by_id(calc.history(FIGS, bank=False))  # type: ignore[arg-type]
    assert v["revenue_growth_2025-12-31"] == pytest.approx(10.0)
    assert v["operating_margin_2025-12-31"] == pytest.approx(20.0)
    assert v["net_margin_2025-12-31"] == pytest.approx(10.0)
    assert v["free_cash_flow_2025-12-31"] == pytest.approx(25.0)  # capital spending counted as an outflow
    assert v["revenue_growth_ytd_2026-09-30"] == pytest.approx(20.0)
    assert v["net_debt"] == pytest.approx(-25.0)
    assert v["return_on_equity_2025-12-31"] == pytest.approx(22.0)


def test_bank_history() -> None:
    figs = [
        fig("net_interest_income", "2025-12-31", 80.0), fig("noninterest_income", "2025-12-31", 20.0),
        fig("noninterest_expense", "2025-12-31", 55.0), fig("net_interest_income", "2024-12-31", 72.0),
        fig("noninterest_income", "2024-12-31", 18.0),
        fig("revenue", "2023-12-31", 10.0), fig("revenue", "2025-12-31", 500.0),
        fig("revenue", "2025-09-30", 50.0, "year_to_date"), fig("revenue", "2026-09-30", 100.0, "year_to_date"),
        fig("total_loans", "2025-12-31", 900.0, "balance_sheet_date"),
        fig("total_deposits", "2025-12-31", 1200.0, "balance_sheet_date"),
    ]  # fmt: skip
    v = by_id(calc.history(figs, bank=True))  # type: ignore[arg-type]
    assert "revenue_growth_ytd_2026-09-30" not in v and "revenue_growth_2024-12-31" not in v
    assert v["total_revenue_2025-12-31"] == 100.0
    assert v["revenue_growth_2025-12-31"] == pytest.approx(100 / 90 * 100 - 100)
    assert v["efficiency_ratio_2025-12-31"] == pytest.approx(55.0)
    assert v["loans_to_deposits"] == pytest.approx(75.0)


def test_dcf_matches_hand_calculation() -> None:
    a = {"revenue_growth": 0, "operating_margin": 20, "tax_rate": 0, "reinvestment_rate": 0,
         "discount_rate": 10, "terminal_growth": 0}  # fmt: skip
    out = calc.dcf(100.0, 0.20, a)
    # constant cash flow of 20 a year forever at 10% is worth 200
    assert out["enterprise_value"] == pytest.approx(200.0)


def test_dcf_refuses_growth_above_discount_rate() -> None:
    a = {"revenue_growth": 5, "operating_margin": 20, "tax_rate": 20, "reinvestment_rate": 30,
         "discount_rate": 3, "terminal_growth": 3}  # fmt: skip
    with pytest.raises(ValueError):
        calc.dcf(100.0, 0.2, a)


def test_bank_value() -> None:
    a = {"return_on_equity": 15, "cost_of_equity": 10, "long_term_growth": 5}
    assert calc.bank_value(100.0, a) == pytest.approx(207.5)


def assumptions(**over: tuple[float, float, float]) -> list[dict[str, object]]:
    base = {"revenue_growth": (2, 5, 8), "operating_margin": (15, 20, 25), "tax_rate": (20, 20, 20),
            "reinvestment_rate": (40, 30, 20), "discount_rate": (11, 10, 9), "terminal_growth": (2, 2.5, 3)}  # fmt: skip
    base.update(over)
    return [{"name": n, "lower": v[0], "base": v[1], "upper": v[2], "reason": "r"} for n, v in base.items()]


def test_valuation_three_scenarios_in_order() -> None:
    hist = calc.history(FIGS, bank=False)  # type: ignore[arg-type]
    res = calc.valuation(FIGS, hist, assumptions(), bank=False)  # type: ignore[arg-type]
    assert res["problems"] == []
    lo, base, up = (res["scenarios"][s]["per_share"] for s in calc.SCENARIOS)
    assert lo < base < up
    assert res["scenarios"]["base"]["equity_value"] == pytest.approx(
        res["scenarios"]["base"]["enterprise_value"] + 40 - 15
    )


def test_valuation_rejects_out_of_bounds_assumption() -> None:
    hist = calc.history(FIGS, bank=False)  # type: ignore[arg-type]
    res = calc.valuation(FIGS, hist, assumptions(terminal_growth=(9, 9, 9)), bank=False)  # type: ignore[arg-type]
    assert res["scenarios"] == {}
    assert any("terminal_growth" in p for p in res["problems"])


def test_scenarios_are_ordered_by_effect_not_by_number() -> None:
    a = assumptions(tax_rate=(18, 20, 24), revenue_growth=(12, 10, 7), discount_rate=(8, 9, 10.5))
    found, problems = calc.check_assumptions(a, bank=False)  # type: ignore[arg-type]
    assert problems == []
    assert (found["tax_rate"]["lower"], found["tax_rate"]["upper"]) == (24, 18)  # a higher tax rate is the worse case
    # a rate is not a view on the business: the base value in all three scenarios
    assert [found["discount_rate"][s] for s in calc.SCENARIOS] == [9, 9, 9]
    assert [found["terminal_growth"][s] for s in calc.SCENARIOS] == [2.5, 2.5, 2.5]
    assert (
        found["revenue_growth"]["lower"],
        found["revenue_growth"]["base"],
        found["revenue_growth"]["upper"],
    ) == (7, 10, 12)


def test_growth_needs_consecutive_years() -> None:
    figs = [fig("revenue", "2023-12-31", 100.0), fig("revenue", "2025-12-31", 121.0)]
    assert "revenue_growth_2025-12-31" not in by_id(calc.history(figs, bank=False))  # type: ignore[arg-type]


def test_net_debt_needs_one_date() -> None:
    figs = [fig("cash_and_equivalents", "2025-12-31", 10.0, "balance_sheet_date"),
            fig("long_term_debt", "2025-09-30", 5.0, "balance_sheet_date")]  # fmt: skip
    assert "net_debt" not in by_id(calc.history(figs, bank=False))  # type: ignore[arg-type]


def test_failed_scenario_publishes_nothing() -> None:
    hist = calc.history(FIGS, bank=False)  # type: ignore[arg-type]
    bad = assumptions(discount_rate=(4, 4, 4), terminal_growth=(4, 4, 4))  # the rate must exceed the growth
    res = calc.valuation(FIGS, hist, bad, bank=False)  # type: ignore[arg-type]
    assert res["scenarios"] == {} and res["calcs"] == [] and res["problems"]


def test_bank_growth_direction_follows_return_versus_cost() -> None:
    a = [{"name": "return_on_equity", "lower": 5, "base": 5, "upper": 5, "reason": "r"},
         {"name": "cost_of_equity", "lower": 10, "base": 10, "upper": 10, "reason": "r"},
         {"name": "long_term_growth", "lower": 0, "base": 2, "upper": 4, "reason": "r"}]  # fmt: skip
    figs = [
        fig("total_equity", "2025-12-31", 100.0, "balance_sheet_date"),
        fig("preferred_equity", "2025-12-31", 0, "balance_sheet_date"),
        fig("diluted_shares", "2025-12-31", 1.0),
    ]
    res = calc.valuation(figs, [], a, bank=True)  # type: ignore[arg-type]
    lo, base, up = (res["scenarios"][s]["per_share"] for s in calc.SCENARIOS)
    assert lo <= base <= up


def test_bank_growth_direction_uses_each_scenarios_own_return() -> None:
    a = [{"name": "return_on_equity", "lower": 6, "base": 12, "upper": 14, "reason": "r"},
         {"name": "cost_of_equity", "lower": 10, "base": 10, "upper": 10, "reason": "r"},
         {"name": "long_term_growth", "lower": 1, "base": 2, "upper": 3, "reason": "r"}]  # fmt: skip
    found, _ = calc.check_assumptions(a, bank=True)  # type: ignore[arg-type]
    assert found["long_term_growth"]["lower"] == 3  # a 6% return below a 10% cost: more growth is worse
    assert found["long_term_growth"]["upper"] == 3


def test_bank_value_uses_fiscal_year_common_equity_and_shares() -> None:
    a = [{"name": "return_on_equity", "lower": 10, "base": 12, "upper": 14, "reason": "r"},
         {"name": "cost_of_equity", "lower": 10, "base": 10, "upper": 10, "reason": "r"},
         {"name": "long_term_growth", "lower": 2, "base": 2, "upper": 2, "reason": "r"}]  # fmt: skip
    figs = [fig("net_income","2026-09-30",12),fig("total_equity", "2026-09-30", 110.0, "balance_sheet_date"),
            fig("preferred_equity", "2026-09-30", 10.0, "balance_sheet_date"),
            fig("diluted_shares", "2025-12-31", 2.0), fig("diluted_shares", "2026-09-30", 1.0, "quarter")]  # fmt: skip
    res = calc.valuation(figs, [], a, bank=True)  # type: ignore[arg-type]
    assert res["scenarios"]["base"]["common_equity"] == pytest.approx(100.0)
    assert res["scenarios"]["base"]["per_share"] == pytest.approx(100.0 * (12 * 1.01 - 2) / 8)
    assert res["shares"]["period_type"] == "quarter"


def test_zero_share_count_gives_no_valuation() -> None:
    figs = [fig("total_equity", "2025-12-31", 100.0, "balance_sheet_date"), fig("diluted_shares", "2025-12-31", 0.0)]
    a = [{"name": n, "lower": v, "base": v, "upper": v, "reason": "r"}
         for n, v in (("return_on_equity", 12), ("cost_of_equity", 10), ("long_term_growth", 2))]  # fmt: skip
    res = calc.valuation(figs, [], a, bank=True)  # type: ignore[arg-type]
    assert res["scenarios"] == {} and any("share count" in p for p in res["problems"])


def test_assumption_history_and_rival_calcs() -> None:
    calcs = [{"id": "revenue_growth_2025-12-31", "display": "10.0%"}, {"id": "revenue_growth_2024-12-31", "display": "8.0%"},
             {"id": "revenue_growth_ytd_2026-09-30", "display": "5.0%"}]  # fmt: skip
    h = calc.assumption_history(calcs)  # type: ignore[arg-type]
    assert [x["year_end"] for x in h["revenue_growth"]] == ["2024-12-31", "2025-12-31"]  # year to date left out
    figs = [{**fig("revenue", "2025-12-31", 110.0), "company": "RVA"}, {**fig("revenue", "2024-12-31", 100.0), "company": "RVA"},
            {**fig("operating_income", "2025-12-31", 11.0), "company": "RVA"}]  # fmt: skip
    v = by_id(calc.rival_calcs(figs))  # type: ignore[arg-type]
    assert v["rival_RVA_revenue_growth_2025-12-31"] == pytest.approx(10.0)
    assert v["rival_RVA_operating_margin_2025-12-31"] == pytest.approx(10.0)


def test_bank_rival_revenue_is_interest_plus_fees() -> None:
    figs = [{**fig(m, e, v), "company": "BNK"} for m, e, v in (
        ("net_interest_income", "2025-12-31", 80.0), ("noninterest_income", "2025-12-31", 20.0),
        ("net_interest_income", "2024-12-31", 70.0), ("noninterest_income", "2024-12-31", 10.0),
        ("net_income", "2025-12-31", 25.0))]  # fmt: skip
    v = by_id(calc.rival_calcs(figs))  # type: ignore[arg-type]
    assert v["rival_BNK_revenue_2025-12-31"] == pytest.approx(100.0)
    assert v["rival_BNK_revenue_growth_2025-12-31"] == pytest.approx(25.0)
    assert v["rival_BNK_net_margin_2025-12-31"] == pytest.approx(25.0)


def test_valuation_without_an_operating_income_line() -> None:
    figs = [f for f in FIGS if f["metric"] != "operating_income"]
    res = calc.valuation(figs, calc.history(figs, bank=False), assumptions(), bank=False)  # type: ignore[arg-type]
    assert res["problems"] == [] and "held at the assumed level" in res["margin_note"]
    assert len(res["scenarios"]) == 3


def test_a_tax_benefit_gives_a_negative_tax_rate() -> None:
    figs = [fig("pretax_income", "2025-12-31", 100.0), fig("income_tax_expense", "2025-12-31", -10.0),
            fig("revenue", "2025-12-31", 500.0)]  # fmt: skip
    v = by_id(calc.history(figs, bank=False))  # type: ignore[arg-type]
    assert v["tax_rate_2025-12-31"] == pytest.approx(-10.0)


def test_dcf_fades_growth_to_the_long_run_rate() -> None:
    a = {"revenue_growth": 10, "operating_margin": 20, "tax_rate": 0, "reinvestment_rate": 50,
         "discount_rate": 10, "terminal_growth": 2}  # fmt: skip
    out = calc.dcf(100.0, 0.20, a)
    rev = 100.0 * 1.10**5
    for growth in (0.084, 0.068, 0.052, 0.036, 0.02):  # equal steps from 10% to 2% over years six to ten
        rev *= 1 + growth
    assert out["revenue_final"] == pytest.approx(rev)
    assert out["fcf_year1"] == pytest.approx(110 * 0.20 * 0.5)
    # return on new capital is 10% / 50% = 20%, so 2% growth for ever needs 10% of profit reinvested
    terminal = rev * 1.02 * 0.20 * (1 - 0.10) / (0.10 - 0.02) / 1.10**10
    assert out["pv_terminal"] == pytest.approx(terminal)


def test_market_measures_at_the_close() -> None:
    figs = [*FIGS, fig("diluted_eps", "2025-12-31", 2.0)]
    hist = calc.history(figs, bank=False)  # type: ignore[arg-type]
    price = {"price": 50.0, "date": "2026-01-15", "source": "a price source"}
    found = {c.id: c for c in calc.market_calcs(figs, hist, price, bank=False)}  # type: ignore[arg-type]
    assert found["close_price"].inputs == []  # market data, not a calculation from the filings
    assert found["price_to_earnings"].value == pytest.approx(25.0)
    assert found["market_value"].value == pytest.approx(500.0)
    assert found["free_cash_flow_yield"].value == pytest.approx(5.0)
    assert found["price_to_book"].value == pytest.approx(10.0)
    assert found["enterprise_value"].value == pytest.approx(500 + 15 - 40)
    assert found["ev_to_revenue"].value == pytest.approx(475 / 110)
    assert found["ev_to_operating_income"].value == pytest.approx(475 / 22)
    assert calc.fmt(found["price_to_earnings"].value, "multiple") == "25.0x"
    assert calc.market_calcs(figs, hist, {"error": "no price"}, bank=False) == []  # type: ignore[arg-type]


def test_the_growth_the_price_implies_gives_back_the_price() -> None:
    hist = calc.history(FIGS, bank=False)  # type: ignore[arg-type]
    plain = calc.valuation(FIGS, hist, assumptions(), bank=False)  # type: ignore[arg-type]
    base = plain["scenarios"]["base"]["per_share"]
    stale = calc.valuation(FIGS, hist, assumptions(), False, {"price": base, "date": "2026-01-15"})
    assert "unavailable" in stale["implied_note"]
    assert not any(c["id"].startswith("implied_") for c in stale["calcs"])
    res = calc.valuation(FIGS, hist, assumptions(), False, {"price": base, "date": "2025-12-31"})  # type: ignore[arg-type]
    found = {c["id"]: c for c in res["calcs"]}
    assert found["implied_revenue_growth"]["value"] == pytest.approx(5.0, abs=1e-6)  # the base growth itself
    assert "calc:fiscal_close_price" in found["implied_revenue_growth"]["inputs"]
    assert found["fiscal_close_price"]["value"] == base
    assert found["model_fcf_first_year"]["value"] == pytest.approx(110 * 1.05 * 0.20 * 0.8 * 0.7)
    assert "fcf_check" not in res and "Not comparable" in res["fcf_note"]
    assert [s["per_share"] for s in res["scenarios"].values()] == [s["per_share"] for s in plain["scenarios"].values()]


def test_rival_price_to_earnings_needs_a_price_and_positive_earnings() -> None:
    figs = [{**fig("diluted_eps", "2025-12-31", 4.0), "company": "AAA"},
            {**fig("diluted_eps", "2025-12-31", -1.0), "company": "BBB"},
            {**fig("diluted_eps", "2025-12-31", 3.0), "company": "CCC"}]  # fmt: skip
    prices = {"AAA": {"price": 60.0, "date": "2026-01-15"}, "BBB": {"price": 10.0, "date": "2026-01-15"}}
    found = {c.id: c.value for c in calc.rival_market_calcs(figs, prices)}  # type: ignore[arg-type]
    assert found == {"rival_AAA_close_price": 60.0, "rival_AAA_price_to_earnings": pytest.approx(15.0)}


def test_cash_record_series() -> None:
    figs = [
        *FIGS,
        fig("interest_expense", "2025-12-31", 3.0),
        fig("income_tax_expense", "2025-12-31", 4.0),
        fig("pretax_income", "2025-12-31", 20.0),
    ]
    calcs = [vars(c) for c in calc.history(figs, bank=False)]  # type: ignore[arg-type]
    rows = calc.series(calcs, calc.CASH_RECORD)
    assert [r["year_end"] for r in rows] == ["2025-12-31"]
    assert next(c for c in calcs if c["id"] == "cash_conversion_2025-12-31")["value"] == pytest.approx(
        (25 + 3 * 0.8) / (22 * 0.8) * 100
    )


def test_a_tax_charge_printed_in_brackets_is_an_expense() -> None:
    figs = [fig("pretax_income", "2025-12-31", 9166.0), fig("income_tax_expense", "2025-12-31", -2028.0),
            fig("net_income", "2025-12-31", 7138.0), fig("revenue", "2025-12-31", 24510.0),
            fig("pretax_income", "2024-12-31", 100.0), fig("income_tax_expense", "2024-12-31", -10.0),
            fig("net_income", "2024-12-31", 110.0),  # a real benefit: profit after tax is above profit before it
            fig("pretax_income", "2023-12-31", 100.0), fig("income_tax_expense", "2023-12-31", -20.0)]  # fmt: skip
    signs = calc.tax_signs(figs)  # type: ignore[arg-type]
    assert signs == {"income_tax_expense-2025-12-31": 2028.0}  # 2024 is a benefit; 2023 has no net income to tell
    for f in figs:
        f["value"] = signs.get(str(f["id"]), f["value"])
    v = by_id(calc.history(figs, bank=False))  # type: ignore[arg-type]
    assert v["tax_rate_2025-12-31"] == pytest.approx(2028 / 9166 * 100)
    assert calc.figure_checks(figs, bank=False) == [  # type: ignore[arg-type]
        "The effective tax rate for the year to 2023-12-31 works out at -20.0%, outside the usual range; the tax "
        "line may be a benefit, or may be printed with the opposite sign.",
        "The effective tax rate for the year to 2024-12-31 works out at -10.0%, outside the usual range; the tax "
        "line may be a benefit, or may be printed with the opposite sign.",
    ]


TTM_FIGS = [
    *FIGS, fig("diluted_eps", "2025-12-31", 1.1), fig("diluted_shares", "2026-09-30", 10., "quarter"),
    fig("operating_income", "2025-09-30", 16.0, "year_to_date"), fig("operating_income", "2026-09-30", 20.0, "year_to_date"),
    fig("net_income", "2025-09-30", 8.0, "year_to_date"), fig("net_income", "2026-09-30", 10.0, "year_to_date"),
    fig("diluted_eps", "2025-09-30", 0.8, "year_to_date"), fig("diluted_eps", "2026-09-30", 1.0, "year_to_date"),
    fig("operating_cash_flow", "2025-09-30", 21.0, "year_to_date"), fig("operating_cash_flow", "2026-09-30", 27.0, "year_to_date"),
    fig("capital_expenditures", "2025-09-30", -3.0, "year_to_date"), fig("capital_expenditures", "2026-09-30", 4.0, "year_to_date"),
    fig("depreciation_amortization", "2025-12-31", 4.0), fig("depreciation_amortization", "2025-09-30", 3.0, "year_to_date"),
    fig("depreciation_amortization", "2026-09-30", 3.5, "year_to_date"),
    fig("cash_and_equivalents", "2026-09-30", 50.0, "balance_sheet_date"),
    fig("long_term_debt", "2026-09-30", 20.0, "balance_sheet_date"),
]  # fmt: skip


def test_the_latest_twelve_months() -> None:
    v = by_id(calc.history(TTM_FIGS, bank=False))  # type: ignore[arg-type]
    assert v["ttm_revenue"] == pytest.approx(110 + 96 - 80)  # the year, plus this year to date, less last year's
    assert v["ttm_operating_income"] == pytest.approx(22 + 20 - 16)
    assert v["ttm_operating_margin"] == pytest.approx(26 / 126 * 100)
    assert v["ttm_diluted_eps"] == pytest.approx(1.1 + 1.0 - 0.8)
    assert v["ttm_free_cash_flow"] == pytest.approx((30 + 27 - 21) - (5 + 4 - 3))  # spending counted as an outflow
    assert v["ttm_ebitda"] == pytest.approx(26 + 4 + 3.5 - 3)
    assert v["ebitda_2025-12-31"] == pytest.approx(26.0)
    assert v["net_debt_to_ebitda"] == pytest.approx((20 - 50) / 30.5)  # the twelve months end on the balance sheet date
    assert calc.trailing(FIGS, "net_income") is None  # no year to date after the fiscal year  # type: ignore[arg-type]
    old = [f for f in TTM_FIGS if f["period_end"] != "2026-09-30"]
    # the only year to date is from before the fiscal year end
    assert calc.trailing(old, "revenue") is None  # type: ignore[arg-type]
    assert not [k for k in by_id(calc.history(TTM_FIGS, bank=True)) if k.startswith("ttm_") and k != "ttm_net_income"
                and k != "ttm_diluted_eps"]  # type: ignore[arg-type]  # fmt: skip


def test_cover_stock_pay_and_cash_returned() -> None:
    figs = [*FIGS, fig("interest_expense", "2025-12-31", 4.0), fig("stock_based_compensation", "2025-12-31", 3.0),
            fig("dividends_paid", "2025-12-31", 6.0), fig("share_repurchases", "2025-12-31", -9.0)]  # fmt: skip
    found = {c.id: c for c in calc.history(figs, bank=False)}  # type: ignore[arg-type]
    assert found["interest_cover_2025-12-31"].value == pytest.approx(5.5)
    assert found["fcf_after_stock_pay_2025-12-31"].value == pytest.approx(22.0)
    assert found["cash_returned_2025-12-31"].value == pytest.approx(15.0)
    one = {c.id: c for c in calc.history(figs[:-1], bank=False)}  # type: ignore[arg-type]
    assert "no share repurchases line was found" in one["cash_returned_2025-12-31"].formula
    price = {"price": 50.0, "date": "2026-01-15", "source": "a price source"}
    market = {c.id: c for c in calc.market_calcs(figs, list(found.values()), price, bank=False)}  # type: ignore[arg-type]
    assert market["cash_return_yield"].value == pytest.approx(15 / 500 * 100)


def test_figure_checks_catch_figures_that_do_not_fit_together() -> None:
    figs = [fig("net_income", "2025-12-31", 11.0), fig("diluted_shares", "2025-12-31", 10.0),
            fig("diluted_eps", "2025-12-31", 1.1), fig("revenue", "2025-12-31", 110.0), fig("revenue", "2024-12-31", 100.0)]  # fmt: skip
    assert calc.figure_checks(figs, bank=False) == []  # type: ignore[arg-type]
    figs[1]["value"] = 10_000.0  # shares in thousands beside a profit in millions
    figs[4]["value"] = 100_000.0
    notes = calc.figure_checks(figs, bank=False)  # type: ignore[arg-type]
    assert len(notes) == 2 and "Net income divided by diluted shares" in notes[0] and "fivefold" in notes[1]


def test_market_measures_for_the_latest_twelve_months() -> None:
    hist = calc.history(TTM_FIGS, bank=False)  # type: ignore[arg-type]
    price = {"price": 26.0, "date": "2026-11-17", "source": "a price source"}
    found = {c.id: c for c in calc.market_calcs(TTM_FIGS, hist, price, bank=False)}  # type: ignore[arg-type]
    assert found["price_to_earnings_ttm"].value == pytest.approx(26 / 1.3)
    assert "twelve months to 2026-09-30" in found["price_to_earnings_ttm"].label
    assert found["enterprise_value"].value == pytest.approx(260 + 20 - 50)
    assert found["ev_to_ebitda"].value == pytest.approx(230 / 30.5)


def cost(figs: list[dict[str, object]], bank: bool = False, **over: object) -> dict[str, calc.Calc]:
    hist = calc.history(figs, bank)  # type: ignore[arg-type]
    price = {"price": 26.0, "date": "2026-11-17", "source": "a price source"}
    rates = {"rate": 4.0, "date": "2026-11-17", "source": "a rates source", **over}
    beta = {"raw": 1.5, "weeks": 260, "end": "2026-11-14", "index": "an index", "source": "a price source"}
    known = [*hist, *calc.market_calcs(figs, hist, price, bank)]  # type: ignore[arg-type]
    return {c.id: c for c in calc.cost_of_capital(figs, known, rates, beta, bank)}  # type: ignore[arg-type]


def test_cost_of_capital_from_market_data() -> None:
    figs = [*TTM_FIGS, fig("interest_expense", "2025-12-31", 1.0), fig("pretax_income", "2025-12-31", 20.0),
            fig("income_tax_expense", "2025-12-31", 5.0)]  # fmt: skip
    found = cost(figs)
    beta = 0.67 * 1.5 + 0.33
    assert found["equity_beta"].value == pytest.approx(beta)
    assert found["cost_of_equity"].value == pytest.approx(4 + beta * 5)
    assert found["cost_of_debt"].value == pytest.approx(5.0)  # interest of 1 on debt of 20
    weight = 260 / 280  # market value of the shares over that plus the debt
    assert found["cost_of_capital"].value == pytest.approx(weight * (4 + beta * 5) + (1 - weight) * 5 * 0.75)
    rate = calc.derived_rate(list(found.values()), bank=False)
    assert rate and rate["name"] == "discount_rate" and rate["lower"] == rate["base"] == rate["upper"] == 10.2
    assert rate["derived"] and "calc:cost_of_capital" in rate["evidence"] and "calc:equity_beta" in rate["evidence"]
    no_interest = cost([f for f in figs if f["metric"] != "interest_expense"])
    assert (
        no_interest["cost_of_debt"].value == pytest.approx(5.5) and "convention" in no_interest["cost_of_debt"].formula
    )
    assert cost(figs, rate=None) == {}  # no Treasury yield: nothing is worked out, and the convention stands
    assert calc.derived_rate([], bank=False) is None
    no_debt = cost([f for f in figs if f["metric"] != "long_term_debt"])
    assert no_debt["cost_of_capital"].value == pytest.approx(no_debt["cost_of_equity"].value)


def test_a_bank_is_discounted_at_its_cost_of_equity() -> None:
    figs = [fig("total_equity", "2025-12-31", 100.0, "balance_sheet_date"), fig("diluted_shares", "2025-12-31", 10.0),
            fig("diluted_eps", "2025-12-31", 2.0)]  # fmt: skip
    found = cost(figs, bank=True)
    assert set(found) == {"risk_free_rate", "equity_beta", "cost_of_equity"}
    rate = calc.derived_rate(list(found.values()), bank=True)
    assert rate and rate["name"] == "cost_of_equity" and rate["base"] == pytest.approx(10.7)


def test_the_model_uses_trailing_flows_and_the_matching_interim_balance_sheet() -> None:
    hist = calc.history(TTM_FIGS, bank=False)  # type: ignore[arg-type]
    res = calc.valuation(TTM_FIGS, hist, assumptions(), bank=False)  # type: ignore[arg-type]
    assert res["problems"] == [] and res["base_period"] == "the trailing twelve months to 2026-09-30"
    base = res["scenarios"]["base"]
    assert base["equity_value"] == pytest.approx(base["enterprise_value"] + 50 - 20)
    assert base["fcf_year1"] == pytest.approx(126 * 1.05 * ((26 / 126) * 0.8 + 0.2 * 0.2) * 0.8 * 0.7)
    assert "calc:ttm_revenue" in res["calcs"][0]["inputs"]
    for missing in ("diluted_shares", "long_term_debt", "cash_and_equivalents", "revenue"):
        partial = [f for f in TTM_FIGS if (f["metric"], f["period_end"]) != (missing, "2026-09-30")]
        fallback = calc.valuation(
            partial, calc.history(partial, False), assumptions(), False, reported_quarter="2026-09-30"
        )
        assert fallback["scenarios"] and fallback["measurement_date"] == "2025-12-31" and fallback["start_note"]
    old = calc.valuation(FIGS, calc.history(FIGS, bank=False), assumptions(), bank=False)  # type: ignore[arg-type]
    assert old["base_period"] == "the fiscal year to 2025-12-31"  # no operating income for the year to date


def test_sensitivity_table_holds_the_base_value_at_its_centre() -> None:
    hist = calc.history(FIGS, bank=False)  # type: ignore[arg-type]
    res = calc.valuation(FIGS, hist, assumptions(discount_rate=(4.4, 4.4, 4.4), terminal_growth=(4, 4, 4)), bank=False)  # type: ignore[arg-type]
    grid = res["sensitivity"]
    assert (grid["rate"], grid["growth"]) == ("discount_rate", "terminal_growth")
    assert grid["rates"] == [3.4, 3.9, 4.4, 4.9, 5.4] and grid["growths"] == [3.5, 4.0, 4.5]
    assert grid["per_share"][2][1] == pytest.approx(res["scenarios"]["base"]["per_share"])
    assert grid["per_share"][0] == [None, None, None]  # a rate that does not exceed the growth has no value
    assert grid["per_share"][2][2] is None and grid["per_share"][4][0] is not None
    assert grid["per_share"][3][1] > grid["per_share"][4][1]  # a higher rate, a lower value


def test_fixed_stage_retains_every_original_scenario_value() -> None:
    saved = assumptions()
    hist = calc.history(FIGS, False)
    fixed = calc.valuation(FIGS, hist, saved, False, preserve_scenarios=True)
    for a in saved:
        assert fixed["assumptions"][a["name"]] == a


def test_average_common_equity_uses_common_earnings_and_both_books() -> None:
    figs = [
        fig("total_equity", "2023-12-31", 150, "balance_sheet_date"),
        fig("total_equity", "2022-12-31", 110, "balance_sheet_date"),
        fig("preferred_equity", "2023-12-31", 10, "balance_sheet_date"),
        fig("preferred_equity", "2022-12-31", 10, "balance_sheet_date"),
        fig("common_income", "2023-12-31", 24),
        fig("net_income", "2023-12-31", 25),
    ]
    r = next(c for c in calc.history(figs, True) if c.id == "return_on_equity_2023-12-31")
    assert r.value == 20 and len(r.inputs) == 5


def test_implied_path_reproduces_base_when_incremental_returns_are_below_discount_rate() -> None:
    a = {
        "revenue_growth": 3,
        "operating_margin": 20,
        "tax_rate": 25,
        "reinvestment_rate": 60,
        "discount_rate": 10,
        "terminal_growth": 2,
    }
    base = calc.dcf(100, 0.18, a)
    fixed = calc.dcf(100, 0.18, {**a, "fixed_roc": 0.05})
    assert fixed == pytest.approx(base)


def test_contraction_does_not_get_a_higher_return_on_recovery_than_base() -> None:
    hist = calc.history(FIGS, False)
    a = assumptions(
        revenue_growth=(-1.5, 0.5, 2),
        reinvestment_rate=(40, 25, 15),
        operating_margin=(9, 11.5, 13),
        terminal_growth=(2, 2, 2),
        discount_rate=(9, 9, 9),
    )
    v = calc.valuation(FIGS, hist, a, False)
    assert v["scenarios"]["lower"]["per_share"] < v["scenarios"]["base"]["per_share"]
    assert v["forecast_inputs"]["recovery_roc"] == pytest.approx(0.02)


def test_price_solver_rejects_growth_requiring_out_of_bounds_reinvestment() -> None:
    a = assumptions(revenue_growth=(1, 1, 1), reinvestment_rate=(50, 50, 50), terminal_growth=(2, 2, 2))
    hist = calc.history(FIGS, False)
    v = calc.valuation(FIGS, hist, a, False, {"date": "2025-12-31", "price": 1000})
    assert "No solution" in v["implied_note"] and "0% to 2% growth" in v["implied_note"]
    assert not any(k["id"] == "implied_revenue_growth" for k in v["calcs"])


@pytest.mark.parametrize("component", ["long_term_debt", "current_debt"])
def test_filed_debt_total_beats_a_partial_sum(component: str) -> None:
    rows = [
        fig(component, "2026-09-30", 30, "balance_sheet_date"),
        fig("long_term_debt_total", "2026-09-30", 32, "balance_sheet_date"),
    ]
    other = "current_debt" if component == "long_term_debt" else "long_term_debt"
    for facts in (rows, [*rows, fig(other, "2026-09-30", 5, "balance_sheet_date")]):
        total = calc.debt_total(facts)
        assert total and total["value"] == 32 and total["ids"] == [rows[-1]["id"]]


def test_combined_leases_require_nonoverlapping_debt_parts() -> None:
    end = "2025-12-31"
    data = [
        fig(name, end, 1.0, "balance_sheet_date")
        for name in (
            "short_borrowings",
            "finance_lease_total",
            "operating_lease_total",
            "current_debt",
            "long_term_debt",
        )
    ]
    data[-2]["definition"] = "LongTermDebtCurrent"
    data[-1]["definition"] = "LongTermDebt"
    assert "debt_including_leases" not in by_id(calc.history(data, False))
    data[-1]["definition"] = "LongTermDebtNoncurrent"
    assert by_id(calc.history(data, False))["debt_including_leases"] == 5.0
