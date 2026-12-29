"""Regression cases reduced from the archived filings and report transport logs."""

import pytest
from test_assumption_coverage import annual, growth, revenue
from test_calc import by_id
from test_presentation_zero import END, fact, report
from test_scorecard import fig

from metis_lite import agents, claude_transport, financial_history, run_settings, scenario_drivers
from metis_lite.financial_factors import Facts
from metis_lite.input_confidence import SUPERSEDED, standard_balance
from metis_lite.market_metrics import cost_of_capital


@pytest.mark.parametrize(
    ("ticker", "stage", "model", "reported", "accepted"),
    [
        ("COST", "research", run_settings.OPUS, "claude-haiku-5-5", False),
        ("COST", "research", run_settings.OPUS, run_settings.OPUS, True),
        ("ESE", "research", run_settings.OPUS, run_settings.OPUS, True),
        ("BELFB", "writing", run_settings.FABLE, run_settings.FABLE, True),
    ],
)
def test_claude_background_work_uses_the_stage_model(tmp_path, monkeypatch, ticker, stage, model, reported, accepted):
    def launch(command, cwd, environment, **options):
        assert options["model"] == model
        assert environment["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == model
        assert environment["ANTHROPIC_SMALL_FAST_MODEL"] == model
        event = {"type": "result", "modelUsage": {model: {}, reported: {}}, "structured_output": {}}
        return claude_transport.Stream(events=[event], code=0)

    monkeypatch.setenv("ANTHROPIC_DEFAULT_HAIKU_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_SMALL_FAST_MODEL", "claude-haiku-5-5")
    monkeypatch.setattr(agents.provider_auth, "command", lambda _: ["stub"])
    monkeypatch.setattr(claude_transport, "launch", launch)
    result = agents._run_stage(
        ticker,
        model=model,
        prompt="",
        system_prompt="",
        schema={},
        cwd=tmp_path,
        log_dir=tmp_path,
        tools=["WebFetch"] if stage == "research" else [],
        max_turns=1,
        max_budget=1,
        stage=stage,
        run_dir=tmp_path,
    )
    assert result.ok is accepted
    assert result.error == ("" if accepted else "Claude returned an unsupported model.")


def test_ese_revenue_growth_uses_the_latest_filing_with_both_years():
    earlier, later = "0001410578-24-002064", "0001104659-25-117276"
    rows = [
        revenue("original-22", "2021-10-01", "2022-09-30", 857_502, filing=earlier, filed="2024-11-29"),
        revenue("recast-23", "2022-10-01", "2023-09-30", 855_793, filing=later, filed="2025-12-01"),
        revenue("recast-24", "2023-10-01", "2024-09-30", 919_127, filing=later, filed="2025-12-01"),
        revenue("original-23", "2022-10-01", "2023-09-30", 956_033, filing=earlier, filed="2024-11-29")
        | {"confidence_blocker": SUPERSEDED},
        revenue("original-24", "2023-10-01", "2024-09-30", 1_026_759, filing=earlier, filed="2024-11-29")
        | {"confidence_blocker": SUPERSEDED},
    ]
    expected = [100 * (956_033 / 857_502 - 1), 100 * (919_127 / 855_793 - 1)]
    values = by_id(financial_history.history(rows, False))
    assert [values[f"revenue_growth_{year}-09-30"] for year in (2023, 2024)] == pytest.approx(expected)
    company = {"cik": "1", "as_of": "2026-11-17"}
    inputs = scenario_drivers.eligible(rows, company, comparatives=True)
    points = scenario_drivers.observations(inputs, "2024-09-30", False, company)["revenue_growth"]
    assert [p["value"] for p in points] == pytest.approx(expected)
    assert points[0]["inputs"] == ["original-22", "original-23"]
    facts = Facts(company, rows, [], {})
    three_years = ["2022-09-30", "2023-09-30", "2024-09-30"]
    expected_cagr = 100 * (((956_033 / 857_502) * (919_127 / 855_793)) ** (365.2425 / 731) - 1)
    assert facts.revenue_cagr(facts.comparable_revenue(three_years)) == pytest.approx(expected_cagr)


@pytest.mark.parametrize(
    ("ticker", "dates", "sales"),
    [
        ("MMSI", ("2022-01-01", "2022-12-31", "2023-01-01", "2023-12-31"), (1_150_981, 1_257_366)),
        ("AGYS", ("2023-04-01", "2024-03-31", "2024-04-01", "2025-03-31"), (237_464, 275_624)),
    ],
)
def test_unrecast_revenue_comparatives_preserve_growth(ticker, dates, sales):
    start_a, end_a, start_b, end_b = dates
    rows = [
        revenue(ticker + "-prior", start_a, end_a, sales[0], filing="0000000001-25-000001", filed="2025-06-01"),
        revenue(ticker + "-latest", start_b, end_b, sales[1]),
        revenue(ticker + "-comparative", start_a, end_a, sales[0]),
    ]
    [point] = growth(rows)
    assert point["value"] == pytest.approx(100 * (sales[1] / sales[0] - 1))


@pytest.mark.parametrize(
    ("ticker", "pretax", "expense", "profit", "cash", "consolidated"),
    [
        ("ESE", 152_853, 36_554, 299_223, 50_045, 393_241),
        ("ESE_without_total", 152_853, 36_554, 299_223, 50_045, None),
        ("MMSI", 170_937, 42_448, 128_489, 31_392, None),
        ("IPAR", 271_332, 63_187, 208_145, 77_711, None),
    ],
)
def test_cash_tax_ratio_uses_consolidated_pretax(ticker, pretax, expense, profit, cash, consolidated):
    rows = [
        annual(metric, value, 2025)
        for metric, value in (
            ("revenue", 1_000_000),
            ("pretax_income", pretax),
            ("income_tax_expense", expense),
            ("consolidated_profit", profit),
            ("cash_taxes_paid", cash),
        )
    ]
    if consolidated:
        rows.append(annual("statement_consolidated_pretax", consolidated, 2025))
    history = scenario_drivers.observations(rows, "2025-12-31", False)
    if ticker == "ESE_without_total":
        assert "more than 2% of pretax income" in history["cash_paid"][0]["rejection"]
        assert history["tax_rate"] == history["accrual"]
        assert history["accrual"][0]["value"] == pytest.approx(100 * expense / pretax)
    else:
        assert history["cash_paid"][0]["value"] == pytest.approx(100 * cash / (consolidated or pretax))


def debt_row(tag, name, amount, prior=0):
    return f"<tr><td>{name}</td><td>{fact(tag, amount)}</td><td>{fact(tag, prior, 'prior')}</td></tr>"


@pytest.mark.parametrize("claim", ["debt", "redeemable"])
def test_belfb_paid_off_revolver_and_reclassified_redeemable_interest(tmp_path, claim):
    # BELFB 0001437749-26-034634, scaled face-statement amounts and comparative.
    debt = debt_row("LongTermDebtNoncurrent", "Long-term debt", 0, prior=197.5)
    redeemable = debt_row(
        "SharesSubjectToMandatoryRedemptionSettlementTermsAmountCurrent",
        "Redeemable noncontrolling interest liability",
        114.038,
    )
    note = (
        "At September 30, 2026, the Company had no outstanding borrowings under the Revolver. "
        "At December 31, 2025, $197.5 million was outstanding."
    )
    figures, bridge, _ = report(
        tmp_path,
        note=note,
        other_liabilities=285.962,
        lease=0,
        structured=[dict(tag="LongTermDebtNoncurrent", end="2025-12-31", val=197.5, unit="USD")],
        liability_lines=debt + redeemable,
    )
    if claim == "redeemable":
        component = next(c for c in bridge["components"] if c["name"] == "redeemable minority equity")
        assert component["value"] == -114.038 and component["period_end"] == END
    else:
        assert bridge["claims"]["carrying borrowings"]["state"] == "established_zero"
        rates = cost_of_capital(
            figures, None, 1000, {"date": END, "rate": 5.29}, {"raw": 1.339984, "weeks": 260, "end": END}, False
        )
        assert round(by_id(rates)["cost_of_capital"], 1) == 11.4


@pytest.mark.parametrize(
    ("ticker", "accession", "carrying"),
    [("MMSI", "0000856982-26-000052", 737_404_000), ("CHRD", "0001486159-26-000047", 1_482_245_000)],
)
def test_funded_debt_keeps_its_dated_carrying_amount(ticker, accession, carrying):
    row = fig(
        "long_term_debt_total",
        END,
        carrying,
        stock=True,
        accession=accession,
        filed="2026-11-05",
        basis="us-gaap:LongTermDebt",
    )
    row.update(confidence="Standard")
    debt = standard_balance([row], "debt", END)
    assert debt["value"] == carrying


@pytest.mark.parametrize(("ticker", "funded", "expected"), [("AGYS", False, 20), ("MLM", True, -80)])
def test_issuer_without_redeemable_interest_keeps_its_bridge(tmp_path, ticker, funded, expected):
    # Reduced bridge patterns from AGYS 0001193125-26-431934 and MLM 0001193125-26-447418.
    _, bridge, _ = report(tmp_path, debt=funded, lease=0)
    assert bridge["value"] == expected
    assert all(c["name"] != "redeemable minority equity" for c in bridge["components"])


def test_noncurrent_redeemable_interest_is_deducted_at_the_bridge_date(tmp_path):
    redeemable = debt_row(
        "SharesSubjectToMandatoryRedemptionSettlementTermsAmountNoncurrent",
        "Redeemable noncontrolling interest liability",
        40,
    )
    _, bridge, _ = report(tmp_path, other_liabilities=360, lease=0, liability_lines=redeemable)
    component = next(c for c in bridge["components"] if c["name"] == "redeemable minority equity")
    assert component["value"] == -40 and component["period_end"] == END
