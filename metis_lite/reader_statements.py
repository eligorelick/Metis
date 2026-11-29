"""Select the statement reader's fixed measurements and extract plain filing text."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

from . import figures, reader_inventory, xbrl_facts
from .scorecard_inputs import period_days

Row = dict[str, Any]
INSTANT = "balance_sheet_date"
FLOW = [metric for metric in xbrl_facts.FLOWS if metric != "diluted_common_income"] + [
    "consolidated_profit", "common_income", "operating_expenses", "statement_cash_interest",
]  # fmt: skip
BALANCE = sorted(
    (figures.BRIDGE_METRICS - {"cash_investments_total", "current_debt", "long_term_debt_total", "short_borrowings"})
    | {"total_assets", "total_liabilities", "consolidated_equity", "minority_interest",
       "finance_lease_total", "operating_lease_total"}
)  # fmt: skip
BANK_FLOW = [metric for metric in xbrl_facts.FLOWS_BANK if metric not in FLOW and metric != "common_stock_issuance"] + [
    "net_chargeoffs",
    "common_cash_dividends_declared",
]
BANK_BALANCE = ("gross_loans", "total_deposits", "cet1_ratio", "cet1_minimum")
DISPOSALS = "asset_disposal_proceeds"
CASH_FLOW = {
    "operating_cash_flow", "capital_expenditures", "dividends_paid", "share_repurchases", "statement_cash_interest", DISPOSALS,
}  # fmt: skip
COMPONENTS = {
    "capital_expenditures": "Each investing cash-flow row purchasing or adding productive assets, including PP&E, "
    "revenue equipment, rental fleet and capitalized software. Use gross purchases whenever shown. Use a filed net "
    "purchase line only when the filing provides no separate purchase and disposal lines for those assets.",
    DISPOSALS: "Each investing cash-flow row for proceeds from productive-asset sales or dispositions.",
}
LABELS = {
    **figures.METRICS,
    "total_liabilities": "Total liabilities, excluding equity",
    "consolidated_equity": "Consolidated total equity including noncontrolling equity",
    "total_equity": "Total stockholders' equity attributable to the parent",
    "current_borrowings": "All current carrying borrowings including current maturities",
    "long_term_debt": "Noncurrent carrying borrowings excluding current maturities",
    "net_chargeoffs": "Net loan charge-offs",
    "common_cash_dividends_declared": "Common cash dividends declared",
    "gross_loans": "Total loans before allowance for credit losses",
    "cet1_ratio": "Binding CET1 capital ratio",
    "cet1_minimum": "Binding minimum CET1 ratio, including all buffers",
    "net_income": "Net income attributable to the parent",
    "operating_expenses": "Total operating expenses below gross profit",
    "interest_expense": "Gross interest expense on borrowings before interest income. Use the gross note row if net on the face.",
    DISPOSALS: "Proceeds from disposals of productive assets",
}
_STATEMENT = re.compile(
    r"^(?:(?:unaudited|condensed|consolidated|combined|interim|comparative|the)\s+)*"
    r"(?:balance sheets?|statements? of (?:financial position|operations|income|earnings|cash flows?|"
    r"equity|changes in equity|stockholders|shareholders|comprehensive))\b",
    re.I,
)
_NOTE = re.compile(
    r"^(?:notes to .*financial statements|note\s+\d{1,2}[a-z]?\b|\(?\d{1,2}[a-z]?\)?[.:-]?\s*[A-Z])", re.I
)
_DEBT = re.compile(
    r"\b(?:debt|borrowings|financing arrangements|credit facilit(?:y|ies)|leases?|interest expense|segment information)\b",
    re.I,
)
_BANK = re.compile(
    r"\b(?:regulatory capital|capital adequacy|capital ratios?|credit quality|loans?|charge.offs)\b", re.I
)
_STOP = re.compile(r"^(?:part (?:ii|iii|iv)\b|item [27]\.? management|signatures)", re.I)
_PERIOD_TAGS = {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "NetIncomeLoss", "ProfitLoss", "EarningsPerShareDiluted", "NetCashProvidedByUsedInOperatingActivities"}  # fmt: skip


def sections(content: str, bank: bool) -> list[str]:
    """Reuse statement and note headings and preserve each table as readable filing rows."""
    lines = content.splitlines()
    boundaries = [(0, True, False)]
    table_start = None
    for index, line in enumerate(lines):
        if line in {"[table]", "[/table]"}:
            table_start = index if line == "[table]" else None
            continue
        cells = [cell.strip() for cell in line.split("|") if cell.strip()]
        if len(cells) != 1 or len(title := cells[0]) > 145 or title.endswith("."):
            continue
        statement = _STATEMENT.match(title)
        if table_start is not None:
            if statement and table_start >= boundaries[-1][0]:
                boundaries.append((table_start, True, True))
            continue
        note = _NOTE.match(title)
        wanted = bool(_DEBT.search(title.lstrip("0123456789")) or (bank and _BANK.search(title)))
        if statement or (wanted and (_DEBT.fullmatch(title) or (bank and _BANK.fullmatch(title)))):
            boundaries.append((index, True, bool(statement)))
        elif (
            (note and "continued" not in title.casefold())
            or _STOP.match(title)
            or title.casefold() == "table of contents"
        ):
            boundaries.append((index, bool(note and wanted), False))
    output = []
    for (start, kept, is_statement), (end, _, _) in zip(
        boundaries, [*boundaries[1:], (len(lines), False, False)], strict=True
    ):
        excerpt = lines[start : min(end, 120) if start == 0 else end]
        if kept and excerpt and (not is_statement or "[table]" in excerpt):
            output.append("\n".join(line for line in excerpt if line.strip()))
    return output


def _contexts(source: Row) -> Iterator[Row]:
    for key, context in source.get("cell_contexts", {}).items():
        for row in context:
            if not row["dimensions"] and figures.cik(row["cik"]) == figures.cik(source["cik"]):
                yield {**row, "line": int(key.partition(":")[0])}


def _starts(source: Row, snapshot: Row, tags: set[str] = _PERIOD_TAGS) -> Counter[tuple[str, str]]:
    return Counter(
        (row["start"], row["end"])
        for row in [*snapshot.get("rows", []), *_contexts(source)]
        if row.get("start") and row["tag"].split(":")[-1] in tags
    )


def _windows(source: Row, snapshot: Row, years: list[str], latest: bool) -> list[tuple[str, str, str]]:
    starts = _starts(source, snapshot)
    end = source["period"]
    if source["form"] not in reader_inventory._ANNUAL:
        cash_periods = _starts(source, snapshot, {"NetCashProvidedByUsedInOperatingActivities"})
        windows = [(INSTANT, "", end)]
        fiscal = max((day for day in years if day < end), default="")
        prior = (dt.date.fromisoformat(end) - dt.timedelta(days=365)).isoformat()
        comparable = {date for _, date in starts if abs(period_days(prior, date) - 1) <= 7}
        for day in [end, *sorted(comparable)]:
            selected: dict[str, tuple[int, str]] = {}
            for (start, date), count in starts.items():
                if day != date or not 65 <= (duration := period_days(start, date)) < 350:
                    continue
                kind = "quarter" if duration <= 105 else "year_to_date"
                selected[kind] = max(selected.get(kind, (0, "")), (count, start))
            if not selected and day == end and fiscal and 65 <= period_days(fiscal, end) - 1 <= 105:
                selected["quarter"] = (0, (dt.date.fromisoformat(fiscal) + dt.timedelta(days=1)).isoformat())
            if "quarter" in selected and "year_to_date" not in selected:
                count, start = selected["quarter"]
                if (start, day) in cash_periods or (fiscal and period_days(fiscal, start) == 2):
                    selected["year_to_date"] = count, start
            windows.extend((kind, start, day) for kind, (_, start) in selected.items())
        return windows
    windows = []
    for index, day in enumerate(years[:4]):
        if (latest and index <= 1) or (not latest and index >= 2 and day <= end):
            windows.append((INSTANT, "", day))
        if (latest and index > 2) or (not latest and (index < 3 or day > end)):
            continue
        matching = [
            (count, start)
            for (start, date), count in starts.items()
            if date == day and 350 <= period_days(start, day) <= 380
        ]
        previous = years[index + 1] if index + 1 < len(years) else ""
        fallback = dt.date.fromisoformat(day) - dt.timedelta(days=364)
        if previous:
            fallback = dt.date.fromisoformat(previous) + dt.timedelta(days=1)
        start = max(matching, default=(0, fallback.isoformat()))[1]
        if 350 <= period_days(start, day) <= 380:
            windows.append(("fiscal_year", start, day))
    return windows


def _requests(source: Row, company: Row, snapshot: Row, years: list[str], latest: bool) -> Iterator[Row]:
    bank = company.get("playbook") == "banks"
    currency = company.get("reporting_currency") or snapshot.get("currency") or "USD"
    windows = _windows(source, snapshot, years, latest)
    for kind, start, end in windows:
        base, banking = (BALANCE, BANK_BALANCE) if kind == INSTANT else ([*FLOW, DISPOSALS], BANK_FLOW)
        for metric in [*base, *(banking if bank else ())]:
            if kind != "quarter" or metric not in CASH_FLOW:
                yield _request(company, metric, currency, kind, start, end)
    reported = {end for kind, _, end in windows if kind == INSTANT}
    cover = {
        row["end"]
        for row in _contexts(source)
        if row["tag"] == "dei:EntityCommonStockSharesOutstanding"
        and not row["start"]
        and source["period"] < row["end"] <= source["filed"]
    }
    for day in sorted(cover - reported):
        yield _request(company, "common_shares_outstanding", currency, INSTANT, "", day)


def _request(company: Row, metric: str, currency: str, kind: str, start: str, end: str) -> Row:
    return {
        "id": f"{metric}:{kind}:{end}",
        "metric": metric,
        "label": LABELS[metric],
        "period_type": kind,
        "start": start,
        "end": end,
        "unit": xbrl_facts.statement_unit(metric, currency),
        "cik": figures.cik(company["cik"]),
        **({"components": COMPONENTS[metric]} if metric in COMPONENTS else {}),
    }


def packets(company: Row, snapshot: Row, inventory: dict[str, Row]) -> Iterator[Row]:
    """Assign the fixed schema to selected available filings, with at most two packets per filing."""
    filings, years = reader_inventory.statement_vintages(list(inventory.values()))
    years = sorted(
        {*years, *(day for day in snapshot.get("fiscal_years", []) if day <= company["as_of"])}, reverse=True
    )
    bank = company.get("playbook") == "banks"
    assigned: set[str] = set()
    for access in filings:
        documents = [(sid, row) for sid, row in inventory.items() if row["accession"] == access]
        candidates = [(sid, source, sections(source["content"], bank)) for sid, source in documents]
        sid, source, excerpts = max(candidates, key=lambda item: sum(s.count("[table]") for s in item[2]))
        requests = [
            q for q in _requests(source, company, snapshot, years, access == filings[0]) if q["id"] not in assigned
        ]
        if not requests or not excerpts:
            continue
        assigned.update(q["id"] for q in requests)
        groups = [requests]
        if len(requests) > 85 or sum(map(len, excerpts)) > 130_000:
            groups = [list(group) for group in (requests[: len(requests) // 2], requests[len(requests) // 2 :])]
        for group in groups:
            yield {
                "source_id": sid,
                "form": source["form"],
                "filed": source["filed"],
                "filing_period": source["period"],
                "requests": group,
                "sections": excerpts,
            }
