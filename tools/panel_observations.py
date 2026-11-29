"""Supplemental statement observations used only for the frozen accuracy panel."""

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any

from metis_lite.filing_recovery import _measure, _text

CASH = "us-gaap:CashAndCashEquivalentsAtCarryingValue"
ASSETS = "us-gaap:Assets"
CURRENT_ASSETS = "us-gaap:AssetsCurrent"


def _balance(table: list[ET.Element], by_row: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    labels = [_text(row[0]).lower() if len(row) else "" for row in table]
    tags = [{r["definition"] for r in rows} for rows in by_row]
    if not ({ASSETS, "us-gaap:LiabilitiesAndStockholdersEquity"} <= set().union(*tags)):
        return []
    assets_end = next((i for i, names in enumerate(tags) if ASSETS in names), 0)
    current_end = next((i for i, names in enumerate(tags) if CURRENT_ASSETS in names), assets_end)
    invest = re.compile(
        r"^(?:short.term investments|(?:current )?marketable .*securit|short.term securities|temporary investments)"
    )
    current = [i for i, label in enumerate(labels[:current_end]) if invest.search(label)]
    by_date: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for i, rows in enumerate(by_row[:current_end]):
        for r in rows:
            if not r["period_start"]:
                by_date[r["period_end"]][i] = r
    out = []
    for at in by_date.values():
        cash = next((r for r in at.values() if r["definition"] == CASH), None)
        if not cash:
            continue
        parts = [cash, *(at[i] for i in current if i in at)]
        if len(parts) == 1 + len(current) and len({p["unit"] for p in parts}) == 1:
            out.append(_measure(parts, "current_liquid_assets", " + ".join(r["definition"] for r in parts)))
    return out


def _operating_lease_totals(by_row: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Use the dated maturity table when narrative and schedule use different precision."""
    total = "us-gaap:OperatingLeaseLiability"
    payments = "us-gaap:LesseeOperatingLeaseLiabilityPaymentsDue"
    interest = "us-gaap:LesseeOperatingLeaseLiabilityUndiscountedExcessAmount"
    contexts: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for group in by_row:
        for row in group:
            if not row["period_start"] and row["definition"] in (total, payments, interest):
                contexts[row["column"]][row["definition"]] = row
    return [
        _measure([at[total]], "operating_lease_total", total)
        for at in contexts.values()
        if {total, payments, interest} <= at.keys()
        and len({r["unit"] for r in at.values()}) == 1
        and at[total]["signed"] == at[payments]["signed"] - abs(at[interest]["signed"])
    ]


def panel_observations(table: list[ET.Element], by_row: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Return supplemental comparison rows from the same filed statement and dates as the report."""
    got = _balance(table, by_row) + _operating_lease_totals(by_row)
    table_tags = {x["definition"] for group in by_row for x in group}
    income_statement = (
        "us-gaap:EarningsPerShareDiluted" in table_tags
        and "us-gaap:IncomeTaxExpenseBenefit" in table_tags
        and "us-gaap:NetIncomeLoss" in table_tags
    )
    for row, group in zip(table, by_row, strict=True):
        if not len(row):
            continue
        label = _text(row[0]).lower()
        for r in group:
            tag = r["definition"].split(":")[-1]
            if income_statement and label in ("net income", "net income (loss)") and tag == "NetIncomeLoss":
                got.append(_measure([r], "statement_net_income", r["definition"]))
            if (
                income_statement
                and label in ("provision for income taxes", "income tax expense")
                and tag == "IncomeTaxExpenseBenefit"
            ):
                got.append(_measure([r], "statement_income_tax_expense", r["definition"]))
            if (
                tag == "WeightedAverageNumberOfDilutedSharesOutstanding"
                and r["decimals"] == "0"
                and ("diluted" in label and ("shares" in label or "denominator" in label or label == "diluted"))
            ):
                got.append(_measure([r], "diluted_shares", r["definition"]))
            if tag == "NonMarketableSecurities" and label == "non-marketable securities":
                got.append(_measure([r], "long_term_investments", r["definition"]))
    return got
