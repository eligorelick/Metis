"""Filed events that void the accounts or fix the share price: withdrawn statements, bankruptcy and a cash merger."""

from __future__ import annotations

import re

from .figures import Row
from .reference_data import REPORT_LABELS
from .scorecard_evidence import own_sources
from .sec import FORM_10K, FORM_10Q

_REASONS: dict[str, str] = REPORT_LABELS["filed_events"]
_OWN = r"(?:our|(?:the )?company(?:['’]s)?|{name}(?:['’]s)?)"
_STOCK = r"(?:class \w )?(?:common|ordinary) (?:stock|shares)"
_CASH_MERGER = (
    rf"\beach (?:[\w-]+ ){{{{0,6}}}}shares? of (?:{_OWN} {_STOCK}|{_STOCK}[^;]{{{{0,80}}}}? of (?:the company|{{name}}))\b"
    r"(?:(?!\beach\b).)*\b(?:will|shall)\b[^;]{{0,120}}converted into the right to receive "
    r"(?![^;]{{0,200}}(?:(?<![$\d.,])\d[\d.]* (?:\([^)]{{0,40}}\) )?(?:of an? )?|\b(?:one|number of) )(?:[\w-]+,? ){{0,6}}shares?\b)"  # paid in both
    r"(?=[^;]{{0,160}}\bcash\b)[^;$]{{0,140}}(?<!par value )\$(\d[\d,]*\.?\d*)"
)
_EMERGED = r"(?:\bwe|\bthe (?:company|debtors)|\b{name})\b[^.]{{0,80}}?(?<!shall have )\bemerged from\b[^.]{{0,60}}(?:chapter 11|bankruptcy)"


def notices(company: Row, sources: Row) -> dict[str, str]:
    """Give the dated reason for each event in the company's own filings that no later filing has ended."""
    own = sorted(own_sources(company, sources).values(), key=lambda s: s["filed"])
    filings = [{"title": "", "form": "", "content": "", **s} for s in own]
    first = re.match(r"(?:the )?(\w+)", company.get("name") or "", re.I)
    emerged, merger = (re.compile(p.format(name=first[1] if first else "our"), re.I) for p in (_EMERGED, _CASH_MERGER))
    found = {}
    if (notice := _latest(filings, "4.02")) and not _replaced(notice, filings):
        found["withdrawn"] = _REASONS["withdrawn"].format(date=notice["filed"])
    petition = _latest(filings, "1.03")
    if petition and not _ended(petition, filings, emerged):
        found["bankruptcy"] = _REASONS["bankruptcy"].format(date=petition["filed"])
    annual = max((s["filed"] for s in filings if s["form"] in FORM_10K), default="")
    for source in (s for s in filings if s["filed"] >= annual and s["form"] in (*FORM_10K, "10-Q", "8-K")):
        text = source["content"]
        if _latest([source], "1.02") and re.search(r"merger\s+agreement", text, re.I):
            found.pop("merger", None)
        for paid in re.finditer(r"converted\s+into\s+the\s+right\s+to\s+receive\b", text, re.I):
            wording = " ".join(text[max(0, paid.start() - 1500) : paid.end() + 200].split())
            if offer := merger.search(wording):
                found["merger"] = _REASONS["merger"].format(price=offer[1], form=source["form"], date=source["filed"])
    return found


def _ended(petition: Row, filings: list[Row], emerged: re.Pattern[str]) -> bool:
    """Tell whether the newest report no longer mentions the bankruptcy, or the company's first exit came after it."""
    reports = [s for s in filings if s["filed"] > petition["filed"] and s["form"] in (*FORM_10K, *FORM_10Q)]
    newest = " ".join(s["content"] for s in reports if s["filed"] == reports[-1]["filed"])  # a report and its exhibits
    if newest.strip() and not re.search(r"chapter\s+11|bankruptcy\s+court", newest, re.I):
        return True
    return petition["filed"] <= next((s["filed"] for s in filings if emerged.search(s["content"])), "")


def _latest(filings: list[Row], item: str) -> Row | None:
    """Return the last current report that names this item of Form 8-K."""
    pattern = re.compile(rf"\(items [\d.,]*\b{re.escape(item)}\b")
    return next((s for s in reversed(filings) if pattern.search(s["title"])), None)


def _replaced(notice: Row, filings: list[Row]) -> bool:
    """Tell whether a later report carries new statements. An amended quarter cannot replace a withdrawn year."""
    yearly = re.search(r"10-K|annual report|fiscal year", notice["content"], re.I)
    amended = ("10-K/A",) if yearly else ("10-K/A", "10-Q/A")
    later = [s for s in filings if s["filed"] >= notice["filed"]]
    return any(s["form"] in FORM_10K or s["form"] in amended and re.search(r"total\s+assets", s["content"], re.I)
               for s in later)  # fmt: skip
