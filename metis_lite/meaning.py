"""Recover a quoted amount's context from the inline XBRL in its own saved filing."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, TypeVar

from .figures import filed_authority
from .reader_ixbrl import decode_number, parse_document

T = TypeVar("T")
FactKey = tuple[str, str, str]
Fact = dict[str, Any]
EPS_TAGS = ("NetIncomeLoss", "WeightedAverageNumberOfSharesOutstandingBasic", "EarningsPerShareBasic")
_EPS_TAGS = {f"us-gaap:{tag}" for tag in EPS_TAGS}


def annual_years(cells: list[str]) -> list[str]:
    """Recognize an exact row of fiscal-year labels."""
    return cells if all(re.fullmatch(r"(?:19|20)\d\d", cell) for cell in cells) else []


def table_rows(root: ET.Element) -> Iterator[list[ET.Element]]:
    """Yield direct rows of each inline financial table, including explicit table bodies."""
    for table in root.iterfind(".//{*}table"):
        yield [*table.findall("./{*}tr"), *table.findall("./{*}tbody/{*}tr")]


def fact_index(facts: Iterable[Fact]) -> dict[FactKey, Fact]:
    """Retain the filing's last fact at each tag, context and exact printed token."""
    return {(f["definition"], f["column"], f["printed"]): f for f in facts}


def row_facts(row: ET.Element, facts: Mapping[FactKey, T]) -> Iterator[T]:
    """Resolve visible inline fact elements against an issuer-scoped index."""
    for node in row.iterfind(".//{*}nonFraction"):
        key = node.get("name", ""), node.get("contextRef", ""), "".join(node.itertext()).strip()
        if key in facts:
            yield facts[key]


class InlineFiling:
    """One parsed filing with the signed facts belonging to the requested issuer."""

    def __init__(self, raw: bytes, cik: int):
        self.raw = raw
        self.root, namespaces = parse_document(raw)
        self.facts = [f for f in _filing_facts(self.root, namespaces) if f["issuer"].lstrip("0") == str(cik)]

    def dated_facts(self, end: str, *units: str) -> Iterator[Fact]:
        """Select this issuer's monetary or share facts in the specified reporting units."""
        return (f for f in self.facts if f["period_end"] <= end and f["unit"] in units)


def _filing_facts(root: ET.Element, namespaces: dict[str, str]) -> list[Fact]:
    contexts = {}
    for e in root.iterfind(".//{*}context"):
        if e.find(".//{*}typedMember") is not None:
            continue
        dimensions = {m.attrib["dimension"]: (m.text or "").strip() for m in e.iterfind(".//{*}explicitMember")}
        # Untyped scope markers cannot establish that a value is consolidated.
        if not dimensions and (e.find(".//{*}segment") is not None or e.find(".//{*}scenario") is not None):
            continue
        issuer = e.findtext(".//{*}identifier")
        end = e.findtext(".//{*}endDate") or e.findtext(".//{*}instant")
        if issuer and end:
            contexts[e.attrib["id"]] = (issuer, e.findtext(".//{*}startDate") or "", end, dimensions)
    units = {}
    for e in root.iterfind(".//{*}unit"):
        measure = e.findtext("{*}measure")
        numerator = e.findall(".//{*}unitNumerator/{*}measure")
        denominator = e.findall(".//{*}unitDenominator/{*}measure")
        if measure and len(e.findall("{*}measure")) == 1:
            units[e.attrib["id"]] = measure.split(":")[-1]
        elif len(numerator) == len(denominator) == 1:
            units[e.attrib["id"]] = "/".join((m.text or "").split(":")[-1] for m in numerator + denominator)
    row_text = {}
    eps_tables: dict[ET.Element, int] = {}
    scale_headers: dict[ET.Element, tuple[str, int]] = {}
    for i, parent in enumerate(root.iter()):
        rows = parent.findall("{*}tr")
        labels = {" ".join("".join(row[0].itertext()).split()).casefold() for row in rows if len(row)}
        eps_table = {"basic per share", "diluted per share"} <= labels or any(
            label.startswith("earnings per share") and "available to common stockholders" in label for label in labels
        )
        declaration = None
        previous = ""
        for tr in rows:
            heading = " ".join("".join(tr[0].itertext()).split()).casefold() if len(tr) else ""
            if "thousand" in heading or "million" in heading or "billion" in heading:
                match = re.fullmatch(
                    r"\(?in (thousands|millions|billions)(, except per[ -]share (?:data|amounts))?\)?", heading
                )
                declaration = (heading, {"thousands": 3, "millions": 6, "billions": 9}[match[1]]) if match else None
            line = " ".join(" ".join(cell.itertext()).strip() for cell in tr).strip()
            for fact in tr.iterfind(".//{*}nonFraction"):
                if declaration and not tr.findall(".//{*}table"):
                    scale_headers[fact] = declaration
                if eps_table and fact.get("name") in _EPS_TAGS:
                    row_text[fact] = " ".join(line.split())
                    eps_tables[fact] = i
                if fact.get("name") in {
                    "us-gaap:CommonStockSharesOutstanding",
                    "us-gaap:CommonStockSharesIssued",
                    "us-gaap:TreasuryStockCommonShares",
                }:
                    row_text[fact] = (previous + " " if line.lower().startswith("shares issued:") else "") + line
            previous = line
    facts = []
    for e in root.iterfind(".//{*}nonFraction"):
        ctx = contexts.get(e.get("contextRef", ""))
        unit = units.get(e.get("unitRef", ""))
        printed = "".join(e.itertext()).strip()
        if (
            not ctx
            or not unit
            or not (number := decode_number(printed, {k.lower(): v for k, v in e.attrib.items()}, namespaces))
        ):
            continue
        exponent, _, value = number
        facts.append(
            dict(
                dimensions=ctx[3],
                column=e.attrib["contextRef"],
                printed=printed,
                row_text=row_text.get(e, ""),
                exponent=exponent,
                **({"table_scale": scale_headers[e]} if e in scale_headers else {}),
                decimals=e.get("decimals", ""),
                issuer=ctx[0],
                period_start=ctx[1],
                period_end=ctx[2],
                unit=unit,
                definition=e.attrib["name"],
                signed=float(value),
                **({"eps_table": eps_tables[e]} if e in eps_tables else {}),
            )
        )
    return facts


def reported_returns(run: Path, items: list[dict[str, Any]], paths: list[Path] | None = None) -> None:
    """Add reported return figures parsed directly from the saved filings."""
    annual = {
        i["period_end"][:4]: i
        for i in items
        if i.get("period_type") == "fiscal_year"
        and i.get("period_start")
        and not i.get("company")
        and i.get("status", "kept") == "kept"
        and not i.get("incompatible")
    }
    sources = (
        {s["id"]: s for s in json.loads((run / "sources/sec_index.json").read_text("utf8"))}
        if (run / "sources/sec_index.json").exists()
        else {}
    )
    seen = set()
    for p in sorted(paths if paths is not None else (run / "sources/sec").glob("10-K_*_item-*.txt"), reverse=True):
        source = p.relative_to(run).as_posix()
        meta = sources.get(source, {})
        years: list[str] = []
        for line in p.read_text("utf8").splitlines():
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 2:
                years = []
            elif columns := annual_years(cells):
                years = columns
            elif (
                re.fullmatch(r"return on average common (?:shareholders. )?equity", cells[0], re.I)
                and len(cells) == len(years) + 1
            ):
                for year, cell in zip(years, cells[1:], strict=True):
                    base = annual.get(year)
                    if not base or year in seen or not re.fullmatch(r"-?\d+(?:\.\d+)?%?", cell):
                        continue
                    seen.add(year)
                    printed = cell.rstrip("%")
                    number = float(printed)
                    authority = filed_authority(
                        cik=str(base["issuer"]),
                        metric="reported_roe",
                        basis="reported return on average common equity",
                        start=base["period_start"],
                        end=base["period_end"],
                        filed=meta.get("filed", ""),
                        accession=meta.get("accession", ""),
                        unit="percent",
                        scale="units",
                        value=number,
                        source=source,
                        passage=line,
                    )
                    if authority:
                        authority["column"] = year
                    items.append(
                        {
                            **({"authority": authority} if authority else {}),
                            **{k: base[k] for k in ("issuer", "period_start", "period_end", "period_type", "company")},
                            "filing": p.name,
                            "filed": p.name.split("_")[1],
                            "unit": "percent",
                            "currency": "",
                            "definition": "reported return on average common equity",
                            "sign_convention": "as printed",
                            "id": "filing.roe_" + year,
                            "agent": "filing",
                            "type": "figure",
                            "metric": "reported_roe",
                            "question": "figures",
                            "value": printed,
                            "number": number,
                            "scale": "units",
                            "status": "kept",
                            "source": source,
                            "source_kind": "sec",
                            "passage": line,
                            "context": " | ".join(years),
                            "checker": "code, filing row and year column",
                            "text": f"Reported return on average common equity in {year} was {printed}%.",
                        }
                    )
