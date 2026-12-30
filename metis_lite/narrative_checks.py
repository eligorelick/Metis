"""Validate report prose and table cells against bound financial and filing evidence."""

from __future__ import annotations

import hashlib
import json
import re
from calendar import month_abbr, month_name, monthrange
from collections.abc import Iterator
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise, takewhile
from typing import Any

from . import binding
from .figures import Row, excluded_accessions, fmt
from .reference_data import REPORT_LABELS
from .source_records import SourceIndex
from .text import numbers_in, passage_found

SECTIONS: list[tuple[str, str]] = list(REPORT_LABELS["sections"].items())
WORDING: dict[str, str] = REPORT_LABELS["wording_patterns"]
BANNED = re.compile(WORDING["banned"], re.I)  # advice and dealing words


VALUE_CALCS = ("calc:value_per_share_", "calc:implied_")


def scenarios_shown(judgments: dict[str, Row] | None) -> bool:
    """Return whether the report shows its bear, base and bull cases, so that its text may describe them too."""
    return any(j["kind"] == "scenario" for j in (judgments or {}).values())


def evidence(claims: list[Row], calcs: list[Row], sources: SourceIndex | None = None,
             assumptions: dict[str, Row] | None = None, *, company: Row | None = None, rivals: list[Row] | None = None,
             judgments: dict[str, Row] | None = None, facts: dict[str, Row] | None = None) -> dict[str, Row]:  # fmt: skip
    """Everything a sentence may cite, keyed by id, with the text its numbers may come from."""
    ev: dict[str, Row] = {}
    if facts is None:
        facts = binding.authorities(claims, sources or {}, company)
    issuers = {r["ticker"]: r["name"] for r in rivals or []}
    known = company or {}
    cutoff = min(known.get("cutoff") or "9999", known.get("as_of") or "9999")[:10]
    excluded = excluded_accessions(known)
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
            issuer = claim.get("company") or known.get("name") or f"CIK {facts[cid]['cik']}"
            item.update(atom=facts[cid], issuer=issuers.get(issuer, issuer))
        given = {"web": ("published", "updated"), "sec": ("filed",)}.get(source.get("kind", ""), ())
        item["sites"] = re.findall(r"[\w-]*(?:[a-z]{2}\d|\d[a-z]{2})[\w-]*", source.get("host", ""))  # such as ny1
        # The days that a page or a filing gives as its own may be named with the claim.
        item["publication_dates"] = days = [day for key in given if (day := _iso_day(source.get(key)))]
        day = max(days, default="")
        # No look-ahead: a source dated after the cutoff or an excluded filing supports nothing. An undated one backs
        # no scenario or grade sentence, and nothing under a historical cutoff (else it was saved during the run).
        filing = re.search(r"/Archives/edgar/data/\d+/(\d{18})/", source.get("url", ""))
        accession = (source.get("accession") or (filing[1] if filing else "")).replace("-", "")
        item["undated"] = not day and "atom" not in item
        # A page is saved under a UTC time, so an evening run may stamp it with the next day.
        saved = _iso_day(source.get("fetched"))
        after = bool(saved) and (date.fromisoformat(saved) - timedelta(days=1)).isoformat() > cutoff
        item["late"] = day > cutoff or accession in excluded or item["undated"] and (after or bool(known.get("cutoff")))
        if passage_found(claim["passage"], source.get("content", ""), figure="atom" in item):
            item["quoted_passage"] = claim["passage"]
        ev[cid] = item
    # News can attach a filed amount to something else, so the filings' own statements of it go beside the news.
    origin = {cid: (sources or {}).get(item["claim"].get("source", ""), {}) for cid, item in ev.items()}
    filed = {item["text"]: _large_amounts(item["text"]) for cid, item in ev.items()
             if origin[cid].get("kind") == "sec" and not origin[cid].get("rival")}  # fmt: skip
    for cid, item in ev.items():
        if origin[cid].get("kind") == "web" and (amounts := _large_amounts(item["text"])):
            item["filed_as"] = " ".join(text for text, own in filed.items() if own & amounts)
    shown = scenarios_shown(judgments)
    for cid, calc in binding.calc_authorities(calcs, facts).items():
        if cid.startswith(VALUE_CALCS) and not shown:
            continue
        ev[cid] = {
            "kind": "calc",
            "atom": calc,
            "text": calc["label"],
            "issuer": binding.calc_scope(calc)[0],
            "currency": binding.output_currency(calc["unit"]),
        }
    for name, assumption in (assumptions or {} if shown else {}).items():
        values = {case: fmt(assumption[case], "percent") for case in ("lower", "base", "upper") if case in assumption}
        ev["assumption:" + name] = {"kind": "assumption", "text": name.replace("_", " "), "record": assumption,
                                    "shown": values}  # fmt: skip
    return ev | {cid: {**judgment, "text": judgment["label"]} for cid, judgment in (judgments or {}).items()}


def _iso_day(value: Any) -> str:
    """A source's date as an ISO day, or "" when it is missing or malformed."""
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
SCALE_WORDS = {word + end: value for word, value in SCALES.items() for end in ("", "s")}
MISSING = "not found in the sources"
SPELLED_AMOUNT = re.compile(WORDING["spelled_amount"], re.I)


def _large_amounts(text: str) -> set[float]:
    """Return the dollar amounts printed in millions or more, without round ones such as $1 billion."""
    found = re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)[\s-]*(million|billion|trillion)", text, re.I)
    return {float(number.replace(",", "")) * SCALE_WORDS[scale.lower()] for number, scale in found
            if len(re.sub(r"\D", "", number).strip("0")) > 1}  # fmt: skip


def quantitative(text: str) -> bool:
    """Return whether the text makes a quantitative claim."""
    return bool(numbers_in(text) or SPELLED_AMOUNT.search(text))


LABEL_SKIP = set(REPORT_LABELS["label_skip"].split())
BLANK_CELL = re.compile(WORDING["blank_cell"].replace("{missing}", MISSING), re.I)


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


NEGATION = re.compile(r"(?i)\b(?:no|not|never|nor|neither|none|without|cannot|few|fail\w*|\w+n['\u2019]t)\b")


def repeats(text: str, other: str) -> bool:
    """Return whether another sentence holds every word and number of a long enough one, in the same order."""
    words, others = ([w.strip(".,;:()") for w in t.casefold().split()] for t in (text, other))
    rest = iter(others)
    return (len(set(words)) >= 6 and all(word in rest for word in words)
            and len(NEGATION.findall(text)) == len(NEGATION.findall(other)))  # fmt: skip


REPEAT = "repeats another sentence in this section"


def drop_repeats(sec: Row, dropped: list[dict[str, str]]) -> None:
    """Remove repeated body sentences from a section and record their rejections."""
    body = [x for para in sec["paragraphs"] for x in para["sentences"]]
    outcomes = [{c for c in x["cites"] if c.startswith(("grade:", "scenario:"))} for x in body]
    gone: set[int] = set()
    for i, x in enumerate(body):
        if any(
            i != j
            and outcomes[i] == outcomes[j]
            and repeats(x["text"], y["text"])
            and not (i < j and repeats(y["text"], x["text"]))
            for j, y in enumerate(body)
        ):
            gone.add(id(x))
            dropped.append({"kind": "sentence", "section": sec["key"], "text": x["text"], "reason": REPEAT})
    for para in sec["paragraphs"]:
        para["sentences"] = [x for x in para["sentences"] if id(x) not in gone]


# "GLP-1", "5G", "Level 3" and "737 MAX" are names; "47%", "$812 million" and "340 stores" are not.
NAMED = re.compile(WORDING["named"])


def check_heading(text: str, known: str = "") -> str:
    """Refuse advice wording, and any number other than a year, a date or a name written alike in the evidence."""
    if BANNED.search(text):
        return "banned wording in a table heading"
    rest = re.sub(r"\b(?:(?:10-K|10-Q|8-K)(?:/A)?|(?:Q[1-4] )?(?:19|20)\d\d)\b", "", DATE_TOKEN.sub("", text))
    rest = re.sub(rf"\b(?:{MONTH})\.? \d{{1,2}}\b", "", rest, flags=re.I)  # "fiscal years ended December 31"
    # "Level 3" is a name where a sentence uses it, and "Deliveries 340" at the start of a line is a label and its figure.
    names = {
        m[0] for m in NAMED.finditer(known) if " " not in m[0] or re.search(r"\b[a-z]+,? \(?\Z", known[: m.start()])
    }
    rest = NAMED.sub(lambda m: "" if m[0] in names else m[0], rest)
    return "a number in a table heading" if re.search(r"\d", rest) else ""


GRADE_WORDING = re.compile(WORDING["grade_wording"])
CREDIT_RATING = re.compile(WORDING["credit_rating"])
CASE_WORDING = re.compile(r"\b(lower|base|upper|bear|bull) (?:-\s*)?(?:case|scenario)\b", re.I)
CASE_ALIASES = {"bear": "lower", "bull": "upper"}


def _check_judgment(text: str, cited: list[Row]) -> str:
    """No grade letters in prose, and a sentence citing a scenario is about that case: the first case it names."""
    passages = " ".join(item.get("quoted_passage", "") for item in cited if item["kind"] == "claim")
    for grade in GRADE_WORDING.finditer(text):  # an agency's credit rating of the debt is a fact, not a grade
        symbol = re.findall(r"(?<![A-Za-z])[A-F][+-]?(?![A-Za-z])", grade[0])[-1]
        filed = re.search(rf"(?<![\w+-]){re.escape(symbol)}(?![\w+-])", passages)
        if not (filed and CREDIT_RATING.search(text)):
            return "grade letters are supplied by the code scorecard"
    cases = [CASE_ALIASES.get(name, name) for name in map(str.casefold, CASE_WORDING.findall(text))]
    bound = {item["case"] for item in cited if item.get("kind") == "scenario"}
    if bound and (len(bound) != 1 or cases[:1] != list(bound)):
        return "scenario explanation must name and cite exactly its own case"
    return ""


MONTHS = {name.lower(): i for names in (month_name, month_abbr) for i, name in enumerate(names) if i} | {"sept": 9}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_TOKEN = re.compile(WORDING["date"].replace("{month}", MONTH), re.I)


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


def typed_statement(item: Row) -> str:
    """The statement the writer is shown for a filed figure or a calculation."""
    if "atom" not in item:
        return ""
    if item["kind"] == "calc":
        return binding.calc_phrase(item["atom"])
    return binding.figure_phrase(item["atom"], item["issuer"])


PERIOD_END = re.compile(r"\b(?:end(?:ed|ing|s)?(?: on)?|as of|as at|through|until)\s+$", re.I)
FISCAL_END = re.compile(r"(?:fiscal year ended|fiscal year from \S+ to|year to) ((?:19|20)\d\d)-(?:0[3-9]|1[0-2])-\d\d")


def _without_bound_dates(text: str, cited: list[Row]) -> str:
    dates = {(day, day) for item in cited for day in item.get("publication_dates", ())}
    months = {day[:7] for day, _ in dates} if re.search(r"\b(?:filed|published)\b", text) else set[str]()
    for item in cited:
        quote = f"{item.get('text', '')} {typed_statement(item)} {item.get('quoted_passage', '')}"
        # A filed form prints 03/31/2026. A date such as 03/04/2026 has two readings and supports neither.
        quote = re.sub(r"\b(0[1-9]|1[0-2])/(1[3-9]|2\d|3[01])/((?:19|20)\d\d)\b", r"\3-\1-\2", quote)
        if item["kind"] == "assumption":  # the fiscal years an assumption was measured from
            rows = [row for row in item["record"].get("observations", []) if not row.get("trailing")]
            quote += "".join(f" fiscal year ended {row['end']}" for row in rows)
        # A fiscal year ending March to December is named for that calendar year.
        if "atom" in item or item["kind"] == "assumption":
            dates.update((m[1], "FY") for m in FISCAL_END.finditer(quote))
        # The checked statement names the period that its passage's column heading or bare year only implies.
        quote = re.sub(r"(\bfiscal \d{4} and )(?=\d{4}\b)", r"\1fiscal ", quote, flags=re.I)
        windows = {m: window for m in DATE_TOKEN.finditer(quote) if (window := _date_window(m))}
        dates.update(windows.values())
        if "atom" not in item:  # a month holds an event whose day the evidence prints, unless a period ends that day
            months |= {start[:7] for m, (start, end) in windows.items()
                       if start == end and not PERIOD_END.search(quote[: m.start()])}  # fmt: skip

    def bound(m: re.Match[str]) -> bool:
        """Whether the evidence prints this date, or a day in this month."""
        month_alone = m["month"] and not (m["lead"] or m["day"])
        window = _date_window(m)
        return window in dates or bool(month_alone and window and window[0][:7] in months)

    return DATE_TOKEN.sub(lambda m: "" if bound(m) else m[0], text)


FALL = r"\b(?:fell|declined?|decreased?|dropped|drop|shrank|down|loss|lower|fall)\b"  # words a display of -2.8%
LABEL_PHRASE = re.compile(r"(?<![\w.])(\d[\d,.]*)[- ]([a-zA-Z]{4})|[A-Z][\w&]* \d[\d,.]*\d(?![\w.])")
COMPARISON = re.compile(r"\b(higher|lower|greater|bigger|top|leading|than|larger|smaller|largest|smallest|rank\w*|exceed\w*|ahead|behind|surpass\w*)\b", re.I)  # fmt: skip


def check_sentence(s: Row, ev: dict[str, Row], allow_empty: bool = False, label: list[str] | None = None) -> str:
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
    if unknown := [c for c in s["cites"] if c not in ev]:
        return f"cites unknown items {unknown[:3]}"
    if m := BANNED.search(text):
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
    currencies = {code for item in cited if re.fullmatch("[A-Z]{3}", code := item.get("currency", ""))}
    foreign = currencies - {"USD"}
    issuers = {item["issuer"] if "atom" in item else "" for item in cited}
    own_figures = len(cited) > 1 and len(issuers) == 1 and "" not in issuers  # one company's filed figures compared
    if foreign and (len(currencies) > 1 or COMPARISON.search(text) and not own_figures):
        return "not comparable: different reporting currencies"
    if is_quant and foreign and any(currency not in text for currency in foreign):
        return "name the reporting currency"
    return ""


def _displays(item: Row) -> list[str]:
    """The values a cited item shows the writer, each of which may be copied into a sentence."""
    if "atom" in item:
        return [binding.calc_display(item["atom"]) if item["kind"] == "calc" else binding.display(item["atom"])]
    if item["kind"] == "assumption":
        return list(item.get("shown", {}).values())
    if item["kind"] == "scenario":
        record = item["record"]
        value = [record["per_share"] + " per share"] if "per_share" in record else []
        value += [
            effect.partition(" ")[2] for effect in record.get("each_input_alone_against_the_base_value", {}).values()
        ]
        return value + [a["value"] for a in record.get("assumptions", {}).values()]
    return []


NUMBER_SCALE = re.compile(rf"(\d[\d,]*(?:\.\d+)?)(?:[\s-]*({'|'.join(SCALES)})s?\b)?", re.I)


def _digit_scales(text: str) -> list[tuple[str, str]]:
    """Each number of a text by its digits, with the scale word after it, if any."""
    return [(min(numbers_in(number), key=len), scale.lower()) for number, scale in NUMBER_SCALE.findall(text)]


def _only_at_another_scale(text: str, filed: str) -> bool:
    """Whether an amount shares its digits with the evidence but not its scale: "$81,412 million" for thousand."""
    written, known = _digit_scales(text), dict[str, set[str]]()
    for digits, scale in _digit_scales(filed):
        known.setdefault(digits, set()).add(scale)
    scaled = any(scale for _, scale in written)  # the first number of "$10 to $12 million" takes the scale of the last
    return any(
        any(at := known.get(digits, set())) and scale not in at and (scale or not scaled) for digits, scale in written
    )


def _check_bound_numbers(remaining: str, evidence: list[Row]) -> str:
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
        for site in item.get("sites", ()):
            rest = re.sub(rf"\b{re.escape(site)}\b", " ", rest, flags=re.I)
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
    bare_year = re.compile(
        rf"(?<![\w.,$£€])(?<![$£€] )(?<!USD )(?:19|20)\d\d{unit}(?!\s*(?:%|percent\b|dollars?\b))", re.I
    )
    filed = " ".join(i["quoted_passage"] + " " + i["text"] for i in evidence if i.get("quoted_passage")).lower()
    years.update(bare_year.findall(filed))
    rest = bare_year.sub(lambda m: " " if m[0] in years else m[0], rest)
    # $4,500 million may be restated as $4.5 billion, with its sign. A figure shown to the writer is copied as shown.
    typed = {_scaled(m)[1] for item in evidence for d in _displays(item) for m in AMOUNT_RE.finditer(d)}
    amounts = [_scaled(m)[:3] for m in AMOUNT_RE.finditer(filed)]
    printed = {a for a in amounts if 1e6 <= a[1] not in typed}
    for currency, size, *_ in map(_scaled, AMOUNT_RE.finditer(rest)):
        if currency and any(a[1] == size for a in amounts) and not any(a[:2] == (currency, size) for a in amounts):
            return "amount in another currency than its evidence"
    if _only_at_another_scale(rest, filed):
        return "amount at another scale than its evidence"
    rest = AMOUNT_RE.sub(lambda m: " " if _scaled(m)[:3] in printed else m[0], rest)
    left, spelled = numbers_in(rest), [m[0].lower() for m in SPELLED_AMOUNT.finditer(rest)]
    if not left and not spelled:
        return ""
    # A number or spelled amount from a cited claim's passage, found word for word in its saved source, or from the
    # checked statement of it, passes. The independent checker still binds each one to its period, unit and subject.
    if (
        not left & shown
        and filed
        and left <= numbers_in(bare_year.sub(" ", filed))
        and all(word in filed for word in spelled)
    ):
        return ""
    return "numeric occurrence has no matching typed fact in its issuer, metric, period and unit scope"


def cell_where(table: Row, row: Row, i: int) -> str:
    """Where a table cell sits: its table, row label and column heading."""
    label = style_amounts(row["cells"][0]["text"]) if row["cells"] else ""
    col = table["columns"][i] if i < len(table.get("columns", [])) else ""
    return f'table "{table.get("title", "")}", row "{label}", column "{col}"'


HEADING = "paragraph heading"
FIXED_ROWS: list[str] = REPORT_LABELS["fixed_rows"]  # labels the instructions dictate, which state no fact


def _paragraphs(sec: Row) -> Iterator[tuple[list[Any], Row]]:
    for i, paragraph in enumerate(sec.get("paragraphs", [])):
        yield ["paragraphs", i], paragraph
    yield ["meaning"], sec.get("meaning", {})


def _units(sec: Row) -> Iterator[tuple[str, Row, str]]:
    """Yield each sentence and each table cell other than a generated placeholder."""
    for path, paragraph in _paragraphs(sec):
        kind = "meaning" if path == ["meaning"] else "paragraph"
        if kind == "paragraph" and paragraph.get("heading") and paragraph.get("heading_cites"):
            yield HEADING, {"text": paragraph["heading"], "cites": paragraph["heading_cites"]}, HEADING
        for sentence in paragraph.get("sentences", []):
            yield kind, sentence, ""
    for table in sec.get("tables", []):
        for row in table["rows"]:
            for i, cell in enumerate(row["cells"]):
                if (cell["cites"] or cell["text"] != MISSING) and (i or cell["text"] not in FIXED_ROWS):
                    yield "cell", cell, cell_where(table, row, i)


def bad_headings(table: Row, ev: Row) -> Iterator[tuple[list[Any], str, str]]:
    """Yield the path, text and fault of each table title or column heading that cannot be printed."""
    cited = {c for row in table["rows"] for cell in row["cells"] for c in cell["cites"] if c in ev}
    known = "\n".join(f"{ev[c]['text']}\n{ev[c].get('quoted_passage', '')}" for c in cited)
    for i, text in enumerate([table["title"], *table["columns"]]):
        if why := check_heading(text, known):
            yield ["columns", i - 1] if i else ["title"], text, why


def unit_key(x: Row, where: str = "") -> str:
    """Hash a sentence and its location for review lookup."""
    parts = [x["text"], sorted(x["cites"])] + ([where] if where else [])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def _display_key(x: Row, where: str = "") -> str:
    return unit_key({**x, "text": style_amounts(x["text"])}, where)


def _verdict(verdicts: Row, x: Row, where: str = "") -> Row:
    return verdicts.get(unit_key(x, where)) or verdicts.get(_display_key(x, where)) or {}


def _review_reason(verdicts: Row | None, x: Row, where: str = "") -> str:
    if verdicts is None or not x["cites"]:
        return ""
    verdict = _verdict(verdicts, x, where)
    if verdict.get("verdict") == "supported":
        return ""
    return f"checker: says more than its cited items ({verdict.get('reason', 'no verdict')})"


class _DraftCheck:
    def __init__(self, ev: Row, names: tuple[str, ...], review: Row | None) -> None:
        self.ev = ev
        self.names = names
        self.verdicts = review.get("verdicts", {}) if review is not None else None
        self.dropped: list[dict[str, str]] = []

    def _bound_cell(self, cell: Row) -> bool:
        return bool(cell["cites"]) and quantitative(cell["text"]) and not check_sentence(cell, self.ev)

    def _check_headings(self, paragraphs: list[Row], own: list[list[str]]) -> None:
        """Judge each heading on the evidence of all the paragraphs under it."""
        for i, para in enumerate(paragraphs):
            head = para.get("heading", "").strip()
            under = takewhile(lambda j: not paragraphs[j].get("heading", "").strip(), range(i + 1, len(paragraphs)))
            unit = {"text": head, "cites": list(dict.fromkeys(c for j in (i, *under) for c in own[j]))}
            refused = _review_reason(self.verdicts, unit, HEADING)
            if len(head.split()) > 8 or check_heading(head) or numbers_in(head) or refused:
                head = ""
            para.update(heading=head, heading_cites=unit["cites"])
        for para, later in pairwise(paragraphs):  # a heading whose own paragraph is gone stands above the next one
            if not para["sentences"] and not later["heading"]:
                later.update(heading=para["heading"], heading_cites=para["heading_cites"])

    def _check_paragraphs(self, sec: Row) -> None:
        own: list[list[str]] = []
        body = [style_amounts(s["text"]) for para in sec["paragraphs"] for s in para["sentences"]]
        for _, para in _paragraphs(sec):
            keep = []
            cites: list[str] = []  # fixed before the checker's rejections, so that a heading's verdict stays its own
            for s in para["sentences"]:
                why, shown = check_sentence(s, self.ev), style_amounts(s["text"])
                cites += [] if why else s["cites"]
                unread = self.verdicts is not None and not _verdict(self.verdicts, s)  # no review is sent a repeat
                if not why and unread and sum(repeats(shown, text) for text in body) > 1:
                    why = REPEAT
                if why := why or _review_reason(self.verdicts, s):
                    self.dropped.append({"kind": "sentence", "section": sec["key"], "text": s["text"], "reason": why})
                else:
                    keep.append({**s, "text": shown})
            para["sentences"] = keep
            own.append(cites)
        drop_repeats(sec, self.dropped)
        self._check_headings(sec["paragraphs"], own)
        sec["paragraphs"] = [p for p in sec["paragraphs"] if p["sentences"]]

    def _check_row(self, table: Row, row: Row, section: str) -> bool:
        refs = list(dict.fromkeys(c for cell in row["cells"] for c in cell["cites"] if c in self.ev))
        context = [*self.names, *(self.ev[c].get("label_text", self.ev[c]["text"]) for c in refs)]
        bound_row = any(map(self._bound_cell, row["cells"][1:]))
        fixed = bool(row["cells"]) and row["cells"][0]["text"] in FIXED_ROWS
        for i, cell in enumerate(row["cells"]):
            if not cell["cites"] and i and BLANK_CELL.fullmatch(cell["text"].strip()):
                cell = {"text": MISSING, "cites": []}
            elif fixed and i == 0:
                cell = {**cell, "cites": []}  # it takes the citations of its row
            label_is_bound = i == 0 and (fixed or bound_row and not cell["cites"] and not BANNED.search(cell["text"]))
            why = "" if label_is_bound else check_sentence(cell, self.ev, True, context if i == 0 else None)
            if not why and i == 0 and not cell["cites"]:
                cell = {**cell, "cites": refs}
                why = "" if refs or fixed else "cites nothing"
            if i or not fixed:
                why = why or _review_reason(self.verdicts, cell, cell_where(table, row, i))
            if why:
                self.dropped.append({"section": section, "text": cell["text"], "reason": "table cell " + why})
                if i == 0:
                    reason = "table row removed: its label did not pass"
                    self.dropped.append({"section": section, "text": cell["text"], "reason": reason, "why": why})
                    return False
                row["cells"][i] = {"text": MISSING, "cites": [], "failed": True}
            else:
                row["cells"][i] = {**cell, "text": style_amounts(cell["text"])}
        cells = row["cells"]
        return bool(cells) and (fixed or len(cells) == 1 or any(c["text"] != MISSING for c in cells[1:]))

    def _check_tables(self, sec: Row) -> None:
        for table in sec["tables"]:
            title = table["title"]
            if bad := next(bad_headings(table, self.ev), None):
                self.dropped.append({"section": sec["key"], "text": bad[1], "reason": "table " + bad[2]})
                table["rows"] = []
                continue
            retained = []
            bound_columns = set()
            for row in table["rows"]:
                written = [cell["text"] for cell in row["cells"]]  # a restyled amount is no longer the filed text
                if not self._check_row(table, row, sec["key"]):
                    continue
                cells = row["cells"]
                bound = {i for i, cell in enumerate(cells) if self._bound_cell({**cell, "text": written[i]})}
                if quantitative(cells[0]["text"]) and not bound - {0}:
                    continue
                retained.append(row)
                bound_columns.update(bound)
            if (quantitative(title) and not bound_columns - {0}) or any(
                quantitative(col) and i not in bound_columns for i, col in enumerate(table["columns"])
            ):
                self.dropped.append({"section": sec["key"], "text": title, "reason": "unbound number in table heading"})
                retained = []
            failed = [cell.get("failed", False) for row in retained for cell in row["cells"]]
            table["rows"] = retained if sum(failed) * 3 <= len(failed) else []
        sec["tables"] = [table for table in sec["tables"] if table["rows"]]


def check_report(draft: Row, ev: dict[str, Row], names: tuple[str, ...] = (),
                 review: Row | None = None) -> tuple[Row, list[dict[str, str]]]:  # fmt: skip
    """Filter a draft against evidence and optional review, returning the report and rejection log."""
    sections = [deepcopy(s) for key, _ in SECTIONS for s in draft.get("sections", []) if s["key"] == key]
    checker = _DraftCheck(ev, names, review)
    for sec in sections:
        sec.setdefault("meaning", {"sentences": []})
        if sec["key"] == "competitors":  # code builds the competitor table
            sec["tables"] = []
        checker._check_paragraphs(sec)
        checker._check_tables(sec)
    return {"sections": sections}, checker.dropped


_SAME_CURRENCY = {"US$": "$", "USD": "$", "EUR": "€", "GBP": "£", "CNY": "RMB", "CAD": "C$", "AUD": "A$", "HKD": "HK$", "TWD": "NT$"}  # fmt: skip
AMOUNT_RE = re.compile(WORDING["amount"], re.I)
OTHER_DOLLAR = re.compile(WORDING["other_dollar"], re.I)  # "CAD $5", "$5 (Canadian dollars)"; \0 stands for the amount


def _scaled(m: re.Match[str]) -> tuple[str, Decimal, bool, str]:
    """Read a printed amount as its currency, full value, whether a minus sign or bracket precedes it, and scale."""
    currency, digits, scale = m.group(1, 2, 3) if m[1] else ("", m["count"], "thousand")
    word, before = (scale or "").lower(), m.string[max(0, m.start() - 20) : m.start()]
    below = re.search(r"(?:[-\u2212\u2013(]|\bminus|\bnegative)\s?$", before, re.I)
    currency = _SAME_CURRENCY.get(currency.strip().upper(), currency.strip().upper())
    if other := OTHER_DOLLAR.search(f"{before}\0{m.string[m.end() : m.end() + 30]}"):
        currency = f"{other[0].casefold().strip(' (')}{currency}"
    return currency, Decimal(digits.replace(",", "")) * Decimal(SCALE_WORDS.get(word, 1)), bool(below), word


def style_amounts(text: str) -> str:
    """Money in one style: "$3,219,500 thousand" becomes "$3.2195 billion", keeping every digit the source gave and
    adding none. An amount already in its largest scale is left as written. The checks ran on the original."""

    def one(m: re.Match[str]) -> str:
        """Restate a single scaled amount in the largest scale it reaches."""
        _, value, _, scale = _scaled(m)
        word = next((word for word in ("trillion", "billion", "million") if value >= Decimal(SCALE_WORDS[word])), "")
        if not word or scale in ("", word):
            return m[0]
        currency = re.sub(r"(?<=[$€£])\s", "", m[1] or "")
        return f"{currency}{(value / Decimal(SCALE_WORDS[word])).normalize():,f} {word}"

    return AMOUNT_RE.sub(one, text)
