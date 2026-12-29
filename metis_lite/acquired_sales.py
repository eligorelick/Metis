"""Read what a checked filing passage says a company's acquisitions added to its sales."""

from __future__ import annotations

import re
from calendar import month_name
from collections.abc import Collection
from dataclasses import dataclass, field
from math import inf

from .figures import SCALES
from .reference_data import SCORECARD_RUBRIC
from .scorecard_evidence import SENTENCE_BOUNDARY

RULES: dict[str, list[str]] = SCORECARD_RUBRIC["acquisitions"]
MONTHS = {name: number for number, name in enumerate(month_name)}
NOT_COMPANIES = {*MONTHS, "Company", "Inc", "Corp", "Corporation", "LLC", "Ltd", "Net", "Revenue", "The", "We", "Our"}


@dataclass
class Reading:
    """What a passage establishes about its acquisitions, and the years it speaks for."""

    state: str = "unknown"  # or "measured", "small", or "outside" the years being graded
    added: dict[str, float] = field(default_factory=dict)
    years: set[str] = field(default_factory=set)
    covers: set[str] = field(default_factory=set)  # the years for which it speaks for every acquisition
    partial: bool = False  # the amount may leave out much of a deal's first full year
    price: float = 0  # what the acquired businesses cost, when that is the only size given


def _matches(rule: str, text: str, names: Collection[str] = ()) -> list[re.Match[str]]:
    """Apply a rule. @x@ in a pattern stands for rule x, and @names@ for the acquired companies."""
    found: list[re.Match[str]] = []
    for pattern in RULES[rule]:
        while part := re.search(r"@(\w+)@", pattern):
            choices = map(re.escape, sorted(names or {"acquired"})) if part[1] == "names" else RULES[part[1]]
            pattern = pattern.replace(part[0], f"(?:{'|'.join(choices)})")
        found += re.finditer(pattern, text, re.I)
    return found


def _calls_large(text: str) -> bool:
    return bool(_matches("large", re.sub("|".join(RULES["tiny"]), "", text, flags=re.I)))


def _dates(text: str) -> list[tuple[str, str]]:
    """Return the first and last day that each date in a text can mean."""
    parts = [(m[3], MONTHS.get((m[1] or "").capitalize()), int(m[2] or 0)) for m in _matches("date", text)]
    return [(f"{y}-{m or 1:02}-{d or 1:02}", f"{y}-{m or 12:02}-{d or 31:02}") for y, m, d in parts]


def _years(text: str) -> set[str]:
    return {day[:4] for day, _ in _dates(text)}


def filed_years(day: str) -> set[str]:
    """Name the years a filing may call a fiscal year; one that ends in January or February has two names."""
    return {day[:4]} if day[5:7] > "02" else {day[:4], str(int(day[:4]) - 1)}


def split_done_by(passage: str, day: str) -> bool:
    """Say whether a passage dates its share split on or before a day, so later share counts already include it."""
    dates = _dates(passage)
    return bool(dates and _matches("split_done", passage)) and max(last for _, last in dates) <= day


def _price(text: str, names: set[str]) -> float:
    """Total the dollar amounts of a passage that gives a full price for each business it names, or return 0.

    A passage that calls the effect large returns infinity, so that no price can make the deal small.
    """
    if _calls_large(text):
        return inf
    priced, amounts = _matches("price", text), _matches("amount", text)
    if (not priced or len(names) > len(priced) or text.count("$") != len(amounts)
            or _matches("price_unclear", text)):  # fmt: skip
        return 0
    numbers = [re.findall(r"[\d,.]*\d|[a-z]+", amount[0].lower()) for amount in amounts]
    return sum(float(number.replace(",", "")) * SCALES[scale + "s"] for number, scale in numbers)


def years_spoken_for(report: str, start: str, end: str, filed: str) -> set[str]:
    """Return the years whose acquisitions, all together, an annual report says were small."""
    lines = [line for line in report.splitlines() if _matches("tiny", line) and _matches("all_deals", line)]
    lines = [line for line in lines if not _calls_large(line)]
    readings = (read(part, start, end, filed, True) for line in lines for part in SENTENCE_BOUNDARY.split(line))
    return set().union(*(reading.covers for reading in readings if reading.state == "small"))


def _added(text: str, names: set[str]) -> dict[str, float] | None:
    """Sum the acquired sales or loans in a sentence, or return None when it gives amounts that cannot be placed."""
    found: dict[int, tuple[str, float]] = {}
    rest = text
    for unit in ("loans",) if _matches("not_added", text, names) else ("revenue", "loans"):
        for match in _matches(f"{unit}_added", text, names):
            for group in match.groupdict():
                for amount in _matches("amount", match[group] or ""):
                    at = match.start(group) + amount.start()
                    number, scale = re.findall(r"[\d,.]*\d|[a-z]+|%", amount[0].lower())[:2]
                    kind, size = (unit, SCALES[scale + "s"]) if "$" in amount[0] else ("percent", 1)
                    found[at] = kind, float(number.replace(",", "")) * size
                    rest = rest[:at] + "~" * len(amount[0]) + rest[at + len(amount[0]) :]
    listed = [found[at] for n, at in enumerate(sorted(found)) if not (n and _matches("restated", text[:at]))]
    if listed and "respectively" in text and len(listed) == len(_years(text[max(found, default=0) :])):
        listed = [max(listed, key=lambda row: row[1])]  # one deal's sales in each of several years
    total: dict[str, float] = {}
    for kind, value in listed:
        total[kind] = total.get(kind, 0) + value
    if total.keys() - {"loans"} and _matches("unread", rest):
        return None
    return None if total.get("percent", 0) >= 5 and not _matches("whole", text) else total


def read(passage: str, start: str, end: str, filed: str, annual: bool) -> Reading:
    """Read one passage for deals that closed after one day and by another. Anything unclear stays unknown."""
    text = " ".join(passage.split())
    names = {name for m in _matches("company", text) for part in re.split(r",? and |, ", m[1])
             if (name := part.split()[0].rstrip(".,")) not in NOT_COMPANIES}  # fmt: skip
    outside, ignored, inside, told, stated = set[str](), False, bool(_matches("in_stages", text)), "", ""
    total: dict[str, float] = {}
    covers, opened = set[str](), list[str]()
    sentences = [part for whole in SENTENCE_BOUNDARY.split(text) for part in whole.split("; ")]
    due = [_dates(sentence) for sentence in sentences if _matches("pending", sentence)]
    pending = any(not days or max(days)[1] > end for days in due) and not _matches("done", text)
    if not _matches("deal", text, names) and "pro forma" not in text.lower():
        return Reading()
    for sentence in sentences:
        here = {name for name in names if name in sentence}
        unclear = _matches("not_closing", sentence)  # its dates, or the word "proposed", do not place the deal in time
        closed = [day for m in _matches("closed", sentence, names) for day in _dates(m[0]) if not unclear]
        named = [first for first, _ in _dates(sentence)]
        waits = pending or bool(named) and min(named) > end  # a deal agreed earlier may have closed since
        after = closed and end < min(closed)[0] and max(closed)[0] <= filed and not _matches("loose_year", sentence)
        if (after or max(last for _, last in closed) <= start) if closed else (
                filed > end and waits and not unclear and _matches("pending", sentence) + _matches("agreed", sentence)):  # fmt: skip
            outside, ignored = outside | here, True
            continue
        inside |= bool(closed)
        opened += [first for first, _ in closed]
        if (here and here <= outside) or not _matches("transaction", sentence, names):
            continue
        if _matches("part_year", sentence) or min(_dates(sentence), default=("",))[0] > end:
            continue
        added = _added(sentence, names) if annual else {}
        if added is None:
            return Reading(years=_years(text))
        total = {kind: total.get(kind, 0) + added.get(kind, 0) for kind in total | added}
        if added:
            told += sentence
        elif _matches("small", sentence, names) and not _matches("not_small", sentence, names):
            stated += sentence
            if not here and not _matches("more_said", sentence):
                covers |= set().union(*(_years(m[0]) for m in _matches("all_deals", sentence)))
    if _calls_large(text):
        stated = ""
    names, every = names - outside, bool(_matches("every", told + stated))
    if not told + stated:
        state = "outside" if ignored and not (inside or names) else "unknown"
        return Reading(state, years=_years(text), price=_price(text, names))
    if len(names) > 1 and not every and any(name not in told + stated for name in names):
        return Reading(years=_years(text))
    if told:  # an amount for an earlier year may hold only the weeks after the closing
        latest = max(_years(told) or _years(text), default=end[:4] if filed > end else "")
        whole = total.keys() == {"loans"} or latest >= min(filed_years(end)) or opened and max(opened)[:4] < latest
        return Reading("measured", total, _years(text), partial=not whole)
    years = _years(" ".join(m[0] for m in _matches("closed_in", stated))) or _years(stated) or _years(text)
    return Reading("unknown", years=_years(text)) if _years(text) - years else Reading("small", {}, years, covers)
