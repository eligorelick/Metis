"""HTML to text, and the word-for-word passage check."""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser

BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "section", "article", "header", "footer", "ul", "ol", "dt", "dd", "pre", "blockquote",
}  # fmt: skip
SKIP_TAGS = {"script", "style", "noscript", "head", "ix:header", "svg", "template", "iframe"}
CELL_TAGS = {"td", "th"}
VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "wbr", "col", "area", "base", "source"}
WRAP = 400


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.buf: list[str] = []
        self.cells: list[str] | None = None
        self.skip = 0
        self.hidden_stack: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in VOID_TAGS:
            self.handle_startendtag(tag, attrs)
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        if tag in SKIP_TAGS or "display:none" in style:
            self.skip += 1
            self.hidden_stack.append(True)
            return
        self.hidden_stack.append(False)
        if self.skip:
            return
        if tag == "tr":
            self._flush()
            self.cells = []
        elif tag in CELL_TAGS:
            self._end_cell()
        elif tag in BLOCK_TAGS:
            self._break()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("br", "hr") and not self.skip:
            self._break()

    def _break(self) -> None:
        if self.cells is not None:
            self.buf.append(" ")
        else:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        hidden = self.hidden_stack.pop() if self.hidden_stack else False
        if hidden:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in CELL_TAGS:
            self._end_cell()
        elif tag == "tr":
            self._end_row()
        elif tag == "table":
            self._flush()
        elif tag in BLOCK_TAGS:
            self._break()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)

    def _end_cell(self) -> None:
        if self.cells is None:
            return
        cell = squash("".join(self.buf))
        self.buf = []
        if cell:
            self.cells.append(cell)

    def _end_row(self) -> None:
        self._end_cell()
        if self.cells:
            self.lines.append(join_cells(self.cells))
        self.cells = None

    def _flush(self) -> None:
        if self.cells is not None:
            self._end_row()
            return
        line = squash("".join(self.buf))
        self.buf = []
        if line:
            self.lines.append(line)

    def text(self) -> str:
        self._flush()
        out: list[str] = []
        for line in self.lines:
            out.extend(wrap(line))
        return "\n".join(out) + "\n"


def squash(s: str) -> str:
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


def wrap(line: str, width: int = WRAP) -> list[str]:
    parts: list[str] = []
    while len(line) > width:
        cut = line.rfind(" ", 0, width)
        cut = cut if cut > 0 else width
        parts.append(line[:cut])
        line = line[cut:].lstrip()
    parts.append(line)
    return parts


def html_to_text(raw: str) -> str:
    raw = re.sub(r"<ix:header>.*?</ix:header>", " ", raw, flags=re.S | re.I)
    parser = _Extractor()
    parser.feed(raw)
    parser.close()
    return html.unescape(parser.text())


_TRANS = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
        "“": '"', "”": '"', "„": '"', "″": '"',
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
        " ": " ", " ": " ", " ": " ", "|": " ", "•": " ", "·": " ",
        "\u200b": "", "\u2060": "", "\ufeff": "",  # zero-width characters some filings put in cells
    }
)  # fmt: skip


def normalize(s: str) -> str:
    """The fixed normalisation used before matching: Unicode form, quotes, dashes, spacing, case."""
    s = unicodedata.normalize("NFKC", s).translate(_TRANS)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;:)%])", r"\1", s)
    s = re.sub(r"([($])\s+", r"\1", s)
    return s.strip().casefold()


def passage_found(passage: str, source_text: str) -> bool:
    """True when the passage appears word for word (after normalize) in the source text."""
    p = normalize(passage)
    if len(p) < 12 or "..." in p or "…" in passage:
        return False
    src = normalize(source_text)
    start = src.find(p)
    while start >= 0:  # whole words only: "profitable" must not match inside "unprofitable"
        end = start + len(p)
        before_ok = start == 0 or not (p[0].isalnum() and src[start - 1].isalnum())
        after_ok = end == len(src) or not (p[-1].isalnum() and src[end].isalnum())
        if before_ok and after_ok:
            return True
        start = src.find(p, start + 1)
    return False


def word_count(s: str) -> int:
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


def numbers_in(s: str, *, canonical_only: bool = False) -> set[str]:
    """Digit strings in a text, without commas or signs, for the writer's number check."""
    out: set[str] = set()
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", s):
        v = m.group().replace(",", "").rstrip(".")
        if not canonical_only:
            out.add(v)
        out.add(v.rstrip("0").rstrip(".") if "." in v else v)
    return out
