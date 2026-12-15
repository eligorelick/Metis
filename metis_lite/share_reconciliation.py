"""Reconcile instant common shares and Section 12(b) securities from the same filing."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, NotRequired, TypedDict


class CommonListing(TypedDict):
    """The filed title and economic class attached to a listed symbol."""

    symbol: str
    title: str
    security_class: str
    exchange: NotRequired[str]
    class_member: NotRequired[str]


DECIMALS = re.compile(r"[+-]?[0-9]{1,2}")
ISSUED = "CommonStockSharesIssued"
TREASURY = "TreasuryStockCommonShares"
OUTSTANDING = "CommonStockSharesOutstanding"
SUBTRACTIONS = {TREASURY: "issued common shares less common treasury shares"}
EQUITY_AXIS = "us-gaap:StatementEquityComponentsAxis"
CLASS_AXIS = "us-gaap:StatementClassOfStockAxis"
_TREASURY_SCOPE = {EQUITY_AXIS: "us-gaap:TreasuryStockCommonMember"}
_HOLDERS = r"(?:partnerships?|subsidiar(?:y|ies)|consolidated entit(?:y|ies))"
_TREASURY_TREATMENT = r"(?:treated|considered|classified|accounted for) (?:as )?treasury (?:stock|shares)"
_HOLDER_TREASURY = re.compile(
    rf"\b(?:shares?|stock)\b[^.]{{0,240}}\b(?:{_HOLDERS}\b[^.]{{0,180}}\b{_TREASURY_TREATMENT}"
    rf"|{_TREASURY_TREATMENT}\b[^.]{{0,120}}\b(?:held|owned) by [^.]{{0,70}}\b{_HOLDERS})\b",
    re.I,
)


def class_name(member: str) -> str:
    """Canonicalize the SEC taxonomy's class A/B and generic common members."""
    name = member.split(":")[-1]
    letter = re.fullmatch(r"(?:Common)?Class([A-Z])(?:CommonStock)?Member", name)
    return letter[1] if letter else "common" if name == "CommonStockMember" else member


def consolidated_treasury(text: str) -> str:
    """Find filed treatment of shares attributable to consolidated holders as treasury."""
    hit = _HOLDER_TREASURY.search(" ".join(text.split()))
    return hit[0] if hit else ""


def with_treasury_treatment(
    rows: list[dict[str, Any]], sources: dict[str, Any], company: dict[str, Any]
) -> list[dict[str, Any]]:
    """Bind consolidated treasury treatment to its own eligible filing."""
    if not sources or not any(r["metric"] in {"common_shares_outstanding", "economic_common_shares"} for r in rows):
        return rows
    treasury = {}
    cik = str(company.get("cik", "")).lstrip("0")
    for source in sources.values():
        filed, accession = source.get("filed"), source.get("accession")
        if (
            source.get("rival")
            or source.get("reader_inventory")
            or not filed
            or filed > company.get("as_of", "")
            or not accession
            or accession in company.get("excluded_accessions", [])
            or source.get("kind") != "sec"
            or source.get("form", "").removesuffix("/A") not in {"10-K", "10-Q", "20-F", "40-F"}
            or f"/data/{cik}/{accession.replace('-', '')}/" not in source.get("url", "").lower()
        ):
            continue
        if treatment := consolidated_treasury(source.get("content", "")):
            treasury[accession] = treatment
    return [
        dict(r, consolidated_treasury=matched)
        if r["metric"] in {"common_shares_outstanding", "economic_common_shares"}
        and (matched := treasury.get((r.get("authority") or r).get("accession")))
        else r
        for r in rows
    ]


def common_listings(body: bytes | ET.Element) -> list[CommonListing]:
    """Pair cover trading symbols with directly tagged common-stock titles in the same context."""
    root = ET.fromstring(body) if isinstance(body, bytes) else body
    members = {}
    for node in root.iterfind(".//{*}context"):
        dims = list(node.iterfind(".//{*}explicitMember"))
        if len(dims) == 1 and dims[0].get("dimension") == CLASS_AXIS and dims[0].text:
            members[node.get("id")] = dims[0].text.strip()
    fields: dict[str, dict[str, str]] = {}
    for node in root.iterfind(".//{*}nonNumeric"):
        name, context = node.get("name"), node.get("contextRef")
        if context and name in {"dei:Security12bTitle", "dei:TradingSymbol", "dei:SecurityExchangeName"}:
            fields.setdefault(context, {})[name] = " ".join("".join(node.itertext()).split())
    result: list[CommonListing] = []
    for context, entry in fields.items():
        title = entry.get("dei:Security12bTitle", "")
        symbol = entry.get("dei:TradingSymbol", "")
        match = re.match(r"^(?:Class ([A-Z]) )?Common (?:Stock|Shares)\b", title, re.I)
        if match and symbol:
            listing: CommonListing = dict(
                symbol=symbol, title=title, security_class=match[1].upper() if match[1] else "common"
            )
            if member := members.get(context):
                listing["class_member"] = member
            if exchange := entry.get("dei:SecurityExchangeName"):
                listing["exchange"] = exchange
            result.append(listing)
    return result


def listing_match(symbol: str, classes: set[str], listings: list[CommonListing]) -> bool:
    """Match a filed common ticker to the denominator's proven economic classes."""
    matching = listed_classes(symbol, listings)
    return (
        len(matching) == 1
        and matching <= (classes or {"common"})
        and (bool(classes - {"common"}) or len({entry["symbol"] for entry in listings}) == 1)
    )


def listed_classes(symbol: str, listings: list[CommonListing]) -> set[str]:
    """Return the class labels filed for the requested common ticker."""
    matching = {entry["security_class"] for entry in listings if entry["symbol"].upper().replace(".", "-") == symbol}
    if not matching and (suffix := re.fullmatch(r"([A-Z]+)-([A-Z])", symbol)):
        root, letter = suffix.groups()
        matching = {entry["security_class"] for entry in listings
                    if entry["symbol"].upper() == root + letter and entry["security_class"] == letter}  # fmt: skip
    return matching


def _unique(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not rows or len({r["signed"] for r in rows}) != 1:
        return None
    return rows[0]


def _component(rows: list[dict[str, Any]], tag: str, *scopes: dict[str, str]) -> dict[str, Any] | None:
    for scope in scopes:
        matches = [r for r in rows if r["definition"] == "us-gaap:" + tag and r["dimensions"] == scope]
        if matches:
            return _unique(matches)
    return None


def net_common_parts(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return dated issued and treasury share facts with explicit scopes."""
    issued = _component(rows, ISSUED, {})
    treasury = _component(rows, TREASURY, {}, _TREASURY_SCOPE)
    if issued and treasury and 0 <= treasury["signed"] < issued["signed"]:
        return issued, treasury
    return None


def valid_net_authority(row: dict[str, Any], authorities: list[dict[str, Any]], tags: list[str], formula: Any) -> bool:
    """Check the component types, scopes and amounts of a dated net share derivation."""
    if len(tags) != 2 or tags[0] != ISSUED or tags[1] not in SUBTRACTIONS:
        return False
    issued, subtracted = authorities
    dimensions = subtracted.get("dimensions") or {}
    return (
        row.get("period_type") == "balance_sheet_date"
        and row.get("definition") == OUTSTANDING
        and formula == SUBTRACTIONS[tags[1]]
        and [a["metric"] for a in authorities] == [f"us-gaap:{tag}" for tag in tags]
        and all(a["unit"] == "shares" and not a["currency"] and not a.get("security_class") for a in authorities)
        and not issued.get("dimensions")
        and dimensions in ({}, _TREASURY_SCOPE)
        and 0 <= subtracted["value"] < issued["value"]
    )


def instant_outstanding(dated: list[dict[str, Any]], text: str, *, multi_class: bool) -> list[dict[str, Any]]:
    """Resolve competing statement presentations and recover explicitly dated net counts."""
    direct = [r for r in dated if r["definition"] == "us-gaap:" + OUTSTANDING]
    entity = [r for r in direct if not r["dimensions"]]
    equity = [r for r in direct if r["dimensions"] == {EQUITY_AXIS: "us-gaap:CommonStockMember"}]
    scoped = [r for r in direct if set(r["dimensions"]) == {CLASS_AXIS}]
    if multi_class:
        return entity + scoped
    if entity and not equity:
        return direct
    if equity and entity:
        issued = _component(dated, ISSUED, {})
        if issued:
            gross = issued["signed"]
            tolerance = rounding(issued)
            for other, candidate, explicitly_net in (
                (
                    entity,
                    equity,
                    "shares are net of treasury shares" in text.lower()
                    and all(re.match(r"Balances? (?:at|as of)\b", r["row_text"], re.I) for r in equity),
                ),
                (
                    equity,
                    entity + scoped,
                    all(re.search(r"\boutstanding\b", r["row_text"], re.I) for r in entity)
                    and any(r["signed"] != gross for r in entity),
                ),
            ):
                if explicitly_net and all(abs(r["signed"] - gross) <= rounding(r) + tolerance for r in other):
                    return candidate
        return direct
    if scoped or equity:
        return direct
    parts = net_common_parts(dated)
    if not parts:
        return direct
    issued, treasury = parts
    decimals = [r.get("decimals", "") for r in parts]
    precision = [int(d) for d in decimals if DECIMALS.fullmatch(str(d))]
    return [
        {
            **issued,
            "definition": "us-gaap:" + OUTSTANDING,
            "signed": issued["signed"] - treasury["signed"],
            "share_components": list(parts),
            "decimals": str(min(precision) - 1) if len(precision) == 2 else str(min(precision)) if precision else "INF",
        }
    ]


def rounding(row: dict[str, Any]) -> float:
    """Half a unit of the fact's last filed digit, or 0 when its precision is unknown."""
    decimals = str(row.get("decimals", ""))
    return 0.5 * 10 ** -int(decimals) if DECIMALS.fullmatch(decimals) else 0.0
