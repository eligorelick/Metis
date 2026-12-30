"""Operating profit worked out from an income statement that prints no such line."""

import itertools
import re
from collections.abc import Callable, Iterator
from typing import Any

from . import meaning, xbrl_facts
from .filing_types import FILING_CONCEPTS

BASE = "income before income taxes"
GAIN_LIMIT = 0.02  # a gain above this share of sales, not known to be non-operating, leaves operating profit unsettled
_SPLIT_LINES = {"srt:ProductOrServiceAxis"}  # goods and services printed as separate lines of one statement
_WORDS = ("interest_line", "non_operating_line", "total_line", "catch_all_line", "operating_profit_line")
_INTEREST, _NON_OPERATING, _TOTAL, _CATCH_ALL, _PRINTED = (
    re.compile(FILING_CONCEPTS["patterns"][name], re.I) for name in _WORDS
)
_SALES, PRETAX = (
    {tag if ":" in tag else "us-gaap:" + tag for tag in xbrl_facts.TAGS[metric]}
    for metric in ("revenue", "pretax_income")
)

Line = tuple[str, dict[tuple[str, str], dict[str, Any]]]  # the printed label, and one fact for each period
Amounts = Callable[[Line], list[float]]
Near = Callable[[list[float], list[float]], bool]


def _statements(filing: meaning.InlineFiling) -> Iterator[tuple[list[Line], list[set[str]], int]]:
    """Yield the lines and tags of each table that leads to income tax and net income, and where the tax stands."""
    facts = meaning.fact_index(
        f
        for f in filing.facts
        if re.fullmatch("[A-Z]{3}", f["unit"]) and f["period_start"] and set(f["dimensions"]) <= _SPLIT_LINES
    )
    for table in meaning.table_rows(filing.root):
        lines: list[Line] = []
        for tr in table:
            amounts: dict[tuple[str, str], dict[str, Any]] = {}
            for f in meaning.row_facts(tr, facts):
                amounts.setdefault((f["period_start"], f["period_end"]), f)
            if amounts:
                words = (" ".join("".join(cell.itertext()).split()).replace("|", "/") for cell in tr)
                lines.append((next(filter(None, words), ""), amounts))
        tags = [{f["definition"] for f in amounts.values() if not f["dimensions"]} for _, amounts in lines]
        tax = next((i for i, row in enumerate(tags) if any("IncomeTaxExpenseBenefit" in tag for tag in row)), 0)
        if tax and any(row & {"us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss"} for row in tags[tax:]):
            yield lines, tags, tax


def _cost_lines(middle: list[Line], sales: list[float], amounts: Amounts, near: Near) -> list[Line]:
    """Leave out the subtotals: lines that repeat a sum of the lines above them, and lines named a total or nothing."""
    kept: list[Line] = []
    for line in middle:
        value, above = amounts(line), [amounts(k) for k in kept]
        sums = [[sum(column) for column in zip(*above[i:], strict=True)] for i in range(len(above) - 1)]
        left = [total - sum(column) for total, *column in zip(sales, *above, strict=True)]
        subtotal = any(near(value, one) for one in [*sums, *([left] if above else [])])
        if any(value) and not subtotal and not (len(kept) > 1 and _TOTAL.search(line[0])):
            kept.append(line)
    return kept


def _below(lines: list[Line], tags: list[set[str]], tax: int) -> dict[tuple[str, str], list[tuple[Line, int]]] | None:
    """Return, for each period, the lines that are not operating and whether each adds to profit (1) or cuts it (-1).

    None means that the lines do not lead from sales to profit before tax in every column. All lines are costs, except
    the one smallest set of them that has to be income for the statement to add up."""
    sold = [i for i in range(tax) if tags[i] & _SALES]
    before_tax = [line for line, row in zip(lines[:tax], tags, strict=False) if row & PRETAX]
    if not sold or not before_tax:
        return None
    total = max(sold, key=lambda i: (max(f["signed"] for f in lines[i][1].values()), i))
    pretax = before_tax[-1]
    periods = [period for period in pretax[1] if period in lines[total][1]]
    unit = min(10.0 ** (f["exponent"] - len(f["printed"].partition(".")[2])) for _, row in lines[total:tax] for f in row.values())  # fmt: skip

    def amounts(line: Line) -> list[float]:
        return [line[1][period]["signed"] if period in line[1] else 0.0 for period in periods]

    def near(one: list[float], other: list[float]) -> bool:
        return all(abs(a - b) <= 2 * unit for a, b in zip(one, other, strict=True))

    sales = amounts(lines[total])
    costs = _cost_lines(lines[total + 1 : lines.index(pretax)], sales, amounts, near)
    values = [amounts(line) for line in costs]
    gap = [profit - sale + sum(column) for profit, sale, *column in zip(amounts(pretax), sales, *values, strict=True)]
    sets = [
        [chosen for chosen in itertools.combinations(range(len(costs)), size)
         if near([2 * sum(values[i][c] for i in chosen) for c in range(len(periods))], gap)]
        for size in range(min(6, len(costs)) + 1)
    ]  # fmt: skip
    income = next(filter(None, sets), [])
    if len(periods) < 2 or not costs or len(income) != 1:
        return None  # one column can add up by chance
    signed = [(line, 1 if i in income[0] else -1) for i, line in enumerate(costs)]
    signed = [(line, sign) for line, sign in signed if not near(amounts(line), [0.0] * len(periods))]
    interest = [line for line, sign in signed if sign < 0 and _INTEREST.search(line[0])]
    if len(interest) > 1:
        return {}  # interest printed twice as a cost: lending is part of the business
    parts = [(line, 1) for line in lines[:total] if _NON_OPERATING.search(line[0])]  # inside total revenue
    below = parts + [
        (line, sign) for line, sign in signed if _INTEREST.search(line[0]) or _NON_OPERATING.search(line[0])
    ]
    gains = [
        line for line, sign in signed if sign > 0 and (line, sign) not in below and re.search("gain", line[0], re.I)
    ]
    return {
        period: [(pretax, 1), *((line, sign) for line, sign in below if period in line[1])]
        for period, sale, *found in zip(periods, sales, *map(amounts, gains), strict=True)
        if below and max(found, default=0) <= GAIN_LIMIT * sale
    }


def read(filing: meaning.InlineFiling, lender: bool = False) -> dict[str, Any] | None:
    """Say whether the income statement prints operating profit and, if not, work it out for each period.

    None means that no statement could be read. A lender's operating profit is not worked out."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    found = False
    for lines, tags, tax in _statements(filing):
        if any("us-gaap:OperatingIncomeLoss" in row or _PRINTED.search(line[0]) for line, row in zip(lines, tags, strict=True)):  # fmt: skip
            return {"printed": True, "rows": []}
        periods = _below(lines, tags, tax)
        found |= periods is not None
        for (start, end), below in (periods or {}).items():
            facts = [dict(line[1][start, end], label=line[0], sign=sign) for line, sign in below]
            value = facts[0]["signed"] - sum(f["sign"] * f["signed"] for f in facts[1:])
            formula = BASE + "".join(f" {'less' if f['sign'] > 0 else 'plus'} {f['label']}" for f in facts[1:])
            rows.setdefault((start, end), dict(start=start, end=end, val=value, statement_lines=facts, formula=formula,
                                               unit=facts[0]["unit"]))  # fmt: skip
    return {"printed": False, "rows": [] if lender else list(rows.values())} if found else None


def lines_left_out(formula: str, authorities: list[dict[str, Any]]) -> list[tuple[str, float]] | None:
    """Read back what each named line of a worked-out profit adds to profit before tax, or None if the words differ."""
    rest, found = formula.removeprefix(BASE), []
    for authority in authorities[1:]:
        label = authority["passage"].partition(" | ")[0]
        sign = 1 if rest.startswith(f" less {label}") else -1 if rest.startswith(f" plus {label}") else 0
        if not sign:
            return None
        rest = rest[len(label) + 6 :]
        found.append((label, sign * authority["value"]))
    return found if formula.startswith(BASE) and not rest else None


def unexplained(row: dict[str, Any]) -> float:
    """Return what lines called only "other" add to profit before tax. Such a line can hold operating costs."""
    derivation = row.get("derivation") or {"formula": "", "figures": []}
    lines = lines_left_out(derivation["formula"], [leaf["authority"] for leaf in derivation["figures"]])
    return sum(amount for label, amount in lines or [] if _CATCH_ALL.search(label))
