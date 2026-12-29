import datetime as dt

import pytest
from test_calc import a_beta

from metis_lite import pipeline
from metis_lite.assumptions import DRIVERS, LONG_RUN, REINVESTMENT, parameter
from metis_lite.scenario_records import DriverEvidence


@pytest.mark.parametrize("problem", ["missing", "null", "conflict", "other-date", "other-symbol", "valid"])
def test_independent_market_capitalization_requires_one_matching_observation(monkeypatch, problem):
    from metis_lite import market_yahoo

    point = dict(currencyCode="USD", asOfDate="2025-12-31", reportedValue={"raw": 123.0})
    result = dict(meta={"symbol": ["TST"]}, quarterlyMarketCap=[point])
    if problem == "null":
        result["quarterlyMarketCap"] = [None]
    elif problem == "missing":
        result["meta"] = None
    elif problem == "other-date":
        point["asOfDate"] = "2025-12-30"
    elif problem == "other-symbol":
        result["meta"] = {"symbol": ["OTHER"]}
    elif problem == "conflict":
        result["quarterlyMarketCap"].append(dict(point, reportedValue={"raw": 124}))
    monkeypatch.setattr(market_yahoo, "_get", lambda url: {"timeseries": {"result": [result]}})
    cap = market_yahoo.quarterly_cap("TST", dt.date(2025, 12, 31))
    if problem == "valid":
        assert (cap["value"], cap["as_of_date"], cap["ticker"]) == (123.0, "2025-12-31", "TST")
    else:
        assert cap == {}


def test_market_equity_identifies_a_diluted_average(monkeypatch):
    from metis_lite import market_metrics

    day = "2025-12-31"
    shares = {"diluted": True, "value": 100.0, "period_end": day, "inputs": ["shares"]}
    val = {"valuation_date": day, "shares": shares}
    monkeypatch.setattr(market_metrics, "_usable_beta", lambda *_: True)
    rate = {"rate": 4.0, "date": day, "source": "fixture"}
    beta = a_beta(1.0, day)
    record = market_metrics.model_capital([], [], val, {"price": 8, "date": day}, rate, beta, bank=True, bridge={})
    equity = next(r for r in record["calculations"] if r["id"] == "model_market_equity")
    assert equity["value"] == 800
    assert "diluted weighted-average" in equity["formula"] and "Estimated" in equity["label"]


@pytest.mark.parametrize("field,day", [("rate", "2025-12-16"), ("price", "2025-12-23"), ("price", "2026-01-01")])
def test_capital_cost_rejects_stale_or_future_market_inputs(monkeypatch, field, day):
    from metis_lite import market_metrics

    anchor = "2025-12-31"
    val = {"valuation_date": anchor, "shares": {"value": 100, "inputs": ["shares"], "period_end": anchor}}
    monkeypatch.setattr(market_metrics, "_usable_beta", lambda *_: True)
    beta = a_beta(1.0, anchor)
    rate = {"rate": 4, "date": day if field == "rate" else anchor, "source": "fixture"}
    price = {"price": 8, "date": day if field == "price" else anchor, "source": "fixture"}
    record = market_metrics.model_capital([], [], val, price, rate, beta, bank=True, bridge={})
    assert record["status"] == "unavailable"


def test_beta_requires_recent_returns_from_distinct_adjacent_weeks():
    from metis_lite.market_metrics import _usable_beta

    end = dt.date(2025, 12, 26)
    observations = []
    for i in range(104):
        day = end - dt.timedelta(weeks=103 - i)
        market = (-1) ** i * 0.01
        observations.append(
            dict(
                start_date=(day - dt.timedelta(weeks=1)).isoformat(),
                date=day.isoformat(),
                stock_return=2 * market,
                benchmark_return=market,
            )
        )
    beta = dict(raw=2, end=end.isoformat(), source="fixture", weeks=104, index="SPY", observations=observations)
    beta.update(basis=pipeline.market.BETA_BASIS, adjustment_basis="2025-12-31T23:59:59-05:00", as_of="2026-02-27")
    beta.update(dict.fromkeys(("fetched_at", "benchmark_fetched_at"), "2026-02-27T17:00:00-05:00"))
    beta["end_available_at"] = "2025-12-26T16:00:00-05:00"
    assert _usable_beta(beta, "2025-12-31")
    assert not _usable_beta({**beta, "raw": 1}, "2025-12-31")
    assert not _usable_beta({**beta, "observations": observations[:-1]}, "2025-12-31")
    assert not _usable_beta(beta, "2026-02-01")
    changed = [*observations]
    shared = dt.date.fromisoformat(observations[2]["date"])
    changed[3] = {**observations[3], "start_date": (shared - dt.timedelta(days=1)).isoformat()}
    assert not _usable_beta({**beta, "observations": changed}, "2025-12-31")
    changed[3] = {**observations[3], "stock_return": -2, "benchmark_return": -1}
    assert not _usable_beta({**beta, "observations": changed}, "2025-12-31")
    observations[3]["start_date"] = observations[0]["start_date"]
    assert not _usable_beta(beta, "2025-12-31")


def test_treasury_selects_nominal_observation_at_or_before_model_date(tmp_path, monkeypatch):
    from metis_lite import treasury

    rows = {"2025": [("2025-12-31", 4.18)], "2026": [("2026-01-02", 4.20)]}
    monkeypatch.setattr(treasury, "_year", lambda year: rows[year])
    selected = treasury.model_yield(tmp_path, "2026-01-01")
    assert selected["rate"] == 4.18
    assert selected["date"] == "2025-12-31"
    assert "home.treasury.gov" in selected["source"]
    monkeypatch.setattr(treasury, "_year", lambda year: None)
    assert treasury.model_yield(tmp_path, "2026-01-01") == selected


def test_treasury_xml_uses_ten_year_yield_and_skips_missing_days(tmp_path, monkeypatch):
    from io import BytesIO

    from metis_lite import treasury

    feed = b"""<feed xmlns:m="meta" xmlns:d="data">
    <m:properties><d:NEW_DATE>2026-05-22T00:00:00</d:NEW_DATE>
        <d:BC_2YEAR>3.92</d:BC_2YEAR><d:BC_10YEAR>4.43</d:BC_10YEAR></m:properties>
    <m:properties><d:NEW_DATE>2026-05-25</d:NEW_DATE><d:BC_10YEAR /></m:properties>
    <m:properties><d:NEW_DATE>2026-05-26</d:NEW_DATE><d:BC_10YEAR>4.51</d:BC_10YEAR></m:properties>
    </feed>"""
    monkeypatch.setattr(treasury.urllib.request, "urlopen", lambda *a, **kw: BytesIO(feed))
    result = treasury.model_yield(tmp_path, "2026-05-25")
    assert (result["date"], result["rate"]) == ("2026-05-22", 4.43)


@pytest.mark.parametrize(
    "change",
    [
        {"date": "2026-01-02"},
        {"date": "2026-01-18"},
        {"date": "2026-01-99"},
        {"rate": True},
        {"rate": float("nan")},
        {"rate": "4.6"},
        {"rate": None},
    ],
)
def test_saved_treasury_yields_must_meet_the_same_date_and_value_rules(tmp_path, monkeypatch, change):
    from metis_lite import treasury
    from tools import release_validation

    path = tmp_path / "treasury-ten-year-2026-01-17.json"
    row = {"date": "2026-01-16", "rate": 4.6, "source": treasury._url("2026"), "as_of": "2026-01-17"}
    pipeline._write(path, row | change)
    saved = path.read_bytes()
    assert not release_validation._treasury_output(path, row["as_of"])
    assert "error" in treasury.model_yield(tmp_path, row["as_of"], cached_only=True)
    assert path.read_bytes() == saved
    monkeypatch.setattr(treasury, "_year", lambda year: [(row["date"], row["rate"])])
    assert treasury.model_yield(tmp_path, row["as_of"]) == row
    assert release_validation._treasury_output(path, row["as_of"])


def test_treasury_falls_back_to_the_federal_reserve_copy_when_the_treasury_is_down(tmp_path, monkeypatch):
    from urllib.error import HTTPError

    from metis_lite import treasury
    from tools import release_validation

    fetched = []

    def down(request, timeout=None):
        fetched.append(getattr(request, "full_url", request))
        raise HTTPError(fetched[-1], 404, "Not Found", None, None)

    header = '"Series Description","1-month","10-year"\n' * 5 + '"Time Period","RIFLGFCM01_N.B","RIFLGFCY10_N.B"\n'
    csv_text = header + "2026-09-29,4.04,5.26\n2026-09-30,ND,ND\n2026-10-01,4.00,5.31\n"

    class Response:
        def __init__(self, request, timeout):
            fetched.append(request.full_url)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit):
            return csv_text.encode()

    monkeypatch.setattr(treasury, "_year", down)
    monkeypatch.setattr(treasury.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(treasury.urllib.request, "urlopen", Response)
    selected = treasury.model_yield(tmp_path, "2026-09-30")
    assert (selected["date"], selected["rate"]) == ("2026-09-29", 5.26)
    assert fetched[0] == "2026" and selected["source"] == fetched[1]
    assert selected["source"].startswith("https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&")
    assert "from=09/16/2026&to=09/30/2026" in selected["source"]
    path = tmp_path / "treasury-ten-year-2026-09-30.json"
    assert release_validation._treasury_output(path, "2026-09-30")
    monkeypatch.setattr(treasury.urllib.request, "urlopen", down)
    assert treasury.model_yield(tmp_path, "2026-09-30", cached_only=True) == selected
    assert treasury.model_yield(tmp_path, "2026-09-30") == selected
    assert treasury.model_yield(tmp_path, "2026-10-01")["error"].endswith("could not be loaded (HTTPError).")
    again = fetched[1].replace("09/16/2026&to=09/30/2026", "09/17/2026&to=10/01/2026")
    assert fetched[2:] == ["2026", *[again] * 4]  # the Federal Reserve is asked four times before giving up
    pipeline._write(path, {**selected, "source": "https://example.com/yields.csv"})
    assert not release_validation._treasury_output(path, "2026-09-30")
    assert "error" in treasury.model_yield(tmp_path, "2026-09-30", cached_only=True)
    assert "error" in treasury.model_yield(tmp_path, "2026-09-30")
    answers = iter([b"<html>Service unavailable</html>", b"", csv_text.encode()])  # seen live: an empty page, twice

    class Flaky(Response):
        def read(self, limit):
            return next(answers)

    monkeypatch.setattr(treasury.urllib.request, "urlopen", Flaky)
    assert treasury._fed("https://www.federalreserve.gov/datadownload/Output.aspx")[0] == ("2026-09-29", 5.26)


def test_estimate_records_missing_auto_market_rate_at_valuation_date(tmp_path, monkeypatch):
    company = {"ticker": "X", "cik": 1, "as_of": "2026-03-01", "market_source": "yahoo"}
    observed = []
    monkeypatch.setattr(
        pipeline.market,
        "model_beta",
        lambda run, firm, date: observed.append(date) or {"error": "Beta fixture unavailable."},
        raising=False,
    )
    monkeypatch.setattr(pipeline.market, "scorecard_price", lambda *args: {"error": "Quote fixture unavailable."})
    from test_scorecard import fig

    day = "2025-12-31"
    annual = dict(filed="2026-02-01", accession="0000000001-26-000001")
    rows = [
        fig("revenue", day, 100.0, **annual),
        fig("common_shares_outstanding", day, 10, stock=True, unit="shares", **annual),
    ]
    from metis_lite import treasury

    monkeypatch.setattr(treasury, "model_yield", lambda run, date: {"date": date, "rate": 4.0})
    result = pipeline.estimate(tmp_path, company, pipeline.input_confidence.assess(rows, company), [], [], {})
    assert observed == [dt.date(2025, 12, 31).isoformat()]
    assert result["market_rate"]["status"] == "unavailable"
    assert "Beta fixture unavailable" in result["market_rate"]["reason"]


def test_normal_finish_binds_distinct_company_rates(tmp_path, monkeypatch):
    import json

    import pytest
    from test_scorecard import fig

    from metis_lite import treasury

    model_date = "2025-12-31"
    annual = dict(filed="2026-02-01", accession="0000000001-26-000001")
    rows = [
        fig("revenue", model_date, 1000.0, **annual),
        fig("operating_income", model_date, 180.0, **annual),
        fig("interest_expense", model_date, 2.5, **annual),
        fig("common_income", model_date, 140.0, **annual),
        fig("total_equity", model_date, 1300.0, stock=True, **annual),
        *[
            fig(metric, model_date, value, stock=True, **annual)
            for metric, value in (
                ("cash_and_equivalents", 30.0),
                ("short_term_investments", 0.0),
                ("current_debt", 5.0),
                ("long_term_debt", 45.0),
                ("preferred_equity", 0.0),
                ("minority_interest", 0.0),
                ("finance_lease_total", 0.0),
            )
        ],
        fig("common_shares_outstanding", model_date, 10.0, stock=True, unit="shares", **annual),
    ]
    claims = [
        dict(
            row,
            type="figure",
            status="kept",
            checker="fixture",
            text=row["authority"]["passage"],
            passage=row["authority"]["passage"],
            source="source",
            definition=row["authority"]["basis"],
            number=row["value"],
        )
        for row in rows
    ]
    sources = {
        "source": dict(
            cik="1",
            **annual,
            kind="sec",
            form="10-K",
            period=model_date,
            url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/report.htm",
            content="Notes to Consolidated Financial Statements\nNote 1. Basis of Presentation\n"
            + "\n".join(claim["passage"] for claim in claims)
            + "\nConsolidated Balance Sheets\nAs of December 31,\n"
            "(Amounts in millions) | 2025 | 2024\n"
            "Redeemable noncontrolling interest | 0 | 4\n"
            "Nonredeemable noncontrolling interest | 0 | 0\n"
            "See accompanying notes.\n",
        ),
    }
    company = dict(
        ticker="LOW",
        cik=1,
        name="Rate Fixture",
        sic_description="Fixture industry",
        as_of="2026-03-01",
        listed_tickers=["LOW"],
        exchanges=["NYSE"],
        playbook="general",
        market_source="yahoo",
    )
    monkeypatch.setattr(pipeline.market, "automatic_source", lambda *_: "yahoo", raising=False)
    monkeypatch.setattr(pipeline.verify, "load_sources", lambda *_: sources)
    monkeypatch.setattr(
        pipeline,
        "financial_figures",
        lambda run, firm, *_args, **_kwargs: (pipeline.input_confidence.assess(rows, firm), [], {"figure_checks": []}),
    )

    def quote_fixture(run, firm, val):
        fetched = "2026-02-27T18:00:00-05:00"
        read_at = dict(ticker=firm["ticker"], source_url="https://prices.example/chart", fetched_at=fetched)
        history = [
            dict(
                pipeline.market._session_fields(read_at, "XNYS:" + firm["ticker"], fetched),
                date=day,
                raw_close=close,
                price=close,
                available_at=day + "T16:00:00-05:00",
            )
            for day, close in [("2025-12-30", 140.0), ("2026-02-27", 150.0)]
        ]
        pipeline._write(run / "market_history.json", history)
        pipeline._write(
            run / "market_snapshot.json",
            dict(
                **read_at,
                schema_version=pipeline.market.SNAPSHOT_VERSION,
                splits=[],
                cik=str(firm["cik"]),
                as_of=firm["as_of"],
                cutoff=firm["as_of"],
                market_source="yahoo",
                model_date=val["valuation_date"],
                history=history,
            ),
        )
        return pipeline.market.snapshot(run, firm, val)[0]

    monkeypatch.setattr(pipeline.market, "scorecard_price", quote_fixture)

    def beta_fixture(run, firm, date):
        assert date == model_date
        slope = {"LOW": 0.7, "HIGH": 1.5, "BANK": 1.1}[firm["ticker"]]
        end = dt.date(2025, 12, 26)
        observations = []
        for index in reversed(range(104)):
            day = end - dt.timedelta(weeks=index)
            benchmark = 0.01 if index % 2 else -0.01
            observations.append(
                dict(
                    start_date=(day - dt.timedelta(weeks=1)).isoformat(),
                    date=day.isoformat(),
                    stock_return=slope * benchmark,
                    benchmark_return=benchmark,
                ),
            )
        record = dict(
            raw=slope,
            weeks=104,
            estimator_version=2,
            basis=pipeline.market.BETA_BASIS,
            adjustment_basis="2025-12-31T23:59:59-05:00",
            fetched_at="2026-02-27T17:00:00-05:00",
            end=end.isoformat(),
            end_available_at="2025-12-26T16:00:00-05:00",
            benchmark_fetched_at="2026-02-27T17:00:01-05:00",
            index="SPY",
            source="Fixture weekly closes",
            observations=observations,
            market_source="yahoo",
            ticker=firm["ticker"],
            cik=str(firm["cik"]),
            as_of=firm["as_of"],
            cutoff=firm["as_of"],
            model_date=date,
        )
        pipeline._write(run / "yahoo-beta.json", record)
        return record

    def treasury_fixture(run, date):
        record = dict(rate=4.18, date=date, source=treasury._url("2025"), as_of=date)
        pipeline._write(run / f"treasury-ten-year-{date}.json", record)
        return record

    monkeypatch.setattr(pipeline.market, "model_beta", beta_fixture, raising=False)
    monkeypatch.setattr(treasury, "model_yield", treasury_fixture)
    monkeypatch.setattr(pipeline.writer, "write", lambda *args: None)
    monkeypatch.setattr(pipeline, "review", lambda *args: True)
    gated = tmp_path / "GATED"  # one filed year supports no revenue growth, so there is no valuation to show
    gated.mkdir()
    pipeline._write(gated / "company.json", company)
    pipeline._write(gated / "writer.json", {"sections": []})
    assert pipeline.finish(gated, company, claims, [], print, None)
    gated_val = json.loads((gated / "valuation.json").read_bytes())
    growth = "No evidence supports the revenue growth, which needs two consecutive years of comparable filed revenue."
    assert growth in gated_val["problems"] and not gated_val["scenarios"] and "range" not in gated_val
    assert pipeline.scorecard.load(gated)["market"]["valuation"]["status"] != "graded"
    page = pipeline.layout(gated).read_text(encoding="utf-8")
    assert "calc:value_per_share_" not in page and "value per common share" not in page
    assert "Valuation not available." in page and growth in page
    assert "Valuation range unavailable." in page.split('<h2 id="model">')[0]
    assert 'href="#limits"' in page
    prompt = pipeline.writer.task(company, [], [], gated_val, {}, [])
    assert "Valuation not available, so state no value per share: " + growth in prompt
    down = tmp_path / "DOWN"  # AMZN, December 2026: the Treasury feed was down, and no later step can repeat its error
    down.mkdir()
    pipeline._write(down / "company.json", company)
    pipeline._write(down / "writer.json", {"sections": []})
    monkeypatch.setattr(treasury, "model_yield", lambda run, date: {"error": "The Treasury feed is down."})
    assert pipeline.finish(down, company, claims, [], print, None)
    page = pipeline.layout(down).read_text(encoding="utf-8")
    assert "The Treasury feed is down." in page and "The saved model does not match the verified inputs." not in page
    monkeypatch.setattr(treasury, "model_yield", treasury_fixture)
    chosen = pipeline.scenario_model.drivers.scenario_assumptions
    evidence = [DriverEvidence(inputs=[rows[0]["id"]], value=1000.0, end=model_date)]
    fixed = dict(revenue_growth=(-2.0, 3.0, 8.0), operating_margin=(4.0, 8.0, 12.0), tax_rate=(25.0,) * 3,
                 return_on_equity=(8.0, 11.0, 14.0), payout_rate=(50.0,) * 3)  # fmt: skip
    fixed.update({REINVESTMENT: (30.0,) * 3, LONG_RUN: (40.0, 30.0, 30.0), "terminal_growth": (3.0,) * 3})

    def one_filed_year(history, bank, as_of, rate):
        """Give the company drivers fixed evidence: one filed year is thin, and the thin rules have their own tests."""
        found = chosen(history, bank, as_of, rate)
        return {n: parameter(n, fixed[n], "company", "fixture", as_of, evidence) if n in fixed else found[n]
                for n in DRIVERS[bank]}  # fmt: skip

    monkeypatch.setattr(pipeline.scenario_model.drivers, "scenario_assumptions", one_filed_year)

    for ticker, slope in (("LOW", 0.7), ("HIGH", 1.5)):
        run = tmp_path / ticker
        run.mkdir()
        firm = {**company, "ticker": ticker, "listed_tickers": [ticker]}
        pipeline._write(run / "company.json", firm)
        pipeline._write(run / "writer.json", {"sections": []})
        assert pipeline.finish(run, firm, claims, [], print, None)
        val = json.loads((run / "valuation.json").read_bytes())
        record = val["market_rate"]
        cap_rows = {row["id"]: row for row in record["calculations"]}
        ke = 4.18 + (0.67 * slope + 0.33) * 5
        wacc = (1400 * ke + 50 * 5 * 0.79 - 30 * 4.18) / 1420  # cash of 30 earns the Treasury yield
        assert cap_rows["cost_of_capital"]["value"] == pytest.approx(wacc)
        assert cap_rows["model_market_equity"]["value"] == 1400
        assert val["scenarios"]["base"]["drivers"]["discount_rate"] == round(wacc, 1)
        assert val["sensitivity"]["rates"][2] == round(wacc, 1)
        assert val["calcs"][-1]["id"] == "implied_revenue_growth"
        grade = pipeline.scorecard.load(run)["market"]["valuation"]
        assert grade["status"] == "graded"
        assert grade["price_date"] == "2026-02-27"
        assert record["quote"]["date"] == "2025-12-30"
        html = pipeline.layout(run).read_text(encoding="utf-8")
        assert "The closing price assumes" not in html
        assert "What would match the share price?" in html
        assert 'data-c="calc:grade_implied"' in html and 'data-c="calc:implied_revenue_growth"' in html
        assert "2026-02-27</th><td>Valuation grade" in html and "2025-12-30</th><td>Model inputs" in html
        assert html.index("Price versus base") < html.index("The letter places the closing price against the case")
        for case in ("lower", "base", "upper"):
            assert f'data-c="calc:value_per_share_{case}"' in html
        for phrase in (
            "Company-specific discount rate",
            f"{wacc:.1f}%",
            "2025-12-30",
            "2025-12-31",
            "Fixture weekly closes",
            "Market inputs and share basis",
            "Model value per share at other rates",
            "Initial annualized sales growth",
            "104 pairs",
            "Raw slope",
            "adjusted beta",
        ):
            assert phrase in html
        if ticker == "LOW":
            component = val["equity_bridge"]["components"][0]
            bridge_id = component["inputs"][0]
            assert f'data-c="{bridge_id}"' in html
            for key, changed in (("value", 4e6), ("period_end", "2024-12-31"), ("inputs", ["unrelated-filing"])):
                original_field = component[key]
                component[key] = changed
                pipeline._write(run / "valuation.json", val)
                page = pipeline.layout(run).read_text(encoding="utf8")
                assert 'data-c="calc:value_per_share_base"' not in page
                assert "The saved model does not match the verified inputs." in page
                component[key] = original_field
            pipeline._write(run / "valuation.json", val)
            score_file = run / "scorecard.json"
            original_score = score_file.read_bytes()
            score = json.loads(original_score)
            score["business"]["observed_points"] = 999
            pipeline._write(score_file, score)
            page = pipeline.layout(run).read_text(encoding="utf8")
            assert "Saved scorecard could not be bound" in page
            assert "The letter places the closing price against the case values" in page
            assert 'data-c="calc:value_per_share_base"' in page
            score_file.write_bytes(original_score)
            snapshot_file = run / "market_snapshot.json"
            original = snapshot_file.read_bytes()
            snapshot = json.loads(original)
            snapshot["ticker"] = "WRONG"
            pipeline._write(snapshot_file, snapshot)
            page = pipeline.layout(run).read_text(encoding="utf8")
            assert 'data-c="calc:value_per_share_base"' not in page
            assert "Saved market evidence differs from this run." in page
            assert "What would match the share price?" not in page and "calc:grade_implied" not in page
            snapshot_file.write_bytes(original)
            val["scenarios"]["base"]["per_share"] = 999.0
            pipeline._write(run / "valuation.json", val)
            page = pipeline.layout(run).read_text(encoding="utf8")
            assert "The saved model does not match the verified inputs." in page
            assert 'data-c="calc:value_per_share_base"' not in page
            assert "Company-specific discount rate" not in page

    bank_run = tmp_path / "BANK"
    bank_run.mkdir()
    bank = {**company, "ticker": "BANK", "listed_tickers": ["BANK"], "playbook": "banks"}
    pipeline._write(bank_run / "company.json", bank)
    pipeline._write(bank_run / "writer.json", {"sections": []})
    assert pipeline.finish(bank_run, bank, claims, [], print, None)
    bank_val = json.loads((bank_run / "valuation.json").read_bytes())
    ke = 4.18 + (0.67 * 1.1 + 0.33) * 5
    assert bank_val["scenarios"]["base"]["drivers"]["cost_of_equity"] == round(ke, 1)
    assert bank_val["calcs"][-1]["id"] == "implied_return_on_equity"
    bank_html = pipeline.layout(bank_run).read_text(encoding="utf-8")
    assert "Target return on common equity" in bank_html
    assert "Initial annualized sales growth" not in bank_html
    assert "share price alone cannot identify a standalone growth rate" in bank_html

    failed_run = tmp_path / "missing-interest"
    failed_run.mkdir()
    no_interest = [row for row in rows if row["metric"] != "interest_expense"]
    monkeypatch.setattr(
        pipeline,
        "financial_figures",
        lambda run, firm, *_args, **_kwargs: (
            pipeline.input_confidence.assess(no_interest, firm),
            [],
            {"figure_checks": []},
        ),
    )
    pipeline._write(failed_run / "company.json", company)
    pipeline._write(failed_run / "writer.json", {"sections": []})
    assert pipeline.finish(
        failed_run, company, [row for row in claims if row["metric"] != "interest_expense"], [], print, None
    )
    fallback = json.loads((failed_run / "valuation.json").read_bytes())
    # Without comparable interest expense the cost of debt is the top of its range, labelled Estimated.
    assert fallback["market_rate"]["status"] == "derived"
    assert "No comparable interest expense was filed" in fallback["market_rate"]["rate"]["estimate"]


def test_debt_cost_uses_average_borrowings_and_never_falls_below_the_treasury_yield():
    from test_calc import fig

    from metis_lite import market_metrics

    model, prior = "2025-12-31", "2024-12-31"
    debt = [
        fig("statement_debt", model, 100, "balance_sheet_date"),
        fig("statement_debt", prior, 20, "balance_sheet_date"),
    ]
    rates = {"date": model, "rate": 4}
    beta = a_beta(1, model)
    stale = fig("interest_expense", "2019-12-31", 5)
    result = market_metrics.cost_of_capital(debt + [stale], None, 1000, rates, beta, False)
    # Stale interest never sets a measured rate, so the cost of equity stands in and lower rates are tested.
    assert next(c for c in result if c.id == "cost_of_debt").formula.startswith("the cost of equity")
    recent = {**fig("interest_expense", model, 6), "period_start": "2025-01-01"}
    result = market_metrics.cost_of_capital(debt + [stale, recent], None, 1000, rates, beta, False)
    kd = next(c for c in result if c.id == "cost_of_debt")
    # Borrowings rose from 20 to 100 in the year, 60 on average, so interest of 6 is 10% of what was owed, not 6%.
    assert kd.value == 10 and kd.inputs == [recent["id"], debt[1]["id"], debt[0]["id"]]
    assert not kd.estimate and kd.uncertainty == 0
    # Interest of 2 on 60 is 3.33%, less than the 4% the Treasury pays, so new debt costs more than the record shows.
    # The rate is set at 4% and tested one point higher, or up to the 9% cost of equity when profit covers interest
    # fewer than three times or its cover is unknown.
    low = {**recent, "value": 2}
    for profit, tested in ((6, 1), (5.9, 5), (None, 5)):
        income = [] if profit is None else [{**fig("operating_income", model, profit), "period_start": "2025-01-01"}]
        result = market_metrics.cost_of_capital([*debt, low, *income], None, 1000, rates, beta, False)
        kd = next(c for c in result if c.id == "cost_of_debt")
        assert kd.value == 4 and kd.uncertainty == pytest.approx(tested)
        assert "3.33%" in kd.estimate and f"tested up to {4 + tested:.2f}%" in kd.estimate
        wacc = next(c for c in result if c.id == "cost_of_capital")
        assert wacc.estimate == kd.estimate and wacc.uncertainty == pytest.approx(100 / 1100 * 0.79 * tested)


def test_the_rate_for_the_business_leaves_out_the_cash_the_model_adds_separately():
    from test_calc import fig

    from metis_lite import market_metrics

    day = "2025-12-31"
    figs = [fig("statement_debt", day, 100, "balance_sheet_date"),
            {**fig("interest_expense", day, 6), "period_start": "2025-01-01"}]  # fmt: skip

    def capital(cash, debt=figs):
        bridge = {"components": [dict(name="cash and current liquid investments", value=cash - 50, inputs=["c"]),
                                 dict(name="noncurrent marketable debt securities", value=50, inputs=["n"]),
                                 dict(name="noncontrolling equity", value=12, inputs=["d"]),  # a deficit, not cash
                                 dict(name="carrying borrowings", value=-100, inputs=["d"])]}  # fmt: skip
        rows = market_metrics.cost_of_capital(debt, None, 1000, {"date": day, "rate": 4},
                                              a_beta(1, day), False, bridge=bridge)  # fmt: skip
        return {row.id: row for row in rows}

    # Shares of 1,000 cost 9% and debt of 100 costs 6% before 21% tax. Cash of 300 earns the 4% Treasury yield, so the
    # business itself, worth 800, must earn (90 + 4.74 - 12) / 800 = 10.34%, not the 8.61% of shares and debt alone.
    rate = capital(300)["cost_of_capital"]
    assert rate.value == pytest.approx((90 + 4.74 - 12) / 800 * 100)
    assert "cost of equity x 125.0% + cost of debt x (1 - tax rate) x 12.5% - Treasury yield x 37.5%" in rate.formula
    assert {"c", "n", "calc:risk_free_rate"} <= set(rate.inputs) and "d" not in rate.inputs and not rate.estimate
    # Above half of the 1,100, a small error in the market value moves the rate a lot, so it is an estimate.
    assert not capital(550)["cost_of_capital"].estimate
    assert "more than half" in capital(551)["cost_of_capital"].estimate
    assert "cost_of_capital" not in capital(1100)  # the market puts no value on the business
    free = [fig("statement_debt", day, 0, "balance_sheet_date")]
    assert capital(200, free)["cost_of_capital"].value == pytest.approx((90 - 8) / 800 * 100)


def test_a_discount_rate_below_the_treasury_yield_is_refused():
    from metis_lite.figures import Calc
    from metis_lite.market_metrics import derived_rate

    calcs = [
        Calc(name, name, value, "percent", "x", [])
        for name, value in (("risk_free_rate", 5.3), ("cost_of_capital", 5.2))
    ]
    assert derived_rate(calcs, False) is None  # no company is a safer borrower than the Treasury
    calcs[1].value = 5.3
    assert (derived_rate(calcs, False) or {})["base"] == 5.3


def test_a_year_end_near_february_29_has_a_date_in_every_year(tmp_path):
    """Rite Aid closes on the "Saturday closest to February 29 or March 1". That day stopped the whole report."""
    from metis_lite import forecast

    (tmp_path / "sources/sec").mkdir(parents=True)
    rule = "Our fiscal year ends on the Saturday closest to February 29 or March 1."
    (tmp_path / "sources/sec/10-K_2023-05-01_item-8.txt").write_text(rule, encoding="utf-8")
    closes = ["2020-02-29", "2021-02-27", "2022-02-26", "2023-03-04"]
    assert [d.isoformat() for d in forecast.year_ends(tmp_path, closes, 3)] == [
        "2024-03-02",
        "2025-03-01",
        "2026-02-28",
    ]
