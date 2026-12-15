"""The factual price block and peer P/E multiples are dated calculations that leave out only what is missing."""

import datetime as dt
import json

import pytest
from test_market_yahoo import payload, stamp

from metis_lite import binding, market_metrics, market_yahoo, narrative_checks, publication, report, report_presentation
from metis_lite.narrative_checks import BANNED

COMPANY = {"ticker": "TEST", "cik": 1, "name": "Test Co"}
RIVALS = [{"ticker": "PEER", "name": "Peer Inc.", "basis": "competitor named in the annual report", "claim": "peers.C1",
           "report": {"cik": 2, "period": "2025-12-31"}},
          {"ticker": "LOSS", "name": "Loss Inc.", "basis": "competitor named in the annual report", "claim": "peers.C2",
           "report": {"cik": 3, "period": "2025-12-31"}}]  # fmt: skip
SESSIONS = [dt.date(2025, 1, 2) + dt.timedelta(days=i) for i in range(400)]
DAYS = [d.isoformat() for d in SESSIONS if d.weekday() < 5 and d <= dt.date(2026, 1, 30)]


def row(day, price, **extra):
    return dict(ticker="TEST", date=day, price=price, raw_close=price, basis="split_adjusted_close", currency="USD",
                source="Fixture closes", source_url="https://example.test/TEST", **extra)  # fmt: skip


def snapshot(**overrides):
    # Closes rise by one a session, except a dip to 50 on 2025-06-02, so every measure has a known value.
    history = [row(day, 50.0 if day == "2025-06-02" else 100.0 + i, traded_value=1e6) for i, day in enumerate(DAYS)]
    spy = {day: 400.0 for day in DAYS} | {"2026-01-30": 440.0}
    peers = {
        "closes": {"2025-12-31": 28.0, "2026-01-30": 30.0},
        "splits": [],
        "source_url": "https://example.test/PEER",
    }
    loss = {"closes": {"2025-12-31": 8.0, "2026-01-30": 9.0}, "splits": [], "source_url": "https://example.test/LOSS"}
    return {"history": history, "splits": [], "dividends": [{"date": "2025-01-15", "amount": 0.5}, {"date": "2025-09-02", "amount": 0.5}],
            "comparisons": {"SPY": {"closes": spy, "splits": [], "source_url": "https://example.test/SPY"}, "PEER": peers, "LOSS": loss}} | overrides  # fmt: skip


def eps(company, value, end="2025-12-31", fid=None):
    return {"id": fid or f"{company or 'own'}.eps", "metric": "diluted_eps", "period_type": "fiscal_year",
            "unit": "USD/shares", "company": company, "period_end": end, "value": value}  # fmt: skip


PRICE = {"date": DAYS[-1], "price": float(len(DAYS) + 99)}
VAL = {"shares": {"value": 1000.0, "period_end": "2025-12-31", "inputs": ["own.shares"]}}
FIGS = [eps("", 10.0), eps("", 9.0, "2024-12-31"), eps("PEER", 2.0), eps("LOSS", -1.0)]


def calcs(snap=None, price=PRICE, figs=FIGS):
    return {k["id"]: k for k in market_metrics.price_calcs(snapshot() if snap is None else snap, price, VAL, figs, COMPANY, RIVALS)}  # fmt: skip


@pytest.mark.parametrize("ticker,expected", [("S-B", 15), ("S.A", 0.01), ("S", None)])
def test_pe_uses_only_earnings_for_the_listed_security(ticker, expected):
    company = {**COMPANY, "ticker": ticker}
    prices = [row("2025-12-31", 25), row("2026-01-30", 30)]
    listings = [dict(symbol=f"S-{letter}", security_class=letter) for letter in "AB"]
    a, b = [
        dict(eps("", value, fid=letter), common_listings=listings, authority={"security_class": letter})
        for letter, value in [("A", 3000), ("B", 2)]
    ]

    def measure(*rows):
        return market_metrics._price_to_earnings(company, prices, {"splits": []}, rows, company)

    result = measure(a, b)
    if expected is None:
        assert not result and not measure(a)
    else:
        assert result["value"] == expected and result["inputs"][-1] == ticker[-1]
        assert not measure(a if ticker == "S-B" else b)
        assert not measure(a, b, dict(b if ticker == "S-B" else a, value=12))


def test_pe_requires_explicit_split_coverage_for_the_issuer():
    snap = snapshot()
    assert "price_to_earnings" in calcs(snap)
    del snap["splits"]
    measures = calcs(snap)
    assert "price_to_earnings" not in measures and "rival_PEER_price_to_earnings" in measures


@pytest.mark.parametrize("problem", [{"confidence_blocker": "Conflicting amounts."}, {"unit": "CAD/shares"}])
def test_pe_cannot_substitute_last_year_when_the_latest_eps_is_unusable(problem):
    earlier = eps("", 9.0, "2025-01-31", fid="earlier")
    assert "price_to_earnings" in calcs(figs=[earlier])
    assert "price_to_earnings" not in calcs(figs=[earlier, {**eps("", 10.0), **problem}])


def test_pe_requires_earnings_for_the_latest_filed_year_even_when_the_line_is_absent():
    earlier = eps("", 9.0, "2025-01-31", fid="earlier")
    later_revenue = {**eps("", 100), "metric": "revenue", "unit": "USD"}
    assert "price_to_earnings" not in calcs(figs=[earlier, later_revenue])
    # The peer's latest annual filing date is known even if no other lines were readable.
    snap = snapshot()
    snap["comparisons"]["PEER"]["closes"]["2024-12-31"] = 20.0
    assert "rival_PEER_price_to_earnings" not in calcs(snap, figs=[eps("PEER", 2, "2024-12-31")])


def test_each_measure_comes_from_the_saved_closes_with_its_dates():
    got = calcs()
    close, start = float(len(DAYS) + 99), DAYS[DAYS.index("2025-01-30")]
    year = [(d, 50.0 if d == "2025-06-02" else 100.0 + i) for i, d in enumerate(DAYS) if d >= start]
    assert got["price_close"]["value"] == close and got["price_close"]["label"] == "Latest close on January 30, 2026"
    assert got["price_high"]["value"] == close and got["price_low"]["value"] == 50.0
    assert "June 2, 2025" in got["price_low"]["label"] and got["price_below_high"]["value"] == 0
    assert got["price_average_50"]["value"] == pytest.approx(sum(close - i for i in range(50)) / 50)
    closes = [r["price"] for r in snapshot()["history"]]
    assert got["price_average_200"]["value"] == pytest.approx(sum(closes[-200:]) / 200)  # includes the June dip
    assert got["price_return"]["value"] == pytest.approx(100 * (close / year[0][1] - 1))
    assert "January 30, 2025 to January 30, 2026" in got["price_return"]["label"]
    assert got["price_spy_return"]["value"] == pytest.approx(10.0)
    peak = dict(year)["2025-05-30"]
    assert got["price_drawdown"]["value"] == pytest.approx(100 * (1 - 50 / peak))
    assert "May 30, 2025 to June 2, 2025" in got["price_drawdown"]["label"]
    assert got["price_dividend_yield"]["value"] == pytest.approx(100 * 0.5 / close)  # only the September dividend
    assert got["price_market_value"]["value"] == close * 1000 and got["price_market_value"]["inputs"][1] == "own.shares"
    assert got["price_traded_value"]["value"] == 1e6
    assert got["price_to_earnings"]["value"] == pytest.approx(close / 10)
    assert got["rival_PEER_price_to_earnings"]["value"] == 15.0
    assert "rival_LOSS_price_to_earnings" not in got  # a loss shows a dash, not a negative multiple
    history = got["price_close"]["market"]["market:history"]
    assert history["omitted"] == [] and history["points"][-1] == [DAYS[-1], close] and len(history["points"]) == 13


def test_each_missing_input_leaves_out_one_measure_with_its_reason():
    error = "Yahoo Finance reached its rate limit. Daily market data is unavailable."
    snap = snapshot(comparisons={"SPY": {"error": error}}, history=[{k: v for k, v in r.items() if k != "traded_value"} for r in snapshot()["history"]])  # fmt: skip
    del snap["dividends"]  # saved before dividends were captured
    got = calcs(snap, {"error": "The closing price or filed share basis could not be verified."})
    assert not {"price_spy_return", "price_dividend_yield", "price_traded_value", "price_market_value"} & set(got)
    assert not any(k.startswith("rival_") for k in got)  # no saved peer closes
    assert got["price_close"]["market"]["market:history"]["omitted"] == [
        error, "Dividends were not saved with these prices.",
        "The closing price or filed share basis could not be verified.",
        "Daily volume was not saved, so the average traded value is left out.",
    ]  # fmt: skip
    short = calcs(snapshot(history=snapshot()["history"][-60:]))
    assert {"price_close", "price_market_value", "price_to_earnings"} <= set(short)
    assert not {"price_high", "price_return", "price_average_50", "price_average_200", "price_drawdown"} & set(short)
    assert "Less than a year" in short["price_close"]["market"]["market:history"]["omitted"][0]
    assert calcs(price={"error": "x", "history_error": "The saved market snapshot does not match the run."}) == {}
    assert calcs(snapshot(history=[])) == {}


@pytest.mark.parametrize(
    "start, end",
    [("2025-01-21", "2025-01-31"), ("2025-06-02", "2025-07-01")],
)
def test_price_returns_require_the_same_anniversary_and_continuity_as_the_grade(start, end):
    snap = snapshot()
    snap["history"] = [r for r in snap["history"] if not start <= r["date"] <= end]
    got = calcs(snap)
    assert {"price_close", "price_traded_value", "price_to_earnings"} <= got.keys()
    assert not {"price_return", "price_spy_return", "price_drawdown", "price_high", "price_low"} & got.keys()
    assert got["price_close"]["market"]["market:history"]["omitted"]


@pytest.mark.parametrize(("key", "missing"), [("PEER", "splits"), ("PEER", "source_url"), ("SPY", "source_url")])
def test_incomplete_comparison_leaves_the_other_measures_intact(key, missing):
    snap = snapshot()
    del snap["comparisons"][key][missing]
    got = calcs(snap)
    assert {"price_close", "price_return", "price_to_earnings"} <= got.keys()
    assert ("price_spy_return" if key == "SPY" else "rival_PEER_price_to_earnings") not in got


@pytest.mark.parametrize("bad", ["nan", 0, True, -1, float("inf"), None])
def test_bad_market_supplements_cannot_contaminate_other_price_measures(bad):
    snap = snapshot(dividends=[{"date": "2025-11-06", "amount": bad}])
    snap["history"][-1]["traded_value"] = bad
    rows = calcs(snap)
    assert "price_return" in rows and "price_to_earnings" in rows
    assert not {"price_traded_value", "price_dividend_yield"} & rows.keys()
    assert not any("No dividend went ex" in s for s in rows["price_close"]["market"]["market:history"]["omitted"])


@pytest.mark.parametrize("events", [None, [None], [{}], [{"date": "2025-04-31", "amount": 2}]])
def test_an_incomplete_dividend_record_cannot_be_called_a_zero_dividend_year(events):
    rows = calcs(snapshot(dividends=events))
    assert "price_return" in rows and "price_dividend_yield" not in rows
    assert "Dividends were not saved with these prices." in rows["price_close"]["market"]["market:history"]["omitted"]


def test_an_empty_dividend_year_is_distinct_from_a_missing_benchmark():
    rows = calcs(snapshot(dividends=[], comparisons=None))
    assert {"price_return", "price_to_earnings"} <= rows.keys()
    assert {"price_dividend_yield", "price_spy_return"}.isdisjoint(rows)
    assert "No dividend went ex in the twelve months." in rows["price_close"]["market"]["market:history"]["omitted"]


@pytest.mark.parametrize("comparison", [3, {"closes": [100, 105], "source_url": "https://example.test"}])
def test_damaged_benchmark_or_peer_record_does_not_remove_the_company_price_block(comparison):
    rows = calcs(snapshot(comparisons={"SPY": comparison, "PEER": comparison}))
    assert {"price_return", "price_to_earnings"} <= rows.keys()
    assert not {"price_spy_return", "rival_PEER_price_to_earnings"} & rows.keys()


@pytest.mark.parametrize(
    "change", [{"closes": {"2025-12-31": 28, "2026-01-2X": 30}}, {"splits": [None]}, {"splits": ["2025-06-31"]}]
)
def test_malformed_peer_history_leaves_the_company_pe_intact(change):
    snap = snapshot()
    snap["comparisons"]["PEER"].update(change)
    rows = calcs(snap)
    assert "price_to_earnings" in rows and "rival_PEER_price_to_earnings" not in rows


def test_weekend_anniversary_extends_the_opening_price_but_not_the_dividends():
    snap = snapshot(dividends=[{"date": "2024-03-30", "amount": 2.0}, {"date": "2024-06-17", "amount": 0.5}])
    days = (dt.date(2024, 3, 27) + dt.timedelta(days=i) for i in range(370))
    snap["history"] = [row(d.isoformat(), 50) for d in days if d.weekday() < 5 and d <= dt.date(2025, 3, 31)]
    got = calcs(snap)
    assert got["price_dividend_yield"]["value"] == pytest.approx(1.0)


def test_a_fifty_two_week_high_excludes_an_older_anniversary_close():
    snap = snapshot()
    next(r for r in snap["history"] if r["date"] == "2025-01-30")["price"] = 800
    got = calcs(snap)
    assert got["price_high"]["value"] == PRICE["price"]
    assert got["price_below_high"]["value"] == 0
    assert got["price_return"]["value"] == pytest.approx(100 * (PRICE["price"] / 800 - 1))


def test_a_reviewed_annual_range_survives_only_when_it_also_proves_the_52_week_extreme():
    old = snapshot(schema_version=1)
    fresh = calcs(snapshot(schema_version=2))
    replay = calcs(old)
    for key in ("price_high", "price_low"):
        assert replay[key]["value"] == fresh[key]["value"]
        assert "from 2025-01-30" in replay[key]["formula"]
        assert "from 2025-01-31" in fresh[key]["formula"]
    earlier = next(r for r in old["history"] if r["date"] == "2025-01-30")
    for key, outside in (("price_high", 800), ("price_low", 0.01)):
        earlier["price"] = outside
        assert calcs(old)[key] == fresh[key]


def test_market_value_does_not_describe_diluted_period_average_as_shares_outstanding():
    val = {"shares": {**VAL["shares"], "diluted": True, "confidence": "Estimated"}}
    rows = market_metrics.price_calcs(snapshot(), PRICE, val, FIGS, COMPANY, [])
    market_value = next(k for k in rows if k["id"] == "price_market_value")
    assert "estimated" in market_value["label"].lower()
    assert "diluted weighted-average" in market_value["formula"]
    assert "outstanding" not in market_value["formula"]


@pytest.mark.parametrize("bad_close", [0, -2, None, float("inf")])
def test_invalid_benchmark_and_rival_quotes_leave_the_company_measures_intact(bad_close):
    snap = snapshot()
    snap["comparisons"]["SPY"]["closes"]["2025-01-30"] = bad_close
    snap["comparisons"]["PEER"]["closes"][DAYS[-1]] = bad_close
    got = calcs(snap)
    assert "price_return" in got and "price_to_earnings" in got
    assert "price_spy_return" not in got and "rival_PEER_price_to_earnings" not in got


def test_peer_pe_must_use_a_recent_close_available_by_the_report_cutoff():
    snap = snapshot()
    closes = snap["comparisons"]["PEER"]["closes"]
    closes["2026-02-02"] = 138.0
    company = {**COMPANY, "as_of": "2026-02-04", "cutoff": "2026-01-30"}

    def ratios():
        rows = market_metrics.price_calcs(snap, PRICE, VAL, FIGS, company, RIVALS)
        return {r["id"]: r["value"] for r in rows}

    assert ratios()["rival_PEER_price_to_earnings"] == 15
    del closes[DAYS[-1]]
    assert "rival_PEER_price_to_earnings" not in ratios()


def test_peer_multiples_need_a_price_positive_eps_one_figure_and_no_later_split():
    split = snapshot(comparisons={"PEER": {"closes": {"2025-12-31": 28.0, "2026-01-30": 30.0}, "splits": ["2026-01-05"], "source_url": "u"}})  # fmt: skip
    assert "rival_PEER_price_to_earnings" not in calcs(split)
    assert "rival_PEER_price_to_earnings" not in calcs(figs=[*FIGS, eps("PEER", 2.5, fid="PEER.eps2")])
    assert "rival_PEER_price_to_earnings" not in calcs(figs=[f for f in FIGS if f["company"] != "PEER"])
    other = [{**f, "unit": "CAD/shares"} if f["company"] == "PEER" else f for f in FIGS]
    assert "rival_PEER_price_to_earnings" not in calcs(figs=other)  # another currency
    old = calcs(figs=[eps("", 10.0, "2024-06-30"), eps("PEER", 2.0)])
    assert "price_to_earnings" not in old  # the closes do not reach back to that fiscal year's end


def test_price_chart_retains_sub_dollar_closes_and_identifies_an_incomplete_month():
    ev = {
        "market:history": {
            "points": [["2025-12-31", 0.43], ["2026-01-14", 0.48]],
            "url": "https://example.org/tape",
            "omitted": [],
        },
        "calc:price_close": {"label": "Latest close", "display": "$0.48"},
    }
    chart = report_presentation._price_block(ev)
    assert ">0.43<" in chart and ">0.48<" in chart and "latest available" in chart


def test_saved_closes_bind_the_calculations_and_render_the_block_and_rival_column():
    rows = list(calcs().values())
    facts = {f["id"]: {"cik": c, "currency": "USD", "end": "2025-12-31", "start": "2025-01-01", "period_type": "fiscal_year"}
             for f, c in ((FIGS[0], "1"), (FIGS[2], "2"))} | {"own.shares": {"cik": "1", "currency": "", "end": "2025-12-31",
                                                                            "start": "", "period_type": "balance_sheet_date"}}  # fmt: skip
    bound = binding.calc_authorities(rows, facts)
    assert {"calc:price_close", "calc:price_spy_return", "calc:price_market_value", "calc:price_to_earnings",
            "calc:price_dividend_yield",
            "calc:rival_PEER_price_to_earnings"} <= set(bound)  # fmt: skip
    assert bound["calc:rival_PEER_price_to_earnings"]["lineage"]["cik"] == "2"
    ev = {}
    for k in rows:
        ev.update(k.get("market") or {})
        ev["calc:" + k["id"]] = {"label": k["label"], "display": k["display"]}
    html = report_presentation._market_grade_block({}, ev) + report_presentation._price_block(ev)
    assert "Month-end closes" in html and "<svg" in html and "calc:price_drawdown" in html and "to_earnings" not in html
    # A number in a calculation's own label ("50 sessions", "52-week") is not a new number; its dates are not numbers.
    checked = narrative_checks.evidence([], rows, facts=facts)
    average, high = (binding.calc_display(checked[f"calc:price_{k}"]["atom"]) for k in ("average_50", "high"))
    sentence = f"The 50-session average close to January 30, 2026 was {average.removesuffix(' per share')}."
    assert narrative_checks.check_sentence({"text": sentence, "cites": ["calc:price_average_50"]}, checked) == ""
    assert narrative_checks.check_sentence({"text": sentence, "cites": ["calc:price_high"]}, checked)
    assert "January 30, 2026" in checked["calc:price_high"]["text"]
    sentence = f"The 52-week closing high was {high}."
    assert narrative_checks.check_sentence({"text": sentence, "cites": ["calc:price_high"]}, checked) == ""
    sentence = f"The 52-week closing high was {high}, 30% above the low."  # 30 is only in the label's date
    assert narrative_checks.check_sentence({"text": sentence, "cites": ["calc:price_high"]}, checked)
    # A label's number passes only inside the label's own phrase, never as a value of something else.
    for wrong in (f"Shares rose 50% and averaged {average}.", f"The average was {average} on $50 billion of sales."):
        assert narrative_checks.check_sentence({"text": wrong, "cites": ["calc:price_average_50"]}, checked), wrong
    assert narrative_checks.check_sentence(
        {"text": f"The stock gained 52% to {high}.", "cites": ["calc:price_high"]}, checked
    )
    kept = [{"id": r["claim"], "agent": "peers"} for r in RIVALS]
    table = publication.rival_table({**COMPANY, "name": "Test Co"}, RIVALS, kept, rows, [])
    assert [r["pe"]["text"] for r in table] == ["38.1x", "15.0x", "—"]
    block = report.rival_block(table)
    assert "P/E, latest close" in block and "calc:rival_PEER_price_to_earnings" in block


def test_yahoo_volume_and_dividends_are_read_and_a_bad_dividend_is_ignored():
    rows = [("2023-06-12", 30, 30), ("2023-06-13", 33, 33)]
    data = json.loads(payload(rows, dividends=[dict(date=stamp("2023-06-12"), amount=0.25), dict(date="bad", amount=1)]).read())  # fmt: skip
    data["chart"]["result"][0]["indicators"]["quote"][0]["volume"] = [100, None]
    now = dt.datetime.now(dt.UTC)
    chart = market_yahoo._parse(data, "COST", dt.date(2023, 6, 1), now, "https://example.test", "EQUITY")
    assert chart.traded == {dt.date(2023, 6, 12): 3000.0}
    assert chart.dividends == {dt.date(2023, 6, 12): 0.25}


@pytest.mark.parametrize("text", ["The shares look oversold.", "The stock is expensive.", "A breakout above $100.",
                                  "A golden cross formed in May.", "The $90 support level held."])  # fmt: skip
def test_technical_signal_words_are_banned(text):
    assert BANNED.search(text)
    assert not BANNED.search("Customers support the membership model despite resistance from suppliers.")


def test_drawdown_retains_the_earliest_peak_and_latest_tied_trough_in_one_pass():
    reads = 0

    class CountedClose(dict):
        def __getitem__(self, key):
            nonlocal reads
            if key == "price":
                reads += 1
            return super().__getitem__(key)

    # Both peaks and both troughs tie. The same peak/trough dates must survive a replay.
    rows = [CountedClose(row(day, 90.0)) for day in DAYS]
    for offset, price in ((-190, 100), (-170, 100), (-155, 50), (-120, 50)):
        rows[offset]["price"] = price
    values = calcs(snapshot(history=rows))
    fall = values["price_drawdown"]
    assert fall["value"] == 50
    assert market_metrics.long_date(DAYS[-190]) in fall["label"]
    assert market_metrics.long_date(DAYS[-120]) in fall["label"]
    assert reads < len(rows) * 20
