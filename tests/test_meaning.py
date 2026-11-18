import datetime as dt
import json
from pathlib import Path

import pytest

from metis_lite import calc, forecast, market, meaning, pipeline, research, structured, writer


def test_cost_membership_and_sector_facts_reach_valuation_prompt(tmp_path, monkeypatch):
    from metis_lite import agents

    seen = []

    def fake(name, **kw):
        seen.append(kw["prompt"])
        return agents.RunResult(name, kw["model"], False, 0, 0)

    monkeypatch.setattr(agents, "run_claude", fake)
    facts = [dict(id=f"business.{n}", agent="business", type="claim", text=f"{n} paid memberships") for n in range(195)]
    facts.append(dict(id="sector.1", agent="sector", type="claim", text="Annual renewal cycle"))
    research.choose_assumptions(
        tmp_path, {"name": "Costco", "ticker": "COST"}, {}, pipeline.valuation_claims(facts), lambda a: ""
    )
    assert all(f["id"] + ": " + f["text"] in seen[0] for f in facts)


def test_unp_rival_revenue_displays_cad_and_cannot_be_ranked_in_usd():
    row = dict(
        id="rivals.f1",
        company="CP",
        currency="CAD",
        metric="revenue",
        period_type="fiscal_year",
        period_end="2025-12-31",
        value=15078e6,
    )
    rev = calc.rival_calcs([row])[0]
    assert rev.display == "CAD 15.08 billion"
    ev = writer.evidence([], [vars(rev), vars(calc.Calc("csx", "CSX revenue", 14000e6, "usd", "as reported"))])
    assert "not comparable" in writer.check_sentence(
        {"text": "CP revenue exceeded CSX revenue.", "cites": ["calc:" + rev.id, "calc:csx"]}, ev
    )


def test_cfr_reported_average_common_equity_precedes_fallback(tmp_path: Path):
    sec = tmp_path / "sources/sec"
    sec.mkdir(parents=True)
    (sec / "10-K_2024-02-06_item-7.txt").write_text("2023 | 2022\nReturn on average common equity | 18.66 | 16.86")
    items = [
        dict(
            id=str(y),
            issuer="1",
            company="",
            period_type="fiscal_year",
            period_start=f"{y}-01-01",
            period_end=f"{y}-12-31",
            metric="net_income",
            number=90,
            type="figure",
            status="kept",
        )
        for y in (2022, 2023)
    ]
    meaning.reported_returns(tmp_path, items)
    figs = pipeline.own_figures(items)
    rows = {r.id: r for r in calc.history(figs, True)}
    for year, expected in ((2022, 16.86), (2023, 18.66)):
        row = rows[f"return_on_equity_{year}-12-31"]
        assert row.value == expected and "reported" in row.formula


def test_amgen_historical_firm_cash_includes_after_tax_interest():
    values = {
        "revenue": 40e9,
        "operating_income": 10e9,
        "operating_cash_flow": 10e9,
        "capital_expenditures": 1.9e9,
        "interest_expense": 3e9,
        "pretax_income": 10e9,
        "income_tax_expense": 2.1e9,
    }
    figs = [
        dict(id=k, metric=k, value=v, period_type="fiscal_year", period_end="2025-12-31") for k, v in values.items()
    ]
    by = {r.id: r for r in calc.history(figs, False)}
    assert by["fcff_2025-12-31"].value == pytest.approx(10.47e9)
    assert by["reinvestment_rate_2025-12-31"].value == pytest.approx(100 * (1 - 10.47 / 7.9))


def test_fixed_return_funds_each_year_including_year_one():
    a = dict(
        revenue_growth=12,
        terminal_growth=2,
        discount_rate=9,
        tax_rate=20,
        operating_margin=16,
        reinvestment_rate=20,
        fixed_roc=0.24,
    )
    rows = calc.annual_flows(100, 0.16, a)
    previous = 100
    for r in rows:
        growth = r["revenue"] / previous - 1
        assert r["fcff"] == pytest.approx(r["revenue"] * 0.16 * 0.8 * (1 - growth / 0.24))
        previous = r["revenue"]


def test_forward_record_is_immutable_and_compares_exact_fiscal_periods(tmp_path: Path):
    (tmp_path / "structured.json").write_text(json.dumps({"fiscal_years": ["2022-12-31", "2023-12-31", "2024-12-31"]}))
    company = dict(ticker="EXM", cik=1)
    figs = [
        dict(metric="revenue", period_end="2024-12-31", period_type="fiscal_year", value=100, definition="Revenues")
    ]
    vals = dict(
        revenue_growth=5, operating_margin=20, reinvestment_rate=20, tax_rate=20, discount_rate=10, terminal_growth=2
    )
    val = dict(
        forecast_inputs={"revenue": 100, "margin": None},
        scenarios={"base": {}},
        assumptions={k: dict.fromkeys(calc.SCENARIOS, v) for k, v in vals.items()},
    )
    stamp = dt.datetime(2025, 2, 1, tzinfo=dt.UTC)
    path = forecast.save(tmp_path, company, figs, val, stamp)
    original = path.read_bytes()
    later = stamp.replace(year=2026)
    assert forecast.save(tmp_path, company, figs, val, later) == path
    assert forecast.save(tmp_path, company, figs, val, stamp) == path
    changed_val = {**val, "forecast_inputs": {"revenue": 101, "margin": None}}
    changed_path = forecast.save(tmp_path, company, figs, changed_val, stamp)
    assert changed_path != path
    assert path.read_bytes() == original
    separate = tmp_path / "new-run"
    separate.mkdir()
    (separate / "structured.json").write_bytes((tmp_path / "structured.json").read_bytes())
    independent = forecast.save(separate, company, figs, val, stamp)
    assert json.loads(independent.read_text())["forecast_id"] != json.loads(original)["forecast_id"]
    # Old records omitted IDs, sometimes also the forecast inputs, and used slightly different float arithmetic.
    archived = json.loads(original)
    del archived["forecast_id"], archived["forecast_inputs"]
    archived["periods"][0]["values"]["revenue"] += 1e-14
    path.write_text(json.dumps(archived))
    assert forecast.save(tmp_path, company, figs, val, later) == path
    assert json.loads(path.read_text()) == archived
    record = json.loads(original)
    period = record["periods"][0]
    assert (period["start"], period["end"]) == ("2025-01-01", "2025-12-31")
    record["periods"] = [period, {**period, "end": "2024-12-31"}]
    data = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            dict(start="2025-10-01", end="2025-12-31", val=30, filed="2026-01-31"),
                            dict(start="2025-01-01", end="2025-12-31", val=110, filed="2026-01-31", accn="annual"),
                        ]
                    }
                }
            }
        },
    }
    result = forecast.compare(record, data)
    assert result[0]["difference"] == pytest.approx(5) and result[0]["filings"] == ["annual"]
    assert all(r["end"] == "2025-12-31" for r in result)
    changed = {**record, "definitions": {**record["definitions"], "revenue": "Segment revenue"}}
    unmatched = forecast.compare(changed, data)[0]
    assert unmatched["actual"] is None and "unsupported measure definition" in unmatched["status"]

    record["tags"]["operating_income"] = structured.DERIVED
    annual = data["facts"]["us-gaap"]["Revenues"]["units"]["USD"][1]
    for tag, value in [("GrossProfit", 60), ("OperatingExpenses", 38), (structured.TAGS["pretax_income"][0], 22)]:
        data["facts"]["us-gaap"][tag] = {"units": {"USD": [dict(annual, val=value)]}}
    margin = next(r for r in forecast.compare(record, data) if r["metric"] == "operating_margin")
    assert margin["actual"] == pytest.approx(20) and margin["filings"] == ["annual"]
    data["facts"]["us-gaap"]["OperatingExpenses"]["units"]["USD"][0]["accn"] = "amendment"
    assert next(r for r in forecast.compare(record, data) if r["metric"] == "operating_margin")["actual"] is None


def test_comparison_uses_earliest_complete_accession():
    period = dict(start="2027-01-01", end="2027-12-31", scenario="base", values={"operating_margin": 22})
    record = dict(
        cik=1,
        generated="2027-02-01",
        periods=[period],
        definitions=forecast.DEFINITIONS,
        tags={"operating_income": "OperatingIncomeLoss", "revenue": "Revenues"},
    )
    original = dict(start=period["start"], end=period["end"], filed="2028-02-01", accn="original", val=100)
    revised = dict(original, filed="2028-03-01", accn="amendment", val=200)
    revenues = [original, revised]
    ops = [dict(revised, val=40)]
    data = {
        "cik": 1,
        "facts": {
            "us-gaap": {"OperatingIncomeLoss": {"units": {"USD": ops}}, "Revenues": {"units": {"USD": revenues}}}
        },
    }
    result = forecast.compare(record, data)[0]
    assert (result["actual"], result["filings"]) == (20, ["amendment"])
    revenues.pop()
    assert forecast.compare(record, data)[0]["actual"] is None
    ops.append(dict(original, val=15))
    assert forecast.compare(record, data)[0]["actual"] == 15
    ops.append(dict(original, val=30))
    assert forecast.compare(record, data)[0]["actual"] is None


def test_opening_common_equity_comes_from_the_same_bank_filing():
    p = dict(
        start="2027-01-01", end="2027-12-31", scenario="base", values={"return_on_equity": 10, "equity_growth": 10}
    )
    tags = dict(
        total_equity="StockholdersEquity",
        preferred_equity="NoPreferredSharesOutstanding",
        common_income="NetIncomeLossAvailableToCommonStockholdersBasic",
    )
    r = dict(cik=1, generated="2027-02-01", periods=[p], definitions=forecast.DEFINITIONS, tags=tags)
    close = dict(end=p["end"], accn="annual", filed="2028-02-01", val=110)
    opening = dict(close, end="2026-12-31", val=100)
    equities = [dict(opening, accn="older", filed="2027-01-01", val=90), close]
    facts = {
        "StockholdersEquity": {"units": {"USD": equities}},
        "PreferredStockSharesOutstanding": {"units": {"shares": [dict(opening, val=0), dict(close, val=0)]}},
        tags["common_income"]: {"units": {"USD": [dict(close, start=p["start"], val=10.5)]}},
    }
    data = {"cik": 1, "facts": {"us-gaap": facts}}
    assert all(row["actual"] is None for row in forecast.compare(r, data))
    equities.append(opening)
    rows = forecast.compare(r, data)
    assert all(row["actual"] == pytest.approx(10) and row["filings"] == ["annual"] for row in rows)
    reported = dict(
        metric="reported_roe",
        period_start=p["start"],
        period_end=p["end"],
        issuer="1",
        filed=close["filed"],
        filing="annual",
        number=9.9,
    )
    assert (
        forecast.compare(r, data, [dict(reported, filed="2028-03-01", filing="amended", number=11), reported])[0][
            "actual"
        ]
        == 9.9
    )


def test_assumption_numbers_and_exact_citation_ids():
    ev = {"business.c177": {"numbers": {"6", "2025"}, "scaled": set(), "text": "Sales rose 6% in 2025."}}
    a = dict(lower=2, base=4, upper=6, reason="A 4.0% base reflects 6% growth (business.c177).", evidence=list(ev))
    assert writer.check_assumption_reason(a, ev) == ""
    for reason in (
        "The base is 4.01%.",
        "Sales rose 177%.",
        "The citation is business.c1772.",
        "Sales were $4 billion.",
    ):
        assert writer.check_assumption_reason(dict(a, reason=reason), ev)
    assert writer.check_assumption_reason(dict(a, evidence=["business.c178"]), ev)


def test_fiscal_close_uses_last_trading_day_and_caches_by_anchor(tmp_path, monkeypatch):
    calls = []

    def closes(ticker, start, end):
        calls.append(end)
        return [("2025-12-01", 1), ("2025-12-26", 20), ("2025-12-29", 90)]

    monkeypatch.setattr(market, "_closes", closes)

    def as_traded(endpoint, **params):
        assert endpoint == "historical-price-eod/non-split-adjusted"
        assert params["symbol"] == "EXM"
        return [{"date": "2025-12-26", "adjClose": 20}]

    monkeypatch.setattr(market, "_get", as_traded)
    price = market.fiscal_close("EXM", tmp_path, "2025-12-28")
    assert (price["date"], price["price"], price["as_of"]) == ("2025-12-26", 20, "2025-12-28")
    assert market.fiscal_close("EXM", tmp_path, "2025-12-28") == price
    assert "price" not in market.fiscal_close("EXM", tmp_path, "2025-12-14")
    assert calls == ["2025-12-28", "2025-12-14"]
    monkeypatch.setattr(market, "_get", lambda *args, **kw: [{"date": "2025-12-26", "adjClose": 80}])
    assert "share basis" in market.fiscal_close("EXM", tmp_path, "2025-12-27")["error"]
