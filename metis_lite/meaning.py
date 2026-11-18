"""Recover a quoted amount's context from the inline XBRL in its own saved filing."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

from .calc import figure_value
from .structured import TAGS


def filing_facts(raw: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(raw)
    contexts = {}
    for e in root.iterfind(".//{*}context"):
        if e.find(".//{*}segment") is not None or e.find(".//{*}scenario") is not None:
            continue
        issuer = e.findtext(".//{*}identifier")
        end = e.findtext(".//{*}endDate") or e.findtext(".//{*}instant")
        if issuer and end:
            contexts[e.attrib["id"]] = (issuer, e.findtext(".//{*}startDate") or "", end)
    units = {
        e.attrib["id"]: "/".join((m.text or "").split(":")[-1] for m in e.iterfind(".//{*}measure"))
        for e in root.iterfind(".//{*}unit")
    }
    facts = []
    for e in root.iterfind(".//{*}nonFraction"):
        ctx = contexts.get(e.get("contextRef", ""))
        unit = units.get(e.get("unitRef", ""))
        if not ctx or not unit:
            continue
        try:
            n = float("".join(e.itertext()).strip().replace(",", "")) * 10 ** int(e.get("scale", "0"))
        except ValueError:
            continue
        facts.append(
            dict(
                issuer=ctx[0],
                period_start=ctx[1],
                period_end=ctx[2],
                unit=unit,
                definition=e.attrib["name"],
                signed=n * (-1 if e.get("sign") == "-" else 1),
            )
        )
    return facts


def attach(run: Path, items: list[dict[str, Any]], cache: Path) -> None:
    sources = {s["id"]: s for s in json.loads((run / "sources/sec_index.json").read_text("utf8"))}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if it["type"] == "figure" and it["status"] == "kept":
            groups[sources.get(it["source"], {}).get("url", "")].append(it)
    for url, group in groups.items():
        path = cache / hashlib.sha256(url.encode()).hexdigest()[:32]
        try:
            facts = filing_facts(path.read_bytes())
        except (FileNotFoundError, ET.ParseError):
            facts = []
        for it in group:
            for field in ("incompatible", "structured", "sign_fixed"):
                it.pop(field, None)
            if it.get("currency") and it["text"].endswith(f" Reporting currency {it['currency']}."):
                it["text"] = it["text"][: -len(f" Reporting currency {it['currency']}.")]
            end, kind = it["period_end"], it["period_type"]
            n = figure_value(it["value"], it["scale"])
            if n is None:
                it["incompatible"] = "invalid quoted amount"
                continue
            it["number"] = n
            instant = kind == "balance_sheet_date"
            rows = [r for r in facts if r["period_end"] == end and bool(r["period_start"]) != instant]
            if not instant:

                def fits(r: dict[str, Any], end: str = end, kind: str = kind) -> bool:
                    days = (dt.date.fromisoformat(end) - dt.date.fromisoformat(r["period_start"])).days
                    return (
                        350 <= days <= 380 if kind == "fiscal_year" else days < 101 if kind == "quarter" else days < 350
                    )

                rows = [r for r in rows if fits(r)]
                if kind == "year_to_date" and rows:
                    # The year-to-date begins the day after the preceding fiscal year ended.
                    annual = [
                        r["period_end"]
                        for r in facts
                        if r["period_start"]
                        and r["period_end"] < end
                        and 350
                        <= (dt.date.fromisoformat(r["period_end"]) - dt.date.fromisoformat(r["period_start"])).days
                        <= 380
                    ]
                    start = (dt.date.fromisoformat(max(annual)) + dt.timedelta(days=1)).isoformat() if annual else ""
                    rows = [r for r in rows if r["period_start"] == start]
            candidates = [r for r in rows if abs(abs(r["signed"]) - abs(n)) <= max(1e-7, abs(n) * 1e-12)]
            standard = [
                r
                for r in candidates
                if (
                    r["definition"] in TAGS.get(it["metric"], [])
                    or r["definition"].removeprefix("us-gaap:") in TAGS.get(it["metric"], [])
                )
            ]
            candidates = standard
            choices = {(r["issuer"], r["period_start"], r["unit"], r["definition"]) for r in candidates}
            if len(choices) != 1:
                it["incompatible"] = "filing context or measure is missing or ambiguous"
                continue
            issuer, start, unit, definition = choices.pop()
            currency = unit.split("/")[0] if re.fullmatch("[A-Z]{3}(/shares)?", unit) else ""
            it.update(
                issuer=issuer,
                period_start=start,
                unit=unit,
                currency=currency,
                definition=definition,
                sign_convention="as printed",
                filing=sources[it["source"]].get("accession", url),
            )
            if currency and currency != "USD":
                it["text"] = re.sub(r"US dollars|U\.S\. dollars|USD", currency, it["text"], flags=re.I)
                it["text"] += f" Reporting currency {currency}."


def reported_returns(run: Path, items: list[dict[str, Any]], paths: list[Path] | None = None) -> None:
    annual = {
        i["period_end"][:4]: i
        for i in items
        if i.get("period_type") == "fiscal_year"
        and i.get("period_start")
        and not i.get("company")
        and i.get("status", "kept") == "kept"
        and not i.get("incompatible")
    }
    seen = set()
    for p in sorted(paths if paths is not None else (run / "sources/sec").glob("10-K_*_item-*.txt"), reverse=True):
        years: list[str] = []
        for line in p.read_text("utf8").splitlines():
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 2:
                years = []
            elif all(re.fullmatch(r"(?:19|20)\d\d", c) for c in cells):
                years = cells
            elif (
                re.fullmatch(r"return on average common (?:shareholders. )?equity", cells[0], re.I)
                and len(cells) == len(years) + 1
            ):
                for year, cell in zip(years, cells[1:], strict=True):
                    base = annual.get(year)
                    if not base or year in seen or not re.fullmatch(r"-?\d+(?:\.\d+)?%?", cell):
                        continue
                    seen.add(year)
                    items.append(
                        {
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
                            "value": cell.rstrip("%"),
                            "number": float(cell.rstrip("%")),
                            "scale": "units",
                            "status": "kept",
                            "source": p.relative_to(run).as_posix(),
                            "source_kind": "sec",
                            "passage": line,
                            "context": " | ".join(years),
                            "checker": "code, filing row and year column",
                            "text": f"Reported return on average common equity in {year} was {cell.rstrip('%')}%.",
                        }
                    )
