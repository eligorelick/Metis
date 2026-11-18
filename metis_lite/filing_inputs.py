"""Read primary statements when the Company Facts feed lags the filing in the run."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import meaning, sec

CURRENCY_NAMES = {
    "new taiwan dollars": "TWD",
    "danish kroner": "DKK",
    "danish kroner (dkk)": "DKK",
    "us dollars": "USD",
    "u.s. dollars": "USD",
    "euros": "EUR",
    "pounds sterling": "GBP",
    "canadian dollars": "CAD",
    "japanese yen": "JPY",
    "chinese yuan": "CNY",
    "swiss francs": "CHF",
}


def declared_currency(text: str) -> str:
    words = " ".join(text.lower().split())
    names = "|".join(re.escape(k) for k in CURRENCY_NAMES)
    m = re.search(
        r"(?:presentation currency (?:of (?:the |these )?consolidated financial statements )?(?:are both|is)|consolidated financial statements (?:are (?:presented|expressed) )?in)\s+("
        + names
        + r")\b",
        words,
    )
    return CURRENCY_NAMES[m[1]] if m else ""


def include_filed_statements(raw: dict[str, Any], run: Path, cache: Path, cik: int, as_of: str) -> str:
    index = sec._read_index(run)
    sources = {
        s["url"]: s
        for s in index
        if not s.get("rival")
        and s.get("form") in (*sec.FORM_10K, *sec.FORM_10Q, "20-F", "6-K")
        and s.get("filed", "") <= as_of
    }
    currency = ""
    for url, src in sorted(sources.items(), key=lambda kv: kv[1]["filed"]):
        path = cache / hashlib.sha256(url.encode()).hexdigest()[:32]
        if src["form"] == "20-F":
            declared = declared_currency((run / src["id"]).read_text("utf8"))
            if declared:
                currency = declared
        if not path.exists():
            continue
        try:
            rows = meaning.filing_facts(path.read_bytes())
        except ET.ParseError:
            continue
        unique: dict[tuple[str, str, str, str], set[float]] = defaultdict(set)
        for r in rows:
            if r["issuer"].lstrip("0") == str(cik):
                unique[r["definition"], r["unit"], r["period_start"], r["period_end"]].add(r["signed"])
        for (concept, unit, start, end), values in unique.items():
            ns, _, tag = concept.partition(":")
            if len(values) != 1 or ns not in ("us-gaap", "ifrs-full"):
                continue
            units = raw["facts"].setdefault(ns, {}).setdefault(tag, {"units": {}})["units"]
            units.setdefault(unit, []).append(
                dict(
                    start=start, end=end, accn=src["accession"], val=values.pop(), filed=src["filed"], form=src["form"]
                )
            )
    return currency
