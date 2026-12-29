"""Recover carrying claims from the issuer's dated primary financial statements."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

from . import figures, filing_inputs, meaning, reader_inventory, scorecard_inputs, xbrl_facts
from .figures import Row
from .filing_inputs import cell_text as _text
from .filing_types import FILING_CONCEPTS, DatedFact, FilingSource, filed_figure, row_authority
from .meaning import InlineFiling
from .reference_data import bank_method
from .structured import _filled_figure

BASES = FILING_CONCEPTS["bases"]
_T = TypeVar("_T")
NONCURRENT_MARKETABLE_TAGS = {"AvailableForSaleSecuritiesDebtSecuritiesNoncurrent", "MarketableSecuritiesNoncurrent"}
_INVESTMENT_TAGS = set(FILING_CONCEPTS["investment_tags"])
_PREFERRED_TAGS = set(FILING_CONCEPTS["preferred_tags"])
_PREFERRED_LINE = re.compile(FILING_CONCEPTS["patterns"]["preferred_line"], re.I)


FilingInput = bytes | InlineFiling
FactIndex = dict[meaning.FactKey, DatedFact]
Statement = list[tuple[ET.Element, list[DatedFact]]]
Components = dict[str, list[DatedFact]]
_CARRYING_COMPONENTS = FILING_CONCEPTS["carrying_components"]
_DEBT_ROLES = {"maturity", "current_total", "noncurrent", "short"}
_OWED = ("current", "noncurrent")
_ASSET_SIDES = {"cash": ("assets", "current assets"), "investments": ("assets", "current assets"),
                "marketable_equity": ("current assets",), "marketable_debt": ("noncurrent assets",)}  # fmt: skip
_NOTED_STAKES = ("EquitySecuritiesWithoutReadilyDeterminableFairValueAmount", "EquityMethodInvestments")
_CAPTIONS = {name: re.compile(pattern) for name, pattern in FILING_CONCEPTS["face_captions"].items()}


def classify(label: str, tag: str, side: str = "") -> str | None:
    """Map a visible row label and local XBRL tag to a carrying component. The side of the sheet places other rows."""
    label = re.sub(r"\s*\([^)]*\)|\*", "", label.casefold()).strip()
    held_for_others = _CAPTIONS["held_for_others"].search(label)
    if role := _CARRYING_COMPONENTS.get(tag):
        operating = "lease liability" in label and not re.search(r"debt|finance|borrow", label)
        return None if operating or role == "cash" and held_for_others else role
    if tag == "EquitySecuritiesFvNi":
        return "marketable_equity" if label == "marketable equity securities" else None
    if tag in _INVESTMENT_TAGS | NONCURRENT_MARKETABLE_TAGS and not held_for_others:
        return "investments" if tag in _INVESTMENT_TAGS else "marketable_debt"
    if side == "current assets" and not held_for_others:
        return next((role for role in ("cash", "investments") if _CAPTIONS[role].fullmatch(label)), None)
    if side == "noncurrent assets":
        return "stakes" if _CAPTIONS["stakes"].search(label) and not _CAPTIONS["not_stakes"].search(label) else None
    borrowed = _ZERO_LINES[_DEBT].search(label) or "lease" not in label and _borrowing_tag(tag)
    if side in _OWED and borrowed and not _CAPTIONS["not_borrowed"].search(label):
        return "short" if side == "current" else "noncurrent"
    if side in _OWED and _CAPTIONS["owed_to_others"].search(label):
        return "owed_to_others"
    mandatory = tag.startswith("SharesSubjectToMandatoryRedemptionSettlementTermsAmount")
    redeemable = mandatory and re.search(r"\bredeemable non[ -]?controlling interests?\b", label)
    return (
        "redeemable_minority" if redeemable or tag == "RedeemableNoncontrollingInterestEquityCarryingAmount" else None
    )


def preferred_fact(label: str, tag: str) -> bool:
    """Recognize a parent preferred stock carrying row by label and filing tag."""
    return bool(_PREFERRED_LINE.match(label)) and tag in _PREFERRED_TAGS


def debt_parts(groups: dict[str, list[_T]]) -> list[_T]:
    """Return disjoint carrying lines, or an empty list when coverage is incomplete."""
    noncurrent, maturity = groups.get("noncurrent", []), groups.get("maturity", [])
    current = groups.get("current_total") or (maturity + groups.get("short", []) if maturity else [])
    return noncurrent + current if noncurrent and current else []


_COMBINED = "LongTermDebtAndCapitalLeaseObligations"
_SHORT_TAGS = (scorecard_inputs.BORROWING_TAGS.keys() | {"ShortTermBorrowings"}) - {_COMBINED, _COMBINED + "Current"}
_PLACEMENT = re.compile(r"us-gaap:FinanceLeaseLiability(Current|Noncurrent)StatementOfFinancialPositionExtensibleList")


def _lease_placements(filing: InlineFiling, cik: int) -> dict[str, set[tuple[str, str]]]:
    dated: dict[str, set[tuple[str, str]]] = defaultdict(set)
    dates = {
        ctx.attrib["id"]: day for ctx in filing.root.iterfind(".//{*}context")
        if ctx.findtext(".//{*}identifier", "").lstrip("0") == str(cik)
        and all(ctx.find(f".//{{*}}{t}") is None for t in ("segment", "scenario"))
        and (day := ctx.findtext("./{*}period/{*}instant"))
    }  # fmt: skip
    for node in filing.root.iterfind(".//{*}nonNumeric"):
        if (term := _PLACEMENT.fullmatch(node.get("name", ""))) and (end := dates.get(node.get("contextRef", ""))):
            dated[end].add((term[1], _text(node)))
    return dated


def _lease_note(filing: str) -> tuple[str, str] | None:
    filing = filing.lower()
    if note := re.search(r"finance leases are included in [^.]{0,210}long.term debt[^.]*", filing.replace("\n", " ")):
        return "within debt", note[0].capitalize()
    current = ("current maturities of finance lease liabilities", "finance lease obligations due within one year")
    noncurrent = ("finance lease liabilities, less current maturities", "long-term finance lease obligations")
    labels = {line.split("|", 1)[0].rstrip() for line in filing.splitlines() if "|" in line}
    if labels.intersection(current) and labels.intersection(noncurrent):
        return "outside debt", " / ".join(sorted(labels.intersection(current + noncurrent)))
    return None


def finance_lease_scope(debt: list[Row], leases: dict[str, Row], filing: str = "") -> tuple[str, list[str]]:
    """Resolve dated lease placement and return any additional amount inputs."""
    lines = [cells for row in debt if row["metric"] == "statement_debt" for line in row.get("context", "").splitlines()
             if len(cells := line.split(" | ", 3)) == 4]  # fmt: skip
    tagged = [(row.get("definition", row.get("authority", {}).get("basis", "")).split(":")[-1], row["value"])
              for row in debt if row["metric"] != "statement_debt"]  # fmt: skip
    tags = {line[1] for line in lines} | {tag for tag, _ in tagged}
    evidence = {tuple(p) for row in [*debt, *leases.values()] for p in row.get("lease_placement", [])}
    placement = {(term, value) for term, value in evidence if term in ("Current", "Noncurrent")}
    scopes = {scope for scope, _ in evidence - placement}
    if note := _lease_note(filing):
        scopes.add(note[0])
    if placement:
        targets = {re.split(r"[#:]", target)[-1] for _, value in placement for target in value.split() or [""]}
        carrying = tags | ({"LongTermDebtCurrent"} if "DebtCurrent" in tags else set())
        if {term for term, _ in placement} != {"Current", "Noncurrent"}:
            return "unknown", []
        if targets <= carrying:
            scopes.add("within debt")
        elif not targets & carrying and all(
            re.search(r"(?:Other|Accrued|Lease).*Liabilit", tag) and "Debt" not in tag for tag in targets
        ):
            scopes.add("outside debt")
        else:
            return "unknown", []
        return (scopes.pop() if len(scopes) == 1 else "unknown"), []
    current = leases.get("finance_lease_current", {})
    accession = current.get("authority", {}).get("accession")
    inputs = []
    if {_COMBINED, _COMBINED + "Current"} <= tags:
        scopes.add("within debt")
    elif accession and _COMBINED in tags and {r.get("authority", {}).get("accession") for r in debt} == {accession}:
        values = [float(line[2].split()[0]) for line in lines if line[1] == "DebtCurrent"]
        if values == [current["value"]]:
            scopes.add("within debt")
            inputs.append(current["id"])
    if scopes:
        return (scopes.pop(), inputs) if len(scopes) == 1 else ("unknown", [])
    separate = {"LongTermDebtNoncurrent", "LongTermDebtCurrent"} <= tags and not any(
        "Lease" in tag or tag == "DebtCurrent" for tag in tags
    )
    short = tagged and not lines and not any(value and tag not in _SHORT_TAGS for tag, value in tagged)
    return ("outside debt" if separate or short or (debt and not any(row["value"] for row in debt)) else "unknown"), []


def _row_text(row: ET.Element) -> str:
    return " | ".join(filter(None, map(_text, row)))


def _supplement_debt(facts: FactIndex, groups: dict[str, Components]) -> None:
    """Bind a missing current maturity to a note that repeats the face statement's noncurrent carrying debt."""
    for tag, role in FILING_CONCEPTS["debt_note_components"].items():
        peers = [f for f in facts.values() if f.tag == tag and not f.dimensions]
        for f in _one_per_date(peers):
            at = groups[f.date]
            face = at.get("noncurrent", []) + at.get("maturity", []) + at.get("short", [])
            if f.value and role in _DEBT_ROLES and any(_agrees([f], [r]) for r in face):
                continue  # The balance sheet already shows this amount under another caption.
            if role == "statement_debt" and (not re.match(r"total (?:borrowings|debt)", f.row, re.I)
                                               or f.value < sum(r.value for r in face)):  # fmt: skip
                continue
            totals = {t.value for t in facts.values() if t.date == f.date and not t.dimensions
                      and t.tag in {"LongTermDebt", "DebtInstrumentCarryingAmount", "LongTermDebtNoncurrent"}}  # fmt: skip
            if role == "maturity" and (not face or f.value and not totals & {face[0].value, face[0].value + f.value}):
                continue
            at.setdefault(role, [f])


def _noted_stakes(facts: FactIndex, at: Components, end: str) -> None:
    """Take a minimum from the notes when no line shows the stakes. One amount under two tags counts once."""
    held = {tag: {f.value: f for f in facts.values() if f.tag == tag and f.date == end and not f.dimensions}
            for tag in ("LongTermInvestments", *_NOTED_STAKES)}  # fmt: skip
    if not (at.get("stakes") or at.get("owed_to_others") or held.pop("LongTermInvestments")):
        found = {value: f for rows in held.values() if len(rows) == 1 for value, f in rows.items() if value > 0}
        at["stakes"] = list(found.values())


def _one_per_date(facts: list[DatedFact]) -> list[DatedFact]:
    groups: Components = defaultdict(list)
    for f in facts:
        groups[f.date].append(f)
    return [rows[0] for rows in groups.values() if len({r.value for r in rows}) == 1]


def _groups(statement: Statement) -> dict[str, Components]:
    by_date: dict[str, Components] = defaultdict(lambda: defaultdict(list))
    splits: dict[tuple[str, str], list[DatedFact]] = defaultdict(list)
    section = ""
    printed = {f.tag for _, row in statement for f in row if not f.dimensions}
    side = "current assets" if "AssetsCurrent" in printed else "assets"
    after = {"AssetsCurrent": "noncurrent assets", "Assets": "noncurrent", "LiabilitiesCurrent": "noncurrent",
             "Liabilities": "equity", "CommonStockValue": "equity", "StockholdersEquity": "equity"}  # fmt: skip
    if "LiabilitiesCurrent" in printed:
        after["Assets"] = "current"
    owed: Components = defaultdict(list)
    untagged = False
    for tr, group in statement:
        label = _text(tr[0]).casefold() if len(tr) else ""
        if not len(tr) or not (label or group):
            continue
        section = FILING_CONCEPTS["debt_sections"].get(
            label, section if label in {"financial products", "machinery, power & energy"} else ""
        )
        tags = {f.tag for f in group if not f.dimensions}
        candidates: Components = defaultdict(list)
        # A caption can also carry a fair value in brackets. The row's own amount is the one that counts.
        group = [f for f in group if "FairValue" not in f.tag] or group
        for f in group:
            role = classify(label, f.tag, side)
            if not role and re.search(r"\b(?:finance|capital) lease (?:liabilit|obligation)", label):
                role = "separate_lease_line"
            if preferred_fact(label, f.tag) or (_PREFERRED_LINE.match(label) and f.tag in _TEMPORARY):
                role = "preferred"
            if side not in _ASSET_SIDES.get(role or "", side):
                continue
            if not role and f.value and side in _OWED and _borrowing_tag(f.tag) and not label.startswith("total"):
                role = "unresolved_debt"
            member = f.dimensions[0][1] if len(f.dimensions) == 1 else ""
            preferred = role == "preferred" and member.endswith("PreferredStockMember")
            if f.dimensions and not (member and section == role or preferred or role == "owed_to_others"):
                if role in _DEBT_ROLES and not tags:
                    splits[f.date, role].append(f)
                continue
            if role:
                candidates[role].append(f)
        for role, entries in candidates.items():
            for fact in _one_per_date(entries):
                by_date[fact.date][role].append(fact)
        if side in _OWED and not group:
            untagged |= filing_inputs.has_statement_amount(tr, (node for node, _ in statement))
        for f in {f.date: f for f in group if not f.dimensions}.values():
            if (f.tag == "Liabilities" and "LiabilitiesCurrent" not in printed
                and (untagged or not _agrees(owed[f.date], [f]))):  # fmt: skip
                by_date[f.date]["unresolved_debt"].append(f)  # A liability on this sheet was not read.
            if side in _OWED:
                owed[f.date].append(f)
        side = next((after[tag] for tag in after if tag in tags), side)
    for (day, role), parts in splits.items():
        _place_split(by_date[day], role, parts)
    for at in by_date.values():
        _drop_printed_totals(at)
    return by_date


def _place_split(at: Components, role: str, parts: list[DatedFact]) -> None:
    """Add rows that name one instrument each. Rows for one party or business need the whole company's amount."""
    read = at.get(role, [])
    axes = {axis.split(":")[-1] for f in parts for axis, _ in f.dimensions}
    if axes <= {"DebtInstrumentAxis", "LongtermDebtTypeAxis", "ShortTermDebtTypeAxis"}:
        at[role] = read + [f for f in parts if f.tag not in {r.tag for r in read}]
        return
    members = [f.dimensions[0][1] for f in parts if len(f.dimensions) == 1 and f.value >= 0]
    complete = axes == {"RelatedPartyTransactionsByRelatedPartyAxis"} and len(parts) == 2 and sorted(members) == [
        "us-gaap:NonrelatedPartyMember", "us-gaap:RelatedPartyMember"]  # fmt: skip
    if complete and _agrees(parts, read or parts):
        at.setdefault(role, parts)
    elif any(f.value for f in parts):
        at["unresolved_debt"].extend(parts)


def _drop_printed_totals(at: Components) -> None:
    """Count a printed debt total once. A total that differs from its lines leaves the borrowings unresolved."""
    for role in ("short", "noncurrent"):
        for f in at.get(role, []):
            others = [r for r in at[role] if r is not f]
            total = f.row.casefold().startswith("total")
            if others and (total or len(others) > 1) and _agrees([f], others):
                at[role] = [f]
            elif others and total:
                at["unresolved_debt"].append(f)
    current, short = at.get("current_total", []), at.get("short", [])
    facts = [(f.tag, f.column, f.dimensions) for role in ("short", "noncurrent") for f in at.get(role, [])]
    if len(set(facts)) < len(facts) or current and short and not _agrees(current, short + at.get("maturity", [])):
        at["unresolved_debt"].extend(short or at["noncurrent"])


_PRESENTATION = "BalanceSheetPresentationZero"
_DISPLAYED_ZERO = "DisplayedPreferredStockZero"
_LEASE_ZERO = "FinanceLeaseTaggingZero"
_FINANCE_LEASE = re.compile(r"FinanceLease|CapitalLease", re.I)
_OPERATING_LEASE = {"OperatingLeaseLiability", "OperatingLeaseLiabilityCurrent", "OperatingLeaseLiabilityNoncurrent"}
_DEBT, _MINORITY = "statement_debt", "minority_interest"
_PREFERRED, _STAKES = "statement_preferred", "long_term_investments"
_ZERO_TAGS = {key: re.compile("|".join(tags), re.I) for key, tags in FILING_CONCEPTS["zero_claim_tags"].items()}
_ZERO_LINES = {
    _DEBT: re.compile(r"\b(?:debt(?! securities)|borrowings?|notes? payable|commercial paper|lines? of credit|"
                      r"credit facilit\w+|revolv\w*|loans?(?! receivable)|credit agreement|indebtedness|debentures?|"
                      r"(?:senior|convertible|subordinated|secured) notes)\b", re.I),
    "preferred": re.compile(_PREFERRED_LINE.pattern, re.I | re.M),
}  # fmt: skip
_CAPACITY = re.compile(r"Availab|Un(?:used|drawn|utilized|amortized)|Capacity|Commitment|Expir|Covenant|Maximum|Dividends|Waiver|TextBlock|Threshold|FairValue|Maturities|IssuanceCosts|Warrant|Derivative", re.I)  # fmt: skip
_PARENT = {"StockholdersEquity", "EquityAttributableToOwnersOfParent"}
_PARENT_COMPONENT = re.compile(FILING_CONCEPTS["patterns"]["parent_component"])
_EQUITY = {"Equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"}
_TEMPORARY = set(FILING_CONCEPTS["temporary_equity_tags"])
_TOTAL = "LiabilitiesAndStockholdersEquity"
_LEASE_BOUND = "Finance lease upper bound"
_LIABILITY_TOTALS = {"LiabilitiesCurrent", "LiabilitiesNoncurrent"}
_SEPARATE = set(FILING_CONCEPTS["separate_liabilities"])


def _borrowing_tag(tag: str) -> bool:
    return bool(_ZERO_TAGS[_DEBT].search(tag) and not _CAPACITY.search(tag))


def presentation_evidence(row: Row) -> str:
    """Return the dated evidence sentence for a presentation-based zero."""
    if row.get("number", row.get("authority", {}).get("value", row.get("value"))) != 0:
        return ""
    tag = row.get("context", "").split(" | ", 2)[1:2]
    if tag == [_DISPLAYED_ZERO]:
        return f"The balance sheet shows zero on the preferred equity line for {row['period_end']}."
    if tag == [_LEASE_ZERO]:
        return f"The saved filings tag operating lease liabilities and contain no finance lease facts, establishing zero finance leases for {row['period_end']}."
    if tag == [_PRESENTATION]:
        label = {_DEBT: "borrowings", _PREFERRED: "preferred equity", _MINORITY: "noncontrolling interest"}[
            row["metric"]
        ]
        return f"The reconciled balance sheet for {row['period_end']} and its disclosures establish zero {label}."
    return ""


def claim_bound(rows: list[Row], name: str) -> float | None:
    """Recover a dated upper bound preserved with a reconciled balance-sheet claim."""
    label = re.escape(_LEASE_BOUND if name == "Finance leases" else name + " upper bound")
    return max((
        float(match[1]) for r in rows
        if not r.get("confidence_blocker") and (match := re.search(rf"\[{label} ([\d.e+\-]+) USD:", r.get("context", "")))
    ), default=None)  # fmt: skip


def _equity_column(
    table: list[ET.Element], index: FactIndex, end: str
) -> tuple[list[DatedFact], bool, list[DatedFact]]:
    totals = {"Assets", "Liabilities", _TOTAL} | _PARENT | _EQUITY | _TEMPORARY
    at: dict[str, DatedFact] = {}
    liabilities: list[DatedFact] = []
    components: list[DatedFact] = []
    in_equity = segmented = False
    for tr in table:
        cells = list(tr)[1:]
        dated = [f for cell in cells for f in meaning.row_facts(cell, index) if f.date == end]
        facts = [f for f in dated if not f.dimensions or f.tag == "CommonStockValue" and in_equity]
        if not facts:
            detail = "Assets" in at and "Liabilities" not in at and not in_equity
            if dated and detail and all(f.us_gaap for f in dated):
                if all(f.tag in _SEPARATE for f in dated):
                    continue
                if all(_borrowing_tag(f.tag) or f.tag.startswith("OtherLiabilities") for f in dated):
                    segmented = True
                    continue
            if "Assets" in at and filing_inputs.has_statement_amount(tr, table):
                return [], False, []
            continue
        f = replace(facts[0], row=_row_text(tr))
        if f.tag in at or len({(x.tag, x.value, x.dimensions) for x in facts}) != 1:
            return [], False, []
        in_equity |= f.tag in _TEMPORARY or f.tag.startswith(
            ("CommonStock", "PreferredStock", "ConvertiblePreferredStock", "AdditionalPaidInCapital")
        )
        if f.tag in totals:
            at[f.tag] = f
        elif in_equity or "Liabilities" in at:
            if not f.value and f.us_gaap and f.tag == "CommitmentsAndContingencies":
                continue
            contra = f.tag.startswith("TreasuryStock") or f.us_gaap and f.tag == "CommonStockSharesHeldInEmployeeTrust"
            components.append(replace(f, value=-abs(f.value)) if contra else f)
        elif "Assets" in at:
            liabilities.append(f)
        if f.tag == _TOTAL:
            break
    assets, total = at.get("Assets"), at.get(_TOTAL)
    parent, equity, temporary = ([at[tag] for tag in at.keys() & group] for group in (_PARENT, _EQUITY, _TEMPORARY))
    parent_matches = parent and equity and _agrees(parent, equity)
    equity = equity or parent
    leaves = [f for f in liabilities if f.tag not in _LIABILITY_TOTALS]
    current = next((i for i, f in enumerate(liabilities) if f.tag == "LiabilitiesCurrent"), len(liabilities))
    subtotals = [f for f in liabilities if f.tag in _LIABILITY_TOTALS]
    if "Liabilities" in at:
        liabilities = [at["Liabilities"]]
    elif [f.tag for f in subtotals] == ["LiabilitiesCurrent", "LiabilitiesNoncurrent"]:
        liabilities = subtotals
    else:
        liabilities = liabilities[current:]
    parts = liabilities + equity + temporary
    if (
        not (assets and total and liabilities and equity and components)
        or max(map(len, (parent, equity, temporary))) > 1
        or assets.value <= 0
        or (segmented and "Liabilities" not in at)
        or not (_agrees([assets], [total]) and _agrees([assets], parts) and _agrees(equity, components))
    ):
        return [], False, []
    if not _agrees(liabilities, leaves) or any(f.value < 0 for f in leaves):
        leaves = liabilities
    parent_only = parent_matches or all(_PARENT_COMPONENT.match(f.tag) for f in components)
    return [assets, total, *parts, *components], bool(parent_only), [] if segmented else leaves


def _agrees(left: list[DatedFact], right: list[DatedFact]) -> bool:
    return abs(sum(f.value for f in left) - sum(f.value for f in right)) <= sum(f.rounding for f in left + right)


def _lease_in_other_liabilities(filing: InlineFiling, facts: FactIndex, end: str, at: Components) -> None:
    """Find the finance leases inside other liabilities, from a note whose lines add up to that balance-sheet row."""
    leases = {
        f.value for f in facts.values() if f.tag == "FinanceLeaseLiability" and f.date == end and not f.dimensions
    }
    if len(leases) != 1 or not at.keys() & _DEBT_ROLES or "unresolved_debt" in at:
        return
    for table in meaning.table_rows(filing.root):
        note = [f for tr in table for f in meaning.row_facts(tr, facts) if f.date == end and not f.dimensions]
        if (
            len({(f.tag, f.column) for f in note}) == len(note) > 1
            and note[-1].tag == "OtherLiabilities"
            and "FinanceLeaseLiability" in {f.tag for f in note}
            and {f.tag for f in note[:-1]} <= set(FILING_CONCEPTS["other_liability_components"])
            and _agrees(note[:-1], note[-1:])
        ):
            at["other_liability_note"] = note
            at["lease_total"] = [f for f in note if f.tag == "FinanceLeaseLiability"]
            return


_FUNDED = re.compile(r"(?:drawn|borrowed|owed)\s+\$\s*[1-9]|\$\s*[1-9][\d,.]*(?:\s+(?:million|billion))?\s+(?:(?:was|were)\s+)?(?:drawn|(?:in )?outstanding|owed|in borrowings)\b", re.I)  # fmt: skip
_UNDRAWN = re.compile(FILING_CONCEPTS["patterns"]["undrawn"], re.I)


def _presentation_claims(
    table: list[ET.Element], index: FactIndex, end: str, preferred_tags: set[str], saved: str, last_funding: str
) -> dict[str, DatedFact]:
    operands, parent_only, liabilities = _equity_column(table, index, end)
    if not operands:
        return {}
    tags = {f.tag for f in index.values() if f.date == end}
    labels = "\n".join(_text(tr[0]) for tr in table if len(tr))
    proof = "Reconciled face rows: " + " / ".join(f.row for f in operands)
    presentation_zero = DatedFact(0, _PRESENTATION, end, operands[0].column, proof)
    claims = {}
    if parent_only and not any(_ZERO_TAGS[_MINORITY].search(tag) for tag in tags):
        claims[_MINORITY] = presentation_zero
    preferred_disclosed = any(_ZERO_TAGS["preferred"].search(tag) for tag in preferred_tags)
    if not preferred_disclosed and not _ZERO_LINES["preferred"].search(labels):
        claims["preferred"] = presentation_zero
    if not liabilities:
        return claims
    roles = [(f, classify(f.row.partition(" | ")[0], f.tag, "noncurrent")) for f in liabilities]
    lease_tags = {f.tag for f, role in roles if "lease liability" in f.row.lower() and not role}
    tagged = [f for f in index.values() if f.date == end and _borrowing_tag(f.tag) and f.tag not in lease_tags
              and not any("LettersOfCredit" in member for _, member in f.dimensions)]  # fmt: skip
    notes = [clause for clause in re.split(r"(?<=[.!?])\s+|[;\n]", saved) if _ZERO_LINES[_DEBT].search(clause)]
    day = date.fromisoformat(end)
    dated = re.compile(rf"\b(?:{day:%B}|{day:%b}\.?)\s+0?{day.day},?\s+{day.year}\b", re.I)
    undrawn = next((note for note in notes if dated.search(note) and _UNDRAWN.search(note)), "")
    face = [f for f in liabilities if f.tag not in lease_tags and (_borrowing_tag(f.tag) or _ZERO_LINES[_DEBT].search(f.row.partition(" | ")[0]))]  # fmt: skip
    repaid = bool(undrawn and face and not any(f.value for f in face))
    undrawn_history = not last_funding or bool(undrawn) or any(f.tag.startswith("LongTermDebt") for f in tagged)
    absent = not _ZERO_LINES[_DEBT].search(labels) and not any(_FUNDED.search(note) for note in notes)
    if (last_funding != end or lease_tags) and not any(f.value for f in tagged) and (repaid or absent and (undrawn_history or lease_tags)):  # fmt: skip
        borrowing_proof = " / ".join(filter(None, (proof, undrawn, *(f.row for f in tagged))))
        claims[_DEBT] = replace(presentation_zero, row=borrowing_proof)
    possible = [(f, role) for f, role in roles if f.tag not in _SEPARATE and role != "redeemable_minority"]
    leases = [f for f, role in possible if not role]
    current = {f.tag: f for f in index.values() if f.date == end and not f.dimensions}
    split = [current[t] for t in ("ContractWithCustomerLiabilityCurrent", "OperatingLeaseLiabilityCurrent",
             "StandardProductWarrantyAccrualCurrent", "OtherLiabilitiesCurrent") if t in current]  # fmt: skip
    if len(split) == 4 and any(f.tag.endswith("Current") and "lease liabilities" in f.row.lower()
                              and sum(c.value for c in split) == f.value for f in leases):  # fmt: skip
        other = split[-1]
        claims["Current finance lease upper bound"] = replace(other, value=other.value + other.rounding,
            row="Reconciled other current liabilities after deferred revenue, operating leases and warranty")  # fmt: skip
    borrowings = [f for f, _ in possible if not f.tag.startswith("FinanceAndOperatingLeaseLiability")]
    preferred = [f for f in operands[2:] if _PREFERRED_LINE.match(f.row) or f.tag in _TEMPORARY]
    if not preferred:
        preferred = [f for f in operands[2:] if f.tag.startswith("AdditionalPaidInCapital")]
    for name, lines in (("Carrying borrowings upper bound", borrowings), (_LEASE_BOUND, leases),
                        ("Preferred equity upper bound", preferred)):  # fmt: skip
        claims[name] = replace(operands[0], tag=name, value=sum(max(0, f.value) + f.rounding for f in lines),
                               row="Possible carrying rows: " + " / ".join(f.row for f in lines))  # fmt: skip
    return claims


def _filing_groups(
    raw: FilingInput, cik: int, currency: str, end: str, saved: str | None = None, last_funding: str = ""
) -> dict[str, Components]:
    filing = InlineFiling(raw, cik) if isinstance(raw, bytes) else raw
    balance = meaning.fact_index(f for f in filing.dated_facts(end, currency) if not f["period_start"])
    facts = {
        key: DatedFact(f["signed"], key[0].split(":")[-1], f["period_end"], key[1], f["row_text"] or f["printed"],
                       tuple(f["dimensions"].items()), rounding=figures._precision(f), us_gaap=key[0].startswith("us-gaap:"))
        for key, f in balance.items()
    }  # fmt: skip
    asset_tables = {}
    for table in meaning.table_rows(filing.root):
        rows = [list(meaning.row_facts(row, facts)) for row in table]
        totals = {
            f.tag: (f.date, f.value) for row in rows for f in row if not f.dimensions and f.tag in {"Assets", _TOTAL}
        }
        if "Assets" in totals:
            asset_tables[totals["Assets"]] = table, rows
        if totals.get(_TOTAL) in asset_tables:
            if "Assets" not in totals:
                prior, prior_rows = asset_tables[totals[_TOTAL]]
                table, rows = prior + table, prior_rows + rows
            labelled = [(tr, [replace(f, row=_row_text(tr)) for f in row]) for tr, row in zip(table, rows, strict=True)]
            groups = _groups(labelled)
            asset_row = next(tr for tr, row in labelled if any(f.tag == "Assets" for f in row))
            for tr in table:
                if not len(tr) or not _PREFERRED_LINE.match(_text(tr[0])):
                    continue
                for cell, asset_cell in zip(list(tr)[1:], list(asset_row)[1:], strict=False):
                    if not re.fullmatch(r"(?:[-–—]|0(?:\.0+)?)", _text(cell)):
                        continue
                    for asset in meaning.row_facts(asset_cell, facts):
                        if asset.tag == "Assets" and not groups[asset.date].get("preferred"):
                            groups[asset.date]["preferred"] = [
                                replace(asset, value=0, tag=_DISPLAYED_ZERO, row=_row_text(tr))
                            ]
            if saved is not None:
                preferred_tags = {f["definition"].split(":")[-1] for f in filing.facts if f["period_end"] == end}
                presentation = _presentation_claims(table, facts, end, preferred_tags, saved, last_funding)
                groups[end].update({role: [fact] for role, fact in presentation.items() if role not in groups[end]})
            _supplement_debt(facts, groups)
            _lease_in_other_liabilities(filing, facts, end, groups[end])
            _noted_stakes(facts, groups[end], end)
            return groups
    return {}


def _claim(parts: list[DatedFact], metric: str, source: FilingSource, cik: int, unit: str) -> Row | None:
    end, start = parts[0].date, parts[0].start
    basis = BASES.get(metric, f"reconciled balance sheet presentation of {metric}")
    if parts[0].tag == _LEASE_ZERO:
        basis = parts[0].row
    days = xbrl_facts.period_days(start, end) + 1 if start else 0
    value = sum(f.value for f in parts)
    if value < 0 or start and not 65 <= days <= 380:
        return None
    kind = "balance_sheet_date" if not start else "fiscal_year" if days >= 350 else "year_to_date"
    span, printed = f"{start} to {end}" if start else end, f"{value:,.6f}".rstrip("0").rstrip(".")
    passage = f"{basis} | {span} | {printed} | {unit} | {source['filed']} {source['accession']}"
    row = dict(source, issuer=str(cik), start=start, end=end, unit=unit, scale="units", val=value, line=passage)
    if not (a := row_authority(row, metric, source["id"], basis=basis)):
        return None
    rows = [f"{f.column} | {f.tag} | {f.value:.6f} {unit} | {f.row}" for f in parts]
    claim = filed_figure(
        a, "sec_data.bridge_" + hashlib.sha256(passage.encode()).hexdigest()[:20], kind, printed, "\n".join(rows),
        "code, from the filed balance sheet", "Matched visible rows to dated issuer columns",
        f"{basis} at {end} was {printed} {unit}.",
    )  # fmt: skip
    return {**claim, "text": presentation_evidence(dict(claim)) or claim["text"]}


def _includes_leases(parts: list[DatedFact]) -> bool:
    """Require both GAAP debt-and-lease concepts and a current caption covering long-term maturities."""
    if len(parts) != 2 or not all(f.us_gaap and not f.dimensions for f in parts):
        return False
    long, current = parts
    return (
        (long.tag, current.tag) == (_COMBINED, "DebtCurrent")
        and long.column == current.column
        and bool(re.search(r"\bcurrent (?:portion|maturities) of long[ -]term debt\b", current.row.split("|")[0], re.I))
        and not re.search(r"\bexclud|\bexcept\b", long.row + " " + current.row, re.I)
    )


def _statement_claims(
    raw: FilingInput, src: FilingSource, cik: int, unit: str, bank: bool, saved: str | None = None, funded_on: str = ""
) -> list[Row]:
    groups = _filing_groups(raw, cik, unit, src["period"], saved, funded_on)
    claims: list[Row] = []
    for at in groups.values():
        proposed = {_PREFERRED: at.get("preferred", []), _MINORITY: at.get(_MINORITY, [])}
        if not bank:
            proposed["redeemable_minority"] = at.get("redeemable_minority", [])
            cash, investments = at.get("cash", []), at.get("investments", [])
            if len(cash) == 1:
                proposed["statement_cash"] = cash + investments
                if len(at.get("marketable_equity", [])) == 1 and all(
                    "DebtSecurit" in f.tag or f.tag.startswith("HeldToMaturity") for f in investments
                ):
                    proposed["statement_marketable_equity"] = at["marketable_equity"]
            proposed["statement_marketable_debt"] = at.get("marketable_debt", [])
            proposed[_STAKES] = at.get("stakes", [])
            proposed[_DEBT] = at.get(_DEBT, [])
            if not proposed[_DEBT] and "unresolved_debt" not in at:
                proposed[_DEBT] = debt_parts(at) or at.get("noncurrent", []) + at.get("short", [])
            lease = at.get("lease_total") or at.get("lease_current", []) + at.get("lease_noncurrent", [])
            combined = any("Lease" in f.tag and "financing obligation" not in f.row.lower() for f in proposed[_DEBT])
            if lease and not combined:
                term = lease[0].tag.removeprefix("FinanceLeaseLiability").lower() if len(lease) == 1 else ""
                proposed["finance_lease_" + (term or "total")] = lease
        for metric, parts in proposed.items():
            if parts and (claim := _claim(parts, metric, src, cik, unit)):
                if metric == _DEBT and (note := at.get("other_liability_note")):
                    terms = [f"{f.tag} {f.value:.15g}" for f in note]
                    proof = " + ".join(terms[:-1]) + " = " + terms[-1]
                    claim["lease_placement"] = [("outside debt", proof)]
                    claim["context"] += f" [{proof}]"
                if metric == _DEBT and not lease and not at.get("separate_lease_line") and _includes_leases(parts):
                    claim["lease_placement"] = [("within debt", f"DebtCurrent and {_COMBINED}")]
                if metric == _STAKES and (owed := at.get("owed_to_others")):
                    claim["held_for_others"] = owed[0].row.partition(" | ")[0]
                if metric in ("statement_cash", _DEBT):
                    for name in (_LEASE_BOUND, "Current finance lease upper bound", "Carrying borrowings upper bound", "Preferred equity upper bound"):  # fmt: skip
                        if bound := at.get(name):
                            claim["context"] += f" [{name} {bound[0].value} {unit}: {bound[0].row}]"
                claims.append(claim)
    return claims


_GROSS_INTEREST = {"us-gaap:InterestExpense", "us-gaap:InterestExpenseNonoperating"}
_INTEREST_COMPONENTS = {tuple(row) for row in FILING_CONCEPTS["interest_components"]}


def _interest_from_net(filing: InlineFiling, facts: dict[meaning.FactKey, Any]) -> list[DatedFact]:
    net_tag, income_tag = "us-gaap:InterestIncomeExpenseNonoperatingNet", "us-gaap:InvestmentIncomeInterest"
    incomes = {
        (f["period_start"], f["period_end"], f["column"]): (f["signed"], _text(node))
        for node in filing.root.iter() if node.tag.endswith(("}p", "}div", "}tr", "p", "div", "tr"))
        and re.match(r"Included in Interest .*?\bnet was interest income\b", _text(node), re.I)
        for f in meaning.row_facts(node, facts) if f["definition"] == income_tag and not f["dimensions"]
    }  # fmt: skip
    return [
        DatedFact(income - f["signed"], "InvestmentIncomeInterest less InterestIncomeExpenseNonoperatingNet",
                  f["period_end"], f["column"], f"{note} / Net interest income: {f['signed']:g}", start=f["period_start"])
        for f in facts.values() if f["definition"] == net_tag and not f["dimensions"]
        and (pair := incomes.get((f["period_start"], f["period_end"], f["column"])))
        and (income := pair[0]) > f["signed"] and (note := pair[1])
    ]  # fmt: skip


def _reported_interest(filing: InlineFiling, source: FilingSource, cik: int, currency: str) -> list[Row]:
    """Use one consolidated expense or both operating and finance components from the same dated statement."""
    facts = meaning.fact_index(f for f in filing.dated_facts(source["period"], currency) if f["period_start"])
    gross: dict[tuple[str, str], list[DatedFact]] = defaultdict(list)
    split = {}
    for table in meaning.table_rows(filing.root):
        names = {n.get("name") for row in table for n in row.iterfind(".//{*}nonFraction")}
        income_statement = "us-gaap:IncomeTaxExpenseBenefit" in names and names & {
            "us-gaap:NetIncomeLoss",
            "us-gaap:ProfitLoss",
        }
        paired: dict[tuple[str, str], list[DatedFact]] = defaultdict(list)
        for row in filter(len, table):
            label = _text(row[0]).casefold()
            for f in meaning.row_facts(row, facts):
                name = f["definition"]
                tag = name.split(":")[-1]
                members = tuple(v.split(":")[-1] for v in f["dimensions"].values())
                if label == "interest expense" and income_statement and name in _GROSS_INTEREST and not members:
                    group = gross
                elif (label, tag, *members) in _INTEREST_COMPONENTS:
                    group = paired
                else:
                    continue
                start, end = f["period_start"], f["period_end"]
                group[start, end].append(
                    DatedFact(abs(f["signed"]), tag, end, f["column"], _row_text(row), start=start)
                )
        split.update({p: parts for p, parts in paired.items() if len(parts) == len({f.tag for f in parts}) == 2})
    candidates = {
        period: claim
        for period, parts in (split or gross).items()
        if (split or len({f.value for f in parts}) == 1)
        and (claim := _claim(parts if split else parts[:1], "statement_interest", source, cik, currency))
    }
    for fact in _interest_from_net(filing, facts):
        if claim := _claim([fact], "statement_interest", source, cik, currency):
            candidates.setdefault((fact.start, fact.date), claim)
    return [
        candidates[min(p for p in candidates if p[1] == end)] for end in dict.fromkeys(day for _, day in candidates)
    ]


def _consolidated_pretax(document: InlineFiling, source: FilingSource, cik: int, currency: str) -> Iterator[Row]:
    tags = (
        "us-gaap:ProfitLoss",
        "us-gaap:IncomeTaxExpenseBenefitContinuingOperationsDiscontinuedOperationsExtraordinaryItems",
    )
    periods: dict[tuple[str, str], dict[str, dict[float, DatedFact]]] = defaultdict(lambda: defaultdict(dict))
    for f in document.dated_facts(source["period"], currency):
        start, end, tag = f["period_start"], f["period_end"], f["definition"]
        if tag not in tags or f["dimensions"] or not 349 <= xbrl_facts.period_days(start, end) <= 379:
            continue
        citation = f["row_text"] or f["printed"]
        periods[start, end][tag][f["signed"]] = DatedFact(f["signed"], tag, end, f["column"], citation, start=start)
    for rows in periods.values():
        parts = [next(iter(rows[tag].values())) for tag in tags if len(rows[tag]) == 1]
        if len(parts) == len(tags) and (claim := _claim(parts, "statement_consolidated_pretax", source, cik, currency)):
            yield claim


def _saved_statements(
    run: Path, cache: Path, company: Row, cik: int
) -> Iterator[tuple[FilingSource, str | None, InlineFiling | None]]:
    forms = {"10-K", "10-Q", "10-K/A", "10-Q/A"}
    excluded = figures.excluded_accessions(company)
    sources: dict[str, FilingSource] = {}
    paths: dict[str, list[Path]] = defaultdict(list)
    for s in filing_inputs.primary_sources(run, company["as_of"], excluded, forms):
        sources[s["url"]] = s
        paths[s["url"]].append(run / s["id"])
    manifest = run / reader_inventory.MANIFEST
    inventory = json.loads(manifest.read_bytes()) if manifest.is_file() else {}
    by_url = {r["url"]: (sid, r) for sid, r in inventory.items()}
    bank = bank_method(company)
    for sid, r in inventory.items():
        if (not bank and r.get("form") in forms and str(r.get("cik")) == str(cik) and r["filed"] <= company["as_of"]
            and r["accession"].replace("-", "") not in excluded and (not company.get("cutoff") or r["accepted"] <= company["cutoff"])):  # fmt: skip
            sources.setdefault(r["url"], {**r, "id": sid, "kind": "sec"})
    for url, source in sources.items():
        sid, archived = by_url.get(url, ("", {}))
        items = paths.get(url, [run / source["id"]])
        texts = [p.read_text(encoding="utf8") for p in items if p.is_file()]
        text = "\n".join(texts) if texts else None
        doc = filing_inputs.read_inline(filing_inputs.cache_path(cache, url), cik)
        if not doc and reader_inventory._SOURCE_ID.fullmatch(sid) and (digest := archived.get("raw_sha256")):
            doc = filing_inputs.read_inline(run / (sid + ".html"), cik, digest)
        yield {**source, "title": f"Form {source['form']} for {source['period']}"}, text, doc


def apply_report(run: Path, cache: Path, company: Row, items: list[Row]) -> None:
    """Append primary-statement claims and save the matching rows as report sources."""
    currency, cik = company.get("reporting_currency"), company.get("cik")
    if not currency or not isinstance(cik, int):
        return
    statements = list(_saved_statements(run, cache, company, cik))
    snapshot = run / xbrl_facts.ROWS_FILE
    data = json.loads(snapshot.read_bytes()) if snapshot.is_file() else {}
    rows = data.get("rows", [])
    # A rolling twelve-month column in a 10-Q has annual duration but does not close a fiscal year.
    fiscal_ends = {s["period"] for s, _, _ in statements if s.get("form") in {"10-K", "10-K/A"}}
    fiscal_ends.update(data.get("fiscal_years", []))
    tags = {r["tag"].split(":")[-1] for r in rows}
    tags.update(n.get("name", "").split(":")[-1] for _, _, doc in statements if doc for n in doc.root.iter())
    lease_tags = tags - {_COMBINED, _COMBINED + "Current", "LongTermDebtAndFinanceLeasesNoncurrent"}
    lease_zero = bool(lease_tags & _OPERATING_LEASE) and not any(_FINANCE_LEASE.search(tag) for tag in lease_tags)
    funded = {r["end"] for r in rows if r.get("unit") == currency and not r.get("start")
              and r["val"] and _borrowing_tag(r["tag"])}  # fmt: skip
    present = {r["id"] for r in items}
    items.extend(dict(f) for r in rows if r["tag"] == "FinanceLeaseLiability" and "val" in r and "value" in r
                 and (f := _filled_figure("finance_lease_total", "balance_sheet_date", r, currency, set()))["id"] not in present)  # fmt: skip
    by_key: dict[tuple[str, str, str], Row] = {}
    placement: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    bank = bank_method(company)
    for source, saved, document in sorted(statements, key=lambda item: item[0].get("filed", "")):
        if "accession" not in source:
            continue
        accession, end = source["accession"], source["period"]
        if saved and (note := _lease_note(saved)):
            placement[accession, end].add(note)
        for day, proof in (_lease_placements(document, cik) if document else {}).items():
            placement[accession, day].update(proof)
        if not document:
            continue
        prefix = "balance-bridge" if bank else "primary-bridge"
        excerpt: FilingSource = {**source, "id": f"sources/sec/{prefix}-{accession}.txt", "bridge_table": True}
        last_funding = max((day for day in funded if day <= end), default="")
        claims = _statement_claims(document, excerpt, cik, currency, bank, saved, last_funding)
        if not bank:
            from .filing_recovery import primary_observations, save_report_rows

            observations = primary_observations(document, source, saved or "", currency, fiscal_ends=fiscal_ends)
            save_report_rows(observations, source, run, items, primary=True)
            claims.extend(_reported_interest(document, excerpt, cik, currency))
            claims.extend(_consolidated_pretax(document, excerpt, cik, currency))
            if lease_zero:
                zero = DatedFact(0, _LEASE_ZERO, end, "saved filings", "no finance lease facts in the saved filings")
                if claim := _claim([zero], "finance_lease_total", excerpt, cik, currency):
                    claims.append(claim)
        if claims:
            filing_inputs.save_excerpt(run, excerpt, "".join(f"{c['passage']}\n{c['context']}\n" for c in claims))
        by_key.update({(c["metric"], c["period_start"], c["period_end"]): c for c in claims})
    ids = {r["id"] for r in by_key.values()}
    items[:] = [*by_key.values(), *(r for r in items if r["id"] not in ids and not presentation_evidence(r)
               and (not (r["id"].startswith("sec_data.bridge_") or r.get("metric") == _STAKES)
                    or (r["metric"], r["period_start"], r["period_end"]) not in by_key))]  # fmt: skip
    for row in items:
        key = (row.get("authority", {}).get("accession", ""), row.get("period_end", ""))
        if key in placement and not (row.get("reader_evidence") or row.get("reader_verification")):
            row["lease_placement"] = sorted(placement[key].union(map(tuple, row.get("lease_placement", ()))))
