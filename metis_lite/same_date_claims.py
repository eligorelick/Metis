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
from functools import partial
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
_PREFERRED_LINE = re.compile(
    r"^(?:(?:non)?redeemable )?(?:series \w+ )?(?:convertible )?(?:preferred|preference) (?:stock|shares|equity)\b",
    re.I,
)


FilingInput = bytes | InlineFiling
FactIndex = dict[meaning.FactKey, DatedFact]
Statement = list[tuple[ET.Element, list[DatedFact]]]
Components = dict[str, list[DatedFact]]
_CARRYING_COMPONENTS = FILING_CONCEPTS["carrying_components"]
_LABELLED_COMPONENTS = FILING_CONCEPTS["labelled_components"]


def classify(label: str, tag: str) -> str | None:
    """Map a visible row label and local XBRL tag to a carrying component."""
    label = label.casefold().strip()
    if tag in _CARRYING_COMPONENTS:
        if "lease liability" in label and not re.search(r"debt|finance|borrow", label):
            return None
        return _CARRYING_COMPONENTS[tag]
    if tag in _LABELLED_COMPONENTS:
        labels, component = _LABELLED_COMPONENTS[tag]
        return component if label in labels else None
    if tag in _INVESTMENT_TAGS and re.match(
        r"(?:short.term investments|marketable (?:debt )?securities|investments)\b", label
    ):
        return "investments"
    if tag == "SecuredDebt" and re.fullmatch(r"(?:short.term )?securiti[sz]ation borrowings", label):
        return "securitization"
    if tag == "RedeemableNoncontrollingInterestEquityCarryingAmount" or (
        tag.startswith("SharesSubjectToMandatoryRedemptionSettlementTermsAmount")
        and re.search(r"\bredeemable non[ -]?controlling interests?\b", label)
    ):
        return "redeemable_minority"
    return None


def preferred_fact(label: str, tag: str) -> bool:
    """Recognize a parent preferred stock carrying row by label and filing tag."""
    return bool(_PREFERRED_LINE.match(label)) and tag in _PREFERRED_TAGS


def debt_parts(groups: dict[str, list[_T]]) -> list[_T]:
    """Return disjoint carrying lines, or an empty list when coverage is incomplete."""
    noncurrent = groups.get("noncurrent", [])
    securitization = groups.get("securitization", [])
    maturity = groups.get("maturity", [])
    current = groups.get("current_total") or (maturity + groups.get("short", []) if maturity else [])
    return noncurrent + current + securitization if noncurrent and current and len(securitization) <= 1 else []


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
            if role == "statement_debt" and (not re.match(r"total (?:borrowings|debt)", f.row, re.I)
                                               or f.value < sum(r.value for r in face)):  # fmt: skip
                continue
            if role == "maturity" and (
                not face
                or f.value
                and not any(
                    total.tag in {"LongTermDebt", "DebtInstrumentCarryingAmount", "LongTermDebtNoncurrent"}
                    and total.date == f.date
                    and not total.dimensions
                    and total.value in {face[0].value, face[0].value + f.value}
                    for total in facts.values()
                )
            ):
                continue
            at.setdefault(role, [f])


def _one_per_date(facts: list[DatedFact]) -> list[DatedFact]:
    groups: Components = defaultdict(list)
    for f in facts:
        groups[f.date].append(f)
    return [rows[0] for rows in groups.values() if len({r.value for r in rows}) == 1]


def _groups(statement: Statement) -> dict[str, Components]:
    by_date: dict[str, Components] = defaultdict(lambda: defaultdict(list))
    splits: dict[tuple[str, str], list[DatedFact]] = defaultdict(list)
    section = ""
    classified = any(f.tag == "AssetsCurrent" and not f.dimensions for _, row in statement for f in row)
    current_assets, noncurrent_assets = True, False
    for tr, group in statement:
        label = _text(tr[0]).casefold() if len(tr) else ""
        if not len(tr) or not (label or group):
            continue
        section = FILING_CONCEPTS["debt_sections"].get(
            label, section if label in {"financial products", "machinery, power & energy"} else ""
        )
        tags = {f.tag for f in group if not f.dimensions}
        candidates: Components = defaultdict(list)
        for f in group:
            role = classify(label, f.tag)
            if not role and re.search(r"\b(?:finance|capital) lease (?:liabilit|obligation)", label):
                role = "separate_lease_line"
            if preferred_fact(label, f.tag) or (_PREFERRED_LINE.match(label) and f.tag in _TEMPORARY):
                role = "preferred"
            if (role in {"cash", "investments", "marketable_equity"} and not current_assets
                or role == "marketable_equity" and not classified
                or role == "marketable_debt" and not noncurrent_assets):  # fmt: skip
                continue
            member = f.dimensions[0][1] if len(f.dimensions) == 1 else ""
            preferred = role == "preferred" and member.endswith("PreferredStockMember")
            if f.dimensions and not (member and section == role or preferred):
                if role in {"maturity", "current_total", "noncurrent", "short"}:
                    splits[f.date, role].append(f)
                continue
            if role:
                candidates[role].append(f)
        for role, entries in candidates.items():
            for fact in _one_per_date(entries):
                by_date[fact.date][role].append(fact)
        if {"AssetsCurrent", "Assets"} & tags:
            current_assets, noncurrent_assets = False, "Assets" not in tags
    axis = "us-gaap:RelatedPartyTransactionsByRelatedPartyAxis"
    for (day, role), parts in splits.items():
        members = {dict(f.dimensions).get(axis) for f in parts if len(f.dimensions) == 1 and f.value >= 0}
        complete = len(parts) == 2 and members == {"us-gaap:RelatedPartyMember", "us-gaap:NonrelatedPartyMember"}
        if complete and _agrees(parts, by_date[day].get(role, parts)):
            by_date[day].setdefault(role, parts)
        elif complete or (role not in by_date[day] and any(f.value for f in parts)):
            by_date[day]["unresolved_debt"].extend(parts)
    return by_date


_PRESENTATION = "BalanceSheetPresentationZero"
_DISPLAYED_ZERO = "DisplayedPreferredStockZero"
_LEASE_ZERO = "FinanceLeaseTaggingZero"
_FINANCE_LEASE = re.compile(r"FinanceLease|CapitalLease", re.I)
_OPERATING_LEASE = {"OperatingLeaseLiability", "OperatingLeaseLiabilityCurrent", "OperatingLeaseLiabilityNoncurrent"}
_DEBT, _MINORITY = "statement_debt", "minority_interest"
_PREFERRED = "statement_preferred"
_ZERO_TAGS = {
    _DEBT: re.compile(r"LongTermDebt|ShortTermDebt|DebtInstrument|DebtCurrent|DebtNoncurrent|SecuredDebt|Borrowing|"
                      r"Notes(?:AndLoans)?Payable|BankLoan|CommercialPaper|Lines?OfCredit|CreditFacility|Revolv|TermLoan", re.I),
    _MINORITY: re.compile(r"^(?:(?:Non)?Redeemable)?(?:MinorityInterest|NoncontrollingInterest)s?$|^EquityAttributableToNoncontrollingInterests?$", re.I),
    "preferred": re.compile(r"^(?:(?:Non)?Redeemable|Convertible)?(?:Preferred(?:Stock|Shares|Equity)|PreferenceShares)", re.I),
}  # fmt: skip
_ZERO_LINES = {
    _DEBT: re.compile(r"\b(?:debt(?! securities)|borrowings?|notes? payable|commercial paper|lines? of credit|"
                      r"credit facilit\w+|revolv\w*|loans?(?! receivable)|credit agreement)\b", re.I),
    "preferred": re.compile(_PREFERRED_LINE.pattern, re.I | re.M),
}  # fmt: skip
_CAPACITY = re.compile(r"Availab|Un(?:used|drawn|utilized|amortized)|Capacity|Commitment|Expir|Covenant|Maximum|Dividends|Waiver|TextBlock|Threshold|FairValue|Maturities|IssuanceCosts", re.I)  # fmt: skip
_PARENT = {"StockholdersEquity", "EquityAttributableToOwnersOfParent"}
_PARENT_COMPONENT = re.compile(
    r"CommonStock|(?:Convertible)?PreferredStock|AdditionalPaidInCapital|RetainedEarnings|AccumulatedOtherComprehensive|TreasuryStock"
)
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


finance_lease_bound = partial(claim_bound, name="Finance leases")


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


def _instrument_debt(filing: InlineFiling, facts: FactIndex, statement: Statement, end: str, at: Components) -> None:
    """Read borrowings by instrument only on a fully reconciled, unclassified balance sheet."""
    if at.keys() & {_DEBT, "short", "maturity", "current_total", "noncurrent", "unresolved_debt"}:
        return
    face = [(i, f) for i, (_, row) in enumerate(statement) for f in row if f.date == end and not f.dimensions]
    tags = [f.tag for _, f in face]
    if tags.count("Assets") != 1 or tags.count("Liabilities") != 1 or _LIABILITY_TOTALS.intersection(tags):
        return
    start = face[tags.index("Assets")][0] + 1
    stop, total = face[tags.index("Liabilities")]
    tagged = {i for i, _ in face}
    missing = (statement[i][0] for i in range(start, stop) if i not in tagged)
    if any(filing_inputs.has_statement_amount(tr, (node for node, _ in statement)) for tr in missing):
        return
    parts = [f for i, f in face if start <= i < stop]
    if not total.us_gaap or len({f.tag for f in parts}) != len(parts) or not _agrees(parts, [total]):
        return
    instruments = FILING_CONCEPTS["debt_instruments"]
    borrowings = []
    for f in parts:
        if f.column != total.column or f.value < 0:
            return
        key = "us-gaap:" + f.tag if f.us_gaap else f.tag
        label = f.row.partition(" | ")[0].casefold().removesuffix(", net")
        if label in instruments.get(key, []):
            borrowings.append(f)
        elif not f.us_gaap or (f.tag not in _SEPARATE and f.tag not in FILING_CONCEPTS["unclassified_payables"]):
            return
    if not borrowings:
        return
    at[_DEBT] = borrowings
    other = next((f for f in parts if f.tag == "OtherLiabilities"), None)
    leases = [f for f in facts.values() if f.tag == "FinanceLeaseLiability" and f.date == end and not f.dimensions]
    if not other or len({f.value for f in leases}) != 1:
        return
    for table in meaning.table_rows(filing.root):
        note = [f for tr in table for f in meaning.row_facts(tr, facts) if f.column == other.column]
        if not note or note[-1].tag != other.tag or note[-1].value != other.value:
            continue
        components = note[:-1]
        labels = {f.tag for f in components}
        if (
            "FinanceLeaseLiability" in labels
            and len(labels) == len(components)
            and labels <= set(FILING_CONCEPTS["other_liability_components"])
            and all(f.us_gaap and f.value >= 0 for f in note)
            and _agrees(components, [other])
        ):
            at["other_liability_note"] = note
            at["lease_total"] = [next(f for f in components if f.tag == "FinanceLeaseLiability")]
            return


_FUNDED = re.compile(r"(?:drawn|borrowed|owed)\s+\$\s*[1-9]|\$\s*[1-9][\d,.]*(?:\s+(?:million|billion))?\s+(?:(?:was|were)\s+)?(?:drawn|(?:in )?outstanding|owed|in borrowings)\b", re.I)  # fmt: skip
_UNDRAWN = re.compile(
    r"\bno (?:amounts outstanding|outstanding (?:debt|borrowings)|borrowings)\b|\bamounts outstanding under .{0,250}\bwere zero\b",
    re.I,
)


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
    lease_tags = {
        f.tag
        for f in liabilities
        if "lease liability" in f.row.lower() and not classify(f.row.partition(" | ")[0], f.tag)
    }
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
    borrowings = [
        f
        for f in liabilities
        if f.tag not in _SEPARATE and classify(f.row.partition(" | ")[0], f.tag) != "redeemable_minority"
    ]
    leases = [f for f in borrowings if not classify(f.row.partition(" | ")[0], f.tag)]
    current = {f.tag: f for f in index.values() if f.date == end and not f.dimensions}
    split = [current[t] for t in ("ContractWithCustomerLiabilityCurrent", "OperatingLeaseLiabilityCurrent",
             "StandardProductWarrantyAccrualCurrent", "OtherLiabilitiesCurrent") if t in current]  # fmt: skip
    if len(split) == 4 and any(f.tag.endswith("Current") and "lease liabilities" in f.row.lower()
                              and sum(c.value for c in split) == f.value for f in leases):  # fmt: skip
        other = split[-1]
        claims["Current finance lease upper bound"] = replace(other, value=other.value + other.rounding,
            row="Reconciled other current liabilities after deferred revenue, operating leases and warranty")  # fmt: skip
    borrowings = [f for f in borrowings if not f.tag.startswith("FinanceAndOperatingLeaseLiability")]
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
            _instrument_debt(filing, facts, labelled, end, groups[end])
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
            if len(at.get("marketable_debt", [])) == 1:
                proposed["statement_marketable_debt"] = at["marketable_debt"]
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
               and (not r["id"].startswith("sec_data.bridge_") or (r["metric"], r["period_start"], r["period_end"]) not in by_key))]  # fmt: skip
    for row in items:
        key = (row.get("authority", {}).get("accession", ""), row.get("period_end", ""))
        if key in placement and not (row.get("reader_evidence") or row.get("reader_verification")):
            row["lease_placement"] = sorted(placement[key].union(map(tuple, row.get("lease_placement", ()))))
