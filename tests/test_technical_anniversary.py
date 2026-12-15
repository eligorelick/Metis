"""Calendar anniversary measurements and the original archive binding."""

from datetime import date, timedelta

import pytest

from metis_lite import market, report_presentation, scorecard

COMPANY = {"ticker": "TEST", "cik": 1, "as_of": "2026-11-25"}


def history(end, first, *, missing=()):
    rows = []
    for offset in range((end - first).days + 1):
        day = first + timedelta(days=offset)
        if day.weekday() < 5 and day.isoformat() not in missing:
            rows.append(dict(ticker="TEST", date=day.isoformat(), price=100 + offset / 10, currency="USD",
                             instrument="XNAS:TEST", source="Fixture close", basis="split_adjusted_close",
                             adjustment_basis=f"XNAS:TEST:split-only:{end.isoformat()}"))  # fmt: skip
    return rows


@pytest.mark.parametrize(
    ("cutoff", "end", "first", "missing", "anniversary", "opening"),
    [
        ("2026-11-25", "2026-11-25", "2025-11-17", (), "2025-11-25", "2025-11-25"),
        ("2026-03-02", "2026-03-02", "2025-02-21", (), "2025-03-02", "2025-02-28"),
        ("2024-02-29", "2024-02-29", "2023-02-21", (), "2023-02-28", "2023-02-28"),
        ("2026-11-25", "2026-11-18", "2025-11-11", ("2025-11-18",), "2025-11-18", "2025-11-17"),
        # Seven days of closing staleness plus seven days of anniversary tolerance exceeds the old buffer.
        (
            "2026-11-25",
            "2026-11-18",
            "2025-11-11",
            ("2025-11-12", "2025-11-13", "2025-11-14", "2025-11-17", "2025-11-18"),
            "2025-11-18",
            "2025-11-11",
        ),  # fmt: skip
    ],
)
def test_new_technicals_selects_the_anniversary_or_the_preceding_close(
    cutoff, end, first, missing, anniversary, opening
):
    rows = history(date.fromisoformat(end), date.fromisoformat(first), missing=missing)
    company = {**COMPANY, "as_of": cutoff}
    grade = scorecard.build(company, [], [], market_history=rows)["market"]["technicals"]
    summary = grade["inputs"][0]
    prices = {row["date"]: row["price"] for row in rows}
    assert (summary["start"], summary["end"], summary["anniversary"]) == (opening, end, anniversary)
    assert summary["observations"] == sum(opening <= day <= end for day in prices)
    assert grade["value"] == pytest.approx(100 * (prices[end] / prices[opening] - 1))
    evidence = {}
    report_presentation._market_grade_block({"technicals": grade}, evidence)
    audit = evidence["report:market:technicals"]["text"]
    assert anniversary in audit and opening in audit and end in audit
    assert str(summary["observations"]) in audit and "adjustment_basis" not in audit


def test_no_price_observations_cannot_define_an_annual_window():
    assert market.annual_window([], date(2026, 1, 1)) is None


def test_nearest_after_anniversary_and_over_tolerance_are_ineligible():
    rows = history(date(2026, 11, 25), date(2025, 11, 17), missing=("2025-11-18", "2025-11-19", "2025-11-20",
                                                                  "2025-11-21", "2025-11-24", "2025-11-25"))  # fmt: skip
    grade = scorecard.build(COMPANY, [], [], market_history=rows)["market"]["technicals"]
    assert grade["status"] == "unavailable"


def test_price_trend_respects_an_earlier_research_cutoff():
    rows = history(date(2026, 11, 25), date(2025, 11, 1))
    company = {**COMPANY, "cutoff": "2026-11-18"}
    grade = scorecard.build(company, [], [], market_history=rows)["market"]["technicals"]
    assert grade["price_date"] == "2026-11-18"
    assert grade["inputs"][0]["start"] == "2025-11-18"


@pytest.mark.parametrize("cutoff", [None, ""])
def test_empty_cutoff_labels_the_grade_with_the_report_day(cutoff):
    card = scorecard.build({**COMPANY, "cutoff": cutoff}, [], [])
    assert card["cutoff"] == COMPANY["as_of"]
