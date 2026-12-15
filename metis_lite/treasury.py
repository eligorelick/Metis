"""Dated nominal ten-year par yields from the U.S. Treasury, or the Federal Reserve's copy when it is down."""

from __future__ import annotations

import csv
import datetime as dt
import math
import time
import urllib.request
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from . import storage
from .scorecard_inputs import finite_number, iso_day
from .source_records import response_body

FEED = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
SERIES = "daily_treasury_yield_curve"
MAX_AGE = dt.timedelta(days=14)
FED = "https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&series=bf17364827e38702b42a58cf8eaa3f78&lastobs=&from={:%m/%d/%Y}&to={:%m/%d/%Y}&filetype=csv&label=include&layout=seriescolumn"


def _url(year: str) -> str:
    return f"{FEED}?data={SERIES}&field_tdr_date_value={year}"


def _year(year: str) -> list[tuple[str, float]]:
    request = urllib.request.Request(
        _url(year), headers={"User-Agent": "Mozilla/5.0", "Accept": "application/xml, text/xml, */*"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        root = ElementTree.fromstring(response_body(response, 4_000_000))
    rows = []
    for row in root.findall(".//{*}properties"):
        date = row.findtext("{*}NEW_DATE")
        yield_text = row.findtext("{*}BC_10YEAR")
        if date and yield_text:
            value = float(yield_text)
            if math.isfinite(value):
                rows.append((dt.date.fromisoformat(date[:10]).isoformat(), value))
    return rows


def _fed(url: str, tries: int = 4) -> list[tuple[str, float]]:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            table = list(csv.reader(response_body(response, 4_000_000).decode("utf-8-sig").splitlines()))
        start = [row[:1] for row in table].index(["Time Period"])
    except (OSError, ValueError):
        if tries > 1:  # the Federal Reserve sometimes answers with an empty page: wait and ask again
            time.sleep(3)
            return _fed(url, tries - 1)
        raise
    column = table[start].index("RIFLGFCY10_N.B")  # the ten-year column; days without a yield read "ND"
    return [(dt.date.fromisoformat(row[0]).isoformat(), float(row[column]))
            for row in table[start + 1 :] if len(row) > column and row[column].replace(".", "", 1).isdigit()]  # fmt: skip


def saved_yield(path: Path, model_date: str | None) -> dict[str, Any]:
    """Accept only finite, dated observations from an eligible source for the requested model."""
    row = storage.read(path)
    try:
        day, model = iso_day(row["date"]), iso_day(row["as_of"])
        sources = (_url(str(day.year)), FED.format(model - MAX_AGE, model))
    except (KeyError, TypeError, ValueError, OverflowError):
        return {}
    if (
        path.name == f"treasury-ten-year-{model}.json"
        and model_date in (None, row["as_of"])
        and model - MAX_AGE <= day <= model
        and finite_number(row.get("rate"))
        and row.get("source") in sources
    ):
        return row
    return {}


def model_yield(run_dir: Path, model_date: str, *, cached_only: bool = False) -> dict[str, Any]:
    """Return the cached or published ten-year Treasury yield for the run and model date."""
    anchor = iso_day(model_date)
    earliest = anchor - MAX_AGE
    path = run_dir / f"treasury-ten-year-{anchor}.json"
    if saved := saved_yield(path, model_date):
        return saved
    if cached_only:
        return {"error": "A dated U.S. Treasury yield was unavailable."}
    fed = FED.format(earliest, anchor)
    try:
        for year in range(anchor.year, earliest.year - 1, -1):
            try:
                source, published = _url(str(year)), _year(str(year))
            except (OSError, ValueError, ElementTree.ParseError):
                source, published = fed, _fed(fed)  # the Treasury is down: use the Federal Reserve's copy
            rows = [(date, rate) for date, rate in published if earliest.isoformat() <= date <= model_date]
            if rows:
                date = max(date for date, _ in rows)
                values = {rate for day, rate in rows if day == date}
                if len(values) != 1:
                    return {"error": "Treasury returned conflicting ten-year yields for one day."}
                result = {"as_of": model_date, "date": date, "rate": values.pop(), "source": source}
                storage.write(path, result, indent=1)
                return result
    except (OSError, ValueError, IndexError, ElementTree.ParseError) as exc:
        return {"error": f"The U.S. Treasury nominal ten-year yield could not be loaded ({type(exc).__name__})."}
    return {"error": "No U.S. Treasury nominal ten-year yield was available within 14 days of the model date."}
