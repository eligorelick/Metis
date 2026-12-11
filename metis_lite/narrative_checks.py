"""Validate report prose and table cells against bound financial and filing evidence."""

from __future__ import annotations

import hashlib
import json
import re
from calendar import month_abbr, month_name, monthrange
from collections.abc import Iterator
from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Any

from . import binding
from .figures import fmt
from .source_records import SourceIndex
from .text import numbers_in, passage_found

SECTIONS = [
    ("summary", "Summary"), ("business", "Business"), ("sector", "Sector"),
    ("competitors", "Competitors"), ("leadership", "Leadership and governance"),
    ("financials", "Financial results"), ("outlook", "Outlook and valuation"),
    ("risks", "Risks and upcoming events"),
]  # fmt: skip
BANNED = re.compile(
    r"\b(buy|sell|hold|outperform|underperform|overweight|underweight)\s+(rating|recommendation)\b|price target|"
    r"\bundervalued\b|\bovervalued\b|\brecommend|\bshould\b|\binvestors (should|may want|could)\b|\bwe\b|\bour\b|"
    r"\byou\b|\byour\b|\bupside\b|\bdownside\b|\bfair value (of|per) (the )?(stock|shares?)\b|\bintrinsic value\b|"
    r"\bcheap\b|\bexpensive\b|\bover(?:sold|bought)\b|\bbreak ?outs?\b|\b(?:golden|death) cross|\b(?:support|resistance) (?:level|line|zone)",
    re.I,
)


def evidence(claims: list[dict[str, Any]], calcs: list[dict[str, Any]],
             sources: SourceIndex | None = None,
             assumptions: dict[str, dict[str, Any]] | None = None, *, company: dict[str, Any] | None = None,
             rivals: list[dict[str, Any]] | None = None,
             judgments: dict[str, dict[str, Any]] | None = None,
             facts: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:  # fmt: skip
    """Everything a sentence may cite, keyed by id, with the text its numbers may come from."""
    ev: dict[str, dict[str, Any]] = {}
    if facts is None:
        facts = binding.authorities(claims, sources or {}, company)
    issuers = {r["ticker"]: r["name"] for r in rivals or []}
    known = company or {}
    cutoff = min(known.get("cutoff") or "9999", known.get("as_of") or "9999")[:10]
    excluded = {a.replace("-", "") for a in known.get("excluded_accessions", [])}
    for claim in claims:
        cid = claim["id"]
        source = (sources or {}).get(claim.get("source", ""), {})
        labels = [claim.get(key, "") for key in ("text", "passage", "context", "near")]
        item = {
            "kind": "claim",
            "claim": claim,
            "currency": claim.get("currency", ""),
            "text": claim["text"],
            "label_text": " ".join([*labels, source.get("title", "")]),
        }
        if claim.get("type") == "figure":
            if cid not in facts:
                continue
            issuer = claim.get("company") or (company or {}).get("name") or f"CIK {facts[cid]['cik']}"
            item.update(atom=facts[cid], issuer=issuers.get(issuer, issuer))
        day = _iso_day({"web": source.get("published"), "sec": source.get("filed")}.get(source.get("kind", "")))
        if day:  # a page's publication or a filing's filed date may be named with the claim
            item["publication_date"] = day
        # No look-ahead: a source dated after the cutoff or an excluded filing supports nothing. An undated one backs
        # no scenario or grade sentence, and nothing under a historical cutoff (else it was saved during the run).
        filing = re.search(r"/Archives/edgar/data/\d+/(\d{18})/", source.get("url", ""))
        accession = (source.get("accession") or (filing[1] if filing else "")).replace("-", "")
        item["undated"] = not day and "atom" not in item
        item["late"] = day > cutoff or accession in excluded or item["undated"] and bool(known.get("cutoff"))
        if passage_found(claim["passage"], source.get("content", "")):  # word for word, whoever published it
            item["quoted_passage"] = claim["passage"]
        ev[cid] = item
    for cid, calc in binding.calc_authorities(calcs, facts).items():
        ev[cid] = {
            "kind": "calc",
            "atom": calc,
            "text": calc["label"],
            "issuer": binding.calc_scope(calc)[0],
            "currency": binding.output_currency(calc["unit"]),
        }
    for name, assumption in (assumptions or {}).items():
        shown = {case: fmt(assumption[case], "percent") for case in ("lower", "base", "upper") if case in assumption}
        ev["assumption:" + name] = {"kind": "assumption", "text": name.replace("_", " "), "record": assumption,
                                    "shown": shown}  # fmt: skip
    return ev | {cid: {**judgment, "text": judgment["label"]} for cid, judgment in (judgments or {}).items()}


def _iso_day(value: Any) -> str:
    """A source's date as an ISO day, or "" when it is missing or malformed."""
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


SCALE_WORDS = {"thousand": 1e3, "thousands": 1e3, "million": 1e6, "millions": 1e6, "billion": 1e9,
               "billions": 1e9, "trillion": 1e12, "trillions": 1e12}  # fmt: skip
MISSING = "not found in the sources"
SPELLED_AMOUNT = re.compile(
    r"\b(?:half|double[ds]?|triple[ds]?|twice|threefold|"
    r"(?:a|one|two|three|four|five|six|seven|eight|nine|ten|zero|[a-z]+teen|[a-z]+ty)"
    r"[- ]+(?:hundred|thousand|million|billion|trillion|percent|per cent|dollars|euros|shares))\b",
    re.I,
)


def quantitative(text: str) -> bool:
    """Return whether the text makes a quantitative claim."""
    return bool(numbers_in(text) or SPELLED_AMOUNT.search(text))


LABEL_SKIP = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "per", "the", "to", "vs", "with",
              "total", "fy", "fiscal", "year", "years"}  # fmt: skip
BLANK_CELL = re.compile(
    rf"({MISSING}|not (given|reported|disclosed|available|stated|applicable)|n\.?/?a\.?|none|[-\u2013\u2014]+)?", re.I
)


def _label_words(text: str) -> set[str]:
    text = re.sub(r"\bEPS\b", "earnings per share", text)
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z]+", text.casefold())}


def label_found(text: str, context: list[str]) -> bool:
    """Return whether every substantive word and number in the row label appears in the cited context."""

    def squash(t: str) -> str:  # "Non-interest income" and "Noninterest income" are the same label
        """Normalize equivalent table label spellings for comparison."""
        return re.sub(r"[\s\-]+", "", t).casefold()

    if any(squash(text) in squash(t) for t in context):
        return True
    joined = " ".join(context)
    words = _label_words(text) - LABEL_SKIP
    return (bool(words) and words <= _label_words(joined) | {w for t in context for w in _label_words(squash(t))}
            and numbers_in(text) <= numbers_in(joined))  # fmt: skip


def _content_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", text.casefold()))


def repeats(text: str, other: str) -> bool:
    """Return whether a sufficiently long sentence adds no numbers and few words to another."""
    words = _content_words(text)
    return (len(words) >= 6 and len(words & _content_words(other)) >= 0.8 * len(words)
            and numbers_in(text) <= numbers_in(other))  # fmt: skip


def drop_repeats(sec: dict[str, Any], dropped: list[dict[str, str]]) -> None:
    """Remove repeated body sentences from a section and record their rejections."""
    body = [x for para in sec["paragraphs"] for x in para["sentences"]]
    outcomes = [{c for c in x["cites"] if c.startswith(("grade:", "scenario:"))} for x in body]
    gone: set[int] = set()
    for i, x in enumerate(body):
        for j, y in enumerate(body):
            if (
                i != j
                and outcomes[i] == outcomes[j]
                and repeats(x["text"], y["text"])
                and not (i < j and repeats(y["text"], x["text"]))
            ):
                gone.add(id(x))
                reason = "repeats another sentence in this section"
                dropped.append({"kind": "sentence", "section": sec["key"], "text": x["text"], "reason": reason})
                break
    for para in sec["paragraphs"]:
        para["sentences"] = [x for x in para["sentences"] if id(x) not in gone]


def check_heading(text: str) -> str:
    """Table titles and column headings: no advice wording and no numbers other than years and dates."""
    if BANNED.search(text):
        return "banned wording in a table heading"
    rest = re.sub(r"\b(?:(?:10-K|10-Q|8-K)(?:/A)?|(?:Q[1-4] )?(?:19|20)\d\d)\b", "", DATE_TOKEN.sub("", text))
    rest = re.sub(rf"\b(?:{MONTH})\.? \d{{1,2}}\b", "", rest, flags=re.I)  # "fiscal years ended December 31"
    return "a number in a table heading" if re.search(r"\d", rest) else ""


GRADE_WORDING = re.compile(
    r"(?i:\b(?:grade[ds]?|score[ds]?|rating|rated|marks?)\s+(?:(?:of|at|is|was|as|an?)\s+)*)"
    r"[A-F][+-]?(?=$|[.,;:)])|\b[A-F][+-]?\s+(?i:grade|rating|score)\b",
)
CASE_WORDING = re.compile(r"\b(lower|base|upper|bear|bull) (?:-\s*)?(?:case|scenario)\b", re.I)
CASE_ALIASES = {"bear": "lower", "bull": "upper"}


def _check_judgment(text: str, cited: list[dict[str, Any]]) -> str:
    """No grade letters in prose, and a sentence citing a scenario is about that case: the first case it names."""
    if GRADE_WORDING.search(text):
        return "grade letters are supplied by the code scorecard"
    cases = [CASE_ALIASES.get(name, name) for name in map(str.casefold, CASE_WORDING.findall(text))]
    bound = {item["case"] for item in cited if item.get("kind") == "scenario"}
    if bound and (len(bound) != 1 or cases[:1] != list(bound)):
        return "scenario explanation must name and cite exactly its own case"
    return ""


MONTHS = {name.lower(): i for names in (month_name, month_abbr) for i, name in enumerate(names) if i} | {"sept": 9}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_TOKEN = re.compile(
    rf"(?<![\w$./-])(?:(?P<iso>(?:19|20)\d{{2}}-\d{{2}}-\d{{2}})|"
    rf"(?:(?P<lead>\d{{1,2}})\s+)?(?P<month>{MONTH})\.?\s+(?:(?P<day>\d{{1,2}}),?\s+)?(?P<year>(?:19|20)\d{{2}})|"
    r"(?:(?P<quarter>Q[1-4])\s+)?(?:FY\s*|fiscal\s+(?:year\s+)?)(?P<fiscal>(?:19|20)\d{2}))(?![\w/-])",
    re.I,
)


def _date_window(token: re.Match[str]) -> tuple[str, str] | None:
    """Canonicalize calendar intervals and preserve issuer fiscal-year and quarter precision."""
    if token["fiscal"]:
        return token["fiscal"], (token["quarter"] or "FY").upper()
    day = token["lead"] or token["day"]  # "30 September 2026" or "September 30, 2026"
    value = token["iso"] or f"{token['year']}-{MONTHS[token['month'].lower()]:02d}-{int(day or 1):02d}"
    try:
        start = date.fromisoformat(value)
    except ValueError:
        return None
    end = start if token["iso"] or day else start.replace(day=monthrange(start.year, start.month)[1])
    return start.isoformat(), end.isoformat()


def typed_statement(item: dict[str, Any]) -> str:
    """The statement the writer is shown for a filed figure or a calculation."""
    if "atom" not in item:
        return ""
    if item["kind"] == "calc":
        return binding.calc_phrase(item["atom"])
    return binding.figure_phrase(item["atom"], item["issuer"])


FISCAL_END = re.compile(r"(?:fiscal year ended|fiscal year from \S+ to|year to) ((?:19|20)\d\d)-(?:0[3-9]|1[0-2])-\d\d")


def _without_bound_dates(text: str, cited: list[dict[str, Any]]) -> str:
    dates = {(day, day) for item in cited if (day := item.get("publication_date"))}
    for item in cited:
        quote = f"{item.get('text', '')} {typed_statement(item)} {item.get('quoted_passage', '')}"
        if item["kind"] == "assumption":  # the fiscal years an assumption was measured from
            rows = [row for row in item["record"].get("observations", []) if not row.get("trailing")]
            quote += "".join(f" fiscal year ended {row['end']}" for row in rows)
        # A fiscal year ending March to December is named for that calendar year.
        if "atom" in item or item["kind"] == "assumption":
            dates.update((m[1], "FY") for m in FISCAL_END.finditer(quote))
        # The checked statement names the period that its passage's column heading or bare year only implies.
        quote = re.sub(r"(\bfiscal \d{4} and )(?=\d{4}\b)", r"\1fiscal ", quote, flags=re.I)
        dates.update(window for m in DATE_TOKEN.finditer(quote) if (window := _date_window(m)))
    return DATE_TOKEN.sub(lambda m: "" if _date_window(m) in dates else m[0], text)


FALL = r"\b(?:fell|declined?|decreased?|dropped|drop|shrank|down|loss|lower|fall)\b"  # words a display of -2.8%
LABEL_PHRASE = re.compile(r"(?<![\w.])(\d[\d,.]*)[- ]([a-zA-Z]{4})|[A-Z][\w&]* \d[\d,.]*\d(?![\w.])")
COMPARISON = re.compile(r"\b(higher|lower|greater|bigger|top|leading|than|larger|smaller|largest|smallest|rank\w*|exceed\w*|ahead|behind|surpass\w*)\b", re.I)  # fmt: skip


def check_sentence(s: dict[str, Any], ev: dict[str, dict[str, Any]], allow_empty: bool = False,
                   label: list[str] | None = None) -> str:  # fmt: skip
    """Check a sentence or table cell against its evidence and return any rejection reason."""
    text = s["text"].strip()
    if not text:
        return "empty"
    if not s["cites"]:
        is_label = (label is not None and len(text.split()) <= 8 and not BANNED.search(text)
                    and label_found(text, label))  # a label with a date or number must appear in the row's items  # fmt: skip
        if is_label and numbers_in(text):
            return "numeric row label needs a checked figure in its row"
        return "" if allow_empty and (text.lower() == MISSING or is_label) else "cites nothing"
    unknown = [c for c in s["cites"] if c not in ev]
    if unknown:
        return f"cites unknown items {unknown[:3]}"
    m = BANNED.search(text)
    if m:
        return f"uses banned wording '{m.group()}'"
    cited = [ev[c] for c in s["cites"]]
    if any(item.get("late") for item in cited):
        return "cites a source dated after the report cutoff or a filing excluded from it"
    if any(item.get("undated") for item in cited) and any(item["kind"] in ("scenario", "grade") for item in cited):
        return "a source without a valid date cannot support a scenario or grade sentence"
    remaining = _without_bound_dates(text, cited) if DATE_TOKEN.search(text) else text
    if why := _check_judgment(remaining, cited):
        return why
    is_quant = quantitative(remaining)
    if is_quant and (why := _check_bound_numbers(remaining, cited)):
        return why
    currencies = {ev[c].get("currency", "") for c in s["cites"] if re.fullmatch("[A-Z]{3}", ev[c].get("currency", ""))}
    foreign = currencies - {"USD"}
    if foreign and (len(currencies) > 1 or COMPARISON.search(text)):
        return "not comparable: different reporting currencies"
    if is_quant and foreign and any(currency not in text for currency in foreign):
        return "name the reporting currency"
    return ""


def _displays(item: dict[str, Any]) -> list[str]:
    """The values a cited item shows the writer, each of which may be copied into a sentence."""
    if "atom" in item:
        return [binding.calc_display(item["atom"]) if item["kind"] == "calc" else binding.display(item["atom"])]
    if item["kind"] == "assumption":
        return list(item.get("shown", {}).values())
    if item["kind"] == "scenario":
        record = item["record"]
        return [record["per_share"] + " per share", *(a["value"] for a in record["assumptions"].values())]
    return []


def _check_bound_numbers(remaining: str, evidence: list[dict[str, Any]]) -> str:
    # A cited item's supplied display may be worded freely when copied exactly, with no other scale, currency or
    # unit; the independent checker confirms the wording. The issuer named in a statement (an SEC CIK for a
    # calculation), the statement's years and a calculation label's own numbered phrase are not new numbers.
    if DATE_TOKEN.search(remaining):
        return "date has no matching window in its cited evidence"
    rest = re.sub(r"\b(?:10-K|10-Q|8-K)(?:/A)?\b", " ", remaining)  # a form name is not a number
    years, shown = set[str](), set[str]()
    unit = rf"(?![\w%]|[.,]\d|\s+(?:{'|'.join(SCALE_WORDS)}|shares?|per share)\b)"
    signed = r"(?<![\w.$\u20ac\u00a3\u2212\u2013-])"
    for item in evidence:
        for display in _displays(item):
            value = re.escape(display.lstrip("-").removesuffix(" per share"))
            per_share = "(?: per share)?" if display.endswith(" per share") else ""
            minus = rf"(?:-|{FALL}(?: by| of)? |(?={value}{per_share} {FALL}))" if display.startswith("-") else ""
            rest = re.sub(rf"{signed}{minus}{value}{per_share}{unit}", " ", rest)
            shown |= numbers_in(display)
        if "atom" in item:
            rest = rest.replace(item["issuer"], " ")
            years |= {n for n in numbers_in(typed_statement(item)) if re.fullmatch(r"(19|20)\d\d", n)}
        if item["kind"] == "calc":  # the label's own phrase, in its own words: "50 sessions", "52-week", "S&P 500"
            for m in LABEL_PHRASE.finditer(DATE_TOKEN.sub(" ", item["text"])):
                phrase = rf"{re.escape(m[1])}[- ]{m[2]}" if m[1] else re.escape(m[0]) + unit
                rest = re.sub(rf"(?<![\w.,$]){phrase}", " ", rest, flags=re.I)
    # Only a bare four-digit token is a year: "2,025" and "$2025" are amounts.
    bare_year = r"(?<![\w.,$])(?:19|20)\d\d(?![\w%]|[.,]\d)"
    rest = re.sub(bare_year, lambda m: " " if m[0] in years else m[0], rest)
    left, spelled = numbers_in(rest), [m[0].lower() for m in SPELLED_AMOUNT.finditer(rest)]
    if not left and not spelled:
        return ""
    # A number or spelled amount from a cited claim's passage, found word for word in its saved source, or from the
    # checked statement of it, passes. The independent checker still binds each one to its period, unit and subject.
    filed = " ".join(i["quoted_passage"] + " " + i["text"] for i in evidence if i.get("quoted_passage")).lower()
    # A bare year in the passage does not vouch for a grouped amount with its digits, such as "2,025".
    grouped = {m[0].replace(",", "") for m in re.finditer(r"\d{1,3}(?:,\d{3})+", rest)}
    amounts = numbers_in(filed) - (grouped - numbers_in(re.sub(bare_year, " ", filed)))
    if not left & shown and filed and left <= amounts and all(word in filed for word in spelled):
        return ""
    return "numeric occurrence has no matching typed fact in its issuer, metric, period and unit scope"


def cell_where(table: dict[str, Any], row: dict[str, Any], i: int) -> str:
    """Where a table cell sits: its table, row label and column heading."""
    label = style_amounts(row["cells"][0]["text"]) if row["cells"] else ""
    col = table["columns"][i] if i < len(table.get("columns", [])) else ""
    return f'table "{table.get("title", "")}", row "{label}", column "{col}"'


def _paragraphs(sec: dict[str, Any]) -> Iterator[tuple[list[Any], dict[str, Any]]]:
    for i, paragraph in enumerate(sec.get("paragraphs", [])):
        yield ["paragraphs", i], paragraph
    yield ["meaning"], sec.get("meaning", {})


def _units(sec: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Yield each sentence and each table cell other than a generated placeholder."""
    for path, paragraph in _paragraphs(sec):
        kind = "meaning" if path == ["meaning"] else "paragraph"
        for sentence in paragraph.get("sentences", []):
            yield kind, sentence, ""
    for table in sec.get("tables", []):
        for row in table["rows"]:
            for i, cell in enumerate(row["cells"]):
                if cell["cites"] or cell["text"] != MISSING:
                    yield "cell", cell, cell_where(table, row, i)


def unit_key(x: dict[str, Any], where: str = "") -> str:
    """Hash a sentence and its location for review lookup."""
    parts = [x["text"], sorted(x["cites"])] + ([where] if where else [])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def _display_key(x: dict[str, Any], where: str = "") -> str:
    return unit_key({**x, "text": style_amounts(x["text"])}, where)


def _review_reason(verdicts: dict[str, Any] | None, x: dict[str, Any], where: str = "") -> str:
    if verdicts is None or not x["cites"]:
        return ""
    verdict = verdicts.get(unit_key(x, where)) or verdicts.get(_display_key(x, where)) or {}
    if verdict.get("verdict") == "supported":
        return ""
    return f"checker: says more than its cited items ({verdict.get('reason', 'no verdict')})"


class _DraftCheck:
    def __init__(self, ev: dict[str, Any], names: tuple[str, ...], review: dict[str, Any] | None) -> None:
        self.ev = ev
        self.names = names
        self.verdicts = review.get("verdicts", {}) if review is not None else None
        self.dropped: list[dict[str, str]] = []

    def _bound_cell(self, cell: dict[str, Any]) -> bool:
        return bool(cell["cites"]) and quantitative(cell["text"]) and not check_sentence(cell, self.ev)

    def _check_paragraphs(self, sec: dict[str, Any]) -> None:
        for _, para in _paragraphs(sec):
            keep = []
            for s in para["sentences"]:
                why = check_sentence(s, self.ev) or _review_reason(self.verdicts, s)
                if why:
                    self.dropped.append({"kind": "sentence", "section": sec["key"], "text": s["text"], "reason": why})
                else:
                    keep.append({**s, "text": style_amounts(s["text"])})
            para["sentences"] = keep
            head = para.get("heading", "").strip()
            para["heading"] = "" if len(head.split()) > 8 or check_heading(head) or numbers_in(head) else head
        drop_repeats(sec, self.dropped)
        sec["paragraphs"] = [p for p in sec["paragraphs"] if p["sentences"]]

    def _check_row(self, table: dict[str, Any], row: dict[str, Any], section: str) -> bool:
        refs = list(dict.fromkeys(c for cell in row["cells"] for c in cell["cites"] if c in self.ev))
        context = [*self.names, *(self.ev[c].get("label_text", self.ev[c]["text"]) for c in refs)]
        bound_row = any(map(self._bound_cell, row["cells"][1:]))
        for i, cell in enumerate(row["cells"]):
            if not cell["cites"] and i and BLANK_CELL.fullmatch(cell["text"].strip()):
                cell = {"text": MISSING, "cites": []}
            label_is_bound = i == 0 and bound_row and not cell["cites"] and not BANNED.search(cell["text"])
            why = "" if label_is_bound else check_sentence(cell, self.ev, True, context if i == 0 else None)
            if not why and i == 0 and not cell["cites"]:
                cell = {**cell, "cites": refs}
                why = "" if refs else "cites nothing"
            why = why or _review_reason(self.verdicts, cell, cell_where(table, row, i))
            if why:
                self.dropped.append({"section": section, "text": cell["text"], "reason": "table cell " + why})
                if i == 0:
                    reason = "table row removed: its label did not pass"
                    self.dropped.append({"section": section, "text": cell["text"], "reason": reason})
                    return False
                row["cells"][i] = {"text": MISSING, "cites": [], "failed": True}
            else:
                row["cells"][i] = {**cell, "text": style_amounts(cell["text"])}
        cells = row["cells"]
        return bool(cells) and (len(cells) == 1 or any(c["text"] != MISSING for c in cells[1:]))

    def _check_tables(self, sec: dict[str, Any]) -> None:
        for table in sec["tables"]:
            title = table["title"]
            if bad := next(filter(None, map(check_heading, [title, *table["columns"]])), ""):
                self.dropped.append({"section": sec["key"], "text": title, "reason": "table " + bad})
                table["rows"] = []
                continue
            retained = []
            bound_columns = set()
            for row in table["rows"]:
                if not self._check_row(table, row, sec["key"]):
                    continue
                cells = row["cells"]
                bound = {i for i, cell in enumerate(cells) if self._bound_cell(cell)}
                if quantitative(cells[0]["text"]) and not bound - {0}:
                    continue
                retained.append(row)
                bound_columns.update(bound)
            if (quantitative(title) and not bound_columns - {0}) or any(
                quantitative(col) and i not in bound_columns for i, col in enumerate(table["columns"])
            ):
                self.dropped.append({"section": sec["key"], "text": title, "reason": "unbound number in table heading"})
                retained = []
            retained_cells = [c for row in retained for c in row["cells"]]
            table["rows"] = (
                retained if sum(c.get("failed", False) for c in retained_cells) * 3 <= len(retained_cells) else []
            )
        sec["tables"] = [table for table in sec["tables"] if table["rows"]]


def check_report(draft: dict[str, Any], ev: dict[str, dict[str, Any]], names: tuple[str, ...] = (),
                 review: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, str]]]:  # fmt: skip
    """Filter a draft against evidence and optional review, returning the report and rejection log."""
    order = {k: i for i, (k, _) in enumerate(SECTIONS)}
    sections = sorted((deepcopy(s) for s in draft.get("sections", []) if s["key"] in order),
                      key=lambda s: order[s["key"]])  # fmt: skip
    checker = _DraftCheck(ev, names, review)
    for sec in sections:
        sec.setdefault("meaning", {"sentences": []})
        if sec["key"] == "competitors":  # code builds the competitor table
            sec["tables"] = []
        checker._check_paragraphs(sec)
        checker._check_tables(sec)
    return {"sections": sections}, checker.dropped


AMOUNT_RE = re.compile(
    r"([$\u20ac\u00a3]\s?)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(thousand|million|billion)s?\b"
    r"|(?<![\w.$,])(?P<count>\d{1,3}(?:,\d{3})+)\s*thousand\b",
    re.I,
)


def style_amounts(text: str) -> str:
    """Money in one style: "$3,219,500 thousand" becomes "$3.2195 billion", keeping every digit the source gave and
    adding none. An amount already in its largest scale is left as written. The checks ran on the original."""

    def one(m: re.Match[str]) -> str:
        """Restate a single scaled amount in the largest scale it reaches."""
        currency, digits, scale = m.group(1, 2, 3) if m[1] else ("", m["count"], "thousand")
        value = Decimal(digits.replace(",", "")) * Decimal(SCALE_WORDS[scale.lower()])
        word = next((word for word in ("trillion", "billion", "million") if value >= Decimal(SCALE_WORDS[word])), "")
        if not word or word == scale.lower().removesuffix("s"):
            return m[0]
        return f"{currency.strip()}{(value / Decimal(SCALE_WORDS[word])).normalize():,f} {word}"

    return AMOUNT_RE.sub(one, text)
