import json
from pathlib import Path

from metis_lite import figures as filing_figures
from metis_lite import pipeline, xbrl_facts
from metis_lite.filing_inputs import declared_currency
from tools import accuracy


def test_ifrs_uses_declared_currency_and_preserves_eps() -> None:
    currency = declared_currency(
        "The presentation currency of the consolidated financial statements is Canadian dollars."
    )
    assert currency == "CAD"
    raw = {
        "cik": 1,
        "facts": {
            "ifrs-full": {
                "Revenue": {
                    "units": {
                        u: [dict(start="2024-01-01", end="2024-12-31", filed="2025-04-01", form="20-F", val=n)]
                        for u, n in [("CAD", 200), ("USD", 150)]
                    }
                }
            }
        },
    }
    assert not xbrl_facts.extract(raw, "2025-04-01")["rows"]
    data = xbrl_facts.extract(raw, "2025-04-01", currency)
    assert [(r["unit"], r["val"]) for r in data["rows"]] == [("CAD", 200)]
    assert "CAD" in data["rows"][0]["line"]
    assert filing_figures.fmt(3.25, "CAD/shares") == "CAD 3.25"
    for company in ({"annual_form": "20-F"}, {"sic": "6311"}, {"sic": "6798"}):
        assert pipeline.offered_method_limit(company)
    assert not pipeline.offered_method_limit({"sic": "6021", "annual_form": "10-K"})


def test_a_currency_that_covers_only_the_latest_year_of_a_filing_is_a_translation() -> None:
    """JD.com files three years in yuan and translates the latest one into US dollars."""

    def year(end: int, filed: int, val: int) -> dict[str, object]:
        return dict(start=f"{end}-01-01", end=f"{end}-12-31", filed=f"{filed}-04-16", form="20-F", val=val)

    units = {
        "CNY": [year(2023, 2025, 90), year(2024, 2025, 100), year(2024, 2026, 100), year(2025, 2026, 120)],
        "USD": [year(2024, 2025, 14), year(2025, 2026, 17)],
    }
    data = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": units}}}}, "2026-12-30")
    assert data["currency"] == "CNY" and [r["val"] for r in data["rows"]] == [90, 100, 120]


def test_a_combined_foreign_spending_line_is_read_as_capital_spending() -> None:
    tag = (
        "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"
    )
    year = dict(start="2024-01-01", end="2024-12-31", filed="2025-04-01", form="20-F", val=797)
    raw = {"cik": 1, "facts": {"ifrs-full": {name: {"units": {"EUR": [year]}} for name in ("Revenue", tag)}}}
    rows = xbrl_facts.extract(raw, "2025-04-01", "EUR")["rows"]
    assert [(r["tag"], r["line"].split(" | ")[0]) for r in rows][1:] == [("ifrs-full:" + tag, "Capital spending")]


def test_panel_keeps_fiscal_and_quarter_start_even_when_end_agrees(tmp_path: Path) -> None:
    run = tmp_path / "TST"
    run.mkdir()
    (run / "company.json").write_text(json.dumps({"ticker": "TST", "cik": 1}))
    rows = [
        dict(
            metric="diluted_shares",
            definition="WeightedAverageNumberOfDilutedSharesOutstanding",
            id="s",
            period_start="2025-01-01",
            period_end="2025-09-30",
            period_type="year_to_date",
            value=5,
            unit="shares",
        )
    ]
    (run / "figures.json").write_text(json.dumps(rows))
    ref = tmp_path / "ref.json"
    entry = {
        "case": "sample",
        "figure": "fv.dilutedShares",
        "period": "LATEST-PERIOD:2025-09-30",
        "value": 5,
        "unit": "shares",
        "formula": "filed line",
        "points": [
            {"concept": "WeightedAverageNumberOfDilutedSharesOutstanding", "start": "2025-07-01", "end": "2025-09-30"}
        ],
    }
    ref.write_text(json.dumps({"cases": {"sample": {"ticker": "TST"}}, "entries": [entry]}))
    assert accuracy.compare(ref, tmp_path, tmp_path / "result.json")["counts"] == {"different period": 1}
