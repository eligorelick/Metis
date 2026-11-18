"""Market data from Financial Modeling Prep when an FMP_API_KEY is set: the latest closing share price, the
10-year US Treasury yield, and the share's beta against the S&P 500 index. Each is saved in the run folder with
its date and source. The price is shown beside the model value range; it is never compared with it in words, and
there is no rating."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .sec import ENV_FILE
from .verify import write_json

SOURCE = "Financial Modeling Prep (end-of-day prices)"
RATES_SOURCE = "Financial Modeling Prep (US Treasury rates)"
INDEX, INDEX_NAME = "^GSPC", "S&P 500 index"
BETA_WEEKS = 260  # five years of weekly returns: a shorter span moves the estimate a great deal
MIN_WEEKS = 104


def api_key() -> str:
    value = os.environ.get("FMP_API_KEY", "")
    if not value and ENV_FILE.exists():  # read only
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("FMP_API_KEY="):
                value = line.split("=", 1)[1].strip().strip("'\"")
    return value


def _get(path: str, **params: str) -> Any:
    """One request to the data source. Raises when there is no key or the request fails; the key is never shown."""
    key = api_key()
    if not key:
        raise LookupError("no FMP_API_KEY is set")
    url = f"https://financialmodelingprep.com/stable/{path}?{urllib.parse.urlencode({**params, 'apikey': key})}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "metis-lite"}), timeout=30) as r:
        return json.loads(r.read(20_000_000))


def _closes(ticker: str, start: str = "", end: str = "") -> list[tuple[str, float]]:
    """(date, close) rows for a symbol, oldest first."""
    span = {k: v for k, v in (("from", start), ("to", end)) if v}
    rows = _get("historical-price-eod/light", symbol=ticker.upper().replace(".", "-"), **span)
    out = [(str(x["date"])[:10], float(x.get("price") or x["close"])) for x in rows if x.get("price") or x.get("close")]
    return sorted(out)


def _fetch(ticker: str) -> dict[str, Any]:
    try:
        day, price = _closes(ticker)[-1]
        return {"price": price, "date": day, "source": SOURCE}
    except LookupError as exc:
        return {"error": f"no price was fetched: {exc}"}
    except Exception as exc:  # the key is never shown
        return {"error": f"no price was fetched ({type(exc).__name__})"}


def _saved(path: Path, make: Any) -> dict[str, Any]:
    """A saved result, or a new one saved now, so a resumed run asks once and lays out from the same data."""
    if path.exists():
        return dict(json.loads(path.read_text(encoding="utf-8")))
    result: dict[str, Any] = make()
    path.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def latest_close(ticker: str, run_dir: Path) -> dict[str, Any]:
    """{"price", "date", "source"} or {"error"}; saved in the run folder so a resumed run asks once."""
    return _saved(run_dir / "price.json", lambda: _fetch(ticker))


def fiscal_close(ticker: str, run_dir: Path, anchor: str) -> dict[str, Any]:
    """Last available close in the week ending on the model's fiscal balance sheet date."""
    if not anchor:
        return {"error": "no fiscal year end"}
    path = run_dir / f"fiscal-close-{anchor}.json"
    if path.exists():
        return dict(json.loads(path.read_text(encoding="utf8")))
    start = (dt.date.fromisoformat(anchor) - dt.timedelta(days=6)).isoformat()
    try:
        rows = _closes(ticker, start, anchor)
        eligible = [(d, p) for d, p in rows if start <= d <= anchor and math.isfinite(p) and p > 0]
        if not eligible:
            return {"error": f"no closing price in the week ending {anchor}"}
        day, price = max(eligible)
        raw = _get(
            "historical-price-eod/non-split-adjusted",
            symbol=ticker.upper().replace(".", "-"),
            **{"from": day, "to": day},
        )
        # The provider calls the as-traded close "adjClose" on this specific endpoint.
        closes = {float(r["adjClose"]) for r in raw if r.get("date") == day and r.get("adjClose")}
        if len(closes) != 1:
            return {"error": f"no unambiguous as-traded close for {day}"}
        traded = closes.pop()
        if not math.isclose(traded, price, rel_tol=1e-8, abs_tol=0.0001):
            return {
                "error": f"the as-traded and split-adjusted prices differ on {day} and the share basis is unverified"
            }
    except Exception as exc:
        return {"error": f"fiscal closing price unavailable ({type(exc).__name__})"}
    result = {"as_of": anchor, "price": traded, "date": day, "source": "Financial Modeling Prep (as-traded close)"}
    write_json(path, result)
    return result


def rival_closes(tickers: list[str], run_dir: Path) -> dict[str, dict[str, Any]]:
    """The latest close of each rival with a ticker, saved in the run folder; only prices that were found."""
    out = run_dir / "rival_prices.json"
    saved: dict[str, dict[str, Any]] = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    for t in tickers:
        if t not in saved:
            saved[t] = _fetch(t)
    out.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return {t: v for t, v in saved.items() if t in tickers and v.get("price")}


def risk_free(run_dir: Path, as_of: str) -> dict[str, Any]:
    """The latest 10-year US Treasury yield on or before as_of: {"rate" (percent), "date", "source"} or {"error"}."""

    def make() -> dict[str, Any]:
        try:
            start = (dt.date.fromisoformat(as_of) - dt.timedelta(days=14)).isoformat()
            rows = [x for x in _get("treasury-rates", **{"from": start, "to": as_of}) if x.get("year10")]
            row = max(rows, key=lambda x: str(x["date"]))
            return {"rate": float(row["year10"]), "date": str(row["date"])[:10], "source": RATES_SOURCE}
        except LookupError as exc:
            return {"error": f"no Treasury yield was fetched: {exc}"}
        except Exception as exc:
            return {"error": f"no Treasury yield was fetched ({type(exc).__name__})"}

    return _saved(run_dir / "rates.json", make)


def weekly_beta(stock: list[tuple[str, float]], index: list[tuple[str, float]]) -> dict[str, Any] | None:
    """The slope of the share's weekly returns on the index's, over the last five years of weeks both traded.
    A week in which the share moved by more than a company's shares plausibly do in a week (a sign of a share
    split in unadjusted prices) is left out. None with less than two years of weeks."""
    s, i = dict(stock), dict(index)
    last_day: dict[dt.date, str] = {}
    for day in sorted(set(s) & set(i)):
        date = dt.date.fromisoformat(day)
        last_day[date - dt.timedelta(days=date.weekday())] = day
    adjacent = [
        (last_day[prior], day) for week, day in last_day.items() if (prior := week - dt.timedelta(weeks=1)) in last_day
    ]
    pairs = [(b, s[b] / s[a] - 1, i[b] / i[a] - 1) for a, b in adjacent if s[a] > 0 and i[a] > 0]
    pairs = [p for p in pairs if -0.45 < p[1] < 0.8][-BETA_WEEKS:]
    if len(pairs) < MIN_WEEKS:
        return None
    mean_s, mean_i = sum(p[1] for p in pairs) / len(pairs), sum(p[2] for p in pairs) / len(pairs)
    spread = sum((p[2] - mean_i) ** 2 for p in pairs)
    if spread <= 0:
        return None
    raw = sum((p[1] - mean_s) * (p[2] - mean_i) for p in pairs) / spread
    return {"raw": raw, "weeks": len(pairs), "end": pairs[-1][0]}


def beta(ticker: str, run_dir: Path, as_of: str) -> dict[str, Any]:
    """{"raw", "weeks", "end", "index", "source"} for the share against the S&P 500 index, or {"error"}."""

    def make() -> dict[str, Any]:
        try:
            start = (dt.date.fromisoformat(as_of) - dt.timedelta(days=7 * (BETA_WEEKS + 8))).isoformat()
            found = weekly_beta(_closes(ticker, start, as_of), _closes(INDEX, start, as_of))
            if found is None:
                return {"error": "no beta was worked out: less than two years of weekly prices"}
            return {**found, "index": INDEX_NAME, "source": SOURCE}
        except LookupError as exc:
            return {"error": f"no beta was worked out: {exc}"}
        except Exception as exc:
            return {"error": f"no beta was worked out ({type(exc).__name__})"}

    return _saved(run_dir / "beta-adjacent.json", make)
