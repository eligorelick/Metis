"""Arithmetic and filing-date regressions from the independent valuation review."""

from datetime import date

import pytest
from test_calc import fig

from metis_lite import (
    market,
    report_presentation,
    report_valuation,
    scenario_model,
    scorecard,
    valuation,
    verify,
)
from metis_lite.assumptions import DRIVERS, LONG_RUN, REINVESTMENT, SCENARIOS, parameter

DATE = "2024-12-29"
COMPANY = {"ticker": "EX", "as_of": "2026-11-26"}
DCF = {"revenue_growth": 0.0, "operating_margin": 10.0, "tax_rate": 0.0, REINVESTMENT: 0.0, LONG_RUN: 0.0,
       "discount_rate": 10.0, "terminal_growth": 0.0}  # fmt: skip
FILLED = {"revenue_growth": (-2.0, 3.0, 8.0), "operating_margin": (5.0, 10.0, 15.0), "tax_rate": (25.0,) * 3,
          REINVESTMENT: (30.0,) * 3, LONG_RUN: (40.0, 30.0, 30.0), "discount_rate": (10.0,) * 3,
          "terminal_growth": (2.0,) * 3, "return_on_equity": (8.0, 11.0, 14.0), "cost_of_equity": (10.0,) * 3,
          "long_term_growth": (2.0,) * 3, "payout_rate": (50.0,) * 3}  # fmt: skip


@pytest.fixture(autouse=True)
def evidence_for_every_driver(monkeypatch):
    """These regressions test dates, shares and the bridge, so a driver the short fixtures leave unsupported gets
    fixed company evidence."""
    chosen = scenario_model.drivers.scenario_assumptions

    def filled(history, bank, as_of, rate):
        found = chosen(history, bank, as_of, rate)
        return {n: found.get(n) or parameter(n, FILLED[n], "company", "fixture", as_of, []) for n in DRIVERS[bank]}

    monkeypatch.setattr(scenario_model.drivers, "scenario_assumptions", filled)


def balance(metric, value, end=DATE):
    return fig(metric, end, value, "balance_sheet_date")


def zero_equity_claims(end=DATE):
    return [balance("preferred_equity", 0, end), balance("minority_interest", 0, end)]


def _filed_eps(source, end, *classes):
    start = date.fromisoformat(end).replace(year=int(end[:4]) - 1).isoformat()
    rows = []
    for cls in classes:
        row = fig("diluted_eps", end, 2)
        row.update(
            id=f"eps-{end}-{cls}",
            period_start=start,
            unit="USD/shares",
            currency="USD",
            authority=dict(
                source,
                start=start,
                end=end,
                metric="diluted_eps",
                value=2,
                unit="USD/shares",
                currency="USD",
                security_class=cls,
                basis="us-gaap:EarningsPerShareDiluted",
                dimensions={},
            ),
        )
        rows.append(row)
    return rows


@pytest.mark.parametrize(
    ("ticker", "classes"),
    [("SENEA", ("common", "common")), ("GTN", ("custom:CommonStockNoParValueMember", "A")), ("WTS", ("A", "B"))],
)
def test_share_selection_counts_each_filed_common_class(ticker, classes):
    anchor, cover = "2025-09-30", "2025-10-23"
    members = (
        ("us-gaap:CommonClassAMember", "us-gaap:CommonClassBMember")
        if ticker != "GTN"
        else ("custom:CommonStockNoParValueMember", "custom:ClassACommonStockNoParValueMember")
    )
    rows = []
    for end, values in ((anchor, (80, 20)), (cover, (81, 20))):
        for i, (value, member, name) in enumerate(zip(values, members, classes, strict=True)):
            row = balance("common_shares_outstanding", value, end)
            row.update(
                id=row["id"] + str(i),
                share_classes=list(classes),
                common_listings=[dict(symbol=ticker, security_class="common" if ticker == "GTN" else "A")],
            )
            row["authority"].update(security_class=name, dimensions={"us-gaap:StatementClassOfStockAxis": member})
            rows.append(row)
    eps = _filed_eps(rows[0]["authority"], anchor, *(("common", "A") if ticker == "GTN" else ("A", "B")))
    shares = scenario_model.model_basis(rows + eps, {**COMPANY, "ticker": ticker}, [], anchor).header["shares"]
    assert (shares["period_end"], shares["value"], shares["confidence"]) == (cover, 101, "Estimated")
    assert len(shares["inputs"]) == 4
    problems, estimates = scenario_model._materiality({"period_end": anchor}, shares, 1000)
    assert not problems and any("1.0%" in note for note in estimates)


@pytest.mark.parametrize(
    ("ticker", "member"),
    [
        ("META", "issuer:MetaCommonStockMember"),
        ("UHAL", "us-gaap:CommonClassAMember"),
        ("GTN", "issuer:CommonStockNoParValueMember"),
    ],
)
def test_company_defined_class_member_agrees_with_the_filed_listing(ticker, member):
    common, other = (balance("common_shares_outstanding", n) for n in (21, 79))
    common["id"] += "-common"
    common["common_listings"] = [dict(symbol=ticker, class_member=member, security_class="common")]
    for row, security, axis in ((common, "common", member), (other, "B", "us-gaap:CommonClassBMember")):
        row["share_classes"] = ["common", "B"]
        row["authority"].update(security_class=security, dimensions={"us-gaap:StatementClassOfStockAxis": axis})
    eps = _filed_eps(common["authority"], DATE, "common", "B")
    shares = scenario_model.model_basis([common, other, *eps], {**COMPANY, "ticker": ticker}, [], DATE).header["shares"]
    assert shares["value"] == 100 and shares["classes"] == ["B", "common"]


def _forecast_fixture(annual, quarter, *, aligned):
    start = (date.fromisoformat(annual).replace(year=int(annual[:4]) - 1)).isoformat()
    rows = [
        {**fig(metric, annual, value), "authority": {"start": start}}
        for metric, value in (("revenue", 1000), ("operating_income", 200))
    ]
    for end in (annual, quarter):
        rows.extend(
            [
                balance("cash_investments_total", 10, end),
                balance("statement_debt", 0, end),
                balance("finance_lease_total", 0, end),
                *zero_equity_claims(end),
            ]
        )
    rows.append(balance("common_shares_outstanding", 100, quarter))
    if aligned:
        prior = date.fromisoformat(quarter).replace(year=int(quarter[:4]) - 1).isoformat()
        opening = (date.fromisoformat(annual).fromordinal(date.fromisoformat(annual).toordinal() + 1)).isoformat()
        for metric, value in (("revenue", 500), ("operating_income", 100)):
            for end, begin in ((quarter, opening), (prior, start)):
                rows.append({**fig(metric, end, value, "year_to_date"), "authority": {"start": begin}})
    return rows


@pytest.mark.parametrize(
    ("ticker", "annual", "quarter"),
    [("DIS", "2025-09-27", "2026-06-27"), ("OLLI", "2026-01-31", "2026-08-01"), ("COST", "2025-08-31", "2026-05-10")],
)
def test_unavailable_fiscal_calendar_projects_from_the_last_filed_month_and_day(ticker, annual, quarter):
    rows = _forecast_fixture(annual, quarter, aligned=True)
    company = {**COMPANY, "ticker": ticker}
    result = scenario_model.build(scenario_model.model_basis(rows, company, [], quarter), company, None)
    first = result["scenarios"]["base"]["rows"][0]
    assert first["end"] == f"{int(annual[:4]) + 1}{annual[4:]}" and 0 < first["duration"] < 1
    assert any("fiscal year ends" in note and annual in note for note in dict(result)["estimates"])


@pytest.mark.parametrize(
    ("ticker", "annual", "quarter", "withheld"),
    [
        ("LLY", "2025-12-31", "2026-09-30", True),
        ("NKE", "2026-05-31", "2026-08-31", False),
        ("BGS", "2026-01-03", "2026-10-03", True),
    ],
)
def test_unaligned_start_forecasts_full_years_from_the_last_filed_close(ticker, annual, quarter, withheld):
    rows = _forecast_fixture(annual, quarter, aligned=False)
    company = {**COMPANY, "ticker": ticker}
    ends = [date.fromisoformat(annual).replace(year=int(annual[:4]) + n) for n in range(1, 11)]
    result = scenario_model.build(scenario_model.model_basis(rows, company, ends, quarter), company, None)
    assert result["starting_state"]["end"] == annual
    assert result["discount_anchor"] == annual and result["valuation_date"] == quarter
    assert result["equity_bridge"]["period_end"] == annual
    notes = result["problems"] if withheld else dict(result)["estimates"]
    assert any("full fiscal year" in note and annual in note and quarter in note for note in notes)
    if withheld:  # nine months at the discount rate move the value by more than 5%
        assert not result["scenarios"]
    else:
        assert result["scenarios"]["base"]["rows"][0]["duration"] == 1


def test_a_latest_fiscal_year_without_sales_gives_no_value_from_an_older_one():
    # The filings give the loss for 2025 but no total sales: a value must not rest on the sales of 2024.
    rows = _forecast_fixture("2024-12-31", "2025-12-31", aligned=False)
    assert scenario_model.build(scenario_model.model_basis(rows, COMPANY, [], ""), COMPANY, None)["starting_state"]
    loss = {**fig("net_income", "2025-12-31", -83), "authority": {"start": "2025-01-01"}}
    result = scenario_model.build(scenario_model.model_basis([*rows, loss], COMPANY, [], ""), COMPANY, None)
    assert result["fiscal_anchor"] == "2025-12-31" and not result["scenarios"]
    assert "operating profit and sales are unavailable for the fiscal year ended 2025-12-31" in result["problems"][0]


def test_a_withheld_valuation_keeps_the_net_cash_that_the_filings_give():
    """A loss-making company has no tax rate and so no forecast, but its enterprise value is still known."""
    rows = _forecast_fixture("2024-12-31", "2025-12-31", aligned=False)
    loss = {**fig("net_income", "2025-12-31", -83), "authority": {"start": "2025-01-01"}}
    for figs in (rows, [*rows, loss]):  # a missing forecast input, then no sales to start from
        basis = scenario_model.model_basis(figs, COMPANY, [], "2025-12-31")
        result = scenario_model.build(basis, COMPANY, None)
        assert result["problems"] and not result["scenarios"]
        assert result["equity_bridge"]["period_end"] in ("2024-12-31", "2025-12-31")
        assert result["equity_bridge"]["value"] == 10


@pytest.mark.parametrize(
    ("ticker", "claim", "bound", "material"),
    [
        ("EXPE", "preferred equity", 3, False),
        ("UNP", "preferred equity", 6, True),
        ("GEF", "carrying borrowings", 4, False),
        ("KMT", "carrying borrowings", 5, False),
        ("CAT", "carrying borrowings", 8, True),
    ],
)
def test_reconciled_bounds_use_the_base_value_per_share_threshold(ticker, claim, bound, material):
    rows = [balance("cash_investments_total", 100), balance("finance_lease_total", 0), balance("minority_interest", 0)]
    rows.append(balance("statement_debt", 0) if claim == "preferred equity" else balance("preferred_equity", 0))
    rows[0]["context"] = f"[{claim.capitalize()} upper bound {bound} USD: reconciled face rows]"
    bridge = scenario_model._bridge(rows, DATE)
    assert bridge["value"] == 100 and bridge["claims"][claim]["upper"] == bound
    problems, estimates = scenario_model._materiality(bridge, {"period_end": DATE}, 100)
    assert bool(problems) == material and bool(estimates) != material


def test_cash_only_without_a_liquidity_bound_is_unresolved():
    bridge = scenario_model._bridge([balance("cash_and_equivalents", 39)], DATE)
    cash = bridge["claims"]["cash and current liquid investments"]
    assert cash["value"] is None and cash["state"] == "unresolved"


@pytest.mark.parametrize(
    ("annual_lease", "quarter_lease", "chosen", "duration", "debt", "shares"),
    [
        (True, False, "2026-09-30", 92 / 365, 65, 12),
        (True, True, "2026-09-30", 92 / 365, 64, 12),
        (False, False, "2026-09-30", 92 / 365, 68, 12),
    ],
    ids=["annual-fallback", "complete-quarter", "older-fallback"],
)
def test_valuation_selects_a_complete_filed_balance_sheet(annual_lease, quarter_lease, chosen, duration, debt, shares):
    annual, quarter = "2025-12-31", "2026-09-30"
    figs = [
        {
            **fig(metric, end, value * scale, kind),
            "authority": {"start": start},
            "period_start": start,
        }
        for metric, scale in (("revenue", 10), ("operating_income", 1))
        for start, end, value, kind in (
            ("2025-01-01", annual, 100, "fiscal_year"),
            ("2025-01-01", "2025-09-30", 40, "year_to_date"),
            ("2026-01-01", quarter, 50, "year_to_date"),
        )
    ]
    for end, cash, debt_value, count, lease in ((annual, 10, 20, 10, 5), (quarter, 15, 60, 12, 4)):
        figs.extend(
            [
                balance("cash_investments_total", cash, end),
                balance("long_term_debt", debt_value, end),
                balance("current_debt", 0, end),
                balance("common_shares_outstanding", count, end),
                *zero_equity_claims(end),
            ]
        )
        if (end == annual and annual_lease) or (end == quarter and quarter_lease):
            figs.append(balance("finance_lease_total", lease, end))
    if not annual_lease:
        figs.append(balance("finance_lease_total", 8, "2024-12-31"))

    latest_cash = next(r for r in figs if r["period_end"] == quarter and r["metric"] == "cash_investments_total")
    latest_cash["context"] = "[Finance lease upper bound 10 USD: filed carrying rows]"
    ends = [date(year, 12, 31) for year in range(2026, 2036)]
    result = scenario_model.build(scenario_model.model_basis(figs, COMPANY, ends, quarter), COMPANY, None)
    assert result["valuation_date"] == result["discount_anchor"] == chosen
    assert result["starting_state"]["end"] == result["shares"]["period_end"] == chosen
    assert result["shares"]["value"] == shares
    bridge = result["equity_bridge"]
    assert bridge["value"] == 15 - debt
    prior = chosen if quarter_lease else annual if annual_lease else "2024-12-31"
    assert {c["period_end"] for c in bridge["components"]} == {chosen, prior}
    assert result["scenarios"]["base"]["rows"][0]["duration"] == duration
    assert any(f"as of {prior}" in line for line in report_presentation.case_block(result, {}).split("<li>")
               if "finance leases" in line)  # fmt: skip
    diluted = {**result, "shares": {**result["shares"], "diluted": True}}
    assert f"diluted weighted-average common shares for the period ended {chosen}" in report_presentation.case_block(
        diluted, {}
    )
    assert "start_note" not in result
    quote = dict(
        ticker="EX",
        instrument="XNYS:EX",
        date=chosen,
        price=10,
        source="Exchange",
        equivalence_source="Issuer listing",
        basis="as_traded_close",
        currency="USD",
        security_type="common_share",
        share_basis=result["share_basis"],
    )
    scenario_model.add_market_cross_checks(result, quote, [])
    assert result["market_relative"]["date"] == chosen


def test_valuation_uses_latest_filed_shares_without_moving_the_model_date():
    figs = []
    for year in (2024, 2025):
        day, start = f"{year}-12-31", f"{year}-01-01"
        figs.extend(
            [
                {**fig("revenue", day, 100), "authority": {"start": start}},
                {**fig("operating_income", day, 10), "authority": {"start": start}},
                balance("cash_investments_total", 10, day),
                balance("statement_debt", 0, day),
                balance("finance_lease_total", 0, day),
                *zero_equity_claims(day),
            ]
        )
    figs.append(balance("common_shares_outstanding", 10, "2024-12-31"))
    ends = [date(year, 12, 31) for year in range(2026, 2036)]
    result = scenario_model.build(scenario_model.model_basis(figs, COMPANY, ends, ""), COMPANY, None)
    assert result["valuation_date"] == "2025-12-31"
    assert result["scenarios"]
    assert result["shares"]["period_end"] == "2024-12-31"
    assert "365 days" in dict(result)["estimates"][0]


@pytest.mark.parametrize(
    ("ticker", "cover", "withheld"), [("COST", 101, False), ("ORLY", 108, True), ("WMT", 99, False)]
)
def test_later_filed_cover_count_checks_the_dated_denominator(tmp_path, ticker, cover, withheld):
    annual, later = "2025-12-31", "2026-01-20"
    cover_row = balance("common_shares_outstanding", cover, later)
    cover_row["definition"] = cover_row["authority"]["basis"] = "dei:EntityCommonStockSharesOutstanding"
    rows = [
        *(
            {**fig(metric, annual, value), "authority": {"start": "2025-01-01"}}
            for metric, value in (("revenue", 1000), ("operating_income", 200))
        ),
        balance("common_shares_outstanding", 100, annual),
        cover_row,
        balance("cash_investments_total", 10, annual),
        balance("statement_debt", 0, annual),
        balance("finance_lease_total", 0, annual),
        *zero_equity_claims(annual),
    ]
    company = {**COMPANY, "ticker": ticker, "cik": 1, "listed_tickers": [ticker], "exchanges": ["NYSE"]}
    result = scenario_model.build(scenario_model.model_basis(rows, company, [], ""), company, None)
    # One filed year: set aside the default-driver gate, which has its own test, to isolate the share check.
    result["problems"] = [p for p in result["problems"] if not p.startswith("Fewer than three years")]
    assert result["shares"]["value"] == cover
    assert result["shares"]["period_end"] == later
    val = dict(result, market_rate=dict(status="derived", confidence="Standard"))
    fetched, read_at = "2026-11-25T18:00:00-05:00", {"source_url": "https://prices.example/chart"}
    snap = dict(schema_version=market.SNAPSHOT_VERSION, ticker=ticker, cik="1", as_of=COMPANY["as_of"],
                cutoff=COMPANY["as_of"], market_source="yahoo", model_date=annual, splits=[], fetched_at=fetched, **read_at)  # fmt: skip
    history = [
        dict(market._session_fields(snap, f"XNYS:{ticker}", fetched), date=day, raw_close=15, price=15,
             available_at=day + "T16:00:00-05:00")
        for day in (annual, "2026-11-25")
    ]  # fmt: skip
    verify.write_json(tmp_path / "market_history.json", history)
    verify.write_json(tmp_path / "market_snapshot.json", dict(snap, history=history))
    quote, _ = market.snapshot(tmp_path, company, val)
    assert "error" not in quote
    assert quote["model_quote"]["date"] == annual
    assert quote["model_quote"]["share_basis"] == val["share_basis"] == f"{ticker}:economic-common:{later}"
    grades = scorecard._market_score(company, val, quote, [], "general", {row["id"] for row in rows})
    grade = grades["valuation"]
    assert bool(grade["letter"]) is not withheld
    assert bool(result["scenarios"]) is not withheld
    if withheld:
        assert "8.0%" in grade["reason"] and later in grade["reason"]
    else:
        info = grade["inputs"][0]
        assert info["measurement_confidence"] == "Estimated"
        html = report_presentation.case_block(val, {})
        assert "1.0%" in html and later in html


def test_valuation_uses_the_latest_filed_count_even_if_operating_history_is_unavailable():
    figs = [
        fig("revenue", DATE, 100e6),
        balance("cash_investments_total", 39e6),
        balance("statement_debt", 239.4e6),
        balance("finance_lease_total", 0),
        *zero_equity_claims(),
        balance("long_term_debt", 101.9e6, "2025-12-28"),
        balance("common_shares_outstanding", 34_841_186, "2026-10-26"),
    ]
    basis = scenario_model.model_basis(figs, COMPANY, [], "")
    result = scenario_model.build(basis, COMPANY, None)
    assert result["valuation_date"] == DATE
    assert result["shares"]["period_end"] == "2026-10-26"
    assert not result["scenarios"]
    assert DATE in result["problems"][0] and "operating profit" in result["problems"][0]
    bridge = scenario_model._bridge(figs, DATE)
    assert bridge["value"] == -200.4e6
    assert 54.599e6 + bridge["value"] == pytest.approx(-145.801e6)


@pytest.mark.parametrize(
    "metric,name,amount",
    [
        ("cash_investments_total", "cash and current liquid investments", 39e6),
        ("statement_debt", "carrying borrowings", 101.9e6),
        ("preferred_equity", "preferred equity", 10e6),
        ("minority_interest", "noncontrolling equity", 10e6),
        ("statement_marketable_debt", "noncurrent marketable debt securities", 10e6),
    ],
)
def test_bridge_uses_latest_filed_balance_for_each_component(metric, name, amount):
    day = "2024-09-29"
    dated = [
        balance("cash_investments_total", 39e6),
        balance("statement_debt", 239.4e6),
        balance("finance_lease_total", 0),
        *zero_equity_claims(),
    ]
    figs = [f for f in dated if f["metric"] != metric] + [balance(metric, amount, day)]
    known = next(f for f in figs if f["period_end"] == DATE)
    known["context"] = f"[{name.capitalize()} upper bound {amount} USD: filed carrying rows]"
    claim = scenario_model._bridge(figs, DATE)["claims"][name]
    assert (claim["value"], claim["period_end"], claim["confidence"]) == (amount, day, "Estimated")


def test_deficit_floors_cases_sensitivity_and_market_comparison():
    periods, fraction = scenario_model.fiscal_periods(DATE, DATE, [])
    model = scenario_model.OpeningModel(
        False,
        periods,
        fraction,
        {"value": 59_977_156, "inputs": ["shares"], "period_end": DATE},
        {"revenue": 455.396e6, "margin": 0.1, "inputs": []},
        {"value": -763.8e6, "inputs": []},
    )
    case = scenario_model._run_case(model, DCF)
    assert case["enterprise_value"] == pytest.approx(455.396e6 * 1.1**0.5)  # cash arriving through each year
    assert case["enterprise_value"] + model.bridge["value"] == pytest.approx(455.396e6 * 1.1**0.5 - 763.8e6)
    assert case["equity_value"] == 0
    assert case["per_share"] == 0
    record = parameter(REINVESTMENT, (0.0,) * 3, "company", "The filed record", DATE, [])
    result = dict(
        assumptions={REINVESTMENT: record},
        assumption_coverage={"fields": 0, "counts": {}},
        problems=[],
        valuation_date=DATE,
        knowledge_cutoff=DATE,
        method="discounted cash flow",
        ticker="EX",
        currency="USD",
        share_basis=f"EX:economic-common:{DATE}",
        shares={**model.shares, "period_end": DATE},
        starting_state={**model.start, "period": DATE},
        equity_bridge=model.bridge,
    )
    scenario_model._publish_cases(result, model, {key: dict(case) for key in SCENARIOS})
    assert result["sensitivity"]["per_share"] == [[0.0] * 3] * 5
    assert "so the model value is $0." in report_presentation.case_block(result, {})
    assert "common equity a value of $0" in report_valuation.sensitivity_block(result)
    scenario_model.add_market_cross_checks(
        result,
        dict(
            ticker="EX",
            instrument="XNYS:EX",
            date=DATE,
            price=15.0,
            source="Exchange",
            equivalence_source="Issuer listing",
            basis="as_traded_close",
            currency="USD",
            security_type="common_share",
            share_basis=result["share_basis"],
        ),
        [],
    )
    assert result["market_relative"]["base_to_price"] == -1
    assert result["calcs"][-1]["id"] == "implied_revenue_growth"
    assert result["calcs"][-1]["value"] > 20
    # NEOG, third-set-69388bb: enterprise value below the senior claims leaves no common equity.
    grades = scorecard._market_score(COMPANY, result, {}, [], "general", {"shares"})
    grade = grades["valuation"]
    assert grade["letter"] == grade["grade"]["letter"] == "F"
    assert grade["score"] is None and grade["value"] is None
    card = report_presentation._market_grade_block(grades, {})
    assert '<b data-grade="valuation">F</b>' in card and "base-case common equity value is zero or less" in card


@pytest.mark.parametrize("failed", ["lower", "base"])
def test_infeasible_terminal_margin_keeps_other_cases_only_beside_a_base_case(monkeypatch, failed):
    # NTCT, holdout-run-c221ff7: a negative mature margin would never support positive terminal cash flow.
    # The price is compared with the base case, so without one no case value is published (SanDisk, 2026-11-30).
    vals = {name: parameter(name, (value,) * 3, "company", "fixture", DATE, []) for name, value in DCF.items()}
    margins = tuple(-18.063186067960288 if case == failed else 10.0 for case in SCENARIOS)
    vals["operating_margin"] = parameter("operating_margin", margins, "company", "fixture", DATE, [])
    monkeypatch.setattr(scenario_model.drivers, "scenario_assumptions", lambda *args, **kwargs: vals)
    periods, fraction = scenario_model.fiscal_periods(DATE, DATE, [])
    header = dict(ticker="EX", valuation_date=DATE, knowledge_cutoff=DATE, problems=[])
    start = dict(revenue=100.0, margin=0.1, inputs=["sales"], period=DATE, start=DATE, end=DATE)
    shares = dict(value=10.0, inputs=["shares"], period_end=DATE)
    opening = scenario_model.OpeningModel(
        False, periods, fraction, shares, start, dict(value=0, inputs=[], treatments={})
    )
    result = scenario_model.build(scenario_model.ModelBasis([], {**header, "shares": shares}, opening), COMPANY, None)
    assert list(result["scenarios"]) == ([] if failed == "base" else ["base", "upper"])
    assert [r["id"] for r in result["calcs"]] == [f"value_per_share_{case}" for case in result["scenarios"]]
    reason = f"{'Bear' if failed == 'lower' else 'Base'} case unavailable. The case operating margin is -18.06%."
    assert reason in report_presentation.case_block(result, {})
    assert any(reason in problem for problem in result["problems"]) is (failed == "base")
    grades = scorecard._market_score(COMPANY, dict(result), {}, [], "general", {"sales", "shares"})
    assert reason in grades["valuation"]["reason"]
    assert grades["valuation"]["letter"] is None
    assert reason in report_presentation._market_grade_block(grades, {})


@pytest.mark.parametrize(
    ("annual", "quarter", "uncertainty", "withheld"),
    [
        ("2026-05-31", "2026-08-31", 0.095, False),  # NKE 2026-08-31, low debt weight.
        ("2026-08-30", "2026-11-22", 0.01, False),  # COST FY2026 10-K, high equity weight.
        ("2025-12-31", "2026-09-30", 0.79, True),  # CAT 2026-09-30 10-Q, debt-heavy stress.
        # No filed interest: the range from a 10.3% cost of equity down to a 4.2% risk-free rate is carried,
        # weighted by the debt share of capital and (1 - 21% tax).
        ("2025-12-30", "2026-09-29", -0.0527 / 11.05 * 0.79 * 6.1, False),  # TXRH: $52.7M borrowings, ~$11B equity.
        ("2025-12-31", "2026-09-30", -30.3 / 192.0 * 0.79 * 6.1, True),  # UNP: $30.3B borrowings, $161.7B equity.
    ],
)
def test_quarterly_borrowing_cost_estimate_uses_base_case_materiality(annual, quarter, uncertainty, withheld):
    rows = _forecast_fixture(annual, quarter, aligned=True)  # so that borrowing cost is the only uncertainty
    rate = dict(name="discount_rate", lower=9.0, base=9.0, upper=9.0, derived=True, evidence=[],
                reason="Dated borrowing cost", model_date=quarter,
                estimate=f"The cost of capital at {quarter} uses interest at {annual}.", uncertainty=uncertainty)  # fmt: skip
    result = scenario_model.build(scenario_model.model_basis(rows, COMPANY, [], quarter), COMPANY, rate)
    assert bool(result["scenarios"]) is not withheld
    if withheld:
        assert any("Uncertainty in borrowing cost" in reason for reason in result["problems"])
    else:
        assert rate["estimate"] in result["estimates"]


def test_filed_finance_lease_does_not_resolve_missing_borrowings():
    finance = balance("finance_lease_total", 30)
    bridge = scenario_model._bridge([balance("cash_investments_total", 0), finance, *zero_equity_claims()], DATE)
    assert bridge["value"] is None
    assert bridge["claims"]["carrying borrowings"]["state"] == "unresolved"
    claim = bridge["claims"]["finance leases"]
    assert (claim["state"], claim["value"], claim["inputs"]) == ("measured", 30, [finance["id"]])


def test_bridge_withholds_unresolved_overlap_of_filed_lease_and_debt():
    figs = [
        balance("cash_investments_total", 0),
        balance("statement_debt", 60),
        balance("finance_lease_total", 30),
    ]
    bridge = scenario_model._bridge(figs, DATE)
    assert bridge["value"] is None
    assert bridge["claims"]["finance leases"]["state"] == "bounded"


def test_zero_reported_borrowings_cannot_include_a_positive_finance_lease():
    finance = balance("finance_lease_total", 30)
    figs = [balance("cash_investments_total", 0), balance("statement_debt", 0), finance, *zero_equity_claims()]
    bridge = scenario_model._bridge(figs, DATE)
    assert bridge["value"] == -30
    assert finance["id"] in bridge["inputs"]


@pytest.mark.parametrize("includes_lease", [False, True])
def test_bridge_counts_the_filed_lease_once_with_reported_borrowings(includes_lease):
    cash = balance("cash_investments_total", 0)
    finance = balance("finance_lease_total", 30)
    current = balance("current_debt", 0)
    debt = balance("long_term_debt", 90 if includes_lease else 60)
    if includes_lease:
        debt["definition"] = "LongTermDebtAndCapitalLeaseObligations"
        current["definition"] = "LongTermDebtAndCapitalLeaseObligationsCurrent"
    bridge = scenario_model._bridge([cash, finance, debt, current, *zero_equity_claims()], DATE)
    assert bridge["value"] == -90
    assert (finance["id"] in bridge["inputs"]) != includes_lease


def test_stub_sales_reconcile_to_full_year_with_filed_ytd():
    figs = []
    for metric, scale in (("revenue", 1), ("operating_income", 0.1)):
        for start, end, amount, kind in (
            ("2024-01-01", "2024-12-31", 100, "fiscal_year"),
            ("2024-01-01", "2024-09-30", 40, "year_to_date"),
            ("2025-01-01", "2025-09-30", 40, "year_to_date"),
        ):
            row = fig(metric, end, amount * scale, kind)
            figs.append({**row, "authority": {"start": start}, "period_start": start})
    start = scenario_model._start_general(figs, "2025-09-30", "2024-12-31")
    rows, explicit, terminal, _ = scenario_model._project(start, DCF, 0.25, False, 0)
    assert rows[0]["revenue"] == 60
    assert rows[0]["fcff"] == 6
    assert rows[0]["time"] == 0.25
    # The stub's 6 arrives over its quarter year; then 10 a year forever, each from the middle of its year.
    assert explicit + terminal == pytest.approx(6 / 1.1**0.125 + 100 * 1.1**0.5 / 1.1**0.25)


def test_sensitivity_prices_center_with_unrounded_drivers():
    def enterprise_value(drivers):
        return sum(valuation.present_value(valuation.dcf_rows(100, 0.1, drivers), drivers["discount_rate"], 0, "fcff"))

    drivers = {**DCF, "discount_rate": 10.004}
    grid = valuation.sensitivity(enterprise_value, drivers, "discount_rate", "terminal_growth", 1)
    assert grid["rates"][2] == 10.0
    assert grid["per_share"][2][1] == enterprise_value(drivers)
    assert grid["per_share"][2][1] == pytest.approx(99.9600159936 * 1.10004**0.5)


def test_bank_stub_distinguishes_period_return_from_effective_annual_rate():
    drivers = dict(return_on_equity=12.36, terminal_roe=12.36, payout_rate=100, cost_of_equity=10, long_term_growth=0)
    row = valuation.bank_rows(100, drivers, 0.5)[0]
    assert row["common_earnings"] == pytest.approx(6)
    assert row.get("period_return_on_opening_equity") == pytest.approx(6)
    assert row.get("effective_annual_return_on_opening_equity") == pytest.approx(12.36)


@pytest.mark.parametrize(
    ("dividend_metric", "basis"),
    [
        ("dividends_paid", "us-gaap:PaymentsOfDividendsCommonStock"),
        ("common_cash_dividends_declared", "us-gaap:DividendsCommonStockCash"),
    ],
)
def test_bank_payout_accounts_for_net_common_buybacks(dividend_metric, basis):
    from test_scorecard import fig

    from metis_lite import scenario_drivers

    day, prior = "2025-12-31", "2024-12-31"
    flows = [
        fig("common_income", day, 100),
        fig(dividend_metric, day, 20, basis=basis),
        fig("share_repurchases", day, 50, basis="us-gaap:PaymentsForRepurchaseOfCommonStock"),
        fig("common_stock_issuance", day, 10, basis="us-gaap:ProceedsFromIssuanceOfCommonStock"),
    ]
    equity = [fig("common_income", prior, 90)]
    for end, book in [(prior, 1000), (day, 1040)]:
        equity.extend([fig("total_equity", end, book, stock=True), fig("preferred_equity", end, 0, stock=True)])
    payout = scenario_drivers.observations([*equity, *flows], day, True)["payout_rate"][-1]
    assert payout["value"] == 60
    generous = [{**f, "value": 150} if f["metric"] == "share_repurchases" else f for f in flows]
    held = scenario_drivers.observations([*equity, *generous], day, True)["payout_rate"][-1]
    assert held["value"] == 100 and "at most all of them" in held["formula"]  # kept, so an older year can't replace it
    assert set(payout["inputs"]) == {f["id"] for f in flows}
    drivers = dict(
        return_on_equity=10, terminal_roe=10, payout_rate=payout["value"], cost_of_equity=10, long_term_growth=2
    )
    projected = valuation.bank_rows(1000, drivers)[0]
    assert projected["common_distributions"] == pytest.approx(60)
    assert projected["common_equity"] == equity[-2]["value"]
