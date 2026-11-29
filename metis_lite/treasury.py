"""Dated nominal ten-year par yields from the U.S. Treasury."""

from __future__ import annotations

import datetime as dt
import math
import urllib.request
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from . import run_settings, verify

FEED = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
SERIES = "daily_treasury_yield_curve"


def _url(year: str) -> str:
    return f"{FEED}?data={SERIES}&field_tdr_date_value={year}"


def _year(year: str) -> list[tuple[str, float]]:
    request = urllib.request.Request(
        _url(year), headers={"User-Agent": "Mozilla/5.0", "Accept": "application/xml, text/xml, */*"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        root = ElementTree.fromstring(response.read(4_000_000))
    rows = []
    for row in root.findall(".//{*}properties"):
        date = row.findtext("{*}NEW_DATE")
        yield_text = row.findtext("{*}BC_10YEAR")
        if date and yield_text:
            value = float(yield_text)
            if math.isfinite(value):
                rows.append((dt.date.fromisoformat(date[:10]).isoformat(), value))
    return rows


def model_yield(run_dir: Path, model_date: str, *, cached_only: bool = False) -> dict[str, Any]:
    """Return the cached or published ten-year Treasury yield for the run and model date."""
    anchor = dt.date.fromisoformat(model_date)
    earliest = anchor - dt.timedelta(days=14)
    path = run_dir / f"treasury-ten-year-{anchor}.json"
    saved = run_settings.read(path)
    if saved.get("as_of") == model_date and saved.get("source") == _url(str(saved.get("date", ""))[:4]):
        return saved
    if cached_only:
        return {"error": "A dated U.S. Treasury yield was unavailable."}
    try:
        for year in range(anchor.year, earliest.year - 1, -1):
            rows = [(date, rate) for date, rate in _year(str(year)) if earliest.isoformat() <= date <= model_date]
            if rows:
                date = max(date for date, _ in rows)
                values = {rate for day, rate in rows if day == date}
                if len(values) != 1:
                    return {"error": "Treasury returned conflicting ten-year yields for one day."}
                result = {"as_of": model_date, "date": date, "rate": values.pop(), "source": _url(str(year))}
                verify.write_json(path, result)
                return result
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        return {"error": f"The U.S. Treasury nominal ten-year yield could not be loaded ({type(exc).__name__})."}
    return {"error": "No U.S. Treasury nominal ten-year yield was available within 14 days of the model date."}
