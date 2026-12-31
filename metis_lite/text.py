"""HTML to text, and the word-for-word passage check."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from typing import TYPE_CHECKING

from .reference_data import SOURCE_REFERENCE

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .reader_ixbrl import Mark

BLOCK_TAGS = set(SOURCE_REFERENCE["html_block_tags"])
SKIP_TAGS = {"script", "style", "noscript", "head", "ix:header", "svg", "template", "iframe"}
CELL_TAGS = {"td", "th"}
VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "wbr", "col", "area", "base", "source"}
WRAP = 400


@dataclass
class _Table:
    row: list[str] = field(default_factory=list)
    continuation: dict[int, int] = field(default_factory=dict)
    span: tuple[int, int] = (1, 1)
    facts: dict[int, list[Mark]] = field(default_factory=dict)

    def next_column(self) -> int:
        """Fill columns still occupied by a cell from an earlier row."""
        while len(self.row) in self.continuation:
            self.row.append("")
        return len(self.row)

    def place(self, value: str, facts: list[Mark]) -> None:
        """Reserve the cell's full rectangle while anchoring evidence at its first column."""
        first = self.next_column()
        width, height = self.span
        self.row.append(value.replace("|", "\\|"))
        self.row.extend([""] * (width - 1))
        if height > 1:
            self.continuation.update(dict.fromkeys(range(first, first + width), height))
        if facts:
            self.facts[first] = facts
        self.span = (1, 1)


def _span(value: str | None) -> int:
    return min(int(value), 1000) if value and re.fullmatch(r"[1-9]\d{0,3}", value) else 1


class FilingDocument(HTMLParser):
    """Extract visible lines and table rows; retain blank cells and inline positions for the filing reader."""

    def __init__(self, *, physical_rows: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.physical_rows = physical_rows
        self.lines: list[str] = []
        self.parts: list[str] = []
        self.links: set[str] = set()
        self.hidden: list[str] = []
        self.tables: list[_Table] = []
        self.open_facts: list[tuple[int, dict[str, str | None]]] = []
        self.marks: list[tuple[int, int, dict[str, str | None]]] = []
        self.coordinates: dict[str, list[Mark]] = {}

    def _facts(self) -> list[Mark]:
        facts = []
        for start, end, attributes in self.marks:
            original = "".join(self.parts[start:end])
            token = squash(original)
            if not token:
                continue
            leading = original[: len(original) - len(original.lstrip())]
            before = squash("".join(self.parts[:start]) + leading + "x")[:-1]
            facts.append((len(before), token, attributes))
        self.marks.clear()
        self.open_facts.clear()
        return facts

    def _flush(self) -> None:
        line = squash("".join(self.parts))
        for offset, token, attributes in self._facts():
            if line[offset : offset + len(token)] == token:
                key = f"{len(self.lines)}:{offset}:{offset + len(token)}"
                self.coordinates.setdefault(key, []).append((offset, token, attributes))
        if line:
            self.lines.append(line)
        self.parts.clear()

    def _cell(self, table: _Table) -> None:
        value = squash("".join(self.parts))
        if self.physical_rows:
            table.place(value, self._facts())
        elif value:
            table.row.append(value)
        self.parts.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Read visible text, preserving physical table rows and blank columns."""
        attributes = dict(attrs)
        if tag not in VOID_TAGS and (
            self.hidden
            or tag in SKIP_TAGS
            or (self.physical_rows and (tag == "ix:hidden" or "hidden" in attributes))
            or "display:none" in (attributes.get("style") or "").replace(" ", "").lower()
        ):
            self.hidden.append(tag)
        if self.hidden:
            return
        if self.physical_rows and tag == "ix:nonfraction":
            self.open_facts.append((len(self.parts), attributes))
        if self.physical_rows and tag == "a" and (href := attributes.get("href")):
            self.links.add(href)
        if tag == ("table" if self.physical_rows else "tr"):
            self._finish_block()
            if self.physical_rows:
                self.lines.append("[table]")
            self.tables.append(_Table())
        elif tag in CELL_TAGS and self.tables:
            if self.physical_rows:
                self.tables[-1].span = (_span(attributes.get("colspan")), _span(attributes.get("rowspan")))
            else:
                self._cell(self.tables[-1])
        elif tag in BLOCK_TAGS or (not self.physical_rows and tag == "hr"):
            self._break()

    def _break(self) -> None:
        if self.tables:
            self.parts.append(" ")
        else:
            self._flush()

    def _finish_block(self) -> None:
        if self.tables and not self.physical_rows:
            table = self.tables.pop()
            self._cell(table)
            if table.row:
                self.lines.append(join_cells(table.row))
        else:
            self._flush()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Treat a self-closed line break as a break in the visible text."""
        if self.physical_rows:
            super().handle_startendtag(tag, attrs)
        elif not self.hidden and tag in ("br", "hr"):
            self._break()

    def handle_endtag(self, tag: str) -> None:
        """Close a visible block or table row."""
        if self.hidden:
            if tag in self.hidden:
                last = len(self.hidden) - self.hidden[::-1].index(tag) - 1
                del self.hidden[last:]
            return
        if tag == "ix:nonfraction" and self.open_facts:
            start, attributes = self.open_facts.pop()
            self.marks.append((start, len(self.parts), attributes))
        if self.tables and tag in CELL_TAGS:
            self._cell(self.tables[-1])
        elif self.tables and tag == "tr" and self.physical_rows:
            table = self.tables[-1]
            table.next_column()
            for col, facts in table.facts.items():
                self.coordinates[f"{len(self.lines)}:{col}"] = facts
            table.facts.clear()
            self.lines.append(" | ".join(table.row))
            table.row.clear()
            table.continuation = {col: count - 1 for col, count in table.continuation.items() if count > 1}
        elif tag == "table" or (tag == "tr" and not self.physical_rows):
            self._finish_block()
            if self.physical_rows and self.tables:
                self.tables.pop()
                self.lines.append("[/table]")
        elif tag in BLOCK_TAGS:
            self._break()

    def handle_data(self, data: str) -> None:
        """Collect a visible text fragment."""
        if not self.hidden:
            self.parts.append(data)

    def finish(self) -> str:
        """Produce stable LF-delimited text with an unwrapped line for each table row."""
        self.close()
        self._finish_block()
        if self.physical_rows:
            return "\n".join(self.lines) + "\n"
        return "\n".join(part for line in self.lines for part in wrap(line)) + "\n"


def squash(s: str) -> str:
    """Collapse whitespace in the supplied string to single spaces."""
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def join_cells(cells: list[str]) -> str:
    """Join table cells with ' | ', gluing '$' to the next cell and ')' or '%' to the previous one."""
    merged: list[str] = []
    for cell in cells:
        if merged and (cell in (")", "%", ")%") or merged[-1] in ("$", "(", "$(")):
            sep = "" if cell in (")", "%", ")%") or merged[-1] in ("(", "$(") else " "
            merged[-1] = merged[-1] + sep + cell
        else:
            merged.append(cell)
    return " | ".join(merged)


def wrap(line: str) -> list[str]:
    """Wrap a line of text at the width of a saved filing and return the wrapped lines."""
    parts: list[str] = []
    while len(line) > WRAP:
        cut = line.rfind(" ", 0, WRAP)
        cut = cut if cut > 0 else WRAP
        parts.append(line[:cut])
        line = line[cut:].lstrip()
    parts.append(line)
    return parts


def html_to_text(raw: str) -> str:
    """Convert the supplied HTML into readable text with table rows."""
    raw = re.sub(r"<ix:header>.*?</ix:header>", " ", raw, flags=re.S | re.I)
    end = raw.rfind(">") + 1  # tags that are never closed after this point would take the parser hours
    raw = raw[:end] + re.split(r"<(?=[a-zA-Z/!])", raw[end:], maxsplit=1)[0]
    parser = FilingDocument(physical_rows=False)
    parser.feed(raw)
    return html.unescape(parser.finish())


_TRANS = str.maketrans(SOURCE_REFERENCE["text_translations"])


def normalize(s: str) -> str:
    """The fixed normalisation used before matching: Unicode form, quotes, dashes, spacing, case."""
    s = unicodedata.normalize("NFKC", s).translate(_TRANS)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;:)%])", r"\1", s)
    s = re.sub(r"([($])\s+", r"\1", s)
    return s.strip().casefold()


# Hundreds of passages can cite one filing. Key the bounded cache by exact content, never by path.
normalized_source = lru_cache(maxsize=16)(normalize)


def passage_found(passage: str, source_text: str, *, figure: bool = False) -> bool:
    """True when the passage appears word for word (after normalize) in the source text."""
    p = normalize(passage)
    if len(p) < (1 if figure else 12) or "..." in p or "…" in passage:
        return False
    src = normalized_source(source_text)
    start = src.find(p)
    while start >= 0:  # whole words only: "profitable" must not match inside "unprofitable"
        end = start + len(p)
        before, after = src[max(0, start - 2) : start], src[end : end + 2]
        # A digit at either edge must not continue a number outside the passage, as in 1.5 or 2,115.
        cuts_word = p[0].isalnum() and before[-1:].isalnum() or p[-1].isalnum() and after[:1].isalnum()
        edges = (before + p[:2], p[-2:] + after)
        if not cuts_word and not any(re.search(r"\d[.,]\d", edge) for edge in edges):
            return True
        start = src.find(p, start + 1)
    return False


def word_count(s: str) -> int:
    """Count whitespace-delimited words in the supplied string."""
    return len(s.split())


NUM_RE = re.compile(r"(?<![\w.])\(?-?\$?\d[\d,]*(?:\.\d+)?\)?")


def parse_number(text: str) -> float | None:
    """Parse a printed number such as '1,234.5', '(12)' or '$3.10'. Parentheses mean negative."""
    t = text.strip().replace("$", "").replace(",", "").replace(" ", "")
    neg = t.startswith("(") and t.endswith(")") or t.startswith("-")
    t = t.strip("()-%")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def name_pattern(name: str) -> str:
    """Match a company name whatever punctuation a filing prints between its words."""
    return r"\b" + r"[^\w\n]{0,3}".join(map(re.escape, re.findall(r"\w+", name))) + r"\b"


def display_name(name: str, filing: str = "") -> str:
    """Write an SEC company name the way its own filing most often does, else with conventional capitals."""
    name = re.sub(r"\s*[/\\]\s*[A-Z]{2,}[/\\]?$", "", name.strip())
    first, *rest = re.findall(r"\w+|&", name.upper()) or [""]
    forms = SOURCE_REFERENCE["name_forms"]
    for i in range(3):  # the SEC puts a founder's surname first, as in SCHWAB CHARLES CORP
        if forms.keys() & rest[:i]:
            break
        words = [forms.get(word) or r"[.'’]?".join(word) for word in (*rest[:i], first, *rest[i:])]
        printed = re.findall(r"\b" + r"[^\w\n]{0,3}".join(words) + r"\b\.?", filing, re.I)
        if written := [s for s in printed if s not in (s.upper(), s.lower())]:
            return re.sub(r"(\w{5})\.$", r"\1", max(written, key=written.count))  # a full stop, not Corp. or Inc.
    if name != name.upper():
        return name
    small = ("OF", "AND", "THE", "FOR")
    return re.sub(r"[A-Z][A-Z'’]*", lambda m: m[0].lower() if m[0] in small and m.start() else m[0].capitalize(), name)


def company_name(company: Mapping[str, object]) -> str:
    """The reader-facing company name saved with the run, else its SEC name tidied."""
    shown, name = company.get("display_name"), company.get("name")
    return shown if isinstance(shown, str) and shown.strip() else display_name(name) if isinstance(name, str) else ""


def numbers_in(s: str) -> set[str]:
    """Digit strings in a text, without commas or signs, for the writer's number check."""
    printed = {number.replace(",", "") for number in re.findall(r"\d[\d,]*(?:\.\d+)?", s)}
    return printed | {number.rstrip("0").rstrip(".") for number in printed if "." in number}
