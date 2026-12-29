import datetime as dt
import json
import subprocess
import sys
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from metis_lite import market, market_yahoo, run_settings
from tools import release_validation

COMPANY = {
    "ticker": "COST",
    "cik": 909832,
    "as_of": "2023-06-14",
    "market_source": "yahoo",
    "listed_tickers": ["COST"],
    "exchanges": ["Nasdaq"],
}
VALUATION = {
    "valuation_date": "2023-06-13",
    "currency": "USD",
    "shares": {"period_end": "2023-06-13", "classes": ["common"]},
}


def stamp(day):
    return int(dt.datetime.combine(dt.date.fromisoformat(day), dt.time(9, 30), market_yahoo.eastern()).timestamp())


def split(day, numerator, denominator=1):
    return dict(date=stamp(day), numerator=numerator, denominator=denominator, splitRatio=f"{numerator}:{denominator}")


def payload(rows, *, symbol="COST", exchange="NMS", type_="EQUITY", splits=(), dividends=()):
    info = dict(symbol=symbol, currency="USD", exchangeName=exchange, exchangeTimezoneName="America/New_York",
                instrumentType=type_, dataGranularity="1d")  # fmt: skip
    events = {"splits": {str(row["date"]): row for row in splits},
              "dividends": {str(row["date"]): row for row in dividends}}  # fmt: skip
    result = dict(meta=info, timestamp=[stamp(day) for day, *_ in rows], events=events,
                  indicators={"quote": [{"close": [quote for _, quote, _ in rows]}],
                              "adjclose": [{"adjclose": [adjusted for _, _, adjusted in rows]}]})  # fmt: skip
    return BytesIO(json.dumps({"chart": {"result": [result], "error": None}}).encode())


@pytest.mark.parametrize(
    "change",
    [
        {"ticker": "OTHER"},
        {"instrument": "XNYS:COST"},
        {"currency": "CAD"},
        {"basis": "total_return"},
        {"adjustment_basis": "a different split basis"},
        {"price": 0},
        {"price": 31.0},
        {"provider_symbol": "OTHER"},
        {"source": "different source"},
        {"source_url": ""},
        {"fetched_at": "2020-01-01T14:00:00-05:00"},
        {
            "adjustment_available_at": "2023-06-13T18:00:00-04:00",
            "adjustment_basis": "XNAS:COST:split-only:2023-06-13T18:00:00-04:00",
        },
        {"raw_close": -30.0},
        {"available_at": "2023-06-15T16:00:00-04:00"},
        {"date": "2023-06-13"},
    ],
)
def test_a_saved_close_must_match_the_tape_even_if_both_saved_copies_agree(tmp_path, monkeypatch, change):
    rows = [("2023-06-12", 30, 30), ("2023-06-13", 33, 33), ("2023-06-14", 34, 34)]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload(rows))
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION)["price"] == 34.0
    path = tmp_path / "market_snapshot.json"
    saved = json.loads(path.read_bytes())
    saved["history"][0].update(change)
    path.write_text(json.dumps(saved), encoding="utf8")
    (tmp_path / "market_history.json").write_text(json.dumps(saved["history"]), encoding="utf8")
    price, history = market.snapshot(tmp_path, COMPANY, VALUATION)
    assert "history_error" in price and not history


def test_invalid_market_cutoff_is_an_unavailable_input(tmp_path):
    from metis_lite import scorecard

    company = {**COMPANY, "cutoff": "??"}
    quote, history = market.snapshot(tmp_path, company, VALUATION, materialize=True)
    assert "cutoff" in quote["history_error"] and not history
    card = scorecard.build(company, [], [], price=quote, market_history=history)
    assert all(g["status"] == "unavailable" and "cutoff" in g["reason"] for g in card["market"].values())


def test_a_saved_snapshot_cannot_override_an_invalid_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 33, 33)]))
    market.scorecard_price(tmp_path, COMPANY, VALUATION)
    path = tmp_path / "market_snapshot.json"
    saved = json.loads(path.read_bytes())
    assert market.accepted_snapshot(tmp_path, COMPANY)
    path.write_text(json.dumps(dict(saved, cutoff="?")), encoding="utf8")
    assert not market.accepted_snapshot(tmp_path, {**COMPANY, "cutoff": "?"})


@pytest.mark.parametrize("damage", ["splits", "legacy", "predates_close", "unsupported_version"])
def test_current_snapshot_requires_split_history_and_full_price_identity(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 33, 33)]))
    market.scorecard_price(tmp_path, COMPANY, VALUATION)
    path = tmp_path / "market_snapshot.json"
    snap = json.loads(path.read_bytes())
    if damage == "splits":
        del snap["splits"]
    elif damage == "unsupported_version":
        snap["schema_version"] = True
    elif damage == "predates_close":
        snap["history"][0]["fetched_at"] = snap["fetched_at"] = "2023-06-13T10:00:00-04:00"
        (tmp_path / "market_history.json").write_text(json.dumps(snap["history"]), encoding="utf8")
    else:
        row = snap["history"][0]
        for field in ("adjustment_available_at", "adjustment_basis", "price", "basis", "source_url", "fetched_at"):
            del row[field]
        row.update(raw_close=4000, source="Another instrument")
        (tmp_path / "market_history.json").write_text(json.dumps(snap["history"]), encoding="utf8")
    path.write_text(json.dumps(snap), encoding="utf8")
    price, history = market.snapshot(tmp_path, COMPANY, VALUATION)
    assert not history and "history_error" in price
    assert not market.accepted_snapshot(tmp_path, COMPANY)


def test_benchmark_requires_spy_listing_for_both_returns_and_beta(tmp_path, monkeypatch):
    def fetch(request, **kwargs):
        rows = [("2023-06-13", 33, 33)]
        if "/chart/SPY?" in request.full_url:
            return payload(rows, symbol="SPY", exchange="NMS", type_="ETF")
        return payload(rows)

    monkeypatch.setattr(market_yahoo, "_open", fetch)
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION)["price"] == 33.0
    spy = market.accepted_snapshot(tmp_path, COMPANY)["comparisons"]["SPY"]
    assert "NYSE Arca" in spy["error"] and "closes" not in spy
    assert "NYSE Arca" in market.model_beta(tmp_path, COMPANY, VALUATION["valuation_date"])["error"]


@pytest.mark.parametrize(
    "events",
    [
        None,
        [42],
        {"a": None},
        {"a": {"date": stamp("2023-03-16"), "amount": None}},
        {"a": {"date": 10**40, "amount": 0.5}},
        {"a": {"date": stamp("2023-03-16"), "amount": float("inf")}},
        {"a": {"date": stamp("2023-03-16"), "amount": 0.5}, "b": {"date": stamp("2023-06-13")}},
    ],
)
def test_corrupt_dividends_leave_closes_available_without_an_incomplete_yield(tmp_path, monkeypatch, events):
    from metis_lite import market_metrics

    start = dt.date(2022, 6, 13)
    rows = [((start + dt.timedelta(days=n)).isoformat(), 33, 33) for n in range(367)]
    raw = json.loads(payload(rows).read())
    raw["chart"]["result"][0]["events"]["dividends"] = events
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: BytesIO(json.dumps(raw).encode()))
    price = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    snap = market.accepted_snapshot(tmp_path, COMPANY)
    measures = {c["id"]: c for c in market_metrics.price_calcs(snap, price, {}, [], COMPANY, [])}
    assert "price_return" in measures and "price_dividend_yield" not in measures
    omitted = measures["price_close"]["market"]["market:history"]["omitted"]
    assert "Dividends were not saved with these prices." in omitted


def test_an_empty_price_history_cannot_carry_unverified_splits(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 33, 33)]))
    market.scorecard_price(tmp_path, COMPANY, VALUATION)
    path = tmp_path / "market_snapshot.json"
    captured = json.loads(path.read_bytes())
    captured.update(history=[], splits=[{"effective_at": "2023-06-14", "new_shares_per_old_share": 10}])
    path.write_text(json.dumps(captured), encoding="utf8")
    (tmp_path / "market_history.json").write_text("[]", encoding="utf8")
    assert not market.split_note(tmp_path, VALUATION, COMPANY)
    assert not market.accepted_snapshot(tmp_path, COMPANY)


def test_damaged_history_cannot_change_share_checks_or_the_saved_grade(tmp_path, monkeypatch):
    from metis_lite import scorecard

    sessions = [("2023-06-12", 30, 30), ("2023-06-13", 33, 33)]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload(sessions, splits=[split("2023-06-14", 8)]))
    market.scorecard_price(tmp_path, COMPANY, VALUATION)
    (tmp_path / "market_history.json").write_text("[", encoding="utf8")
    price, history = market.snapshot(tmp_path, COMPANY, VALUATION)
    assert not history and price["history_error"]
    monkeypatch.setattr(scorecard, "build", lambda *args, **kwargs: kwargs)
    inputs = scorecard.from_run(tmp_path, COMPANY, [], [], [], {}, VALUATION, price, {}, None)
    assert not inputs["market_history"] and not inputs["market_snapshot"].get("splits")


def test_yahoo_cutoff_without_system_or_site_timezone_data():
    result = subprocess.run(
        [
            sys.executable,
            "-E",
            "-S",
            "-c",
            """
import zoneinfo
from metis_lite.market_yahoo import cutoff

zoneinfo.reset_tzpath(())
for value in ("2024-03-09", "2024-03-10", "2024-11-02", "2024-11-03",
              "2024-11-03T05:30:00Z", "2024-11-03T06:30:00Z"):
    stamp = cutoff({"as_of": value})
    print(stamp.isoformat(), stamp.fold)
""",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "2024-03-09T23:59:59.999999-05:00 0",
        "2024-03-10T23:59:59.999999-04:00 0",
        "2024-11-02T23:59:59.999999-04:00 0",
        "2024-11-03T23:59:59.999999-05:00 0",
        "2024-11-03T01:30:00-04:00 0",
        "2024-11-03T01:30:00-05:00 1",
    ]


def test_yahoo_split_basis_uses_absolute_instants_during_fall_back(monkeypatch):
    events = [
        dict(
            date=int(dt.datetime(2024, 11, 3, hour, 30, tzinfo=dt.UTC).timestamp()),
            numerator=ratio,
            denominator=1,
            splitRatio=f"{ratio}:1",
        )
        for hour, ratio in [(5, 2), (6, 3)]
    ]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2024-11-01", 10, 10)], splits=events))
    chart = market_yahoo.chart("COST", dt.date(2024, 11, 1))
    assert [stamp.isoformat() for stamp in chart.splits] == [
        "2024-11-03T01:30:00-04:00",
        "2024-11-03T01:30:00-05:00",
    ]
    for cutoff, expected in [("2024-11-03T05:30:00Z", 30), ("2024-11-03T06:30:00Z", 10)]:
        assert chart.on_basis(10, market_yahoo.cutoff({"as_of": cutoff})) == expected


@pytest.mark.parametrize("named", ["CBOE", "Cboe BZX", "CboeBZX"])
def test_a_company_listed_on_the_cboe_exchange_gets_its_prices(tmp_path, monkeypatch, named):
    rows = [("2023-06-13", 33, 33), ("2023-06-14", 34, 34)]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload(rows, exchange="BTS"))
    listed = dict(VALUATION["shares"], common_listings=[{"symbol": "COST", "exchange": named, "class": "common"}])
    company = {**COMPANY, "exchanges": [named]}
    assert market._filed_venue_matches("COST", listed, "BATS")
    assert market.scorecard_price(tmp_path, company, VALUATION)["price"] == 34.0


def test_a_company_without_a_filed_share_count_keeps_its_closes_and_says_what_is_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-14", 34, 34)]))
    price, history = market.snapshot(tmp_path, COMPANY, {"research_only": "No model."}, materialize=True)
    assert [row["price"] for row in history] == [34.0]
    assert price["error"] == "No filed share count could be matched to the close, so the market value is left out."


def test_market_snapshot_undoes_future_splits_and_preserves_ex_date_basis(tmp_path, monkeypatch):
    requests = []

    def transport(request, **kwargs):
        url = urlsplit(request.full_url)
        requests.append(url.path)
        assert url.scheme == "https" and url.netloc == "query1.finance.yahoo.com"
        assert request.get_method() == "GET"
        query = parse_qs(url.query)
        assert query["events"] == ["div,splits"] and query["interval"] == ["1d"]
        assert int(query["period2"][0]) > stamp("2023-06-15")
        return payload(
            [("2023-06-12", 30, 10), ("2023-06-13", 33, 15), ("2023-06-14", 34, 15), ("2023-06-15", 19, 16)],
            splits=[split("2023-06-13", 3), split("2023-06-15", 2)],
            dividends=[dict(date=stamp("2023-06-14"), amount=2)],
        )

    monkeypatch.setattr(market_yahoo, "_open", transport)
    quote = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert (quote["date"], quote["price"], quote["instrument"]) == ("2023-06-14", 68, "XNAS:COST")
    assert (quote["model_quote"]["date"], quote["model_quote"]["price"]) == ("2023-06-13", 66)
    assert quote["share_basis"] == "COST:economic-common:2023-06-13"
    assert quote["source_url"].startswith("https://query1.finance.yahoo.com/v8/finance/chart/COST?")
    assert quote["fetched_at"]
    history = json.loads((tmp_path / "market_history.json").read_bytes())
    assert [row["price"] for row in history] == [60, 66, 68]
    assert [row["raw_close"] for row in history] == [180, 66, 68]
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION) == quote
    assert requests == ["/v8/finance/chart/COST", "/v8/finance/chart/SPY"]  # captured once, then replayed
    saved = json.loads((tmp_path / "market_snapshot.json").read_bytes())
    assert saved["dividends"] == [{"date": "2023-06-14", "amount": 4}]  # on the closes' basis before the later split
    # The split after the cutoff only restores the as-traded closes: a replay never treats it as a known event.
    assert [row["effective_at"][:10] for row in saved["splits"]] == ["2023-06-13"]
    assert "did not match" in saved["comparisons"]["SPY"]["error"] and list(saved["comparisons"]) == ["SPY"]


def test_a_rivals_closes_reach_back_before_its_fiscal_year_end(tmp_path, monkeypatch):
    # AAPL, 2026-12-01: HP's P/E was a dash because its saved closes began after its October 31 fiscal year end.
    starts = {}

    def transport(request, **kwargs):
        url = urlsplit(request.full_url)
        starts[url.path.rsplit("/", 1)[1]] = int(parse_qs(url.query)["period1"][0])
        return payload([("2023-06-12", 30, 30), ("2023-06-13", 33, 33), ("2023-06-14", 34, 34)])

    monkeypatch.setattr(market_yahoo, "_open", transport)
    rivals = [{"ticker": "HPQ", "report": {"period": "2021-10-31"}}, {"ticker": "LATE", "report": {"period": ""}}]
    (tmp_path / "rivals.json").write_text(json.dumps(rivals), encoding="utf-8")
    market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert starts["HPQ"] < stamp("2021-10-31") < starts["COST"] == starts["SPY"] == starts["LATE"]


def test_a_split_after_the_filed_share_count_is_stated_for_values_per_share(tmp_path, monkeypatch):
    # Yahoo can leave the sessions after a split without closes, as it did for Sandisk in November 2026.
    rows = [("2023-06-12", 30, 30), ("2023-06-13", 33, 33), ("2023-06-14", None, None)]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload(rows, splits=[split("2023-06-14", 8)]))
    valuation = {**VALUATION, "valuation_date": "2023-06-12", "shares": {"period_end": "2023-06-12"}}
    assert market.split_note(tmp_path, valuation) == ""
    market.scorecard_price(tmp_path, COMPANY, valuation)
    assert market.split_note(tmp_path, valuation) == (
        "Values per share use the common share count at 2023-06-12, before the stock split on 2023-06-14 of "
        "8 new shares for each old share."
    )
    assert market.split_note(tmp_path, {"shares": {"period_end": "2023-06-14"}}) == ""
    assert market.split_note(tmp_path, {}) == ""


@pytest.mark.parametrize(("ticker", "cik"), [("EXM", 12), ("SMP", 30)])
def test_exchange_mismatch_withholds_quotes_and_beta(tmp_path, monkeypatch, ticker, cik):
    company = {**COMPANY, "ticker": ticker, "cik": cik, "listed_tickers": [ticker]}
    bars = [("2023-06-13", 30, 30)]
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload(bars, symbol=ticker, exchange="TEX"))
    assert "exchange did not match" in market.scorecard_price(tmp_path, company, VALUATION)["error"]
    assert "exchange did not match" in market.model_beta(tmp_path, company, VALUATION["valuation_date"])["error"]


def test_yahoo_failure_preserves_reason_without_sensitive_data(tmp_path, monkeypatch):

    def limited(request, **kwargs):
        raise HTTPError(request.full_url, 429, "fixture secret", {"Retry-After": "60"}, None)

    monkeypatch.setattr(market_yahoo, "_open", limited)
    outcome = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert "rate limit" in outcome["error"] and "fixture secret" not in outcome["error"]
    assert json.loads((tmp_path / "market_history.json").read_bytes()) == []


def test_a_ticker_that_the_sec_lists_without_an_exchange_gets_a_reason(tmp_path):
    company = {**COMPANY, "exchanges": [None]}  # as for 144 tickers in the SEC's list of December 2026
    assert (
        "could not be matched to a supported exchange" in market.scorecard_price(tmp_path, company, VALUATION)["error"]
    )


def test_default_and_approved_release_use_yahoo(tmp_path, monkeypatch):
    monkeypatch.delenv("METIS_MARKET_SOURCE", raising=False)
    assert run_settings.initial({"edgar_contact": "Fixture"})["market_source"] == "yahoo"
    directory = release_validation._pin(tmp_path, {"general": "COST", "bank": "JPM"}, "general", "Fixture")
    assert run_settings.snapshot(directory)["market_source"] == "yahoo"
    assert run_settings.snapshot(directory)["validation_policy"] == run_settings.VALIDATION_POLICY
    assert market.automatic_source(directory, COMPANY) == "yahoo"


@pytest.mark.parametrize("count", [103, 104, 260])
def test_versioned_beta_uses_one_chart_per_symbol_and_replays(tmp_path, monkeypatch, count):
    from metis_lite.market_metrics import _usable_beta

    model_day = dt.date(2023, 6, 13)
    company = {**COMPANY, "cutoff": "2023-06-13T19:00:00Z"}
    end = dt.date(2023, 6, 9)
    gaps = 0 if count == 260 else 2
    start = end - dt.timedelta(weeks=count + gaps)
    rows = {"COST": [], "SPY": []}
    stock, fund = 100, 100
    for week in range(count + gaps + 1):
        if gaps and week == 5:
            continue
        day = (start + dt.timedelta(weeks=week, days=-int(week == count + gaps - 1))).isoformat()
        move = (week % 5 - 2) / 100
        stock *= 1 + 1.25 * move
        fund *= 1 + move
        # An adjusted-close field that would erase returns must never supply beta.
        rows["COST"].append((day, stock, 50))
        rows["SPY"].append((day, fund, 50))
    rows["COST"].extend([("2023-06-13", 600, 50), ("2023-06-16", 300, 50)])
    rows["SPY"].extend([("2023-06-13", 600, 50), ("2023-06-16", 300, 50)])
    calls = []

    def transport(request, **kwargs):
        url = urlsplit(request.full_url)
        symbol = url.path.rsplit("/", 1)[-1]
        begin = dt.datetime.fromtimestamp(int(parse_qs(url.query)["period1"][0]), market_yahoo.eastern())
        assert begin.date() == model_day - dt.timedelta(weeks=262)
        calls.append(symbol)
        if symbol == "COST":
            return payload(rows[symbol], splits=[split("2023-06-16", 2)])
        return payload(rows[symbol], symbol="SPY", exchange="PCX", type_="ETF")

    monkeypatch.setattr(market_yahoo, "_open", transport)
    date = model_day.isoformat()
    result = market.model_beta(tmp_path, company, date)
    receipt = tmp_path / "yahoo-beta.json"
    saved = receipt.read_bytes()
    assert result["estimator_version"] == 2
    if count == 103:
        assert "104" in result["error"]
        assert "raw" not in result
    else:
        assert result["raw"] == pytest.approx(1.25)
        assert result["end"] == end.isoformat()
        assert result["weeks"] == len(result["observations"]) == count
        assert result["observations"][0]["start_date"] == start.isoformat()
        assert result["observations"][-1]["start_date"] == "2023-06-01"
        assert _usable_beta(result, date)
        assert not _usable_beta({**result, "basis": "total returns"}, date)
        assert not _usable_beta({**result, "benchmark_fetched_at": "2019-01-01T09:00:00-05:00"}, date)
        assert not _usable_beta({k: v for k, v in result.items() if k != "benchmark_fetched_at"}, date)
        earlier = {**result["observations"][0], "start_date": "2010-01-01"}
        assert not _usable_beta({**result, "observations": [earlier, *result["observations"][1:]]}, date)
    assert market.model_beta(tmp_path, company, date) == result
    assert market.model_beta(tmp_path, company, date, cached_only=True) == result
    assert receipt.read_bytes() == saved
    assert calls == ["COST", "SPY"]


def test_a_beta_saved_by_an_older_estimator_is_refused_and_kept(tmp_path, monkeypatch):
    identity = {k: COMPANY[k] for k in ("ticker", "cik", "as_of")}
    date = VALUATION["valuation_date"]
    record = dict(
        identity, cik=str(COMPANY["cik"]), market_source="yahoo", model_date=date, cutoff=COMPANY["as_of"], raw=2
    )
    path = tmp_path / "yahoo-beta.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    saved = path.read_bytes()
    monkeypatch.setattr(market_yahoo, "_open", lambda *args, **kwargs: pytest.fail("archived evidence refreshed"))
    for cached_only in (True, False):
        assert "older estimator" in market.model_beta(tmp_path, COMPANY, date, cached_only=cached_only)["error"]
    assert path.read_bytes() == saved


def test_utc_cutoff_and_exact_class_listing(tmp_path, monkeypatch):
    company = {**COMPANY, "ticker": "BRK.B", "cik": 1067983, "listed_tickers": ["BRK-A", "BRK-B"],
               "exchanges": ["NYSE", "NYSE"], "cutoff": "2023-06-14T19:59:59Z"}  # fmt: skip

    def transport(request, **kwargs):
        assert urlsplit(request.full_url).path.endswith(("/BRK-B", "/SPY"))
        return payload([("2023-06-13", 330, 330), ("2023-06-14", 331, 331)], symbol="BRK-B", exchange="NYQ")

    monkeypatch.setattr(market_yahoo, "_open", transport)
    assert "common share count" in market.scorecard_price(tmp_path, company, VALUATION)["error"]
    history = json.loads((tmp_path / "market_history.json").read_bytes())
    assert [(r["date"], r["instrument"]) for r in history] == [("2023-06-13", "XNYS:BRK.B")]
    assert history[0]["available_at"] == "2023-06-13T16:00:00-04:00"


def test_listing_failures_withhold_both_yahoo_market_grades(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 100, 100)], exchange="NYQ"))
    result = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert "exchange" in result["error"] == result["history_error"]
    assert json.loads((tmp_path / "market_history.json").read_bytes()) == []


def test_pinned_filing_only_does_not_fetch_yahoo(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: pytest.fail("Unexpected market request"))
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    initial = run_settings.initial({"edgar_contact": "Fixture"})
    billing = {"claude": "claude-subscription"}
    run_settings.write(tmp_path / run_settings.SNAPSHOT, {**initial, "billing": billing})
    assert market.automatic_source(tmp_path, COMPANY) is None
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION)["error"] == market.FILING_ONLY
    assert not (tmp_path / "market_snapshot.json").exists()


def test_yahoo_release_source_and_snapshot_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(release_validation, "ROOT", tmp_path)
    pair = {"general": "COST", "bank": "JPM"}
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 100, 80)]))
    seen = []

    def run(ticker, slot):
        assert market.automatic_source(slot, {"market_source": "filing-only"}) == "yahoo"
        quote = market.scorecard_price(slot, {**COMPANY, "ticker": ticker}, VALUATION)
        assert quote["source"] == market_yahoo.SOURCE and quote["price"] == 100
        seen.append(quote)

    monkeypatch.setattr(release_validation.pipeline, "run_held", run)
    assert release_validation._execute(pair, "general", "Fixture") == 1
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: pytest.fail("Unexpected fetch on resume"))
    assert release_validation._execute(pair, "general", "Fixture") == 1
    assert len(seen) == 2 and seen[0] == seen[1]


def test_replay_withholds_market_data_from_an_unverified_venue_transfer(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 30, 30)]))
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION)["price"] == 30
    path = tmp_path / "market_snapshot.json"
    archived = run_settings.read(path)
    archived["listing_transfer_source"] = "https://example.test/unverified"
    run_settings.write(path, archived)
    beta = {k: archived[k] for k in ("market_source", "ticker", "cik", "as_of", "cutoff", "model_date")}
    run_settings.write(tmp_path / "yahoo-beta.json", {**beta, "raw": 1.0, "listing_transfer_source": "unverified"})
    price, history = market.snapshot(tmp_path, COMPANY, VALUATION)
    assert "venue change" in price["error"] and not history
    assert (
        "venue change" in market.model_beta(tmp_path, COMPANY, VALUATION["valuation_date"], cached_only=True)["error"]
    )


def test_quote_recovers_on_resume_then_replays_without_a_fetch(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(market_yahoo, "_open", offline)
    failed = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert "could not be retrieved" in failed["error"]
    assert market.snapshot(tmp_path, COMPANY, VALUATION)[0] == failed
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 30, 30)]))
    quote = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert quote["price"] == 30
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: pytest.fail("Fetched a frozen quote"))
    assert market.scorecard_price(tmp_path, COMPANY, VALUATION) == quote
    assert market.snapshot(tmp_path, COMPANY, VALUATION)[0] == quote


def test_dated_filing_venue_conflict_withholds_the_chart(tmp_path, monkeypatch):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 30, 30)]))
    dated = {
        **VALUATION,
        "shares": {
            **VALUATION["shares"],
            "common_listings": [
                {"symbol": COMPANY["ticker"], "title": "Common Stock", "security_class": "common", "exchange": "NYSE"}
            ],
        },
    }
    quote, history = market.snapshot(tmp_path, COMPANY, dated, materialize=True)
    assert "venue change" in quote["error"] and not history


@pytest.mark.parametrize(
    ("venues", "listed"),
    [
        (["Nasdaq", "CHX"], True),
        (["Nasdaq", "TXSE"], True),
        (["NYSE", "CHX"], False),
        (["NYSE", "TXSE"], False),
        (["BX"], False),
    ],
)
def test_a_dual_listed_symbol_keeps_its_chart_on_a_filed_venue(tmp_path, monkeypatch, venues, listed):
    monkeypatch.setattr(market_yahoo, "_open", lambda *a, **kw: payload([("2023-06-13", 30, 30)]))
    rows = [{"symbol": "COST", "title": "Common Stock", "security_class": "common", "exchange": v} for v in venues]
    dated = {**VALUATION, "shares": {**VALUATION["shares"], "common_listings": rows}}
    quote, history = market.snapshot(tmp_path, COMPANY, dated, materialize=True)
    assert (quote.get("price") == 30 and bool(history)) is listed
    assert ("venue change" in quote.get("error", "")) is not listed


@pytest.mark.parametrize(("failures", "expected"), [(1, None), (2, "(HTTP 500)")])
def test_one_retry_after_a_yahoo_server_error(tmp_path, monkeypatch, failures, expected):
    calls = []

    def flaky(request, **kwargs):
        calls.append(request.full_url)
        if len(calls) <= failures:
            raise HTTPError(request.full_url, 500, "fixture secret", {}, None)
        return payload([("2023-06-13", 30, 30)])

    monkeypatch.setattr(market_yahoo, "_open", flaky)
    monkeypatch.setattr(market_yahoo.time, "sleep", lambda seconds: None)
    outcome = market.scorecard_price(tmp_path, COMPANY, VALUATION)
    assert len([url for url in calls if "/COST?" in url]) == 2
    assert ("(HTTP 500)" in outcome.get("error", "")) == bool(expected)
