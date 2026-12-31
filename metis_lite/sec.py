"""Download filings from SEC EDGAR: rate limited, cached, and patient when refused."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from calendar import monthrange
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from .filing_types import FilingDetails, FilingSource
from .reference_data import FILING_REFERENCE, SOURCE_REFERENCE
from .source_records import response_body
from .storage import write, write_bytes, write_evidence
from .text import display_name, html_to_text, name_pattern

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # optional settings file in the program folder
MIN_INTERVAL = 0.5  # at most 2 requests a second
REFUSAL_WAITS = [600, 1200, 2400]  # seconds: wait at least 10 minutes, then longer
RETRY_WAITS = (2, 10, 30, 60)  # seconds before asking again after a server error or a dropped connection

SUBMISSIONS = "https://data.sec.gov/submissions/"
COMPANY_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
FORM_10K = ("10-K", "10-K405", "10-KT")
FORM_10Q = ("10-Q",)
FORM_PROXY = ("DEF 14A",)
FORM_8K = ("8-K", "8-K/A")

ITEM_NAMES_10K: dict[str, str] = FILING_REFERENCE["item_names_10k"]
ITEM_NAMES_10Q: dict[str, str] = FILING_REFERENCE["item_names_10q"]


class SecRefused(RuntimeError):
    """A filing request that the SEC client cannot fulfill under its access rules."""


def edgar_contact() -> str:
    """Return the configured EDGAR contact from the environment or local settings."""
    value = os.environ.get("EDGAR_CONTACT", "")
    if not value and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("EDGAR_CONTACT="):
                value = line.split("=", 1)[1].strip().strip("'\"")
    if "@" not in value:
        raise RuntimeError("EDGAR_CONTACT is missing: set it to a name and email address.")
    if not header_safe(value):
        raise RuntimeError(HEADER_SAFE)
    return value


HEADER_SAFE: str = SOURCE_REFERENCE["contact_characters"]


def header_safe(contact: str) -> bool:
    """Return whether the contact can travel in the User-Agent header, which HTTP encodes as Latin-1."""
    return contact.isprintable() and all(ord(c) < 256 for c in contact)


def _json_object(url: str, body: bytes) -> dict[str, Any]:
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object from the SEC.")
    if match := re.search(r"/CIK(\d{10})\.json$", url):
        cik = str(data.get("cik", match[1]))
        if not cik.isdecimal() or int(cik) != int(match[1]):
            raise ValueError("The saved SEC data belong to another issuer.")
    return data


class SecClient:
    """A file cache, refusal handling and a limiter shared by every process that uses the same cache folder."""

    def __init__(self, cache_dir: Path, contact: str | None = None, log: Any = print, waits: Any = RETRY_WAITS) -> None:
        self.cache_dir, self.log, self.waits, self.requests = cache_dir, log, waits, 0
        self.contact = contact or edgar_contact()

    def get(self, url: str, max_age: float | None = None, expect_json: bool = False) -> bytes:
        """Fetch a URL through the cache. max_age None means the cached copy never expires."""
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        path = self.cache_dir / key
        if path.exists() and (max_age is None or max_age > 0 and time.time() - path.stat().st_mtime < max_age):
            return path.read_bytes()
        for wait in (*REFUSAL_WAITS, 0):
            try:
                body = self._fetch(url, expect_json)
                break
            except SecRefused as exc:
                self._refuse(wait or REFUSAL_WAITS[-1])  # every process using this cache pauses too
                if not self.waits or not wait:  # keep the shared pause even for an interactive search
                    raise
                self.log(f"SEC refused the request ({exc}); waiting {wait // 60} minutes before retrying.")
        write_bytes(path, body)
        write_bytes(path.with_suffix(".url"), url.encode())
        return body

    def _refuse(self, seconds: float) -> None:  # the longest pause asked for wins; nothing is sent until it ends
        self._with_gate(lambda g, now: g.update(refused_until=max(g.get("refused_until", 0.0), now + seconds)))

    def _gate(self) -> None:
        """Wait for a request slot: at most 2 a second across processes, none during a refusal pause."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # a slot is granted only when it is due now, so a pause set while waiting is respected
        while (wait := self._with_gate(self._take_slot)) > 0:
            if not self.waits and wait > MIN_INTERVAL:
                raise ConnectionError("SEC requests are paused after a refusal.")
            time.sleep(min(wait, 60.0))

    @staticmethod
    def _take_slot(gate: dict[str, float], now: float) -> float:
        wait = max(gate.get("refused_until", 0.0) - now, gate.get("last", 0.0) + MIN_INTERVAL - now, 0.0)
        if wait <= 0:
            gate["last"] = now
        return wait

    def _with_gate(self, change: Any) -> float:
        """Run change(gate, now) on the shared gate state under a lock file that every process respects."""
        lock, state, denied = self.cache_dir / "_gate.lock", self.cache_dir / "_gate.json", 0
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except (FileExistsError, PermissionError) as exc:
                denied += isinstance(exc, PermissionError)  # Windows says this while a released lock is being deleted
                if denied > 200:  # ten seconds of it means the folder itself is closed to us
                    raise
                with contextlib.suppress(OSError):
                    if time.time() - lock.stat().st_mtime > 30:  # left behind by a killed process
                        lock.unlink()
                time.sleep(0.05)
        try:
            try:
                gate = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
            except ValueError:  # damaged by a stop part way: start again, which only shortens a wait
                gate = {}
            result = change(gate, time.time())
            write(state, gate)
        finally:
            os.close(fd)
            lock.unlink()
        return float(result or 0.0)

    def _fetch(self, url: str, expect_json: bool) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": self.contact, "Accept-Encoding": "gzip, deflate"})
        for wait in (*self.waits, 0):  # a brief server failure is asked again; only a lasting one is raised
            self._gate()
            self.requests += 1
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    body = response_body(resp, 60_000_000, 200_000_000)
                if expect_json:
                    if body.lstrip().startswith(b"<"):
                        raise SecRefused("an HTML page came back where data was expected")
                    _json_object(url, body)
                break
            except (OSError, http.client.BadStatusLine, zlib.error, json.JSONDecodeError, UnicodeError) as exc:
                code = getattr(exc, "code", 599)  # no HTTP status: the connection failed or the body was damaged
                # The SEC also answers 403 for one address it does not serve, such as one an agent guessed.
                if code in (429, 503) or code == 403 and self.waits:
                    raise SecRefused(f"HTTP {code}") from exc
                if code < 500 or not wait:  # a download failure, told apart from an error in a local file
                    raise ConnectionError(f"The SEC could not provide {url} ({exc!r})") from exc
                self.log(f"The SEC's servers failed ({exc!r}); retrying in {wait} seconds.")
                time.sleep(wait)
        return body

    def get_json(self, url: str, max_age: float | None = 86400) -> Any:
        """Read the cached or remote SEC URL as JSON within the supplied freshness limit."""
        body = self.get(url, max_age=max_age, expect_json=True)
        try:
            return _json_object(url, body)
        except ValueError:  # Incomplete or misfiled caches created by earlier versions.
            return _json_object(url, self.get(url, max_age=0, expect_json=True))


@dataclass
class Filing:
    """SEC submission metadata identifying the report and its primary document."""

    form: str
    accession: str
    filed: str
    report_date: str
    primary: str
    items: str

    def directory(self, cik: int) -> str:
        """Return the SEC archive directory shared by this filing's documents."""
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{self.accession.replace('-', '')}/"

    def exhibits(self, client: SecClient, base: str) -> list[tuple[str, str, str]]:
        """Read the exhibit descriptions and paths from this accession's document index."""
        return parse_index(client.get(f"{base}{self.accession}-index.htm").decode("utf-8", errors="replace"))


def ticker_directory(client: SecClient) -> dict[str, tuple[int, str]]:
    """Index unambiguous ticker-to-issuer pairs, retaining separate symbols for each class."""
    rows = client.get_json("https://www.sec.gov/files/company_tickers.json")
    entries: dict[str, tuple[int, str]] = {}
    conflicts = set()
    for row in rows.values():
        if not isinstance(row, dict) or not isinstance(row.get("ticker"), str):
            continue
        ticker, cik = row["ticker"].strip().upper().replace(".", "-"), str(row.get("cik_str"))
        if not ticker or not re.fullmatch(r"[0-9]{1,10}", cik) or not int(cik):
            continue
        if ticker in entries and entries[ticker][0] != int(cik):
            conflicts.add(ticker)
        entries[ticker] = int(cik), str(row.get("title") or "")
    return {key: entry for key, entry in entries.items() if key not in conflicts}


def lookup_cik(client: SecClient, ticker: str) -> int:
    """Return the SEC issuer identifier for the supplied ticker."""
    if entry := ticker_directory(client).get(ticker.strip().upper().replace(".", "-")):
        return entry[0]
    raise RuntimeError(f"No unique company found for ticker {ticker}.")


def recent_filings(subs: dict[str, Any]) -> list[Filing]:
    """Return filing records from an issuer submissions response or one archived column block."""
    r = subs["filings"]["recent"] if "filings" in subs else subs
    r = {"items": [""] * len(r["form"]), **r}
    columns = ("form", "accessionNumber", "filingDate", "reportDate", "primaryDocument", "items")
    return [Filing(*(r[name][i] for name in columns)) for i in range(len(r["form"]))]


def archived_blocks(client: SecClient, subs: dict[str, Any], end: str,
                    earliest: Callable[[], str]) -> Iterator[dict[str, Any]]:  # fmt: skip
    """Yield matching older blocks, stopping once enough history has been read."""
    for block in sorted(subs["filings"].get("files", []), key=lambda b: b["filingTo"], reverse=True):
        if block["filingTo"] < earliest():
            break
        if block["filingFrom"] <= end:
            yield client.get_json(SUBMISSIONS + block["name"])


def filing_window(client: SecClient, subs: dict[str, Any], as_of: str, annual_count: int) -> list[Filing]:
    """Read earlier submissions blocks until they cannot change the required annual history."""
    cutoff = as_of or dt.date.today().isoformat()
    floor = proxy_floor(cutoff) if annual_count > 1 else cutoff
    filings = {f.accession: f for f in recent_filings(subs) if f.filed <= cutoff}

    def earliest() -> str:
        """Return the oldest annual filing date still needed, or blank when more history is required."""
        annuals = sorted(f.filed for f in filings.values() if f.form in (*FORM_10K, "20-F", "40-F"))
        return min(annuals[-annual_count], floor) if len(annuals) >= annual_count else ""

    for rows in archived_blocks(client, subs, cutoff, earliest):
        for filing in recent_filings(rows):
            if filing.filed <= cutoff:
                filings.setdefault(filing.accession, filing)
    return list(filings.values())


def proxy_floor(cutoff: str) -> str:
    """Return the inclusive date 15 calendar months before the filing cutoff."""
    day = dt.date.fromisoformat(cutoff[:10])
    year, month = divmod(day.year * 12 + day.month - 1 - 15, 12)
    month += 1
    return dt.date(year, month, min(day.day, monthrange(year, month)[1])).isoformat()


def select_filings(filings: list[Filing], as_of: str = "") -> list[Filing]:
    """Select current annual and interim filings and the proxies needed for rights evidence."""
    by_date = sorted(filings, key=lambda f: f.filed, reverse=True)
    annual = next((f for f in by_date if f.form in (*FORM_10K, "20-F", "40-F")), None)
    # An unsupported annual form cannot anchor a current report under the available filing methods.
    if annual is None or annual.form == "40-F":
        moved = max((f.filed for f in by_date if f.form == "8-K12B" and not annual), default="")
        note = f" The company moved to a new SEC number on {moved} and has filed none under it yet." if moved else ""
        raise RuntimeError(f"No supported annual report on Form 10-K or 20-F was found.{note}")
    # A foreign annual anchors a separate series of amendments and interim reports.
    if annual.form == "20-F":
        return [
            annual,
            *(f for f in reversed(by_date) if f.form in ("6-K", "6-K/A", "20-F/A") and f.filed >= annual.filed),
        ]
    chosen = [annual, *[f for f in by_date if f.form in FORM_10Q][:1]]
    proxies = [f for f in by_date if f.form in FORM_PROXY]
    floor = min(annual.filed, proxy_floor(as_of or by_date[0].filed))
    chosen.extend([f for f in proxies if f.filed >= floor] or proxies[:1])
    have = {f.accession for f in chosen}
    chosen += [
        f
        for f in reversed(by_date)
        if f.accession not in have
        and (f.filed >= annual.filed and f.form in (*FORM_8K, *FORM_10Q, "10-K/A", "10-Q/A") or "1.03" in f.items)
    ]
    return chosen


def history_filings(filings: list[Filing]) -> list[Filing]:
    """Select the two preceding annual reports and prior-year results releases from a filing window."""
    by_date = sorted(filings, key=lambda f: f.filed, reverse=True)
    annuals = [f for f in by_date if f.form in (*FORM_10K, "20-F")]
    prior = annuals[1:3]
    if not prior:
        return []
    releases = [
        f for f in by_date if f.form in FORM_8K and "2.02" in f.items and prior[0].filed <= f.filed < annuals[0].filed
    ]
    return prior + sorted(releases, key=lambda f: f.filed)


def parse_index(html: str) -> list[tuple[str, str, str]]:
    """Rows of a filing index page as (type, description, document path)."""
    rows = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S | re.I)
        if len(cells) < 4 or not (href := re.search(r'href="([^"]+)"', cells[2])):
            continue
        kind, desc = (re.sub(r"<[^>]+>", "", cell).strip() for cell in (cells[3], cells[1]))
        rows.append((kind, desc, href.group(1).split("doc=")[-1]))
    return rows


HEADINGS = {key: re.compile(pattern, re.I) for key, pattern in FILING_REFERENCE["section_headings"].items()}
Q_WORDS: list[list[str]] = FILING_REFERENCE["quarter_heading_parts"]
# A table-of-contents row ends on its page: "Item 7: | MD&A | 30"
CONTENTS_ENTRY = re.compile(r"\|\s*\d{1,3}\s*\|?\s*$")
SUBSTANTIAL_ITEM = 400  # characters; longer than any table-of-contents row


def _filing_order_heads(heads: list[tuple[int, str]], length: int, order: list[str]) -> list[tuple[int, str]]:
    """The headings that are the filing's own Items: the run in the form's Item order covering the most text.

    A 10-K repeats Item headings in its contents, in running page headers and inside other Items (a financial
    statements index can list "Item 1"). Keeping the longest stretch per Item, as before, could take a stray
    heading deep in Item 8 for Item 1 and fold the real Item 1 into whatever came before it. Items appear in
    the form's order, so this keeps the strictly increasing run with the most substantial Items (contents rows are
    never that long), ties going to the run covering more text, then starts each Item at the first of any directly
    repeated copies of its heading (running page headers)."""
    rank = {key: i for i, key in enumerate(order)}
    size = [end - start for (start, _), (end, _) in pairwise([*heads, (length, "")])]
    weight = [(int(n >= SUBSTANTIAL_ITEM), n) for n in size]
    total, back = weight[:], [-1] * len(heads)
    for j, (_, key) in enumerate(heads):
        for i in range(j):
            run = (total[i][0] + weight[j][0], total[i][1] + size[j])
            if rank[heads[i][1]] < rank[key] and run > total[j]:
                total[j], back[j] = run, i
    out, j = [], max(range(len(heads)), key=total.__getitem__)
    while j >= 0:
        first = j
        while first and heads[first - 1][1] == heads[j][1]:
            first -= 1
        out.append(heads[first])
        j = back[j]
    return out[::-1]


def split_sections(text: str, form: str) -> list[tuple[str, str, str]]:
    """Split 10-K or 10-Q text into (item key, title, text) tuples in filing order."""
    quarterly = form in FORM_10Q
    names = ITEM_NAMES_10Q if quarterly else ITEM_NAMES_10K
    heads: list[tuple[int, str]] = []
    part = "I"
    offset = 0
    for line in text.splitlines(keepends=True):
        start = offset
        offset += len(line)
        heading = HEADINGS["item"].match(line)
        if heading is None:
            if standalone_part := HEADINGS["part"].match(line):
                part = standalone_part[1].upper()
            continue
        if HEADINGS["page_reference"].search(line[heading.end() :]) or CONTENTS_ENTRY.search(line[heading.end() :]):
            continue
        part, item = (heading[1] or part).upper(), heading[2].upper()
        # The words of a 10-Q heading name the Item's part, when they say; otherwise it is the last part printed.
        named = (p for words, p in Q_WORDS if words in line.lower() and f"{p}-{item}" in names)
        key = f"{next(named, part)}-{item}" if quarterly else item
        if key in names:
            heads.append((start, key))
    if not heads:
        return [("full", "Full document", text)]
    starts = _filing_order_heads(heads, len(text), list(names))
    spans = [(end - start, start, key) for (start, key), (end, _) in pairwise([*heads, (len(text), "")])]
    for missing in {key for _, key in heads} - {key for _, key in starts}:
        # printed out of form order, as in a cross-reference 10-K: add its longest stretch to the form-order run
        size, start, _ = max((span for span in spans if span[2] == missing), key=lambda span: span[0])
        if size >= SUBSTANTIAL_ITEM:
            starts.append((start, missing))
    starts.sort()
    out: list[tuple[str, str, str]] = []
    if starts[0][0]:
        out.append(("cover", "Cover page and contents", text[: starts[0][0]]))
    for (start, key), (end, _) in pairwise([*starts, (len(text), "")]):
        item = "Part {}, Item {}".format(*key.split("-")) if "-" in key else f"Item {key}"
        out.append((key, f"{item}. {names[key]}", text[start:end]))
    return out


FORM_TITLES: dict[str, str] = FILING_REFERENCE["form_titles"]


def _save_filing(client: SecClient, f: Filing, cik: int, run_dir: Path, index: list[FilingSource],
                 prefix: str = "", extra: FilingDetails | None = None, items: tuple[str, ...] = ()) -> None:  # fmt: skip
    """Save one filing as text: a 10-K or 10-Q split into Items (only `items` when given), others whole, and an
    8-K with its press-release exhibits."""
    base = f.directory(cik)
    title = FORM_TITLES.get(f.form, f.form)
    stem = f"{prefix}{f.form.replace(' ', '').replace('/', '')}_{f.filed}"
    if f.form in (*FORM_8K, *FORM_PROXY, "6-K", "6-K/A"):
        stem += f"_{f.accession[-4:]}"
    meta: FilingDetails = {"form": f.form, "filed": f.filed, "period": f.report_date, "accession": f.accession,
                           **(extra or {})}  # fmt: skip

    def save(suffix: str, body: str, url: str, title: str) -> None:
        """Write one filing part to the run and index it."""
        rel = f"sources/sec/{stem}_{suffix}.txt"
        write_evidence(run_dir / rel, body)
        index.append({"id": rel, "kind": "sec", "chars": len(body), **meta, "url": url, "title": title})

    url = base + f.primary
    text = html_to_text(client.get(url).decode("utf-8", errors="replace"))
    who = f"{meta['filer']}: " if meta.get("filer") else ""
    if f.form in FORM_10K + FORM_10Q:
        parts = split_sections(text, f.form)
        wanted = [part for key in items for part in parts if part[0] == key]
        for key, sect_title, body in wanted or parts:  # a filing with none of the wanted Items found is kept whole
            save(f"item-{key}", body, url, f"{who}{title} filed {f.filed}: {sect_title}")
        return
    label = f"{title} filed {f.filed}" + (f" (items {f.items})" if f.items else "")
    save("main", text, url, label)
    if f.form not in (*FORM_8K, "6-K", "6-K/A"):
        return
    for kind, desc, path in f.exhibits(client, base):
        extension = Path(path).suffix.lower()
        if extension in {".htm", ".html", ".txt"} and kind.upper().startswith("EX-99"):
            ex_url = base + path.rsplit("/", 1)[-1]  # a joint filing's index links a co-registrant's copy
            body = client.get(ex_url).decode("utf-8", errors="replace")
            body = body if extension == ".txt" else html_to_text(body)
            save(kind.lower().replace(".", "-"), body, ex_url, f"{label}, exhibit {kind}: {desc}")


def _read_index(run_dir: Path) -> list[FilingSource]:
    path = run_dir / "sources" / "sec_index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _write_index(run_dir: Path, index: Sequence[FilingSource]) -> None:
    write(run_dir / "sources" / "sec_index.json", index, indent=1)


def add_history(cik: int, run_dir: Path, cache_dir: Path, log: Any = print, *, as_of: str = "",
                earlier: list[Filing] | None = None) -> int:  # fmt: skip
    """Save earlier annual reports and releases for a CIK and return the number newly added."""
    client = SecClient(cache_dir, log=log)
    if earlier is None:
        subs = client.get_json(f"{SUBMISSIONS}CIK{cik:010d}.json")
        earlier = history_filings(filing_window(client, subs, as_of, 3))
    index = _read_index(run_dir)
    have = {s.get("accession") for s in index}
    new = [f for f in earlier if f.accession not in have]
    for f in new:
        _save_filing(client, f, cik, run_dir, index, extra={"history": True})
    _write_index(run_dir, index)
    log(f"Saved {len(new)} earlier filings (annual reports and results releases).")
    return len(new)


NAMES = {key: re.compile(pattern, re.I) for key, pattern in FILING_REFERENCE["company_names"].items()}
BRAND_USES = 20  # times a filer's annual report must print a brand before the filer counts as the company behind it


def _name_words(name: str) -> list[str]:
    """A company name's words without accents, punctuation, a bracketed note or its legal form."""
    plain = NAMES["noise"].sub("", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode())
    return NAMES["legal_form"].sub(" ", re.sub(r"\W+", " ", plain)).upper().split()


def _within(name: str, title: str) -> bool:
    """Whether the title contains every word of the name or begins with its letters, as Exxon Mobil does ExxonMobil."""
    words, full = (_name_words(NAMES["bank"].sub("bank", text)) for text in (name, title))
    short, joined = "".join(words), "".join(full)
    return bool(words) and (set(words) <= set(full) or short == joined or len(short) > 4 and joined.startswith(short))


def _abroad(name: str, title: str) -> bool:
    """Whether the name has only a foreign legal form and the filer a US one: Merck KGaA is not Merck & Co., Inc."""
    name, title = (NAMES["noise"].sub("", text) for text in (name, title))
    foreign, domestic = NAMES["foreign_form"].search, NAMES["domestic_form"].search
    return bool(foreign(name) and domestic(title)) and not (domestic(name) or foreign(title))


def _only_issuer(issuers: Iterable[tuple[int, str]], name: str) -> int | None:
    wanted = "".join(_name_words(name))
    same = {cik for cik, title in issuers if wanted == "".join(_name_words(title)) and not _abroad(name, title)}
    return same.pop() if wanted and len(same) == 1 else None


def lookup_cik_by_name(client: SecClient, name: str) -> int | None:
    """Return a CIK only when a unique EDGAR issuer name matches after removing company suffixes."""
    if not (words := _name_words(name)):
        return None
    data = client.get_json("https://efts.sec.gov/LATEST/search-index?keysTyped=" + urllib.parse.quote(" ".join(words)))
    hits = data.get("hits", {}).get("hits", [])
    return _only_issuer([(int(hit["_id"]), hit.get("_source", {}).get("entity", "")) for hit in hits], name)


def _latest_annual(client: SecClient, cik: int, as_of: str) -> tuple[dict[str, Any], Filing | None, str]:
    """A filer's SEC record, and its latest annual report with the text on one line, if filed within 15 months."""
    subs, cutoff = client.get_json(f"{SUBMISSIONS}CIK{cik:010d}.json"), as_of or dt.date.today().isoformat()
    annuals = [f for f in filing_window(client, subs, cutoff, 1) if f.form in (*FORM_10K, "20-F", "40-F")]
    latest = max((f for f in annuals if f.filed >= proxy_floor(cutoff)), key=lambda f: f.filed, default=None)
    text = client.get(latest.directory(cik) + latest.primary).decode("utf-8", errors="replace") if latest else ""
    return subs, latest, html_to_text(text).replace("\n", " ")


def _own_name(name: str, filer: dict[str, Any], text: str) -> bool:
    """Whether a filer goes by this name: its initials, or a name its report gives beside "we" or "the Company"."""
    letters, printed = "".join(_name_words(name)), name_pattern(name)
    initials = "".join(word[0] for word in _name_words(filer["name"]) if word != "OF")
    shortened = len(letters) > 1 and initials.startswith(letters) and re.search(printed, text)
    return bool(shortened or re.search(NAMES["own_name"].pattern.replace("NAME", printed), text, re.I))


def _behind(name: str, filer: dict[str, Any], text: str) -> bool:
    """Whether the name is a filer's earlier one, or a brand it prints as often as its own, as Alphabet does Google."""
    printed = name_pattern(name)
    if re.search(NAMES["unit"].pattern.replace("NAME", printed), text):
        return False  # defined apart from the filer, as Lumen does Level 3: only a part of it
    if any(_within(name, old["name"]) for old in filer.get("formerNames") or []):
        return True
    words, plain = _name_words(filer["name"]), re.sub("['\u2019]", "", text)  # the SEC writes KOHLS, its report Kohl's
    own = max(len(re.findall(name_pattern(part), plain, re.I)) for part in (*words, " ".join(words)))
    return len(re.findall(printed, plain)) >= max(BRAND_USES, own)


def _depositary(form: str, text: str) -> bool:
    """Whether a report's cover registers American depositary shares. Banks also list depositary preferred shares."""
    cover = NAMES["registered"].search(text)  # a 20-F's contents page always mentions them, under Item 12
    kind = "20-F depositary" if form == "20-F" else "depositary"
    return bool(NAMES[kind].search(cover[1] if cover else text[:12_000]))


def find_rival(name: str, ticker: str, cache_dir: Path, log: Any = print, *, as_of: str = "") -> dict[str, Any]:
    """Match a named rival to its SEC filer: the name and ticker to show and its annual report, or why it has none."""
    client = SecClient(cache_dir, log=log)
    short, group = re.split(r"\s*\(", name)[0], False  # the row names the company, not a business in brackets
    directory, symbol = ticker_directory(client), ticker.strip().upper()
    own, title = directory.get(symbol.replace(".", "-"), (0, ""))
    fits = own and not _abroad(name, title)
    # An exact name comes before a ticker that fits only in part: "GE Vernova" is not General Electric.
    cik = own if fits and _within(short, title) else _only_issuer(directory.values(), short)
    if not cik and fits and _name_words(short):
        filer, _, text = _latest_annual(client, own, as_of)
        goes_by = _own_name(short, filer, text)
        group = not goes_by and _behind(short, filer, text)
        cik = own if goes_by or group else None
    if not (cik := cik or lookup_cik_by_name(client, short)):  # a ticker the SEC does not list can stay as a label
        if own:
            return {"name": short, "ticker": "", "report": None, "no_report": "ticker", "owner": display_name(title)}
        return {"name": name, "ticker": symbol, "report": None, "no_report": "filing"}
    if cik != own:
        symbol = next((key for key, (issuer, _) in directory.items() if issuer == cik), f"CIK{cik}")
    filer, annual, text = _latest_annual(client, cik, as_of)
    if annual is None:
        return {"name": name, "ticker": symbol, "report": None, "no_report": "filing"}
    report = {"ticker": symbol, "name": filer["name"] or symbol, "cik": cik, "filed": annual.filed, "period": annual.report_date,
              "accession": annual.accession, "form": annual.form, "primary": annual.primary,
              "sic": str(filer.get("sic", "")), "depositary": _depositary(annual.form, text)}  # fmt: skip
    shown = f"{display_name(filer['name'], text)} ({short})" if group else short
    return {"name": shown, "ticker": symbol, "report": report, "group": group}


def add_rival(report: dict[str, Any], run_dir: Path, cache_dir: Path, log: Any = print) -> None:
    """Save the annual report found for a rival, with its risk factors last."""
    client, cik, ticker = SecClient(cache_dir, log=log), report["cik"], report["ticker"]
    index = _read_index(run_dir)
    if not any(s.get("rival") == ticker and s.get("accession") == report["accession"] for s in index):
        annual = Filing(report["form"], report["accession"], report["filed"], report["period"], report["primary"], "")
        _save_filing(client, annual, cik, run_dir, index, prefix=f"rival-{ticker}_",
                     extra={"filer": report["name"], "rival": ticker}, items=("1", "7", "8", "1A"))  # fmt: skip
        _write_index(run_dir, index)
    try:
        client.get_json(COMPANY_FACTS.format(cik))
    except (OSError, ValueError, SecRefused) as exc:
        log(f"Company Facts unavailable for {ticker} ({type(exc).__name__}); using the saved annual filing.")


def current_filings(
    ticker: str, run_dir: Path, cache_dir: Path, log: Any = print, *, as_of: str = ""
) -> tuple[dict[str, Any], list[Filing]]:
    """Save current filings and retain the same submissions window for the historical phase."""
    client = SecClient(cache_dir, log=log)
    cik = lookup_cik(client, ticker)
    subs = client.get_json(f"{SUBMISSIONS}CIK{cik:010d}.json")
    window = filing_window(client, subs, as_of, 3)
    filings = select_filings(window, as_of or dt.date.today().isoformat())
    (run_dir / "sources" / "sec").mkdir(parents=True, exist_ok=True)
    history = history_filings(window)
    annuals = [f.filed for f in (*filings, *history) if f.form in (*FORM_10K, "20-F", "40-F")]
    since = min(annuals) if len(annuals) > 2 else ""  # a newly listed company has filed for less time
    own = (f for f in window if f.filed >= since and f.form.removesuffix("/A") in FILING_REFERENCE["own_forms"])
    write(run_dir / "sources" / "sec_dates.json", {f.accession.replace("-", ""): f.filed for f in own})
    index: list[FilingSource] = []
    for f in filings:
        _save_filing(client, f, cik, run_dir, index)
    annual = "".join((run_dir / r["id"]).read_text(encoding="utf-8") for r in index if r["accession"] == filings[0].accession)  # fmt: skip
    company = {
        "ticker": ticker.upper(), "cik": cik, "name": subs.get("name", ""),
        "display_name": display_name(subs.get("name", ""), annual),
        "sic": str(subs.get("sic", "")), "sic_description": subs.get("sicDescription", ""),
        "fiscal_year_end": subs.get("fiscalYearEnd", ""), "exchanges": subs.get("exchanges", []),
        "listed_tickers": subs.get("tickers", []),
        "sec_requests": client.requests, "annual_form": filings[0].form, "depositary": _depositary(filings[0].form, annual),
    }  # fmt: skip
    _write_index(run_dir, index)
    log(f"Saved {len(index)} filing texts ({client.requests} SEC requests).")
    return company, history
