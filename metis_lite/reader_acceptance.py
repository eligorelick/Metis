"""Apply the paired statement reader's numeric, period and filing-text checks."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from .figures import DEBT_METRICS, MAGNITUDES, Row
from .filing_types import FILING_CONCEPTS
from .same_date_claims import _ZERO_LINES
from .text import normalize

Amount = tuple[Decimal, Decimal]
Column = list[tuple[str, str, str]]
SCALE = {"units": 0, "thousands": 3, "millions": 6, "billions": 9}
NO_VOTES = "Fewer than two votes were available for this amount."
UNAVAILABLE = "Two independent filing answers were unavailable."
UNRESOLVED_CAPTION = "The filing includes this claim in another line, so its balance cannot be inferred as zero."
NOTED_ONLY = "A table in the notes shows an amount under this name, so its balance cannot be inferred as zero."
NO_QUOTED_ROW = "The amount does not appear on the quoted filing row at the reported scale."
_INCLUDES = r"(?:included (?:in|within)|within|(?<=financing arrangement )in) (?:the |our )?"
_ACCRUED = r"(?:accrued (?:expenses|liabilities)|other current liabilities|accounts payable)"
_LIQUID = r"(?:short.term investments|(?:marketable|debt|trading) securities|time deposits|certificates of deposit)"
FOOTED = "The dated balance sheet foots and shows no balance for this claim."
_BALANCE_TOTAL = re.compile(r"^total liabilities and .*equity")
# Amounts a filing prints in brackets where it subtracts them, such as "Less: current portion of long-term debt".
_PAID = {"interest_expense", "statement_cash_interest", "income_tax_expense", "common_cash_dividends_declared"}
_OUTFLOWS = MAGNITUDES | DEBT_METRICS | _PAID
_GROSS_INTEREST = re.compile(FILING_CONCEPTS["patterns"]["gross_interest"])
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+"
_NUMERAL = re.compile(rf"(?<![\w.,])(?:\(\$?(?:{NUMBER})\)|[+-]?\$?(?:{NUMBER}))(?![\w,]|\.\d)")
_DECLARATION = re.compile(r"(?:\bin\s+|^\(?)(whole units|units|thousands|millions|billions)\b")
_SHARE_EXCEPTION = re.compile(r"\bexcept\b[^|]*(?<!per )\bshares?\b")
_AFTER = re.compile(r"^\s*(%|thousand\b|million\b|billion\b)")
_YEAR = re.compile(r"\b(?:19|20)\d{2}$")
_MONTH_DAY = re.compile(FILING_CONCEPTS["patterns"]["month_day"])


@dataclass(frozen=True)
class Reading:
    """The asserted amount, with the saved passage used for evidence and a tag's own rounding step."""

    value: Decimal | None = None
    reason: str = ""
    scale: str = "units"
    passage: str = ""
    footing_start: str = ""
    line: int | None = None
    step: Decimal | None = None


def decimal(token: str) -> Decimal:
    """Decode a plain printed numeral, including negatives in parentheses."""
    return Decimal(token.replace(",", "").replace("$", "").replace("(", "-").replace(")", ""))


def _amount(row: Row, metric: str) -> Amount | None:
    token, scale = row["value"].strip(), row["scale"]
    if scale not in SCALE or len(token) > 32 or not _NUMERAL.fullmatch(token):
        return None
    value, step = _precision(token)
    value = value.scaleb(SCALE[scale])
    return (abs(value) if metric in _OUTFLOWS else value), step.scaleb(SCALE[scale])


def agrees(first: Amount, second: Amount) -> bool:
    """Require overlapping rounding intervals, or an identical reported amount."""
    return first[0] == second[0] or 2 * abs(first[0] - second[0]) < first[1] + second[1]


def gross_interest_label(label: str) -> bool:
    """Accept a gross borrowing-expense caption and exclude net interest lines."""
    return bool(_GROSS_INTEREST.fullmatch(normalize(label).rstrip(":")))


DISAGREEMENT = "The readers disagree on the amount or reported scale."
TAG_DISAGREEMENT = "A comparable tagged filing amount disagrees with the readers."
TAG_CONFLICT = "Comparable filing tags disagree for this measure and period."


def _column(day: dt.date, header: list[str], values: list[str]) -> str:
    for index_line, line in enumerate(header):
        dates = [m[0] for cell in line.split("|") if (m := _YEAR.search(cell.strip()))]
        if len(values) != len(dates) or str(day.year) not in dates:
            continue
        months = _MONTH_DAY.findall(" ".join(header[: index_line + 1]))
        if len(months) == 1:
            months *= len(dates)
        if months and len(months) != len(dates):
            continue
        matches = [
            i
            for i, year in enumerate(dates)
            if year == str(day.year)
            and (not months or months[i][:3] == day.strftime("%b").lower() and int(months[i].split()[-1]) == day.day)
        ]
        if len(matches) == 1:
            return values[matches[0]]
    return ""


@lru_cache(maxsize=8)  # a filing's tables are the same for every date and question
def _tables(sections: tuple[str, ...]) -> list[tuple[list[str], list[tuple[str, list[str], str]]]]:
    tables = []
    for table in "\n".join(sections).split("[table]")[1:]:
        header: list[str] = []
        rows: list[tuple[str, list[str], str]] = []
        for passage in table.partition("[/table]")[0].splitlines():
            label, _, cells = passage.partition("|")
            label = normalize(label)
            cells = re.sub(r"\|\s*\)", ")", cells).replace("$", "")
            numbers = [n for cell in cells.split("|") if (n := normalize(cell)) == "-" or _NUMERAL.fullmatch(n)]
            if label and numbers and not _DECLARATION.search(label):
                rows.append((label, numbers, passage))
            elif not rows:
                header.append("|".join(map(normalize, passage.split("|"))))
        if rows:
            tables.append((header, rows))
    return tables


@lru_cache(maxsize=32)
def _columns(end: str, sections: tuple[str, ...]) -> list[Column]:
    day = dt.date.fromisoformat(end)
    return [
        [(label, _column(day, header, numbers), passage) for label, numbers, passage in rows]
        for header, rows in _tables(sections)
    ]


_MISSING_CLAIMS = {
    "current_borrowings": _ZERO_LINES["statement_debt"],
    "long_term_debt": _ZERO_LINES["statement_debt"],
    "preferred_equity": re.compile(r"\b(?:preferred|preference) (?:stock|shares?|equity)\b"),
    "minority_interest": re.compile(r"\b(?:non[ -]?controlling|minority) interests?\b"),
    "short_term_investments": re.compile(rf"\b(?:investments?|{_LIQUID})\b"),
}


_NOTED = re.compile(r"(?:total )?(?:short.term|current) (?:investments|marketable securities)\b[^|]*\|.*[1-9]", re.I)


def _zero_rows(end: str, sections: list[str]) -> set[str]:
    """Return the printed rows whose amount for this date is a zero or a dash."""
    return {
        p for column in _columns(end, tuple(sections)) for _, token, p in column if token and not _precision(token)[0]
    }


@lru_cache(maxsize=64)  # each date asks the same of the whole text
def _discloses(pattern: str, sections: tuple[str, ...]) -> bool:
    gloss = r"\b(?:debt (?:discounts|issuance costs)\b|no (?:outstanding )?(?:borrowings|debt)\b[^.\n]*)"
    return bool(re.search(pattern, re.sub(gloss, "", "\n".join(sections), flags=re.I), re.I))


def balance_zero(request: Row, sections: list[str], tags: Sequence[Amount]) -> Reading:
    """Establish a zero only from a dated balance sheet that reconciles its printed lines."""
    metric = request["metric"]
    if metric not in _MISSING_CLAIMS or request["start"] or any(value != 0 for value, _ in tags):
        return Reading(reason=NO_VOTES)
    term = _LIQUID if metric == "short_term_investments" else _MISSING_CLAIMS[metric].pattern
    caption = r"other (?:non.current |current )?assets|other (?:non.current )?liabilities|" + _ACCRUED
    if metric == "current_borrowings":
        term = rf"{term}|financing arrangements?"
        caption = _ACCRUED
    elif metric == "long_term_debt":
        caption = r"other (?:non.current|long.term) liabilities"
    embedded = rf"(?:{term})[^.\n]{{0,100}}? {_INCLUDES}(?:prepaid expenses and )?(?:{caption})\b"
    if metric == "short_term_investments":
        embedded += rf"|(?<!not )\binclude [^.\n]{{0,60}}?(?:{term}) in (?:prepaid expenses and )?(?:{caption})\b"
    if not tags and _discloses(embedded, tuple(sections)):
        return Reading(reason=UNRESOLVED_CAPTION)
    noted = {line for text in sections for line in text.splitlines() if _NOTED.match(line)}
    if metric == "short_term_investments" and noted - _zero_rows(request["end"], sections):
        return Reading(reason=NOTED_ONLY)
    results = (_balance_column(metric, table) for table in _columns(request["end"], tuple(sections)))
    return next(filter(None, results), Reading(reason=NO_VOTES))


def _balance_column(metric: str, table: Column) -> Reading | None:
    boundaries = {label: i for i, (label, _, _) in enumerate(table)}
    assets = boundaries.get("total assets", len(table))
    final = next((i for label, i in boundaries.items() if _BALANCE_TOTAL.match(label)), 0)
    if not 0 < assets < final or not _foots(table[: assets + 1]) or not _foots(table[assets + 1 : final + 1]):
        return None
    first, last = _precision(table[assets][1]), _precision(table[final][1])
    if first[0] <= 0 or 2 * abs(first[0] - last[0]) > first[1] + last[1]:
        return None
    face = table[assets + 1 : final]
    if metric == "short_term_investments":
        face = [row for row in table[: boundaries.get("total current assets", assets)] if "long-term" not in row[0]]
    if metric in {"current_borrowings", "long_term_debt"} and (current := boundaries.get("total current liabilities")):
        face = table[assets + 1 : current] if metric == "current_borrowings" else table[current + 1 : final]
    matcher = _MISSING_CLAIMS[metric]
    if any(matcher.search(label) and _precision(token)[0] for label, token, _ in face):
        return None
    return Reading(Decimal(0), FOOTED, passage=table[final][2], footing_start=table[0][2])


def _precision(token: str) -> Amount:
    value = Decimal(0) if token == "-" else decimal(token)
    return value, Decimal(0) if token == "-" else Decimal(1).scaleb(int(value.as_tuple().exponent))


def _foots(column: Column) -> bool:
    if any(not token for _, token, _ in column):
        return False
    details = [_precision(token) for label, token, _ in column[:-1] if not label.startswith("total ")]
    total, step = _precision(column[-1][1])
    value = sum(amount for amount, _ in details)
    tolerance = step + sum(precision for _, precision in details)
    return bool(details and 2 * abs(value - total) <= tolerance)


@lru_cache(maxsize=12)
def _filing_rows(sections: tuple[str, ...]) -> list[tuple[str, str, str, str, bool]]:
    rows = []
    for section in sections:
        heading, shares = "units", False
        for passage in section.splitlines():
            line = normalize(passage)
            if match := _DECLARATION.search(line):
                heading = match[1].removeprefix("whole ")
                shares = bool(_SHARE_EXCEPTION.search(line[match.end() :]))
            label, pipe, values = passage.partition("|")
            label = normalize(label)
            if label and not (pipe and _DECLARATION.search(label)):
                rows.append((passage, label, values if pipe else line, heading, shares))
    return rows


def _match_text(request: Row, row: Row, amount: Decimal, sections: list[str]) -> Reading:
    quote = normalize(row["quote"])
    scale, unit = row["scale"], request["unit"]
    magnitudes = request["metric"] in _OUTFLOWS
    numeral = (abs(amount) if magnitudes else amount).scaleb(-SCALE[scale])
    zeros = set() if amount else _zero_rows(request["end"], sections)
    for passage, label, values, heading, shares in _filing_rows(tuple(sections)):
        if not quote or quote not in label:
            continue
        if request["metric"] == "interest_expense" and not gross_interest_label(label):
            continue
        if unit == "shares" and shares:
            values = f"{label} {values}"
        units = unit == "percent" or unit.endswith("/shares") or unit == "shares" and shares
        default_scale = "units" if units else heading
        if not amount and passage in zeros and scale == default_scale:
            return Reading(amount, scale=scale, passage=passage)
        values = normalize(re.sub(r"\|\s*\)", ")", values))
        for token in _NUMERAL.finditer(values):
            printed = decimal(token[0])
            if numeral != (abs(printed) if magnitudes else printed) or not amount and passage not in zeros:
                continue
            suffix = _AFTER.match(values[token.end() :])
            printed_scale = ("units" if suffix[1] == "%" else suffix[1] + "s") if suffix else default_scale
            if printed_scale == scale:
                return Reading(amount, scale=scale, passage=passage)
    return Reading(reason=NO_QUOTED_ROW)


def evaluate(request: Row, rows: list[Row], sections: list[str], *, tags: Sequence[Amount] = ()) -> Reading:
    """Check independent transcriptions against printed amounts and comparable tags."""
    tag = tags[0] if tags else None
    if tag and any(not agrees(tag, other) for other in tags[1:]):
        return Reading(reason=TAG_CONFLICT)
    tax = request["metric"] == "income_tax_expense"
    sign = -1 if tax and tag and tag[0] < 0 else 1  # a tax benefit
    tag = tag and (sign * tag[0], tag[1])
    located = [row for row in rows if row["status"] == "located"]
    if not located:
        return balance_zero(request, sections, tags) if len(rows) == 2 else Reading(reason=UNAVAILABLE)
    if tax and not tag:  # a printed bracket marks an expense in some statements and a benefit in others
        return Reading(reason="No comparable filing tag gives this income tax amount its sign.")
    same_period = (located[0]["start"], located[0]["end"]) == (request["start"], request["end"])
    votes = [_amount(row, request["metric"]) for row in located]
    if (vote := votes[0]) is None or None in votes:
        return Reading(reason=DISAGREEMENT)
    if len(votes) == 2 and len({(row["scale"], v[0]) for row, v in zip(located, votes, strict=True) if v}) > 1:
        return Reading(reason=DISAGREEMENT)
    if tag and (len(votes) == 2 or same_period) and not agrees(tag, vote):
        return Reading(reason=TAG_DISAGREEMENT)
    if len(rows) != 2:
        return Reading(reason=UNAVAILABLE)
    if len(votes) == 1 and not tag:
        return Reading(reason=NO_VOTES)
    if len(votes) == 1 and not same_period:
        return Reading(reason="The only located reading identified a different filing period.")
    readings = [_match_text(request, row, sign * vote[0], sections) for row in located]
    return next((read for read in readings if read.value is None), readings[0])
