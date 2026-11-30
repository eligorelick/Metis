"""Snowflake's fiscal 2026 annual figures, read offline from the SEC's structured data.

The fixture holds eight rows copied unchanged from
https://data.sec.gov/api/xbrl/companyfacts/CIK0001640147.json: revenue and operating income for
fiscal 2025 as first filed and as repeated a year later, for fiscal 2026, and for the first quarter
of fiscal 2027. It is a subset of the SEC's response, not the whole of it.

Snowflake's fiscal year ends on January 31 and both years show an operating loss, so these tests
hold a real filing's negative margin and off-calendar year to the amounts the company filed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import financial_history, pipeline, structured, xbrl_facts

FIXTURE = Path(__file__).parent / "fixtures" / "snow-fy2026-companyfacts.json"
ANNUAL_2025 = "0001640147-25-000052"  # Form 10-K filed 2025-03-21
ANNUAL_2026 = "0001640147-26-000008"  # Form 10-K filed 2026-03-20
QUARTERLY = "0001640147-26-000030"  # Form 10-Q filed 2026-05-29
FILED = "2026-03-20"
FY2025, FY2026 = "2025-01-31", "2026-01-31"
REVENUE_TAG = "RevenueFromContractWithCustomerExcludingAssessedTax"
OPERATING_TAG = "OperatingIncomeLoss"
REVENUE_2025, REVENUE_2026 = 3_626_396_000, 4_683_946_000
OPERATING_2025, OPERATING_2026 = -1_456_010_000, -1_435_165_000
EXPECTED = {
    ("revenue", FY2025): (REVENUE_TAG, "2024-02-01", REVENUE_2025),
    ("revenue", FY2026): (REVENUE_TAG, "2025-02-01", REVENUE_2026),
    ("operating_income", FY2025): (OPERATING_TAG, "2024-02-01", OPERATING_2025),
    ("operating_income", FY2026): (OPERATING_TAG, "2025-02-01", OPERATING_2026),
}


def company_facts() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


def read(run: Path, data: dict[str, Any], as_of: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return the dated rows and the figures code fills from them, as a run saves and reads them."""
    snapshot = xbrl_facts.extract(data, as_of)
    (run / xbrl_facts.ROWS_FILE).write_text(json.dumps(snapshot), encoding="utf-8")
    source = run / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render(data["entityName"], snapshot, as_of), encoding="utf-8")
    items: list[dict[str, Any]] = []
    structured.apply(run, items, bank=False)
    return snapshot, pipeline.own_figures(items)


def test_fiscal_2026_figures_and_ratios_match_the_annual_report(tmp_path: Path) -> None:
    snapshot, figures = read(tmp_path, company_facts(), FILED)
    assert snapshot["fiscal_years"] == [FY2025, FY2026] and snapshot["interim_end"] is None
    # The prior year comes from the latest annual report that repeats it, not from the year-old filing.
    assert {row["accession"] for row in snapshot["rows"]} == {ANNUAL_2026}

    filed = {(figure["metric"], figure["period_end"]): figure for figure in figures}
    assert len(figures) == len(filed) == len(EXPECTED)
    for key, (tag, start, amount) in EXPECTED.items():
        figure = filed[key]
        assert figure["value"] == amount
        assert (figure["period_type"], figure["period_start"], figure["unit"]) == ("fiscal_year", start, "USD")
        assert (figure["filing"], figure["structured"]) == (ANNUAL_2026, {"status": "filled", "tag": tag})

    calcs = {calc.id: calc for calc in financial_history.history(figures, bank=False)}
    margin, growth = calcs[f"operating_margin_{FY2026}"], calcs[f"revenue_growth_{FY2026}"]
    assert margin.value == pytest.approx(100 * OPERATING_2026 / REVENUE_2026)  # -30.64%
    assert margin.inputs == [filed["operating_income", FY2026]["id"], filed["revenue", FY2026]["id"]]
    assert growth.value == pytest.approx(100 * (REVENUE_2026 / REVENUE_2025 - 1))  # 29.16%
    assert growth.inputs == [filed["revenue", FY2026]["id"], filed["revenue", FY2025]["id"]]
    assert calcs[f"operating_margin_{FY2025}"].value == pytest.approx(100 * OPERATING_2025 / REVENUE_2025)  # -40.15%


@pytest.mark.parametrize(
    ("as_of", "fiscal_years", "interim_end", "accessions"),
    [
        pytest.param("2026-03-19", [FY2025], None, {ANNUAL_2025}, id="day-before-the-annual-report"),
        pytest.param("2026-05-28", [FY2025, FY2026], None, {ANNUAL_2026}, id="day-before-the-quarterly-report"),
        pytest.param("2026-05-29", [FY2025, FY2026], "2026-04-30", {ANNUAL_2026, QUARTERLY}, id="quarterly-report-day"),
    ],
)
def test_only_filings_made_by_the_report_date_are_read(
    as_of: str, fiscal_years: list[str], interim_end: str | None, accessions: set[str]
) -> None:
    snapshot = xbrl_facts.extract(company_facts(), as_of)
    assert (snapshot["fiscal_years"], snapshot["interim_end"]) == (fiscal_years, interim_end)
    assert {row["accession"] for row in snapshot["rows"]} == accessions


def test_operating_income_filed_in_a_per_share_unit_is_not_read(tmp_path: Path) -> None:
    data = company_facts()
    units = data["facts"]["us-gaap"][OPERATING_TAG]["units"]
    units["USD/shares"] = units.pop("USD")  # the filed amounts, relabelled with a unit a dollar total never carries
    _, figures = read(tmp_path, data, FILED)
    assert sorted((figure["metric"], figure["period_end"]) for figure in figures) == [
        ("revenue", FY2025),
        ("revenue", FY2026),
    ]
    calcs = {calc.id: calc.value for calc in financial_history.history(figures, bank=False)}
    assert not [name for name in calcs if name.startswith("operating_margin")]
    assert calcs[f"revenue_growth_{FY2026}"] == pytest.approx(100 * (REVENUE_2026 / REVENUE_2025 - 1))
