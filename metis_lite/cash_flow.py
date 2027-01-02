"""Depreciation and the change in operating capital, read from a filed cash flow statement that adds up."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from typing import Any

from . import meaning
from .xbrl_facts import TAGS, WORKED_OUT

DEPRECIATION, CAPITAL = "depreciation_amortization", "working_capital_investment"
_CASH = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
_TOTALS = (_CASH + "ContinuingOperations", _CASH)  # discontinued operations stay out where the filing separates them
_HEADING = re.compile(r"^(?!.*\bfair value\b)(?:.*\bchanges? in\b|working capital\b)", re.I)
_SUBTOTAL = re.compile(r"\btotal\b|adjust|net cash|\bchanges? in\b", re.I)
_CHANGE = re.compile(r"IncreaseDecrease", re.I)
_NOT_CAPITAL = re.compile(r"Deferred(?:Income)?Tax|DiscontinuedOperation", re.I)
_DEPRECIATION = re.compile(r"Depreciation|AmortizationOf\w*IntangibleAssets|IntangibleAssetsAmortization|:AdjustmentForAmortization")  # fmt: skip
_FIRST_CHOICE = "us-gaap:" + TAGS[DEPRECIATION][0]  # no other filed row replaces an amount with this tag
_DEPRECIATION_LABEL = re.compile(r"^depreciation(?: expense| and amortization| of property\b.*)?$|\bamortization (?:expense )?of (?:(?:acquired|other|purchased) )?intangible", re.I)  # fmt: skip
# A line that also holds impairments, or is about investments or things rented out, whose purchases stand apart.
_MIXED = re.compile(r"impairment|lease|unrealized|vehicle", re.I)
# A lease, commission or bad-debt cost is in operating profit already, so it offsets its share of the changes.
_LEASE_COST = re.compile(r":(?:OperatingLeaseRightOfUseAssetAmortizationExpense|OperatingLease(?:Cost|Expense))$")
_OTHER_COST = re.compile(r":(?:CapitalizedContractCostAmortization|AmortizationOfDeferredSalesCommissions)$")
_BAD_DEBT = "us-gaap:ProvisionForDoubtfulAccounts"
_LEASE_PAYMENT = re.compile(r"\blease payments?\b", re.I)
OTHER_SHARE = 0.25  # lines under the heading that are not tagged as changes can be this share of those that are

Period = tuple[str, str]
Fact = dict[str, Any]
Line = tuple[int, str, Fact]  # the row number, the printed label, and the amount with its printed sign


def _row(row: ET.Element, facts: Mapping[meaning.FactKey, Fact]) -> tuple[str, dict[Period, Fact]]:
    """Return a row's label and its amount for each period. Brackets mean paid out. A row of dashes has no label."""
    label, before, dashed = "", "", False
    amounts: dict[Period, Fact] = {}
    for cell in row:
        text = meaning.cell_text(cell)
        if not label and re.search(r"[A-Za-z]", text):
            label = text.replace("|", "/")
            continue  # an amount quoted inside the label is not the line's own
        for fact in meaning.row_facts(cell, facts):
            lead = text.partition(fact["printed"])[0]
            paid = re.search(r"[(\-–—−]\s*\$?\s*$", lead) or not lead and re.fullmatch(r"\$?\s*\(\s*\$?", before)
            signed = -abs(fact["signed"]) if paid else abs(fact["signed"])
            amounts.setdefault((fact["period_start"], fact["period_end"]), dict(fact, label=label, signed=signed))
        before = text
        dashed = dashed or text.strip("$ ") in {"-", "–", "—"}
    return "" if dashed and not amounts else label, amounts


def is_inflow(
    table: list[ET.Element], facts: dict[meaning.FactKey, Fact], bounds: tuple[int | None, int, int | None], item: Fact
) -> bool:
    """Require a sign reversal on the same line and an exact tie to the investing subtotal."""
    start, index, stop = bounds
    if start is None or stop is None or not start < index < stop:
        return False
    period = item["period_start"], item["period_end"]
    amounts = _row(table[index], facts)[1]
    cell = amounts.get(period)
    if not cell or cell["column"] != item["column"] or cell["definition"] != item["definition"] or cell["signed"] <= 0:
        return False
    if not any(r["definition"] == item["definition"] and r["signed"] < 0 for r in amounts.values()):
        return False
    total = _row(table[stop], facts)[1].get(period)
    parts = [r["signed"] for tr in table[start + 1 : stop] if (r := _row(tr, facts)[1].get(period))]
    return bool(total and total["column"] == item["column"] and total["signed"] == sum(parts) and min(parts) < 0)


def _adds_up(lines: list[Line], total: float) -> list[Line] | None:
    """Return the lines from the opening profit down that add up to the total. The profit is among the first five."""
    unit = max((meaning.last_digit(f) for *_, f in lines), default=1.0)

    def near(amount: float, parts: list[Line]) -> bool:
        """Allow for the rounding of each printed line."""
        return abs(amount - sum(f["signed"] for *_, f in parts)) <= unit * (1 + len(parts) / 4)

    details: list[Line] = []
    for line in lines:  # leave out a subtotal, which repeats the lines just above it
        repeats = any(near(line[2]["signed"], details[i:]) for i in range(len(details) - 1))
        if not (repeats and _SUBTOTAL.search(line[1])):
            details.append(line)
    candidates = (found[i:] for found in (lines, details) for i in range(min(5, len(found) - 3)))
    return next((part for part in candidates if near(total, part)), None)


def _capital(lines: list[Line], heading: int | None) -> list[Line]:
    """Return the changes in operating capital, with the costs that offset payments among them.

    They stand under the "Changes in" heading. A statement without one is read by its tags, and by the words
    "change in" on any other line among those."""
    under = [
        line
        for line in lines
        if (heading is None or line[0] > heading) and not _NOT_CAPITAL.search(line[2]["definition"])
    ]
    changes = [line for line in under if _CHANGE.search(line[2]["definition"])]
    receivables = any("receivable" in (label + fact["definition"]).lower() for _, label, fact in changes)
    costs = [line for line in lines if _OTHER_COST.search(line[2]["definition"])
             or receivables and line[2]["definition"] == _BAD_DEBT]  # fmt: skip
    leases = [line for line in lines if _LEASE_COST.search(line[2]["definition"])]
    others = [line for line in under if line not in [*changes, *costs, *leases]]
    if heading is None:
        others = [x for x in others if changes and changes[0][0] < x[0] < changes[-1][0] and _HEADING.search(x[1])]
    if sum(abs(f["signed"]) for *_, f in others) > OTHER_SHARE * sum(abs(f["signed"]) for *_, f in changes):
        return []
    counted = [*changes, *others]
    if any(_LEASE_PAYMENT.search(line[1]) for line in lines if line not in counted):
        leases = []  # the payment is printed apart from the changes, so none of them holds it
    return sorted([*counted, *costs, *leases], key=lambda line: line[0]) if changes else []


def _depreciation(lines: list[Line]) -> list[Line]:
    """Return every depreciation and amortization line, or none when one holds more than that or is filed as such."""
    named = (x for x in lines if _DEPRECIATION.search(x[2]["definition"]) or _DEPRECIATION_LABEL.search(x[1]))
    found = [line for line in named if line[2]["signed"] > 0]
    if any(_MIXED.search(line[1] + line[2]["definition"]) for line in found):
        return []
    if len(found) == 1 and not found[0][2]["dimensions"]:
        _, label, fact = found[0]
        only_depreciation = fact["definition"] == "us-gaap:Depreciation" and "amorti" not in label.lower()
        if only_depreciation or "excluding amortization" in label.lower() or fact["definition"] == _FIRST_CHOICE:
            return []  # the filed row is used; amortization in a note is checked where that row is read
    return found


def formula(metric: str, labels: Iterable[str]) -> str:
    """Say how the named statement lines give the figure."""
    total = "the sum" if metric == DEPRECIATION else "the sum, with its sign reversed,"
    return f"{total} of the cash flow lines " + "; ".join(labels)


def read(filing: meaning.InlineFiling) -> list[dict[str, Any]]:
    """Work out both figures for each period whose printed lines add up to the filed operating cash flow."""
    facts = meaning.fact_index(f for f in filing.facts if f["period_start"] and re.fullmatch("[A-Z]{3}", f["unit"]))
    rows: list[dict[str, Any]] = []
    read_periods: set[Period] = set()
    for table in meaning.table_rows(filing.root):
        if not any(node.get("name") in _TOTALS for tr in table for node in tr.iterfind(".//{*}nonFraction")):
            continue
        printed = [_row(tr, facts) for tr in table]
        ends = [(_TOTALS.index(f["definition"]), i, period) for i, (_, amounts) in enumerate(printed)
                for period, f in amounts.items() if f["definition"] in _TOTALS and not f["dimensions"]]  # fmt: skip
        for _, end, period in sorted(ends):
            lines = [(i, label, amounts[period]) for i, (label, amounts) in enumerate(printed[:end])
                     if period in amounts and amounts[period]["signed"]
                     and amounts[period]["definition"] not in _TOTALS]  # fmt: skip
            if period in read_periods or not (proven := _adds_up(lines, printed[end][1][period]["signed"])):
                continue
            read_periods.add(period)
            headings = [i for i in range(proven[0][0], end) if not printed[i][1] and _HEADING.search(printed[i][0])]
            for metric, sign, used in (
                (DEPRECIATION, 1, _depreciation(proven)),
                (CAPITAL, -1, _capital(proven, min(headings, default=None))),
            ):
                if used:
                    rows.append(dict(
                        tag=WORKED_OUT[metric], start=period[0], end=period[1], unit=used[0][2]["unit"],
                        val=sign * sum(f["signed"] for *_, f in used), statement_lines=[f for *_, f in used],
                        formula=formula(metric, (label for _, label, _ in used)),
                    ))  # fmt: skip
    return rows
