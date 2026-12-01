from pathlib import Path

import pytest

from metis_lite import agents, pipeline, scenario_drivers, scenario_model, xbrl_facts
from metis_lite.assumptions import DRIVERS, parameter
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


@pytest.mark.parametrize(
    ("sample", "targets", "seed"),
    [
        pytest.param((-50, 49, 61, 210), (20, 20, 20), 20, id="MU"),
        pytest.param((0, 65, 115, 126), (20, 20, 20), 20, id="NVDA"),
        pytest.param((5, 7, 8, 10), (6.5, 7.5, 8.5), 10, id="COST"),
        pytest.param((-1, 15.8, 21.9, 22.2), (11.6, 18.85, 20), 20, id="META"),
        pytest.param((-40, -30, -20, -10), (-32.5, -25, -17.5), -10, id="contraction"),
    ],
)
def test_company_growth_targets_and_seed_respect_forecast_cap(sample, targets, seed):
    as_of = "2026-01-01"
    history = {
        "revenue_growth": [
            dict(value=value, inputs=[str(year)], formula="annual revenue growth", end=f"{year}-12-31")
            for year, value in enumerate(sample, start=2022)
        ]
    }
    assumptions = scenario_drivers.scenario_assumptions(history, False, as_of, None)
    scenario_model._starting_assumptions(dict(assumptions=assumptions, history=history), False, as_of)
    assert assumptions["starting_growth"]["base"] == seed
    for case, target in zip(("lower", "base", "upper"), targets, strict=True):
        assert assumptions["revenue_growth"][case] == pytest.approx(target)
        inputs = {**OTHER_DRIVERS, **{name: entry[case] for name, entry in assumptions.items()}}
        rows = dcf_rows(1000, 0.10, inputs)
        assert rows[0]["growth"] == pytest.approx(0.8 * seed + 0.2 * target)
        assert rows[4]["growth"] == pytest.approx(target)
        assert rows[9]["growth"] == pytest.approx(2)
        if case == "base" and sample == (5, 7, 8, 10):
            assert round(enterprise_value(1000, 0.10, inputs), 2) == 1058.26
    assert "capped at 20% a year" in assumptions["revenue_growth"]["reason"]
    assert [row["value"] for row in assumptions["revenue_growth"]["observations"]] == list(sample)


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
    assert "reinvestment_rate" not in current  # no capital spending was filed, so nothing supports it


@pytest.mark.parametrize(
    ("sample", "cases", "seed"),
    [
        # HEICO's filed years: fast growth is real data, so it is capped, never dropped.
        ((18.4, 34.4, 30.0, 16.3), (17.875, 20, 20), 16.3),
        # Micron's pattern: the latest year sets a seed above the cap.
        ((-49.0, 61.6, 48.9, 249.6), (20, 20, 20), 20),
    ],
)
def test_growth_above_the_cap_keeps_company_growth_capped_at_twenty_percent(sample, cases, seed):
    history = {"revenue_growth": [dict(value=v, inputs=[str(i)], formula="annual", end=f"{2022 + i}-12-31")
                                  for i, v in enumerate(sample)]}  # fmt: skip
    assumptions = scenario_drivers.scenario_assumptions(history, False, "2026-01-01", None)
    scenario_model._starting_assumptions(dict(assumptions=assumptions, history=history), False, "2026-01-01")
    growth = assumptions["revenue_growth"]
    assert growth["cases"]["base"]["source_type"] == "company" and "capped at 20% a year" in growth["reason"]
    assert (growth["lower"], growth["base"], growth["upper"]) == pytest.approx(cases)
    assert assumptions["starting_growth"]["base"] == pytest.approx(seed)
    assert "rejected_observations" not in growth


@pytest.mark.parametrize(
    ("sample", "targets"),
    [
        ((15, 20, 25, 140), (22.5, 20, 17.5)),
        # Amazon 2021 and 2023 to 2025: with fewer than three years inside 100%, every year counts, capped at 100%.
        ((212.51, 52.26, 77.1, 133.82), (100, 88.55, 70.89)),
    ],
)
def test_reinvestment_seed_follows_each_case_target_without_a_qualifying_latest_value(sample, targets):
    name = "reinvestment_rate"
    history = {name: [dict(value=v, inputs=[str(i)], formula="annual", end=f"{i}-12-31") for i, v in enumerate(sample)]}
    assumptions = scenario_drivers.scenario_assumptions(history, False, "2026-01-01", None)
    scenario_model._starting_assumptions(dict(assumptions=assumptions, history=history), False, "2026-01-01")
    assert "starting_reinvestment" not in assumptions
    assert ("a year above 100% as 100%" in assumptions[name]["reason"]) is (max(sample) > 200)
    assert ("rejected_observations" in assumptions[name]) is (max(sample) < 200)
    for case, target in zip(("lower", "base", "upper"), targets, strict=True):
        values = {**OTHER_DRIVERS, **{driver: entry[case] for driver, entry in assumptions.items()}}
        assert dcf_rows(100, 0.1, values)[0][name] == pytest.approx(target, abs=0.01)


@pytest.mark.parametrize(
    ("bank", "years", "problem"),
    [
        (False, 3, None),
        (False, 1, None),
        (False, 0, "No evidence supports the operating margin, which needs a year of filed operating profit"),
        (True, 2, None),
        (True, 0, "No evidence supports the payout rate, which needs a year of filed common distributions"),
    ],
)
def test_a_driver_without_evidence_leaves_the_valuation_unavailable(monkeypatch, bank, years, problem):
    names = ("return_on_equity", "payout_rate") if bank else GROWTH_MARGIN_TAX_REINVESTMENT
    thin = names[-1] if bank else "operating_margin"
    history = {
        name: [dict(value=10.0 + i, inputs=[f"{name}{i}"], formula="annual", end=f"{2023 + i}-12-31")
               for i in range(years if name == thin else 3)]
        for name in names
    }  # fmt: skip
    monkeypatch.setattr(scenario_model.drivers, "observations", lambda *args: history)
    rate = dict(name="cost_of_equity" if bank else "discount_rate", base=9.0, derived=True, evidence=["calc:rate"],
                reason="Worked out by code from market data")  # fmt: skip
    header = dict(ticker="EX", valuation_date="2026-01-01", knowledge_cutoff="2026-01-01", problems=[])
    company = {"ticker": "EX", "as_of": "2026-01-01", **({"sic": "6022", "bank": True} if bank else {})}
    monkeypatch.setattr(scenario_model, "bank_method", lambda _company: bank)
    result = scenario_model.build(scenario_model.ModelBasis([], header), company, rate)
    assert [p for p in result["problems"] if problem and problem in p] == result["problems"]
    assert bool(result["problems"]) is bool(problem)
    assert (thin in result["assumptions"]) is not problem
    if years in (1, 2):
        driver = result["assumptions"][thin]
        assert driver["cases"]["base"]["source_type"] == "company"
        assert f"Only the filed year{'s' if years > 1 else ''} ended 2023-12-31" in driver["reason"]
        assert driver["base"] == pytest.approx(10.0 + (years - 1) / 2)
        assert (driver["lower"] == driver["upper"]) is (years == 1)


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


GROWTH_MARGIN_TAX_REINVESTMENT = ("revenue_growth", "operating_margin", "tax_rate", "reinvestment_rate")
OTHER_DRIVERS = dict(revenue_growth=3.0, operating_margin=10.0, tax_rate=25.0, reinvestment_rate=30.0, discount_rate=10.0,
                     terminal_growth=2.0, terminal_ronic=12.0)  # fmt: skip


def test_terminal_fade_continuous_across_zero_first_stage_growth() -> None:
    a = dict(
        operating_margin=10.0,
        tax_rate=20.0,
        reinvestment_rate=25.0,
        discount_rate=10.0,
        terminal_growth=2.0,
        terminal_ronic=12.0,
    )
    low = enterprise_value(1000, 0.10, {**a, "revenue_growth": -1e-8})
    high = enterprise_value(1000, 0.10, {**a, "revenue_growth": 1e-8})
    assert low == pytest.approx(high, abs=1e-4, rel=0)


def test_bank_book_identity() -> None:
    a = dict(return_on_equity=10.0, terminal_roe=10.0, payout_rate=60.0, cost_of_equity=10.0, long_term_growth=4.0)
    assert bank_value(100, a) == pytest.approx(100)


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
    assert any("No evidence supports the revenue growth, which needs two consecutive" in p for p in result["problems"])


def test_reviewed_general_fixture_and_year_eleven_policy() -> None:
    from metis_lite.valuation import dcf_rows

    inputs = dict(
        revenue_growth=0.0,
        operating_margin=10.0,
        tax_rate=20.0,
        reinvestment_rate=0.0,
        discount_rate=10.0,
        terminal_growth=0.0,
        terminal_ronic=12.0,
    )
    assert (enterprise_value(1000, 0.10, inputs) + 30 - 50) / 10 == pytest.approx(78)
    for growth in (-1.0, 2.0):
        rows = dcf_rows(1000, 0.10, {**inputs, "terminal_growth": growth})
        assert rows[-2]["reinvestment_rate"] == pytest.approx(max(0, growth) / 12 * 100)
        assert rows[-2]["reinvestment_rate"] == rows[-1]["reinvestment_rate"]
        assert rows[-2]["operating_margin"] == pytest.approx(rows[-1]["operating_margin"])
    stub = dcf_rows(1000, 0.1, inputs, 0.5)[0]
    assert stub["fcff"] == pytest.approx(40)
    assert stub["present_value"] == pytest.approx(40 / 1.1**0.5)
    loss = dcf_rows(1000, -0.1, {**inputs, "reinvestment_rate": 20.0})[0]
    assert loss["cash_tax"] == 0
    assert loss["reinvestment"] > 0
    for changed in ({"terminal_growth": 10.0}, {"terminal_ronic": 0.0}, {"discount_rate": float("nan")}):
        with pytest.raises(ValueError):
            dcf_rows(1000, 0.1, {**inputs, **changed})


def test_one_year_residual_income_with_zero_retention() -> None:
    from metis_lite.valuation import bank_rows, present_value

    a = dict(return_on_equity=10.0, terminal_roe=10.0, cost_of_equity=10.0, long_term_growth=0.0, payout_rate=100.0)
    for excess in (-2.0, 0.0, 2.0):
        # With full payout and constant ROE, excess earnings form a level perpetuity.
        rows = bank_rows(100, {**a, "return_on_equity": 10 + excess, "terminal_roe": 10 + excess})
        pv, terminal = present_value(rows, 10.0, 0.0, "residual_income")
        assert rows[0]["common_equity"] == 100
        assert rows[0]["residual_income"] == pytest.approx(excess)
        assert 100 + pv + terminal == pytest.approx(100 + excess / 0.10)
    with pytest.raises(ValueError, match="financed"):
        bank_rows(100, {**a, "terminal_roe": 1, "long_term_growth": 2})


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
        fixed = dict(tax_rate=25.0, reinvestment_rate=30.0, discount_rate=10.0)
        return {n: found.get(n) or parameter(n, (fixed[n],) * 3, "company", "fixture", as_of, evidence)
                for n in DRIVERS[False]}  # fmt: skip

    monkeypatch.setattr(scenario_model.drivers, "scenario_assumptions", supported)
    val = pipeline.estimate(tmp_path, {**company, "market_source": "filing-only"}, figs, [], [], sources)
    assert val["market_status"] == "unavailable"
    assert "market_relative" not in val
    assert val["valuation_date"] == "2026-12-31"
    assert val["report_date"] == val["knowledge_cutoff"] == "2027-03-01"
    assert val["valuation_grade"] is None
    assert val["assumptions"]["revenue_growth"]["cases"]["base"]["source_type"] == "company"
    assert val["assumptions"]["terminal_ronic"]["cases"]["base"]["source_type"] == "default"
    assert val["assumption_coverage"]["fields"] == 3 * len(val["assumptions"])
    assert len(val["scenarios"]) == 3
    assert all(len(case["rows"]) == 11 for case in val["scenarios"].values())
    assert val["sensitivity"]["per_share"][2][1] == pytest.approx(val["range"]["base"])
    persisted = pipeline._read(tmp_path / "assumptions.json")
    assert persisted["assumptions"] == list(val["assumptions"].values())
    facts = {f["id"]: {**f["authority"], "period_type": f["period_type"]} for f in figs}
    assert len(binding.calc_authorities(val["calcs"], facts)) == 3
    missing_period = {fid: {k: v for k, v in fact.items() if k != "period_type"} for fid, fact in facts.items()}
    assert not binding.calc_authorities(val["calcs"], missing_period)
    record = next(c for c in val["calcs"] if c["id"] == "value_per_share_base")
    record["model"]["parameters"]["terminal_ronic"]["source_type"] = "company"  # a policy passed off as evidence
    assert "calc:value_per_share_base" not in binding.calc_authorities(val["calcs"], facts)


def test_bank_sensitivity_leaves_invalid_rate_growth_cell_unavailable() -> None:
    from metis_lite.valuation import sensitivity

    a = dict(return_on_equity=10.0, terminal_roe=10.0, cost_of_equity=3.0, long_term_growth=2.0, payout_rate=60.0)
    grid = sensitivity(lambda vals: bank_value(100.0, vals), a, "cost_of_equity", "long_term_growth", 10.0)
    assert grid["per_share"][0][1] is None
    assert grid["per_share"][0][0] > 0
    assert grid["per_share"][2][1] == pytest.approx(bank_value(100.0, a) / 10.0)


def test_implied_driver_requires_equivalent_as_traded_usd_common_share() -> None:
    from copy import deepcopy

    from metis_lite.scenario_model import add_market_cross_checks

    drivers = dict(
        return_on_equity=10.0, terminal_roe=10.0, cost_of_equity=10.0, long_term_growth=2.0, payout_rate=60.0
    )
    intrinsic = {
        "measurement_date": "2026-12-31",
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
        add_market_cross_checks(record, invalid)
        assert record["scenarios"] == intrinsic["scenarios"]
        assert "market_relative" not in record
        assert not record["calcs"]
    add_market_cross_checks(intrinsic, price)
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
    assert scenario_drivers.eligible([row], {**company, "excluded_accessions": [authority["accession"]]}) == []
    assert (
        binding.authorities(
            [row], {authority["source"]: {**sources[authority["source"]], "content": row["passage"]}}, company
        )
        == {}
    )
