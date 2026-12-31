import datetime as dt
from dataclasses import asdict
from typing import Any

import pytest

from metis_lite import contexts, financial_history, market_metrics, report, xbrl_facts
from metis_lite import figures as filing_figures
from metis_lite.figures import filed_authority
from metis_lite.scorecard_inputs import finite_number
from metis_lite.text import parse_number


def fig(metric: str, end: str, value: float, ptype: str = "fiscal_year") -> dict[str, Any]:
    out = {"id": f"{metric}-{end}", "metric": metric, "period_type": ptype, "period_end": end, "value": value}
    if ptype == "balance_sheet_date":
        unit = "shares" if metric == "common_shares_outstanding" else "USD"
        basis = {
            "common_shares_outstanding": "dei:EntityCommonStockSharesOutstanding",
            "long_term_debt": "LongTermDebtNoncurrent",
            "current_debt": "LongTermDebtCurrent",
            "long_term_debt_total": "LongTermDebt",
        }.get(metric, metric)
        out.update(
            confidence="Standard",
            unit=unit,
            basis=basis,
            issuer="1",
            currency="" if unit == "shares" else "USD",
            definition=basis,
        )
        out["authority"] = filed_authority(
            cik="1",
            metric=metric,
            basis=basis,
            start="",
            end=end,
            filed=(dt.date.fromisoformat(end) + dt.timedelta(days=30)).isoformat(),
            accession="0000000001-26-000001",
            unit=unit,
            scale="units",
            value=value,
            source="synthetic",
            passage=f"{metric} {value}",
        )
    return out


FIGS = [
    fig("revenue", "2024-12-31", 100.0), fig("revenue", "2025-12-31", 110.0),
    fig("operating_income", "2025-12-31", 22.0), fig("net_income", "2025-12-31", 11.0),
    fig("operating_cash_flow", "2025-12-31", 30.0), fig("capital_expenditures", "2025-12-31", -5.0),
    fig("cash_and_equivalents", "2025-12-31", 30.0, "balance_sheet_date"),
    fig("short_term_investments", "2025-12-31", 10.0, "balance_sheet_date"),
    fig("long_term_debt", "2025-12-31", 15.0, "balance_sheet_date"),
    fig("current_debt", "2025-12-31", 0.0, "balance_sheet_date"),
    fig("preferred_equity", "2025-12-31", 0.0, "balance_sheet_date"),
    fig("common_shares_outstanding", "2025-12-31", 10.0, "balance_sheet_date"),
    fig("total_equity", "2025-12-31", 50.0, "balance_sheet_date"),
    fig("diluted_shares", "2025-12-31", 10.0),
    fig("revenue", "2025-09-30", 80.0, "year_to_date"), fig("revenue", "2026-09-30", 96.0, "year_to_date"),
]  # fmt: skip
for row in FIGS:
    if row["metric"] == "revenue":
        row["period_start"] = row["period_end"][:4] + "-01-01"


def by_id(calcs: list[filing_figures.Calc]) -> dict[str, float]:
    return {c.id: c.value for c in calcs}


def test_scaling_and_parsing() -> None:
    assert parse_number("23,769") * filing_figures.SCALES["millions"] == 23_769e6
    assert parse_number("(1.5)") * filing_figures.SCALES["billions"] == -1.5e9
    assert parse_number("n/a") is None
    assert "unspecified" not in filing_figures.SCALES
    assert not finite_number(parse_number("nan"))


def test_history_growth_margins_and_cash() -> None:
    v = by_id(financial_history.history(FIGS, bank=False))  # type: ignore[arg-type]
    assert v["revenue_growth_2025-12-31"] == pytest.approx(10.0)
    assert v["operating_margin_2025-12-31"] == pytest.approx(20.0)
    assert v["net_margin_2025-12-31"] == pytest.approx(10.0)
    assert v["free_cash_flow_2025-12-31"] == pytest.approx(25.0)  # capital spending counted as an outflow
    assert v["revenue_growth_ytd_2026-09-30"] == pytest.approx(20.0)
    assert v["net_debt"] == pytest.approx(-25.0)
    assert v["return_on_equity_2025-12-31"] == pytest.approx(22.0)


def test_return_on_equity_leaves_out_the_profit_of_other_owners() -> None:
    """Freeport, Simon Property and Interactive Brokers tag only the profit of the whole group as net income."""
    day = "2025-12-31"
    whole = fig("net_income", day, 40.0) | {"definition": "ProfitLoss"}
    figs = [fig("revenue", day, 100.0), fig("total_equity", day, 200.0, "balance_sheet_date"), whole]
    ours = fig("common_income", day, 20.0)
    found = {c.id: c for c in financial_history.history([*figs, ours], bank=False)}
    assert found[f"return_on_equity_{day}"].value == pytest.approx(10.0)
    assert ours["id"] in found[f"return_on_equity_{day}"].inputs
    assert found[f"net_margin_{day}"].value == pytest.approx(40.0)  # the group's profit over the group's sales
    alone = by_id(financial_history.history(figs, bank=False))  # no other owners' share is filed
    assert alone[f"return_on_equity_{day}"] == pytest.approx(20.0)
    shares = [fig("diluted_shares", day, 10.0), fig("diluted_eps", day, 2.0)]
    assert financial_history.figure_checks([*figs, ours, *shares], bank=False) == []
    own = [whole | {"definition": "NetIncomeLoss"}, ours, *shares]  # U.S. Bancorp: preferred dividends make the gap
    assert financial_history.figure_checks(own, bank=True) == []
    # Primerica tags its profit before a loss on a closed business as the common shareholders'. Net income fits.
    closed = [fig("net_income", day, 20.0), fig("common_income", day, 31.0), *shares]
    assert financial_history.figure_checks(closed, bank=False) == []
    # Common shareholders' profit is after preferred dividends, so their equity leaves out the preferred shares.
    preferred = [fig("preferred_equity", day, 40.0, "balance_sheet_date")]
    assert by_id(financial_history.history([*figs, ours, *preferred], bank=False))[f"return_on_equity_{day}"] == 12.5
    same = whole | {"value": 20.0}  # Invesco has filed the common shareholders' profit as its net income
    figures = [*figs[:-1], same, ours, *preferred]
    assert by_id(financial_history.history(figures, bank=False))[f"return_on_equity_{day}"] == 12.5
    unsettled = [*preferred, fig("preferred_equity", day, 60.0, "balance_sheet_date")]
    assert f"return_on_equity_{day}" not in by_id(financial_history.history([*figs, ours, *unsettled], bank=False))


def test_growth_this_year_compares_the_same_months_when_earlier_quarters_are_known_too() -> None:
    """Splunk's quarterly reports give sales for three, six and nine months. The growth had disappeared."""
    half = fig("revenue", "2026-06-30", 55.0, "year_to_date") | {"period_start": "2026-01-01"}
    calcs = by_id(financial_history.history([*FIGS, half], bank=False))  # type: ignore[arg-type]
    assert calcs["revenue_growth_ytd_2026-09-30"] == pytest.approx(20.0)
    whole_year = fig("revenue", "2026-12-31", 130.0) | {
        "period_start": "2026-01-01"
    }  # Apple's last nine months are old
    calcs = by_id(financial_history.history([*FIGS, half, whole_year], bank=False))  # type: ignore[arg-type]
    assert "revenue_growth_ytd_2026-09-30" not in calcs


def test_free_cash_flow_and_the_charts_do_not_depend_on_a_filed_sales_total() -> None:
    """A year whose sales are unknown keeps its cash flow, and no chart ends in an older year as if it were the latest."""
    without = [f for f in FIGS if (f["metric"], f["period_end"]) != ("revenue", "2025-12-31")]
    without += [fig("revenue", "2023-12-31", 90.0), fig("operating_income", "2023-12-31", 9.0),
                fig("operating_income", "2024-12-31", 9.0), fig("operating_cash_flow", "2024-12-31", 20.0),
                fig("capital_expenditures", "2024-12-31", -5.0)]  # fmt: skip
    calcs = financial_history.history(without, bank=False)  # type: ignore[arg-type]
    v = by_id(calcs)
    assert v["free_cash_flow_2025-12-31"] == pytest.approx(25.0) and "fcf_margin_2025-12-31" not in v
    drawn = report.charts(without, [asdict(c) for c in calcs])
    assert "Free cash flow" in drawn and "Revenue" not in drawn and "Operating margin" not in drawn


def test_bank_history() -> None:
    figs = [
        fig("net_interest_income", "2025-12-31", 80.0), fig("noninterest_income", "2025-12-31", 20.0),
        fig("noninterest_expense", "2025-12-31", 55.0), fig("net_interest_income", "2024-12-31", 72.0),
        fig("noninterest_income", "2024-12-31", 18.0),
        fig("revenue", "2023-12-31", 10.0), fig("revenue", "2025-12-31", 500.0),
        fig("revenue", "2025-09-30", 50.0, "year_to_date"), fig("revenue", "2026-09-30", 100.0, "year_to_date"),
        fig("total_deposits", "2025-12-31", 1200.0, "balance_sheet_date"),
    ]  # fmt: skip
    v = by_id(financial_history.history(figs, bank=True))  # type: ignore[arg-type]
    assert "revenue_growth_ytd_2026-09-30" not in v and "revenue_growth_2024-12-31" not in v
    assert v["total_revenue_2025-12-31"] == 100.0
    assert v["revenue_growth_2025-12-31"] == pytest.approx(100 / 90 * 100 - 100)
    assert v["efficiency_ratio_2025-12-31"] == pytest.approx(55.0)


def test_growth_needs_consecutive_years() -> None:
    figs = [fig("revenue", "2023-12-31", 100.0), fig("revenue", "2025-12-31", 121.0)]
    assert "revenue_growth_2025-12-31" not in by_id(financial_history.history(figs, bank=False))  # type: ignore[arg-type]


def test_net_debt_needs_one_date() -> None:
    figs = [fig("cash_and_equivalents", "2025-12-31", 10.0, "balance_sheet_date"),
            fig("long_term_debt", "2025-09-30", 5.0, "balance_sheet_date")]  # fmt: skip
    assert "net_debt" not in by_id(financial_history.history(figs, bank=False))  # type: ignore[arg-type]


def test_net_debt_reconciles_marketables_before_subtracting_them():
    end = "2025-12-31"
    line = fig("statement_marketable_debt", end, 4.0, "balance_sheet_date")
    other = fig("statement_marketable_debt", end, 7.0, "balance_sheet_date")
    other["id"] = "another-filing"
    net = by_id(financial_history.history(FIGS, False))["net_debt"]
    assert by_id(financial_history.history([*FIGS, line, line], False))["net_debt"] == net - 4
    for rows in ([line, other], [other, line]):
        assert "net_debt" not in by_id(financial_history.history([*FIGS, *rows], False))
    for change in ({"cik": "2"}, {"currency": "CAD"}):
        foreign = dict(line, authority={**line["authority"], **change})
        assert "net_debt" not in by_id(financial_history.history([*FIGS, foreign], False))


@pytest.mark.parametrize("bank", [True, False])
def test_rival_growth_does_not_cross_a_currency_change(bank):
    metrics = ["net_interest_income", "noninterest_income"] if bank else ["revenue"]
    rows = [
        dict(fig(metric, day, amount), company="PEER", currency=currency)
        for day, amount, currency in [("2024-12-31", 80, "USD"), ("2025-12-31", 110, "CAD")]
        for metric in metrics
    ]
    found = by_id(financial_history.rival_calcs(rows))
    assert "rival_PEER_revenue_2025-12-31" in found
    assert "rival_PEER_revenue_growth_2025-12-31" not in found


def test_rival_calcs() -> None:
    figs = [{**fig("revenue", "2025-12-31", 110.0), "company": "RVA"}, {**fig("revenue", "2024-12-31", 100.0), "company": "RVA"},
            {**fig("operating_income", "2025-12-31", 11.0), "company": "RVA"}]  # fmt: skip
    v = by_id(financial_history.rival_calcs(figs))  # type: ignore[arg-type]
    assert v["rival_RVA_revenue_growth_2025-12-31"] == pytest.approx(10.0)
    assert v["rival_RVA_operating_margin_2025-12-31"] == pytest.approx(10.0)


def test_bank_rival_revenue_is_interest_plus_fees() -> None:
    figs = [{**fig(m, e, v), "company": "BNK"} for m, e, v in (
        ("net_interest_income", "2025-12-31", 80.0), ("noninterest_income", "2025-12-31", 20.0),
        ("net_interest_income", "2024-12-31", 70.0), ("noninterest_income", "2024-12-31", 10.0),
        ("net_income", "2025-12-31", 25.0))]  # fmt: skip
    v = by_id(financial_history.rival_calcs(figs))  # type: ignore[arg-type]
    assert v["rival_BNK_revenue_2025-12-31"] == pytest.approx(100.0)
    assert v["rival_BNK_revenue_growth_2025-12-31"] == pytest.approx(25.0)
    assert v["rival_BNK_net_margin_2025-12-31"] == pytest.approx(25.0)


def test_a_tax_benefit_gives_a_negative_tax_rate() -> None:
    figs = [fig("pretax_income", "2025-12-31", 100.0), fig("income_tax_expense", "2025-12-31", -10.0),
            fig("revenue", "2025-12-31", 500.0)]  # fmt: skip
    v = by_id(financial_history.history(figs, bank=False))  # type: ignore[arg-type]
    assert v["tax_rate_2025-12-31"] == pytest.approx(-10.0)


def test_cash_record_series() -> None:
    figs = [
        *FIGS,
        fig("interest_expense", "2025-12-31", 3.0),
        fig("income_tax_expense", "2025-12-31", 4.0),
        fig("pretax_income", "2025-12-31", 20.0),
    ]
    calcs = [vars(c) for c in financial_history.history(figs, bank=False)]  # type: ignore[arg-type]
    assert next(c for c in calcs if c["id"] == "cash_conversion_2025-12-31")["value"] == pytest.approx(
        (25 + 3 * 0.8) / (22 * 0.8) * 100
    )


def test_a_tax_charge_printed_in_brackets_is_an_expense() -> None:
    figs = [fig("pretax_income", "2025-12-31", 9166.0), fig("income_tax_expense", "2025-12-31", -2028.0),
            fig("net_income", "2025-12-31", 7138.0), fig("revenue", "2025-12-31", 24510.0),
            fig("pretax_income", "2024-12-31", 100.0), fig("income_tax_expense", "2024-12-31", -10.0),
            fig("net_income", "2024-12-31", 110.0),  # a real benefit: profit after tax is above profit before it
            fig("pretax_income", "2023-12-31", 100.0), fig("income_tax_expense", "2023-12-31", -20.0)]  # fmt: skip
    signs = filing_figures.tax_signs(figs)  # type: ignore[arg-type]
    assert signs == {"income_tax_expense-2025-12-31": 2028.0}  # 2024 is a benefit; 2023 has no net income to tell
    for f in figs:
        f["value"] = signs.get(str(f["id"]), f["value"])
    v = by_id(financial_history.history(figs, bank=False))  # type: ignore[arg-type]
    assert v["tax_rate_2025-12-31"] == pytest.approx(2028 / 9166 * 100)
    assert financial_history.figure_checks(figs, bank=False) == [  # type: ignore[arg-type]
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
    fig("current_debt", "2026-09-30", 0.0, "balance_sheet_date"),
    fig("short_term_investments", "2026-09-30", 0.0, "balance_sheet_date"),
    fig("preferred_equity", "2026-09-30", 0.0, "balance_sheet_date"),
    fig("common_shares_outstanding", "2026-09-30", 10., "balance_sheet_date"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("metric", "omitted"),
    [
        ("revenue", "ttm_operating_margin"),
        ("capital_expenditures", "ttm_free_cash_flow"),
        ("depreciation_amortization", "ttm_ebitda"),
    ],
)
def test_trailing_ratios_reconcile_the_full_period_not_just_the_last_day(metric, omitted):
    rows = [
        dict(f, period_end="2025-09-27") if f["metric"] == metric and f["period_end"] == "2025-09-30" else f
        for f in TTM_FIGS
    ]
    assert filing_figures.trailing(rows, metric)
    found = by_id(financial_history.history(rows, bank=False))
    assert "ttm_operating_income" in found and omitted not in found


def test_trailing_history_does_not_guess_between_comparative_periods():
    extra = fig("revenue", "2025-09-27", 85, "year_to_date")
    for rows in ([extra, *TTM_FIGS], [*TTM_FIGS, extra]):
        assert not filing_figures.trailing_parts(rows, "revenue")


def test_trailing_history_checks_the_issuer_and_currency_of_the_source():
    rows = [dict(f, authority={"cik": "01", "currency": "USD"}) for f in TTM_FIGS if f["metric"] == "revenue"]
    current = next(f for f in rows if f["period_end"] == "2026-09-30")
    assert filing_figures.trailing(rows, "revenue")
    for cik, currency in [(2, "USD"), (1, "EUR")]:
        current["authority"] = {"cik": cik, "currency": currency}
        assert not filing_figures.trailing(rows, "revenue")


def test_the_latest_twelve_months() -> None:
    v = by_id(financial_history.history(TTM_FIGS, bank=False))  # type: ignore[arg-type]
    assert v["ttm_revenue"] == pytest.approx(110 + 96 - 80)  # the year, plus this year to date, less last year's
    assert v["ttm_operating_income"] == pytest.approx(22 + 20 - 16)
    assert v["ttm_operating_margin"] == pytest.approx(26 / 126 * 100)
    assert v["ttm_free_cash_flow"] == pytest.approx((30 + 27 - 21) - (5 + 4 - 3))  # spending counted as an outflow
    assert v["ttm_ebitda"] == pytest.approx(26 + 4 + 3.5 - 3)
    assert v["ebitda_2025-12-31"] == pytest.approx(26.0)
    assert v["net_debt_to_ebitda"] == pytest.approx((20 - 50) / 30.5)  # the twelve months end on the balance sheet date
    # no year to date after the fiscal year
    assert filing_figures.trailing(FIGS, "net_income") is None  # type: ignore[arg-type]
    old = [f for f in TTM_FIGS if f["period_end"] != "2026-09-30"]
    # the only year to date is from before the fiscal year end
    assert filing_figures.trailing(old, "revenue") is None  # type: ignore[arg-type]
    assert not [k for k in by_id(financial_history.history(TTM_FIGS, bank=True)) if k.startswith("ttm_") and k != "ttm_net_income"]  # type: ignore[arg-type]  # fmt: skip


def test_cover_stock_pay_and_cash_returned_needs_both_cash_flow_lines() -> None:
    figs = [*FIGS, fig("interest_expense", "2025-12-31", 4.0), fig("stock_based_compensation", "2025-12-31", 3.0),
            fig("dividends_paid", "2025-12-31", 6.0), fig("share_repurchases", "2025-12-31", -9.0)]  # fmt: skip
    found = {c.id: c for c in financial_history.history(figs, bank=False)}  # type: ignore[arg-type]
    assert found["interest_cover_2025-12-31"].value == pytest.approx(5.5)
    assert "gross interest expense" in found["interest_cover_2025-12-31"].label  # what the code divides by
    assert found["fcf_after_stock_pay_2025-12-31"].value == pytest.approx(22.0)
    assert found["cash_returned_2025-12-31"].value == pytest.approx(15.0)
    for lone in (figs[:-1], [*figs[:-2], figs[-1]]):  # only dividends, then only buybacks
        one = [c.id for c in financial_history.history(lone, bank=False)]  # type: ignore[arg-type]
        assert not [k for k in one if k.startswith("cash_returned")]


@pytest.mark.parametrize(("interest", "used"), [(4.0, True), (0.0, True), (-4.0, False)])
def test_interest_filed_as_a_negative_amount_is_not_added_to_cash_flow(interest: float, used: bool) -> None:
    figs = [*FIGS, fig("interest_expense", "2025-12-31", interest), fig("pretax_income", "2025-12-31", 20.0),
            fig("income_tax_expense", "2025-12-31", 5.0)]  # fmt: skip
    found = by_id(financial_history.history(figs, bank=False))  # type: ignore[arg-type]
    assert ("fcff_2025-12-31" in found) == used and ("cash_conversion_2025-12-31" in found) == used
    notes = [n for n in financial_history.figure_checks(figs, bank=False) if "nterest" in n]  # type: ignore[arg-type]
    assert used != any("negative amount" in n for n in notes) and not any("net interest income" in n for n in notes)


@pytest.mark.parametrize(
    "tag", ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"]
)
def test_every_standard_dividend_cash_flow_line_is_read_beside_buybacks(tag: str) -> None:
    def units(val: float) -> dict[str, Any]:
        row = dict(start="2025-01-01", end="2025-12-31", filed="2026-02-01", form="10-K", val=val, accn="a")
        return {"units": {"USD": [row]}}

    names = {"Revenues": 100.0, tag: 55.5, "PaymentsForRepurchaseOfCommonStock": 17.0}
    raw = {"cik": 1, "facts": {"us-gaap": {name: units(val) for name, val in names.items()}}}
    found = {r["tag"]: r["val"] for r in xbrl_facts.extract(raw, "2026-03-01")["rows"]}
    assert found[tag] == 55.5
    assert tag in xbrl_facts.TAGS["dividends_paid"]


def test_figure_checks_catch_figures_that_do_not_fit_together() -> None:
    figs = [fig("net_income", "2025-12-31", 11.0), fig("diluted_shares", "2025-12-31", 10.0),
            fig("diluted_eps", "2025-12-31", 1.1), fig("revenue", "2025-12-31", 110.0), fig("revenue", "2024-12-31", 100.0)]  # fmt: skip
    assert financial_history.figure_checks(figs, bank=False) == []  # type: ignore[arg-type]
    figs[1]["value"] = 10_000.0  # shares in thousands beside a profit in millions
    figs[4]["value"] = 100_000.0
    notes = financial_history.figure_checks(figs, bank=False)  # type: ignore[arg-type]
    assert len(notes) == 2 and "Net income divided by diluted shares" in notes[0] and "fivefold" in notes[1]


def a_beta(raw: float, end: str) -> dict[str, Any]:
    """A measured beta with the fields the pipeline always saves."""
    return dict(
        raw=raw, weeks=260, end=end, index="SPY", source="a price source", observations=[{"start_date": "2021-11-12"}]
    )


def cost(figs: list[dict[str, object]], bank: bool = False, **over: object) -> dict[str, filing_figures.Calc]:
    hist = financial_history.history(figs, bank)  # type: ignore[arg-type]
    cap = filing_figures.Calc("market_value", "Filed shares times price", 260.0, "usd", "10 Ã— 26", ["shares", "close"])
    rates = {"rate": 4.0, "date": "2026-11-17", "source": "a rates source", **over}
    tax = max((c for c in hist if c.id.startswith("tax_rate_")), key=lambda c: c.id, default=None)
    return {
        c.id: c for c in market_metrics.cost_of_capital(figs, tax, cap.value, rates, a_beta(1.5, "2026-11-14"), bank)
    }  # type: ignore[arg-type]


def test_cost_of_capital_from_market_data() -> None:
    figs = [*TTM_FIGS, fig("interest_expense", "2026-09-30", 1.0), fig("pretax_income", "2025-12-31", 20.0),
            fig("income_tax_expense", "2025-12-31", 5.0)]  # fmt: skip
    found = cost(figs)
    beta = 0.67 * 1.5 + 0.33
    assert found["equity_beta"].value == pytest.approx(beta)
    assert found["cost_of_equity"].value == pytest.approx(4 + beta * 5)
    assert found["cost_of_debt"].value == pytest.approx(1 / 17.5 * 100)  # interest of 1 on debt of 15, then 20
    weight = 260 / 280  # market value of the shares over that plus the debt
    assert found["cost_of_capital"].value == pytest.approx(weight * (4 + beta * 5) + (1 - weight) * 1 / 17.5 * 75)
    assert "cost of equity x 92.9% + cost of debt x (1 - tax rate) x 7.1%" in found["cost_of_capital"].formula  # 100%
    rate = market_metrics.derived_rate(list(found.values()), bank=False)
    assert rate and rate["name"] == "discount_rate" and rate["lower"] == rate["base"] == rate["upper"] == 10.2
    assert rate["derived"] and "calc:cost_of_capital" in rate["evidence"] and "calc:equity_beta" in rate["evidence"]
    no_interest = cost([f for f in figs if f["metric"] != "interest_expense"])
    # Without filed interest, the cost of debt sits at the cost of equity, the top of its plausible range, and the
    # materiality test goes down from there to the risk-free rate.
    unfiled = no_interest["cost_of_debt"]
    assert unfiled.value == no_interest["cost_of_equity"].value and unfiled.estimate
    assert unfiled.uncertainty == pytest.approx(4 - no_interest["cost_of_equity"].value)
    assert no_interest["cost_of_capital"].uncertainty == pytest.approx((1 - weight) * 0.75 * unfiled.uncertainty)
    missing = market_metrics.model_capital([], [], {"valuation_date": "2025-12-31"}, {}, {}, {}, bank=False, bridge={})
    assert missing["status"] == "unavailable" and "Treasury" in missing["reason"]
    assert market_metrics.derived_rate([], bank=False) is None
    no_debt = cost([f for f in figs if f["metric"] != "long_term_debt"])
    assert "cost_of_capital" not in no_debt
    zero_debt = cost(
        [f for f in figs if f["metric"] != "long_term_debt"]
        + [fig("long_term_debt", "2026-09-30", 0, "balance_sheet_date")]
    )
    assert zero_debt["cost_of_capital"].value == pytest.approx(zero_debt["cost_of_equity"].value)


def test_a_bank_is_discounted_at_its_cost_of_equity() -> None:
    figs = [fig("total_equity", "2025-12-31", 100.0, "balance_sheet_date"), fig("diluted_shares", "2025-12-31", 10.0),
            fig("diluted_eps", "2025-12-31", 2.0),
            fig("common_shares_outstanding", "2025-12-31", 10.0, "balance_sheet_date")]  # fmt: skip
    found = cost(figs, bank=True)
    assert set(found) == {"risk_free_rate", "equity_beta", "cost_of_equity"}
    rate = market_metrics.derived_rate(list(found.values()), bank=True)
    assert rate and rate["name"] == "cost_of_equity" and rate["base"] == pytest.approx(10.7)


def test_average_common_equity_uses_common_earnings_and_both_books() -> None:
    figs = [
        fig("total_equity", "2023-12-31", 150, "balance_sheet_date"),
        fig("total_equity", "2022-12-31", 110, "balance_sheet_date"),
        fig("preferred_equity", "2023-12-31", 10, "balance_sheet_date"),
        fig("preferred_equity", "2022-12-31", 10, "balance_sheet_date"),
        fig("common_income", "2023-12-31", 24),
        fig("net_income", "2023-12-31", 25),
        fig("net_income", "2022-12-31", 22),
    ]
    bank = {c.id: c for c in financial_history.history(figs, True)}
    roe = bank["return_on_equity_2023-12-31"]
    assert roe.value == 20 and len(roe.inputs) == 5
    growth = bank["equity_growth_2023-12-31"]
    assert growth.value == pytest.approx(40) and set(growth.inputs) == {f["id"] for f in figs[:4]}
    general = by_id(financial_history.history(figs, False))
    assert general["equity_growth_2023-12-31"] == pytest.approx(100 * (150 / 110 - 1))


@pytest.mark.parametrize("metric", ["statement_preferred", "total_equity"])
def test_bank_ratios_do_not_depend_on_the_order_of_conflicting_disclosures(metric):
    start, end = "2024-12-31", "2025-12-31"
    facts = [
        fig("total_equity", start, 110, "balance_sheet_date"),
        fig("total_equity", end, 150, "balance_sheet_date"),
        fig("preferred_equity", start, 10, "balance_sheet_date"),
        fig("preferred_equity", end, 10, "balance_sheet_date"),
        fig("common_income", end, 24),
        fig("net_income", end, 25),
        fig("net_income", start, 20),
    ]
    conflict = dict(fig(metric, end, 30, "balance_sheet_date"), id="other_disclosure")
    for rows in ([*facts, conflict], [conflict, *facts]):
        result = by_id(financial_history.history(rows, True))
        assert {f"equity_growth_{end}", f"return_on_equity_{end}"}.isdisjoint(result)


def test_matching_equity_disclosures_keep_a_consistent_basis_across_years():
    facts = []
    for day, equity, key in [("2024-12-31", 110, "a"), ("2025-12-31", 150, "z")]:
        facts.extend(
            [
                dict(fig(metric, day, 24), currency="USD", issuer="1", definition=metric)
                for metric in ("common_income", "net_income")
            ]
        )
        for metric, amount, basis, other in [
            ("total_equity", equity, "StockholdersEquity", "total_equity"),
            ("preferred_equity", 10, "PreferredStockValue", "PreferredStockValueOutstanding"),
        ]:
            row = fig(metric, day, amount, "balance_sheet_date")
            facts.append(dict(row, id=key + row["id"], definition=basis, authority=dict(row["authority"], basis=basis)))
            facts.append(dict(row, id="m" + row["id"], definition=other, authority=dict(row["authority"], basis=other)))
    for rows in (facts, facts[::-1]):
        notes = []
        results = by_id(contexts.checked(financial_history.history(rows, True), rows, notes))
        assert not notes
        assert results["equity_growth_2025-12-31"] == pytest.approx(40)
        assert results["return_on_equity_2025-12-31"] == pytest.approx(20)


def test_common_book_excludes_consolidated_equity_that_includes_other_owners():
    day = "2025-12-31"
    total = fig("total_equity", day, 100, "balance_sheet_date")
    preferred = fig("preferred_equity", day, 10, "balance_sheet_date")
    total["authority"]["basis"] = "us-gaap:StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    assert filing_figures.book_equity([total, preferred], day, common=True) is None


@pytest.mark.parametrize("component", ["long_term_debt", "current_debt"])
def test_filed_debt_total_beats_a_partial_sum(component: str) -> None:
    rows = [
        fig(component, "2026-09-30", 30, "balance_sheet_date"),
        fig("long_term_debt_total", "2026-09-30", 32, "balance_sheet_date"),
    ]
    other = "current_debt" if component == "long_term_debt" else "long_term_debt"
    total = filing_figures.debt_total(rows)
    assert total and total["value"] == 32 and total["ids"] == [rows[-1]["id"]]
    assert filing_figures.debt_total([*rows, fig(other, "2026-09-30", 2, "balance_sheet_date")]) == total
    assert filing_figures.debt_total([*rows, fig(other, "2026-09-30", 5, "balance_sheet_date")]) is None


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
    data[-1] = fig("long_term_debt_total", end, 0.5, "balance_sheet_date")
    assert "debt_including_leases" not in by_id(financial_history.history(data, False))
    data[-1] = fig("long_term_debt", end, 1.0, "balance_sheet_date")
    assert by_id(financial_history.history(data, False))["debt_including_leases"] == 5.0
    old_debt = filing_figures.debt_total(data)
    next_end = "2026-03-31"
    new_leases = [dict(row, period_end=next_end) for row in data if "_lease_" in row["metric"]]
    reported, adjusted = financial_history.debt_and_leases(new_leases, next_end, old_debt)
    assert set(reported) == {"finance_lease_total", "operating_lease_total"} and adjusted is None


def test_depreciation_alone_stands_for_d_and_a_only_without_separate_amortization() -> None:
    def units(val: float) -> dict[str, Any]:
        row = dict(start="2025-01-01", end="2025-12-31", filed="2026-02-01", form="10-K", val=val, accn="a")
        return {"units": {"USD": [row]}}

    def da_tags(names: dict[str, float]) -> set[str]:
        raw = {"cik": 1, "facts": {"us-gaap": {name: units(val) for name, val in {"Revenues": 100.0, **names}.items()}}}
        rows = xbrl_facts.extract(raw, "2026-03-01")["rows"]
        return {r["tag"] for r in rows if r["tag"] in xbrl_facts.TAGS["depreciation_amortization"]}

    assert da_tags({"Depreciation": 0.6}) == {"Depreciation"}
    assert da_tags({"Depreciation": 0.6, "AmortizationOfIntangibleAssets": 5.7}) == set()
    assert da_tags(
        {"Depreciation": 0.6, "AmortizationOfIntangibleAssets": 5.7, "DepreciationAndAmortization": 6.3}
    ) == {"DepreciationAndAmortization"}


def test_cash_interest_label_states_that_capitalized_interest_is_excluded() -> None:
    assert "net of capitalized interest" in filing_figures.METRICS["statement_cash_interest"]


def test_growth_between_a_53_week_and_a_52_week_year_says_so():
    figs = [
        fig("revenue", "2023-09-30", 371.0),
        fig("revenue", "2024-09-28", 380.0),
        fig("revenue", "2025-09-27", 400.0),
    ]
    for row, start in zip(figs, ("2022-09-25", "2023-10-01", "2024-09-29"), strict=True):
        row["period_start"] = start
    labels = {c.id: c.label for c in financial_history.history(figs, bank=False)}  # type: ignore[arg-type]
    assert labels["revenue_growth_2024-09-28"].endswith("comparing a 53-week year with a 52-week year")
    assert labels["revenue_growth_2025-09-27"] == "Revenue growth, year to 2025-09-27"


def test_trailing_total_refuses_a_prior_interim_restated_after_the_fiscal_year():
    def row(end: str, value: float, ptype: str, filed: str) -> dict[str, Any]:
        return {**fig("revenue", end, value, ptype), "authority": {"filed": filed}}

    annual = row("2024-12-31", 1000.0, "fiscal_year", "2025-02-20")
    current = row("2025-03-31", 200.0, "year_to_date", "2025-05-01")
    # The 10-Q recast last year's quarter after the 10-K: the year and the comparative are on different bases.
    recast = {
        **row("2024-03-31", 180.0, "year_to_date", "2025-05-01"),
        "superseded_values": [{"filed": "2024-05-01", "value": 250.0}],
    }
    assert filing_figures.trailing_parts([annual, current, recast], "revenue") == []  # type: ignore[arg-type]
    # A restatement already filed before the 10-K is the basis the fiscal year uses.
    earlier = {
        **recast,
        "authority": {"filed": "2024-11-01"},
        "superseded_values": [{"filed": "2024-05-01", "value": 250.0}],
    }
    assert filing_figures.trailing_parts([annual, current, earlier], "revenue") == [annual, current, earlier]  # type: ignore[arg-type]
