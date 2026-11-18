import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import accuracy, calc, consensus, forecast, market, pipeline, report, structured
from metis_lite.filing_inputs import declared_currency


def test_consensus_matches_fiscal_year_and_retrieval_date(tmp_path: Path, monkeypatch: Any) -> None:
    ends = [dt.date(2026, 11, 27), dt.date(2027, 12, 3)]
    monkeypatch.setattr(market, "api_key", lambda: "")
    assert "no analyst consensus was fetched" in consensus.read(tmp_path, "TST", ends, 100)["error"].lower()
    monkeypatch.setattr(market, "api_key", lambda: "present")

    def get(path: str, **params: str) -> list[dict[str, Any]]:
        assert path == "analyst-estimates" and params["period"] == "annual" and int(params["limit"]) <= 10
        return [
            dict(symbol="TST", date="2027-11-29", revenueAvg=120, epsAvg=2, numAnalystsEps=0),
            dict(symbol="TST", date="2026-11-29", revenueAvg=110, epsAvg=0, ebitAvg=22),
            dict(symbol="TST", date="2026-08-31", revenueAvg=200, epsAvg=9),
        ]

    monkeypatch.setattr(market, "_get", get)
    actual = consensus.read(tmp_path, "TST", ends, 100)
    first, second = actual["rows"]
    assert first["eps"] == 0 and first["ebit_margin_pct"] == 20 and first["revenue_growth_pct"] == 10
    assert "eps" not in second and second["fiscal_end"] == "2027-12-03"
    assert second["provider_end"] == "2027-11-29"
    page = report.forecast_comparison({"consensus": actual})
    assert actual["retrieved"] in page and "not verified by Metis" in page and "Unavailable" in page
    monkeypatch.setattr(market, "api_key", lambda: "")
    saved = consensus.read(tmp_path, "TST", ends, 100)
    assert saved["rows"] == actual["rows"] and "No new consensus was fetched" in report.forecast_comparison(
        {"consensus": saved}
    )


def test_interim_forecast_uses_only_remaining_growth_to_fiscal_close(tmp_path: Path) -> None:
    years = ["2022-12-31", "2023-12-31", "2024-12-31"]
    (tmp_path / "structured.json").write_text(json.dumps({"fiscal_years": years}))
    figs = [dict(metric="revenue", period_type="fiscal_year", period_end=years[-1], value=100)]
    assumptions = {
        "revenue_growth": 12,
        "operating_margin": 20,
        "reinvestment_rate": 20,
        "terminal_growth": 2,
        "tax_rate": 20,
        "discount_rate": 8,
    }
    val = dict(
        scenarios={"base": {}},
        assumptions={k: dict.fromkeys(calc.SCENARIOS, v) for k, v in assumptions.items()},
        fiscal_anchor=years[-1],
        measurement_date="2025-09-30",
        forecast_inputs={"revenue": 150, "margin": 0.2},
    )
    path = forecast.save(tmp_path, {"ticker": "TST", "cik": 1}, figs, val, dt.datetime(2025, 11, 1, tzinfo=dt.UTC))
    archive = json.loads(path.read_text())
    first = next(p for p in archive["periods"] if p["scenario"] == "base")
    assert (first["start"], first["end"]) == ("2025-01-01", "2025-12-31")
    assert first["values"]["revenue"] == pytest.approx(150 * 1.12 ** (92 / 365))


def test_ifrs_uses_declared_currency_and_preserves_eps(tmp_path: Path) -> None:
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
    assert not structured.extract(raw, "2025-04-01")["rows"]
    data = structured.extract(raw, "2025-04-01", currency)
    assert [(r["unit"], r["val"]) for r in data["rows"]] == [("CAD", 200)]
    assert "CAD" in data["rows"][0]["line"]
    assert calc.fmt(3.25, "CAD/shares") == "CAD 3.25"
    for company in ({"annual_form": "20-F"}, {"sic": "6311"}, {"sic": "6798"}):
        assert pipeline.offered_method_limit(company)
    assert not pipeline.offered_method_limit({"sic": "6021", "annual_form": "10-K"})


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
