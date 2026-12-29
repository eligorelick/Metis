"""Fiscal calendar projection for the scenario engine."""

import calendar
import datetime as dt
import re
from pathlib import Path


def year_ends(run: Path, years: list[str], count: int) -> list[dt.date]:
    """Project fiscal closes from the run's calendar evidence and observed year-end dates."""
    if not years:
        return []
    end = dt.date.fromisoformat(years[-1])
    months = "|".join(calendar.month_name[1:])
    weekdays = "|".join(calendar.day_name)
    nearest = rf"({weekdays}) (?:closest to|nearest to|nearest|nearer) (?:the end of )?({months})(?: (\d{{1,2}}))?"
    last = rf"last ({weekdays}) (?:in|of) ({months})"
    future = range(end.year + 1, end.year + count + 1)
    for pattern, files in ((nearest, "10-K_*_item-*.txt"), (last, "*item-*.txt")):
        for path in sorted((run / "sources/sec").glob(files), reverse=True):
            if not (match := re.search(pattern, path.read_text("utf8"), re.I)):
                continue
            weekday = list(calendar.day_name).index(match[1].capitalize())
            month = list(calendar.month_name).index(match[2].capitalize())
            day = int(match[3]) if pattern == nearest and match[3] else None

            def close(year: int, month: int = month, day: int | None = day,
                      weekday: int = weekday, use_nearest: bool = pattern == nearest) -> dt.date:  # fmt: skip
                """Apply the filing's weekday rule to the stated anchor or month end."""
                days = day or calendar.monthrange(year, month)[1]  # February 29 is March 1 in most years
                base = dt.date(year, month, 1) + dt.timedelta(days=days - 1)
                offset = weekday - base.weekday()
                return base + dt.timedelta(days=(offset + 3) % 7 - 3 if use_nearest else -(-offset % 7))

            if all(close(int(d[:4])).isoformat() == d for d in years):
                return [close(year) for year in future]
    if len(years) >= 3 and all(d[5:] == years[-1][5:] for d in years):
        return [dt.date(y, end.month, min(end.day, calendar.monthrange(y, end.month)[1])) for y in future]
    return []
