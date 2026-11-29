"""Presentation and publication tests for the saved M5 records."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_report_integrity import saved_run

from metis_lite import market, pipeline, report_presentation, scorecard, verify


@pytest.mark.parametrize(
    ("legacy", "ratio", "above_tie", "sample"),
    [
        (True, 1.3421423207768026, 100 * 13 / 21, "legacy development sample"),
        (False, 1.6626699703841568, 100 * 9 / 15, "development sample built using the current valuation policy"),
    ],
)
@pytest.mark.parametrize("retrospective", [False, True])
def test_valuation_reference_dates_and_report(
    legacy: bool, ratio: float, above_tie: float, sample: str, retrospective: bool
) -> None:
    reference = scorecard.LEGACY_VALUATION_REFERENCE if legacy else scorecard.VALUATION_REFERENCE
    frozen = datetime.fromisoformat(reference["frozen_at"])
    cutoff = (frozen - timedelta(seconds=retrospective)).isoformat()
    company = {"ticker": "TEST", "cik": 1, "as_of": cutoff[:10], "cutoff": cutoff}
    valuation = {
        "ticker": "TEST",
        "currency": "USD",
        "scenarios": {"base": {"per_share": 1}},
        "valuation_date": "2026-09-30",
        "shares": {"confidence": "Standard"},
        "share_basis": "common",
        "market_rate": {"status": "derived", "confidence": "Verified"},
        "calcs": [{"id": "value_per_share_base", "inputs": ["filed"]}],
    }
    price = {
        "ticker": "TEST",
        "date": "2026-09-30",
        "price": ratio,
        "basis": "as_traded_close",
        "security_type": "common_share",
        "instrument": "XNYS:TEST",
        "equivalence_source": "matched SEC issuer and share class",
        "share_basis": "common",
        "source": "test quote",
        "currency": "USD",
    }
    result = scorecard._market_score(company, valuation, price, [], "general", {"filed"}, reference)
    grade = result["valuation"]
    assert grade["value"] == ratio
    assert grade["grade"]["letter"] == grade["letter"] == "B"
    evidence = {}
    html = report_presentation._market_grade_block(result, evidence)
    assert f"{100 * (ratio - 1):.1f}% premium" in html and "Grade evidence" in html
    assert ("Retrospective rank" in html) == retrospective
    assert sample in html
    assert reference["name"] not in html
    assert reference["name"] in evidence["report:market:valuation"]["text"]
    assert scorecard.valuation_percentile(ratio + 1e-10, reference["ratios"]) == pytest.approx(above_tie)
    assert scorecard.valuation_percentile(0.001) == 100 and scorecard.valuation_percentile(10) == 0
    rejected = scorecard._market_score(company, valuation, {**price, "currency": "EUR"}, [], "general", {"filed"})
    assert rejected["valuation"]["letter"] is None


def test_case_sales_use_the_last_explicit_year_before_the_perpetuity() -> None:
    rows = [{"end": f"{2027 + i}-09-30", "revenue": (i + 1) * 1e12} for i in range(11)]
    text = report_presentation._projected_sales(rows)
    assert "$1.00 trillion for the period ending 2027-09-30" in text
    assert "$10.00 trillion for the period ending 2036-09-30" in text
    assert "2037" not in text
    assert report_presentation._projected_sales([{"common_equity": 500.0}] * 11) == ""


def test_estimated_historical_balance_displays_sensitivity_beside_component() -> None:
    basis = "No separate borrowings reported. Assigning all unclassified liabilities to debt would deduct 35,529,000 USD from equity."
    row = {
        "name": "carrying borrowings",
        "value": 0,
        "inputs": [],
        "confidence": "Estimated",
        "basis": basis,
        "period_end": "2025-12-31",
    }
    case = {"per_share": 10, "delta_from_base": 0, "rows": [], "driver_delta_from_base": {}, "invalidation": []}
    val = {
        "method": "discounted cash flow",
        "valuation_date": "2025-12-31",
        "knowledge_cutoff": "2026-02-01",
        "starting_state": {"value": 100, "inputs": [], "period": "2025-12-31"},
        "shares": {"value": 10, "inputs": [], "period_end": "2025-12-31"},
        "equity_bridge": {"components": [row]},
        "scenarios": {k: case for k in ("lower", "base", "upper")},
        "assumptions": {},
        "assumption_coverage": {"counts": {}, "fields": 0, "universe": "test"},
    }
    rendered = report_presentation.case_block(val, {})
    assert "carrying borrowings $0 as of 2025-12-31." in rendered
    assert "would deduct $35.5 million from equity." in rendered


def test_case_changes_give_small_percentage_point_deltas_enough_precision() -> None:
    case = {"per_share": 10, "delta_from_base": 0, "rows": [], "invalidation": [], "drivers": {"growth": 2.5}}
    val = {
        "method": "discounted cash flow",
        "valuation_date": "2025-12-31",
        "knowledge_cutoff": "2026-02-01",
        "starting_state": {"value": 100, "inputs": [], "period": "2025-12-31"},
        "shares": {"value": 10, "inputs": [], "period_end": "2025-12-31"},
        "scenarios": {
            key: dict(case, driver_delta_from_base={"growth": delta})
            for key, delta in (("lower", -0.1581), ("base", 0), ("upper", 0.2507))
        },
        "assumptions": {},
    }
    rendered = report_presentation.case_block(val, {})
    assert "+0.25 percentage points" in rendered
    assert "-0.16 percentage points" in rendered


@pytest.mark.parametrize("changed", ["issuer", "cutoff", "grade"])
def test_layout_withholds_swapped_scorecard(tmp_path: Path, changed: str) -> None:
    run = saved_run(tmp_path)
    pipeline._write(run / "writer.json", {"sections": []})
    company = pipeline._read(run / "company.json")
    sources = verify.load_sources(run)
    scorecard.save(run, company, [], [], [], sources, {}, market.scorecard_price(run, company, {}))
    path = run / "scorecard.json"
    before = path.read_bytes()
    page = pipeline.layout(run).read_text(encoding="utf8")
    assert 'id="business-grade"' in page
    assert "0.0% weighted coverage" in page
    assert path.read_bytes() == before
    score = scorecard.load(run)
    if changed == "issuer":
        score["ticker"] = "WRONG"
    elif changed == "cutoff":
        score["cutoff"] = "2027-01-01"
    else:
        score["business"].update(letter="A", status="graded", band_range=["A", "A"])
    pipeline._write(path, score)
    output = pipeline.layout(run)
    assert "Saved scorecard could not be bound" in output.read_text(encoding="utf8")
    assert pipeline.publication(run) == ("partial", output)
    assert pipeline._read(run / "acceptance.json")["saved scorecard matches report evidence"] is False


@pytest.mark.parametrize("issuer_fields", [{"annual_form": "20-F"}, {"sic": "6798"}])
def test_layout_withholds_per_share_values_on_research_routes(tmp_path: Path, issuer_fields: dict) -> None:
    run = saved_run(tmp_path)
    company = {**pipeline._read(run / "company.json"), **issuer_fields}
    pipeline._write(run / "company.json", company)
    pipeline._write(run / "writer.json", {"sections": []})
    pipeline._write(run / "valuation.json", {"scenarios": {"base": {"per_share": 9_999.0}}})
    page = pipeline.layout(run).read_text(encoding="utf8")
    assert "No valuation offered." in page
    assert "$9,999" not in page
    assert 'data-c="calc:value_per_share_' not in page


@pytest.mark.parametrize(
    ("ticker", "reasons", "expected"),
    [
        (
            "UHAL",
            ["The company-specific rate depends on an Estimated input. Scenario values are illustrative."],
            "The rate used to value the shares relies on an estimate",
        ),
        (
            "NTCT",
            [
                "Filed carrying borrowings could not be established at 2026-09-30",
                "Filed carrying borrowings could not be established at 2026-03-31",
            ],
            "The filings do not establish how much the company owed on September 30, 2026 and March 31, 2026",
        ),
        (
            "NWSA",
            ["aligned operating profit and sales from a comparable starting period are unavailable at 2026-09-30"],
            "Comparable operating profit and sales figures are missing for the period ending September 30, 2026",
        ),
    ],
)
def test_market_grade_plain_reason(ticker: str, reasons: list[str], expected: str) -> None:
    evidence = {}
    raw = " ".join(reasons)
    html = report_presentation._market_grade_block(
        {"valuation": {"status": "unavailable", "reason": raw, "unavailable": [*reasons, *reasons]}}, evidence
    )
    assert html.count(expected) == 1, ticker
    assert raw not in html
    assert raw in evidence["report:market:valuation"]["text"]


def test_missing_price_history_and_unknown_business_evidence_stay_readable() -> None:
    evidence = {}
    raw = "A full year of comparable split-adjusted prices is required. Dividends are excluded."
    market = {"technicals": {"status": "unavailable", "reason": raw, "unbound": True}}
    page = report_presentation.scorecard_block(
        {"status": "unbound", "reason": "Internal reason without a mapping", "market": market}, {}, {}, evidence
    )
    assert "The information needed to make a reliable assessment is missing or could not be verified." in page
    assert "A full year of reliable closing prices that account for stock splits is missing." in page
    assert "Internal reason" not in page and raw not in page
    assert evidence["report:business"]["text"] == "Internal reason without a mapping"
    assert evidence["report:market:technicals"]["text"] == raw


def test_scenarios_point_to_valuation_card_when_reasons_match() -> None:
    raw = "Filed carrying borrowings could not be established at 2026-09-30"
    html = report_presentation.case_block({"problems": [raw]}, {}, valuation_reasons=[raw])
    assert 'href="#valuation-grade"' in html
    assert raw not in html and "September 30" not in html
