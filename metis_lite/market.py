"""Dated Yahoo closes, split-only history and benchmark returns."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import market_yahoo, run_settings, share_reconciliation
from .reference_data import FILING_REFERENCE
from .scorecard_inputs import finite_number
from .verify import write_json

BETA_VERSION = 2
BETA_COUNTS = {1: (45, 52), BETA_VERSION: (104, 260)}
BETA_WINDOW = dt.timedelta(weeks=262)
BETA_BASIS = "split-only price returns (cash dividends excluded)"
# A leap year, seven days of closing-date staleness and seven days of anniversary tolerance.
TECHNICAL_HISTORY_DAYS = 366 + 7 + 7
RELEASE_DISABLED = "Market data is disabled for release validation."
VENUE_MISMATCH = "The Yahoo Finance exchange did not match the SEC listing. A venue change could not be verified."
FILING_ONLY = "Market data is disabled for this filing-only report."
LISTING_MICS: dict[str, str] = FILING_REFERENCE["listing_mics"]


def release_disabled(run_dir: Path) -> bool:
    """Return whether the run is pinned to the release validation policy."""
    return (run_settings.snapshot(run_dir) or {}).get("validation_policy") == run_settings.VALIDATION_POLICY


def automatic_source(run_dir: Path, company: dict[str, Any]) -> str | None:
    """Return Yahoo when the saved report enables market data."""
    settings = run_settings.snapshot(run_dir) or {}
    source = settings.get("market_source", company.get("market_source", market_yahoo.SOURCE_ID))
    return source if source == market_yahoo.SOURCE_ID else None


def _day(value: Any) -> dt.date:
    if isinstance(value, str):
        with suppress(ValueError):
            day = dt.date.fromisoformat(value)
            if day.isoformat() == value:
                return day
    raise ValueError("Expected an ISO calendar date.")


def _listing(company: dict[str, Any]) -> tuple[str, bool, str]:
    ticker = company["ticker"]
    symbol = market_yahoo.symbol(ticker)
    cik = str(company.get("cik", "")).lstrip("0")
    if not cik.isascii() or not cik.isdecimal():
        raise market_yahoo.MarketError("Yahoo Finance data requires a resolved SEC issuer CIK.")
    sec = f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"
    tickers = company.get("listed_tickers") or []
    exchanges = company.get("exchanges") or []
    mics = {
        LISTING_MICS.get(exchange.upper())
        for listed, exchange in zip(tickers, exchanges, strict=False)
        if listed.upper().replace(".", "-") == symbol
    }
    if len(mics) != 1 or None in mics:
        raise market_yahoo.MarketError("The SEC listing could not be matched to a supported exchange and symbol.")
    return f"{mics.pop()}:{ticker}", len(set(tickers)) == 1, sec


def _filed_venue_matches(ticker: str, shares: dict[str, Any], mic: str) -> bool:
    symbol = market_yahoo.symbol(ticker)
    reported = {
        LISTING_MICS.get(row["exchange"].upper().removeprefix("THE ").removesuffix(" LLC"))
        for row in shares.get("common_listings") or []
        if row.get("exchange") and row["symbol"].upper().replace(".", "-") == symbol
    }
    return not reported or mic in reported  # a symbol the cover lists on several exchanges trades on each


def accepted_snapshot(run_dir: Path) -> dict[str, Any]:
    """Return the saved raw market evidence only when it did not rely on a curated transfer."""
    captured = run_settings.read(run_dir / "market_snapshot.json")
    return {} if captured.get("listing_transfer_source") else captured


def split_note(run_dir: Path, valuation: dict[str, Any]) -> str:
    """Say that values per share predate a captured stock split that followed the filed share count."""
    basis = (valuation.get("shares") or {}).get("period_end") or "9999"
    for split in accepted_snapshot(run_dir).get("splits", []):
        if (day := split["effective_at"][:10]) > basis:
            return (f"Values per share use the common share count at {basis}, before the stock split on {day} of "
                    f"{split['new_shares_per_old_share']:g} new shares for each old share.")  # fmt: skip
    return ""


def _session_quote(
    captured: dict[str, Any],
    company: dict[str, Any],
    valuation: dict[str, Any],
    limit: dt.datetime,
    model_date: str = "",
) -> dict[str, Any]:
    ticker = company["ticker"]
    shares = valuation.get("shares") or {}
    classes = set(shares.get("classes") or [])
    listings = shares.get("common_listings")
    try:
        instrument, common_listing, listing_source = _listing(company)
        basis = _day(shares.get("period_end"))
        if basis > limit.date():
            return {"error": "The filed common share count is dated after the report cutoff."}
        equivalent = (
            share_reconciliation.listing_match(market_yahoo.symbol(ticker), classes, listings)
            if listings
            else common_listing and not classes - {"common"}
        )
        if not equivalent or company.get("annual_form") in ("20-F", "40-F") or valuation.get("currency") != "USD":
            return {"error": "The listed security could not be reconciled to the filed USD common share count."}
        end = _day(model_date) if model_date else limit.date()
        rows = [
            row for row in captured["history"]
            if row.get("ticker") == ticker and row.get("instrument") == instrument and row.get("currency") == "USD"
            and _day(row["date"]) <= end and market_yahoo._instant(row["available_at"]) <= limit
        ]  # fmt: skip
        row = max(rows, key=lambda row: row["date"], default=None)
        if row is None or (end - (day := _day(row["date"]))).days > 7:
            return {"error": f"No completed closing price is available near {end}."}
        if any(
            min(day, basis) < _day(split["effective_at"][:10]) <= max(day, basis)
            for split in captured.get("splits", [])
        ):
            return {"error": "A stock split separates the closing price and the filed common share count."}
        return {
            **{key: row[key] for key in ("ticker", "date", "currency", "instrument", "source", "source_url",
                                         "provider_symbol", "available_at", "fetched_at") if key in row},
            "price": market_yahoo._positive(row["raw_close"]),
            "as_of": end.isoformat(),
            "basis": "as_traded_close",
            "security_type": "common_share",
            "share_basis": f"{ticker}:economic-common:{basis}",
            "equivalence_source": f"SEC issuer listing and filed common shares ({listing_source})",
        }  # fmt: skip
    except (market_yahoo.MarketError, KeyError, TypeError, ValueError, OverflowError):
        return {"error": "The closing price or filed share basis could not be verified."}


def _identity(company: dict[str, Any]) -> dict[str, Any]:
    return dict(
        market_source=market_yahoo.SOURCE_ID,
        ticker=company.get("ticker"),
        cik=str(company.get("cik", "")).lstrip("0"),
        as_of=company.get("as_of"),
        cutoff=company.get("cutoff") or company.get("as_of"),
    )


def _yahoo_snapshot(
    company: dict[str, Any], valuation: dict[str, Any], peers: Mapping[str, str] | None = None
) -> dict[str, Any]:
    ticker = company["ticker"]
    shares = valuation.get("shares") or {}
    anchor = valuation.get("valuation_date") or shares.get("period_end")
    result = dict(_identity(company), schema_version=1, model_date=anchor, history=[])
    try:
        limit = market_yahoo.cutoff(company)
        instrument, common_listing, listing_source = _listing(company)
        first = limit.date() - dt.timedelta(days=TECHNICAL_HISTORY_DAYS)
        start = min(first, _day(anchor) - dt.timedelta(days=7)) if anchor else first
        chart = market_yahoo.chart(ticker, start)
        if chart.mic != instrument.split(":")[0] or not _filed_venue_matches(ticker, shares, chart.mic):
            raise market_yahoo.MarketError(VENUE_MISMATCH)
        result.update(source_url=chart.source_url, fetched_at=chart.fetched_at.isoformat())
        if not (completed_closes := chart.through(limit)):
            raise market_yahoo.MarketError("Yahoo Finance returned no completed daily closes by the run cutoff.")
    except market_yahoo.MarketError as exc:
        return {**result, "history_error": str(exc)}

    def observation(day: dt.date, price: float) -> dict[str, Any]:
        """Build a price observation for the assigned company using the session date and price."""
        return dict(ticker=ticker, date=day.isoformat(), price=price, currency="USD", instrument=instrument,
                    source=market_yahoo.SOURCE, available_at=chart.available_at(day).isoformat(),
                    source_url=chart.source_url, fetched_at=chart.fetched_at.isoformat(),
                    provider_symbol=chart.symbol)  # fmt: skip

    try:
        result["history"] = [
            {**observation(day, chart.on_basis(price, limit)), "basis": "split_adjusted_close",
             "raw_close": chart.on_basis(price, chart.available_at(day)),
             **({"traded_value": chart.traded[day]} if day in chart.traded else {}),
             "adjustment_basis": f"{instrument}:split-only:{limit.isoformat()}",
             "adjustment_available_at": limit.isoformat()}
            for day, price in sorted(completed_closes.items()) if day >= start
        ]  # fmt: skip
    except (ValueError, OverflowError):
        result["history_error"] = "Yahoo Finance split events did not produce a valid technical history."
    result["splits"] = [
        {"effective_at": stamp.isoformat(), "new_shares_per_old_share": ratio}
        for stamp, ratio in sorted(chart.splits.items())
        if stamp <= limit  # a later split is known only at the time of fetching, not at the cutoff
    ]
    result["dividends"] = [{"date": day.isoformat(), "amount": chart.on_basis(amount, limit)}  # on the closes' basis
                           for day, amount in sorted(chart.dividends.items()) if start <= day <= limit.date()]  # fmt: skip
    peers = peers or {}
    for key in ("SPY", *(peer for peer in peers if not peer.startswith("CIK"))):  # a failure leaves out one measure
        # A rival's closes reach back before its fiscal year end, so a later stock split can be ruled out.
        try:
            begin = min(start, _day(peers[key]) - dt.timedelta(days=7)) if peers.get(key) else start
            other = market_yahoo.chart(key, begin, instrument_type="ETF" if key == "SPY" else "EQUITY")
            record = {"source_url": other.source_url, "splits": sorted(s.date().isoformat() for s in other.splits if s <= limit),
                      "closes": {day.isoformat(): other.on_basis(close, limit) for day, close in other.through(limit).items()}}  # fmt: skip
        except (market_yahoo.MarketError, ValueError, OverflowError) as exc:
            record = {"error": str(exc) or "Yahoo Finance returned an invalid close."}
        result.setdefault("comparisons", {})[key] = record

    latest = _session_quote(result, company, valuation, limit)
    if latest.get("price") and (cap := market_yahoo.quarterly_cap(ticker, _day(latest["date"]))):
        scope = cap.get("scope") or ("company" if common_listing and len(shares.get("classes", [])) <= 1 else "symbol")
        result["market_cap"] = {**cap, "date": cap["as_of_date"], "instrument": instrument, "scope": scope}
    return result


def snapshot(
    run_dir: Path, company: dict[str, Any], valuation: dict[str, Any], *, materialize: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return the independently dated quote and price history; fetch missing inputs only when requested."""
    if not automatic_source(run_dir, company):
        reason = RELEASE_DISABLED if release_disabled(run_dir) else FILING_ONLY
        return {"error": reason, "history_error": reason}, []
    path = run_dir / "market_snapshot.json"
    history_path = run_dir / "market_history.json"
    failed_path = path.with_suffix(".failure.json")
    captured = run_settings.read(path if path.exists() else failed_path)
    expected = dict(_identity(company), schema_version=1)
    matches = all(captured.get(key) == value for key, value in expected.items())
    anchor = valuation.get("valuation_date") or (valuation.get("shares") or {}).get("period_end")
    retry = matches and market_yahoo.transient_failure(captured.get("history_error", ""))
    if materialize and (not path.exists() or retry):
        captured = _yahoo_snapshot(company, valuation, {r["ticker"]: (r.get("report") or {}).get("period", "") for r in json.loads((run_dir / "rivals.json").read_bytes()) if r.get("ticker")} if (run_dir / "rivals.json").exists() else {})  # fmt: skip
        transient = market_yahoo.transient_failure(captured.get("history_error", ""))
        run_settings.write(failed_path if transient else path, captured)
        write_json(history_path, captured["history"])
        matches = all(captured.get(key) == value for key, value in expected.items())
    if captured.get("listing_transfer_source"):
        return {"error": VENUE_MISMATCH, "history_error": VENUE_MISMATCH}, []
    if materialize and not history_path.exists() and matches:
        write_json(history_path, captured["history"])
    try:
        history = json.loads(history_path.read_bytes()) if history_path.exists() else []
    except (OSError, ValueError):
        history = None
    if not matches or not isinstance(history, list) or captured.get("history") != history:
        reason = "The saved market snapshot does not match the run."
        return {"error": reason, "history_error": reason}, []
    instrument = history[0].get("instrument") if history and isinstance(history[0], dict) else None
    if instrument and not _filed_venue_matches(
        company["ticker"], valuation.get("shares") or {}, instrument.split(":")[0]
    ):
        return {"error": VENUE_MISMATCH, "history_error": VENUE_MISMATCH}, []
    if captured.get("history_error"):
        reason = captured["history_error"]
        return {"error": reason, "history_error": reason}, history
    limit = market_yahoo.cutoff(company)
    price = _session_quote(captured, company, valuation, limit)
    if price.get("price"):
        price["model_quote"] = _session_quote(captured, company, valuation, limit, anchor or "")
        if cap := captured.get("market_cap"):
            price["market_cap"] = cap
    return price, history


def scorecard_price(
    run_dir: Path, company: dict[str, Any], valuation: dict[str, Any], *, materialize: bool = True
) -> dict[str, Any]:
    """Return the run's dated quote, capturing missing Yahoo inputs when requested."""
    return snapshot(run_dir, company, valuation, materialize=materialize)[0]


def _paired_returns(s: dict[str, float], i: dict[str, float]) -> list[tuple[str, str, float, float]]:
    last_day: dict[dt.date, str] = {}
    for day in sorted(set(s) & set(i)):
        date = dt.date.fromisoformat(day)
        last_day[date - dt.timedelta(days=date.weekday())] = day
    adjacent = [
        (last_day[prior], day) for week, day in last_day.items() if (prior := week - dt.timedelta(weeks=1)) in last_day
    ]
    return [(a, b, s[b] / s[a] - 1, i[b] / i[a] - 1) for a, b in adjacent if s[a] > 0 and i[a] > 0]


def beta_window_slope(beta: dict[str, Any], anchor: str) -> float | None:
    """Check the window and regress the paired weekly stock returns on the benchmark returns."""
    rows = beta.get("observations")
    version = beta.get("estimator_version", 1)
    if not isinstance(rows, list) or type(version) is not int or version not in BETA_COUNTS:
        return None
    minimum, maximum = BETA_COUNTS[version]
    if len(rows) != beta.get("weeks") or not minimum <= len(rows) <= maximum:
        return None
    try:
        model = _day(anchor)
        dates = [_day(row["date"]) for row in rows]
        starts = [_day(row["start_date"]) for row in rows]
        stock = [row["stock_return"] for row in rows]
        benchmark = [row["benchmark_return"] for row in rows]
        if version == BETA_VERSION:
            basis = market_yahoo._instant(beta["adjustment_basis"])
            available = market_yahoo._instant(beta["end_available_at"])
            fetched = market_yahoo._instant(beta["fetched_at"])
            limit = min(market_yahoo.cutoff(beta, now=fetched), market_yahoo.cutoff({"as_of": anchor}, now=fetched))
            if (
                beta["basis"] != BETA_BASIS
                or starts[0] < model - BETA_WINDOW
                or not available.astimezone(dt.UTC) <= basis.astimezone(dt.UTC) <= limit.astimezone(dt.UTC)
                or dates[-1] != available.astimezone(market_yahoo.eastern()).date()
            ):
                return None
        elif not 330 <= (dates[-1] - starts[0]).days <= 373:
            return None
    except (KeyError, TypeError, ValueError, market_yahoo.MarketError):
        return None
    ending = [day.toordinal() - day.weekday() for day in dates]
    if (
        dates[-1].isoformat() != beta.get("end")
        or not 0 <= (model - dates[-1]).days <= 7
        or ending != sorted(set(ending))
        or any(end - (day.toordinal() - day.weekday()) != 7 for end, day in zip(ending, starts, strict=True))
        or not all(finite_number(value) for value in [*stock, *benchmark])
    ):
        return None
    mean_s, mean_b = sum(stock) / len(stock), sum(benchmark) / len(benchmark)
    variance = sum((b - mean_b) ** 2 for b in benchmark)
    if variance <= 0:
        return None
    return sum((s - mean_s) * (b - mean_b) for s, b in zip(stock, benchmark, strict=True)) / variance


def model_beta(run_dir: Path, company: dict[str, Any], model_date: str, *, cached_only: bool = False) -> dict[str, Any]:
    """Capture paired weekly company and SPY returns, or replay an existing beta receipt."""
    if not automatic_source(run_dir, company):
        return {"error": "Yahoo Finance market data is disabled for this report."}
    ticker = company["ticker"]
    identity = dict(_identity(company), model_date=model_date)
    path = run_dir / "yahoo-beta.json"
    failed_path = path.with_suffix(".failure.json")
    data = run_settings.read(path if path.exists() else failed_path)
    if cached_only or path.exists() or data:
        if data.get("listing_transfer_source"):
            return {"error": VENUE_MISMATCH}
        if any(data.get(key) != value for key, value in identity.items()):
            return {"error": "The saved Yahoo Finance beta does not match the model date or issuer."}
        if not cached_only and data.get("estimator_version") != BETA_VERSION:
            return {"error": "The saved beta uses an older estimator. Use a new report directory for a fresh run."}
        if cached_only or path.exists():
            return data
    result: dict[str, Any] = dict(identity, estimator_version=BETA_VERSION)
    try:
        instrument, _, _ = _listing(company)
        limit = market_yahoo.cutoff(company)
        model = _day(model_date)
        if model > limit.date():
            raise ValueError
        cutoff = market_yahoo.cutoff({**company, "as_of": model_date, "cutoff": limit.isoformat()})
        start = model - BETA_WINDOW
        stock = market_yahoo.chart(ticker, start)
        if stock.mic != instrument.split(":")[0]:
            raise market_yahoo.MarketError(VENUE_MISMATCH)
        spy = market_yahoo.chart("SPY", start, instrument_type="ETF")
        if spy.mic != "ARCX":
            raise market_yahoo.MarketError("Yahoo Finance did not return the expected NYSE Arca listing for SPY.")
        series = [
            {day.isoformat(): chart.on_basis(price, cutoff) for day, price in chart.through(cutoff).items()}
            for chart in (stock, spy)
        ]
        minimum, maximum = BETA_COUNTS[BETA_VERSION]
        pairs = _paired_returns(*series)[-maximum:]
        if not pairs:
            raise market_yahoo.MarketError(f"Yahoo Finance beta requires at least {minimum} paired weekly returns.")
        end = pairs[-1][1]
        available = max(chart.available_at(_day(end)).astimezone(dt.UTC) for chart in (stock, spy))
        result.update(
            weeks=len(pairs),
            end=end,
            source=market_yahoo.SOURCE,
            index="SPY",
            instrument=instrument,
            source_url=stock.source_url,
            fetched_at=stock.fetched_at.isoformat(),
            benchmark_source_url=spy.source_url,
            benchmark_fetched_at=spy.fetched_at.isoformat(),
            basis=BETA_BASIS,
            adjustment_basis=cutoff.isoformat(),
            end_available_at=available.isoformat(),
            observations=[dict(start_date=a, date=b, stock_return=s, benchmark_return=i) for a, b, s, i in pairs],
        )
        slope = beta_window_slope(result, model_date)
        if not finite_number(slope):
            result = dict(identity, estimator_version=BETA_VERSION)
            raise market_yahoo.MarketError(
                f"Yahoo Finance beta requires at least {minimum} paired returns in a recent window with varying SPY returns."
            )
        result["raw"] = slope
    except (ValueError, OverflowError):
        result["error"] = "The beta date or split-adjusted close is invalid."
    except market_yahoo.MarketError as exc:
        result["error"] = str(exc)
    run_settings.write(failed_path if market_yahoo.transient_failure(result.get("error", "")) else path, result)
    return result
