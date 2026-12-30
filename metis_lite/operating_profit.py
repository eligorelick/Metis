"""Operating profit worked out from an income statement that prints no such line."""

import itertools
import re
from collections.abc import Iterator
from typing import Any

from . import meaning, xbrl_facts
from .filing_types import FILING_CONCEPTS

BASE = "income before income taxes"
LENDS = ", with interest also earned as sales"  # ends the formula when interest paid can be an operating cost
PRINTED_PRETAX = "the line printed before income taxes, which the filing tags as something else"
GAIN_LIMIT = 0.02  # a gain above this share of sales, not known to be non-operating, leaves operating profit unsettled
_SPLIT_LINES = {"srt:ProductOrServiceAxis"}  # goods and services printed as separate lines of one statement
_WORDS = ("interest", "non_operating", "total", "catch_all", "operating_profit", "before_tax")
_INTEREST, _NON_OPERATING, _TOTAL, _CATCH_ALL, _PRINTED, _BEFORE_TAX = (
    re.compile(FILING_CONCEPTS["patterns"][name + "_line"], re.I) for name in _WORDS
)
_SALES, _PRETAX = (
    {tag if ":" in tag else "us-gaap:" + tag for tag in xbrl_facts.TAGS[metric]}
    for metric in ("revenue", "pretax_income")
)

Period = tuple[str, str]
Line = tuple[str, dict[Period, dict[str, Any]]]  # the printed label, and one fact for each period


def is_pretax(tags: set[str], label: str) -> bool:
    """Know profit before tax by its tag, or by its printed label when the company tags the line as something else."""
    return bool(tags & _PRETAX or _BEFORE_TAX.search(label))


def _amounts(line: Line, periods: list[Period]) -> list[float]:
    return [line[1][period]["signed"] if period in line[1] else 0.0 for period in periods]


def _near(one: list[float], other: list[float], unit: float) -> bool:
    return all(abs(a - b) <= 2 * unit for a, b in zip(one, other, strict=True))


def _statements(filing: meaning.InlineFiling) -> Iterator[tuple[list[Line], list[set[str]], int]]:
    """Yield the lines and tags of each table that leads to income tax and net income, and where the tax stands."""
    flows = (f for f in filing.facts if f["period_start"] and set(f["dimensions"]) <= _SPLIT_LINES)
    facts = meaning.fact_index(f for f in flows if re.fullmatch("[A-Z]{3}", f["unit"]))
    for table in meaning.table_rows(filing.root):
        lines: list[Line] = []
        for tr in table:
            amounts: dict[Period, dict[str, Any]] = {}
            for f in meaning.row_facts(tr, facts):
                amounts.setdefault((f["period_start"], f["period_end"]), f)
            if amounts:
                words = (meaning.cell_text(cell).replace("|", "/") for cell in tr)
                lines.append((next(filter(None, words), ""), amounts))
        tags = [{f["definition"] for f in amounts.values() if not f["dimensions"]} for _, amounts in lines]
        tax = next((i for i, row in enumerate(tags) if any("IncomeTaxExpenseBenefit" in tag for tag in row)), 0)
        if tax and any(row & {"us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss"} for row in tags[tax:]):
            yield lines, tags, tax


def _cost_lines(middle: list[Line], sales: list[float], periods: list[Period], unit: float) -> list[Line]:
    """Leave out the subtotals: lines that repeat a sum of the lines above them, and lines named a total or nothing."""
    kept: list[Line] = []
    for line in middle:
        value, above = _amounts(line, periods), [_amounts(k, periods) for k in kept]
        sums = [[sum(column) for column in zip(*above[i:], strict=True)] for i in range(len(above) - 1)]
        left = [total - sum(column) for total, *column in zip(sales, *above, strict=True)]
        subtotal = any(_near(value, one, unit) for one in [*sums, *([left] if above else [])])
        if any(value) and not subtotal and not (len(kept) > 1 and _TOTAL.search(line[0])):
            kept.append(line)
    return kept


def _below(lines: list[Line], tags: list[set[str]], tax: int) -> dict[Period, list[tuple[Line, int]]] | None:
    """Return, for each period, the lines that are not operating and whether each adds to profit (1) or cuts it (-1).

    A zero marks interest earned as sales, which stays in.
    None means that the lines do not lead from sales to profit before tax in every column. All lines are costs, except
    the one smallest set of them that has to be income for the statement to add up."""
    sold = [i for i in range(tax) if tags[i] & _SALES]
    before_tax = [line for line, row in zip(lines[:tax], tags, strict=False) if is_pretax(row, line[0])]
    if not sold or not before_tax:
        return None
    total = max(sold, key=lambda i: (max(f["signed"] for f in lines[i][1].values()), i))
    pretax = before_tax[-1]
    periods = [period for period in pretax[1] if period in lines[total][1]]
    unit = min(meaning.last_digit(f) for _, row in lines[total:tax] for f in row.values())
    sales = _amounts(lines[total], periods)
    middle = lines[total + 1 : lines.index(pretax)]
    costs = _cost_lines(middle, sales, periods, unit)
    values = [_amounts(line, periods) for line in costs]
    profit = _amounts(pretax, periods)
    gap = [after - sale + sum(column) for after, sale, *column in zip(profit, sales, *values, strict=True)]
    sets = [
        [chosen for chosen in itertools.combinations(range(len(costs)), size)
         if _near([2 * sum(values[i][c] for i in chosen) for c in range(len(periods))], gap, unit)]
        for size in range(min(6, len(costs)) + 1)
    ]  # fmt: skip
    income = next(filter(None, sets), [])
    if len(periods) < 2 or not costs or len(income) != 1:
        return None  # one column can add up by chance
    signed = [(line, 1 if i in income[0] else -1) for i, line in enumerate(costs)
              if not _near(values[i], [0.0] * len(periods), unit)]  # fmt: skip
    if sum(sign < 0 and bool(_INTEREST.search(line[0])) for line, sign in signed) > 1:
        return {}  # interest printed twice as a cost: lending is part of the business
    named = [line for line in middle if _INTEREST.search(line[0]) and "before" not in line[0].lower()]
    if named and not any(line in costs for line in named):
        return {}  # only a subtotal is called interest, so the lines that hold it are not known
    below = [(line, 1) for line in lines[:total] if _NON_OPERATING.search(line[0])]  # inside total revenue
    below += [(line, sign) for line, sign in signed if _INTEREST.search(line[0]) or _NON_OPERATING.search(line[0])]
    below += [(line, 0) for line in lines[:total] if below and _INTEREST.search(line[0]) and (line, 1) not in below]
    gains = [[sign * n for n in _amounts(line, periods)] for line, sign in [*((line, 1) for line in lines[:total]), *signed]
             if (line, sign) not in below and re.search("gain|fair value", line[0], re.I)]  # fmt: skip
    return {
        period: [(pretax, 1), *((line, sign) for line, sign in below if period in line[1])]
        for period, sale, *found in zip(periods, sales, *gains, strict=True)
        if below and max(found, default=0) <= GAIN_LIMIT * sale
    }


def read(filing: meaning.InlineFiling, lender: bool = False) -> dict[str, Any] | None:
    """Say whether the income statement prints operating profit and, if not, work it out for each period.

    None means that no statement could be read. A lender's operating profit is not worked out."""
    rows: dict[Period, dict[str, Any]] = {}
    found = False
    for lines, tags, tax in _statements(filing):
        if not found and any("us-gaap:OperatingIncomeLoss" in row or _PRINTED.search(line[0]) for line, row in zip(lines, tags, strict=True)):  # fmt: skip
            return {"printed": True, "rows": []}
        periods = _below(lines, tags, tax)
        found |= periods is not None
        for (start, end), below in (periods or {}).items():
            facts = [dict(line[1][start, end], label=line[0], sign=sign) for line, sign in below if sign]
            value = facts[0]["signed"] - sum(f["sign"] * f["signed"] for f in facts[1:])
            formula = BASE + "".join(f" {'less' if f['sign'] > 0 else 'plus'} {f['label']}" for f in facts[1:])
            formula += LENDS * (len(facts) < len(below))
            rows.setdefault((start, end), dict(tag=xbrl_facts.DERIVED, start=start, end=end, val=value,
                                               statement_lines=facts, formula=formula, unit=facts[0]["unit"]))  # fmt: skip
    return {"printed": False, "rows": [] if lender else list(rows.values())} if found else None


def pretax(filing: meaning.InlineFiling) -> list[dict[str, Any]]:
    """Read profit before tax from its printed line when the company tags that line as something else.

    The line less the tax has to give a profit printed below it, within the rounding of those lines."""
    rows: dict[Period, dict[str, Any]] = {}
    statements = list(_statements(filing))
    if any(row & _PRETAX for _, tags, _ in statements for row in tags):
        return []
    for lines, _, tax in statements:
        printed = [line for line in lines[:tax] if _BEFORE_TAX.search(line[0])]
        for period, fact in printed[-1][1].items() if printed else ():
            after = [line[1][period]["signed"] for line in lines[tax:] if period in line[1]]
            if fact["dimensions"] or period not in lines[tax][1]:
                continue
            if not any(_near([fact["signed"] - after[0]], [left], meaning.last_digit(fact)) for left in after[1:]):
                continue
            rows.setdefault(period, dict(tag=xbrl_facts.WORKED_OUT["pretax_income"], start=period[0], end=period[1],
                                         val=fact["signed"], unit=fact["unit"], formula=PRINTED_PRETAX,
                                         statement_lines=[dict(fact, label=printed[-1][0])]))  # fmt: skip
    return list(rows.values())


def lines_left_out(formula: str, authorities: list[dict[str, Any]]) -> list[tuple[str, float]] | None:
    """Read back what each named line of a worked-out profit adds to profit before tax, or None if the words differ."""
    rest, found = formula.removeprefix(BASE).removesuffix(LENDS), []
    for authority in authorities[1:]:
        label = authority["passage"].partition(" | ")[0]
        sign = 1 if rest.startswith(f" less {label}") else -1 if rest.startswith(f" plus {label}") else 0
        if not sign:
            return None
        rest = rest[len(label) + 6 :]
        found.append((label, sign * authority["value"]))
    return found if formula.startswith(BASE) and not rest else None


def unexplained(row: dict[str, Any]) -> float:
    """Return what lines that can hold operating costs add to profit before tax: any called only "other", and
    interest paid by a company that earns interest as sales."""
    derivation = row.get("derivation") or {"formula": "", "figures": []}
    lines = lines_left_out(derivation["formula"], [leaf["authority"] for leaf in derivation["figures"]]) or []
    lends = derivation["formula"].endswith(LENDS)
    return sum(n for label, n in lines if _CATCH_ALL.search(label) or (lends and n < 0 and _INTEREST.search(label)))
