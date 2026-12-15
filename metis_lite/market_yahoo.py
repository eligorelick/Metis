"""No-key Yahoo Finance daily chart transport and share-basis conversions."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .source_records import response_body

SOURCE = "Yahoo Finance (historical daily chart)"
SOURCE_ID = "yahoo"
FILING_ONLY = "filing-only"
HOST = "https://query1.finance.yahoo.com"
CHART_PATH = "/v8/finance/chart/"
EASTERN = "America/New_York"
EXCHANGES = {
    "NMS": "XNAS", "NGM": "XNAS", "NCM": "XNAS", "NYQ": "XNYS", "ASE": "XASE",
    "TEX": "TXSE", "PCX": "ARCX", "BTS": "BATS", "BATS": "BATS",
}  # fmt: skip


class MarketError(RuntimeError):
    """A user-facing market-data failure."""


def transient_failure(reason: str) -> bool:
    """Identify sanitized transport failures, including those saved by older runs."""
    return (
        "reached its rate limit" in reason
        or "could not be retrieved or read" in reason
        or bool(re.search(r"\(HTTP (?:408|425|5[0-9]{2})\)\.$", reason))
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep market requests on the configured chart host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        """Reject the redirect for a Yahoo chart request."""
        return None


def _open(request: urllib.request.Request, *, timeout: int) -> Any:
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def _get(url: str) -> Any:
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, method="GET"
    )
    for attempt in range(2):
        try:
            with _open(request, timeout=12) as response:
                return json.loads(response_body(response, 8_000_000))
        except urllib.error.HTTPError as exc:
            status = exc.code
            retry = exc.headers.get("Retry-After", "1") if exc.headers else "1"
            exc.close()
            if attempt == 0 and (status == 429 or status >= 500) and re.fullmatch(r"[0-3]", retry):
                time.sleep(max(1, int(retry)))
                continue
            if status == 429:
                raise MarketError("Yahoo Finance reached its rate limit. Daily market data is unavailable.") from None
            raise MarketError(f"Yahoo Finance daily market data is unavailable (HTTP {status}).") from None
        except (OSError, ValueError):
            raise MarketError("Yahoo Finance daily market data could not be retrieved or read.") from None
    raise AssertionError("Unreachable retry state")


def symbol(ticker: str) -> str:
    """Return the Yahoo Finance symbol for an exchange ticker."""
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:[.\-][A-Z0-9]{1,4})?", ticker):
        raise MarketError("The ticker is outside the supported U.S. stock symbol format.")
    return ticker.replace(".", "-")


@cache
def eastern() -> ZoneInfo:
    """Return the New York time zone, using the bundled database when needed."""
    try:
        return ZoneInfo(EASTERN)
    except ZoneInfoNotFoundError:
        # Public-domain IANA 2026f TZif from Python tzdata 2026.6, zoneinfo/America/New_York.
        # https://github.com/python/tzdata/releases/tag/2026.6
        with files("metis_lite").joinpath("new_york.tzif").open("rb") as zone:
            return ZoneInfo.from_file(zone, key=EASTERN)


def _instant(value: str) -> dt.datetime:
    if len(value) == 10:
        return dt.datetime.combine(dt.date.fromisoformat(value), dt.time.max, eastern())
    stamp = dt.datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError
    return stamp


def cutoff(company: dict[str, Any], *, now: dt.datetime | None = None, replay: bool = False) -> dt.datetime:
    """Apply the report limits in exchange time and cap live observations at the current instant."""
    try:
        limits = [_instant(company["as_of"])]
        if company.get("cutoff"):
            limits.append(_instant(company["cutoff"]))
        if now is not None and now.utcoffset() is None:
            raise ValueError
        if not replay:
            limits.append(now or dt.datetime.now(dt.UTC))
        return min(stamp.astimezone(dt.UTC) for stamp in limits).astimezone(eastern())
    except (KeyError, TypeError, ValueError, OverflowError):
        raise MarketError("A valid market cutoff is required.") from None


def _epoch(value: Any) -> dt.datetime:
    if type(value) is not int:
        raise ValueError
    return dt.datetime.fromtimestamp(value, eastern())


def _positive(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
        raise ValueError
    return float(value)


@dataclass(frozen=True)
class Chart:
    """Daily closes and split events for one confirmed listing at the retrieval date."""

    symbol: str
    mic: str
    closes: dict[dt.date, float]
    splits: dict[dt.datetime, float]
    regular_close: dt.datetime | None
    source_url: str
    fetched_at: dt.datetime
    traded: dict[dt.date, float] = field(default_factory=dict)  # close x shares traded, in dollars
    dividends: dict[dt.date, float] = field(default_factory=dict)  # by ex-dividend date
    dividends_complete: bool = True

    def available_at(self, day: dt.date) -> dt.datetime:
        """Return the closing timestamp for a session in Eastern time."""
        if self.regular_close and self.regular_close.date() == day:
            return self.regular_close
        return dt.datetime.combine(day, dt.time(16), eastern())

    def through(self, limit: dt.datetime) -> dict[dt.date, float]:
        """Return chart closes whose sessions ended on or before the supplied cutoff."""
        limit_utc = limit.astimezone(dt.UTC)
        return {
            day: close for day, close in self.closes.items() if self.available_at(day).astimezone(dt.UTC) <= limit_utc
        }

    def on_basis(self, close: float, basis: dt.datetime) -> float:
        # Yahoo divides earlier closes by each later split ratio. Undo only splits after the desired basis.
        """Express a chart close on the share basis at the supplied timestamp."""
        basis_utc = basis.astimezone(dt.UTC)
        return _positive(
            close * math.prod(ratio for stamp, ratio in self.splits.items() if stamp.astimezone(dt.UTC) > basis_utc)
        )


def _parse(data: Any, key: str, start: dt.date, fetched: dt.datetime, url: str, instrument_type: str) -> Chart:
    try:
        chart = data["chart"]
        if chart.get("error") is not None:
            raise ValueError
        (result,) = chart["result"]
        meta = result["meta"]
        mic = EXCHANGES[meta["exchangeName"]]
        if any(meta.get(k) != v for k, v in dict(symbol=key, currency="USD", exchangeTimezoneName=EASTERN,
                                                instrumentType=instrument_type, dataGranularity="1d").items()):  # fmt: skip
            raise MarketError("Yahoo Finance symbol, exchange, currency or instrument metadata did not match the run.")
        if key == "SPY" and instrument_type == "ETF" and mic != "ARCX":
            raise MarketError("Yahoo Finance did not return the expected NYSE Arca listing for SPY.")
        (quote,) = result["indicators"]["quote"]
        closes: dict[dt.date, float] = {}
        traded, volumes = {}, dict(zip(result["timestamp"], quote.get("volume") or [], strict=False))
        for ts, close in zip(result["timestamp"], quote["close"], strict=True):
            stamp = _epoch(ts)
            day = stamp.date()
            if close is None or not start <= day or stamp > fetched:
                continue
            value = _positive(close)
            if closes.get(day, value) != value:
                raise ValueError
            closes[day] = value
            if type(volume := volumes.get(ts)) is int and volume > 0:
                traded[day] = value * volume
        payments = result.get("events", {}).get("dividends", {})
        dividends = {}
        if isinstance(payments, dict):
            for event in payments.values():
                with suppress(KeyError, TypeError, OverflowError, OSError, ValueError):
                    dividends[_epoch(event["date"]).date()] = _positive(event["amount"])
        complete = isinstance(payments, dict) and len(dividends) == len(payments)
        splits: dict[dt.datetime, float] = {}
        for event in result.get("events", {}).get("splits", {}).values():
            stamp = _epoch(event["date"])
            if not start <= stamp.date() or stamp > fetched:
                continue
            numerator, denominator = _positive(event["numerator"]), _positive(event["denominator"])
            ratio = _positive(numerator / denominator)
            left, right = event["splitRatio"].split(":")
            # Fixed offsets preserve Eastern dates and distinguish both occurrences of a repeated hour as keys.
            offset = stamp.utcoffset()
            assert offset is not None
            stamp = stamp.replace(tzinfo=dt.timezone(offset))
            if not math.isclose(ratio, float(left) / float(right)) or splits.get(stamp, ratio) != ratio:
                raise ValueError
            splits[stamp] = ratio
        regular = (meta.get("currentTradingPeriod") or {}).get("regular", {})
        end = _epoch(regular["end"]) if "end" in regular else None
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError, ZeroDivisionError):
        raise MarketError("Yahoo Finance returned missing or inconsistent daily bars or split events.") from None
    if not closes:
        raise MarketError("Yahoo Finance returned no daily closes for the listed symbol.")
    return Chart(key, mic, closes, splits, end, url, fetched, traded, dividends, complete)


def chart(ticker: str, start: dt.date, *, instrument_type: str = "EQUITY") -> Chart:
    """Fetch the Yahoo chart for a ticker from the start date and check its instrument type."""
    key = symbol(ticker)
    now = dt.datetime.now(dt.UTC)
    begin = dt.datetime.combine(start, dt.time.min, eastern())
    # Historic bars are restated for later splits. Request through retrieval so the response also includes those events.
    query = urllib.parse.urlencode(dict(period1=int(begin.timestamp()), period2=math.ceil(now.timestamp()),
                                         interval="1d", events="div,splits", includePrePost="false"))  # fmt: skip
    url = f"{HOST}{CHART_PATH}{urllib.parse.quote(key)}?{query}"
    return _parse(_get(url), key, start, now, url, instrument_type)


def quarterly_cap(ticker: str, end: dt.date) -> dict[str, Any]:
    """Read Yahoo's independently reported USD capitalization for an exact fiscal observation date."""
    key = symbol(ticker)
    series = "quarterlyMarketCap"
    start = dt.datetime.combine(end - dt.timedelta(days=7), dt.time.min, dt.UTC)
    stop = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min, dt.UTC)
    query = urllib.parse.urlencode(
        dict(symbol=key, type=series, period1=int(start.timestamp()), period2=int(stop.timestamp()))
    )
    url = f"{HOST}/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(key)}?{query}"
    try:
        data = _get(url)["timeseries"]
        matches = {
            _positive(item["reportedValue"]["raw"])
            for result in data["result"]
            if result["meta"].get("symbol") == [key]
            for item in result.get(series, [])
            if item.get("currencyCode") == "USD" and item.get("asOfDate") == end.isoformat()
        }
        if not data.get("error") and len(matches) == 1:
            return dict(
                value=matches.pop(),
                as_of_date=end.isoformat(),
                source=url,
                currency="USD",
                fetched_at=dt.datetime.now(dt.UTC).isoformat(),
                ticker=ticker,
            )
    except (MarketError, AttributeError, KeyError, ValueError, TypeError, OverflowError):
        pass
    return {}
