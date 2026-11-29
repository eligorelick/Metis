"""Filing authority for separately disclosed industrial and captive-finance balances."""

import re
from datetime import date
from typing import Any

SCOPE = "captive_finance_scope"
DEBT = "industrial_external_debt"
LIQUIDITY = "industrial_available_liquidity"
ASSETS = "industrial_assets_after_eliminations"

COLUMNS = r"^Consolidated \| ([^|\n]+) \| ([^|\n]+) \| Consolidating Adjustments$"
AMOUNT = r"(?:\d[\d,]*|\(\d[\d,]*\)|—)"


def _cells(table: str, label: str, count: int) -> list[int]:
    rows = re.findall(rf"^{re.escape(label)} \| (.+)$", table, re.M)
    if len(rows) != 1:
        raise ValueError(label)
    cells = [cell.strip().lstrip("$ ") for cell in rows[0].split(" | ")][:count]
    if len(cells) != count or any(not re.fullmatch(AMOUNT, cell) for cell in cells):
        raise ValueError(label)
    return [int(cell.replace("—", "0").replace(",", "").replace("(", "-").rstrip(")")) for cell in cells]


def _material(segment: float, total: float) -> bool:
    return total > 0 and 5 * segment >= total


def _external_debt(
    primary: str, supplemental: str, industrial: str, finance: str, columns: str
) -> tuple[int, int, list[str]] | None:
    industrial_debt = finance_debt = 0
    debt_passages = []
    for label in (
        "Short-term borrowings",
        "Long-term debt due within one year",
        "Long-term debt due after one year",
    ):
        block = re.search(rf"^{label}:\n((?:(?:{columns}) \| [^\n]+\n)+)", primary, re.M)
        if not block:
            return None
        external = [_cells(block[1], name, 1)[0] if name + " | " in block[1] else 0 for name in (industrial, finance)]
        if min(external) < 0 or sum(external) != _cells(supplemental, label, 1)[0]:
            return None
        industrial_debt += external[0]
        finance_debt += external[1]
        debt_passages.append(block[0])
    return industrial_debt, finance_debt, debt_passages


def segment_scope(facts: list[dict[str, Any]], end: str) -> str:
    """Flag material, separately reported finance assets when industrial debt scope is unresolved."""
    totals: set[tuple[str, float]] = set()
    finance: set[tuple[str, float]] = set()
    for f in facts:
        if f["definition"] != "us-gaap:Assets" or f["period_start"] or f["period_end"] != end:
            continue
        dims = f["dimensions"]
        member = dims.get("us-gaap:StatementBusinessSegmentsAxis", "").split(":")[-1]
        if not dims:
            totals.add((f["unit"], f["signed"]))
        elif (
            len(dims) == 2
            and dims.get("srt:ConsolidationItemsAxis") == "us-gaap:OperatingSegmentsMember"
            and re.fullmatch(r"(?:Financial(?:Services|Products)|CaptiveFinance)SegmentMember", member)
        ):
            finance.add((f["unit"], f["signed"]))
    if len(totals) == len(finance) == 1:
        (unit, assets), (finance_unit, segment) = next(iter(totals)), next(iter(finance))
        if unit == finance_unit and _material(segment, assets):
            return f"Filed finance segment assets {segment:,.0f} {unit} and consolidated assets {assets:,.0f} {unit}."
    return ""


def disclosures(text: str, end: str) -> dict[str, tuple[float, str]]:
    """Accept a reconciled consolidating schedule with independently scoped external debt."""
    text = text.replace("\r\n", "\n")
    words = " ".join(text.split())
    scope = None
    for industrial, finance in dict.fromkeys(re.findall(COLUMNS, text, re.M)):
        i, f = re.escape(industrial), re.escape(finance)
        scope = re.search(
            rf"{i} [–—-] The company defines ([^.;]{{1,80}}?) as .{{1,160}}?excluding {f}\. "
            rf".{{1,350}}?{f} [–—-] The company defines {f} as .{{1,300}}?"
            rf"finance (?:and insurance )?subsidiaries\b.{{1,450}}?financing to customers and dealers"
            rf".{{1,300}}?Consolidating Adjustments [–—-] Elimination of transactions between {i} and {f}\.",
            words,
        )
        if scope:
            break
    if not scope:
        return {}

    result: dict[str, tuple[float, str]] = {SCOPE: (1, scope[0])}
    instant = date.fromisoformat(end)
    day = re.escape(f"{instant:%B} {instant.day}, {instant.year}")
    supplemental = re.search(
        rf"^Supplemental Data for Financial Position\nAt {day}\n"
        rf"(?:\(Unaudited\)\n)?\(Millions of dollars\)\nSupplemental Consolidating Data\n"
        rf"Consolidated \| {i} \| {f} \| Consolidating Adjustments\n"
        r"(Assets\n[\s\S]+?^Total liabilities \| [^\n]+)",
        text,
        re.M,
    )
    primary = re.search(
        rf"^Consolidated Statement of Financial Position\n(?:\(Unaudited\)\n)?"
        rf"\(Dollars in millions\)\n{day} \| [^\n]+\n(Assets\n[\s\S]+?^Total liabilities \| [^\n]+)",
        text,
        re.M,
    )
    if not supplemental or not primary:
        return result

    try:
        positions = {
            label: _cells(supplemental[1], label, 4) for label in ("Cash and cash equivalents", "Total assets")
        }
        if any(
            parts[0] != _cells(primary[1], label, 1)[0] or sum(parts[1:]) != parts[0]
            for label, parts in positions.items()
        ):
            return result
        cash, assets = positions.values()
        if cash[3] != 0 or min(cash[:3]) < 0 or min(assets[:3]) <= 0 or not 0 < assets[0] - assets[2] <= assets[1]:
            return result

        debt = _external_debt(primary[1], supplemental[1], industrial, finance, f"{i}|{f}")
    except ValueError:
        return result
    if debt is None:
        return result
    industrial_debt, finance_debt, debt_passages = debt

    material = _material(assets[2], assets[0]) or _material(finance_debt, industrial_debt + finance_debt)
    asset_passage = next(line for line in supplemental[1].splitlines() if line.startswith("Total assets | "))
    position_passage = f"{supplemental[0].splitlines()[1]} | {industrial} | {finance} | {asset_passage}"
    debt_passage = " ".join(debt_passages)
    result[SCOPE] = (int(material), f"{scope[0]} {position_passage} {debt_passage}")
    if not material:
        return result

    label = rf"(?:{i}|{re.escape(scope[1])})"
    investments = re.search(
        rf"{label} invests in available-for-sale debt securities and bank time deposits that are considered highly "
        rf"liquid and are available for current operations\. These {label} securities were "
        rf"\$(\d+(?:\.\d+)?) (million|billion) as of {day}\b",
        words,
    )
    if not investments:
        return result
    cash_passage = next(
        line for line in supplemental[1].splitlines() if line.startswith("Cash and cash equivalents | ")
    )
    liquid = float(investments[1]) * (1000 if investments[2] == "billion" else 1)
    return {
        **result,
        DEBT: (industrial_debt * 1e6, f"{position_passage} {debt_passage}"),
        LIQUIDITY: ((cash[1] + liquid) * 1e6, f"{position_passage} {cash_passage} {investments[0]}"),
        ASSETS: ((assets[0] - assets[2]) * 1e6, position_passage),
    }
