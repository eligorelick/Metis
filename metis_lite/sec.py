"""Download filings from SEC EDGAR: rate limited, cached, and patient when refused."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from calendar import monthrange
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from .filing_types import FilingDetails, FilingSource
from .text import html_to_text

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # optional settings file in the program folder
MIN_INTERVAL = 0.5  # at most 2 requests a second
REFUSAL_WAITS = [600, 1200, 2400]  # seconds: wait at least 10 minutes, then longer

SUBMISSIONS = "https://data.sec.gov/submissions/"
COMPANY_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
FORM_10K = ("10-K", "10-K405", "10-KT")
FORM_10Q = ("10-Q",)
FORM_PROXY = ("DEF 14A",)
FORM_8K = ("8-K", "8-K/A")

ITEM_NAMES_10K = {
    "1": "Business", "1A": "Risk Factors", "1B": "Unresolved Staff Comments", "1C": "Cybersecurity",
    "2": "Properties", "3": "Legal Proceedings", "4": "Mine Safety Disclosures",
    "5": "Market for Common Equity", "6": "Reserved", "7": "Management's Discussion and Analysis",
    "7A": "Market Risk", "8": "Financial Statements and Notes", "9": "Changes in Accountants",
    "9A": "Controls and Procedures", "9B": "Other Information", "9C": "Foreign Jurisdictions",
    "10": "Directors and Officers", "11": "Executive Compensation", "12": "Security Ownership",
    "13": "Relationships and Related Transactions", "14": "Accountant Fees", "15": "Exhibits",
    "16": "Form 10-K Summary",
}  # fmt: skip
ITEM_NAMES_10Q = {
    "I-1": "Financial Statements and Notes", "I-2": "Management's Discussion and Analysis",
    "I-3": "Market Risk", "I-4": "Controls and Procedures", "II-1": "Legal Proceedings",
    "II-1A": "Risk Factors", "II-2": "Unregistered Sales and Repurchases", "II-3": "Defaults",
    "II-4": "Mine Safety", "II-5": "Other Information", "II-6": "Exhibits",
}  # fmt: skip


class SecRefused(RuntimeError):
    """A filing request that the SEC client cannot fulfill under its access rules."""

    pass


def edgar_contact() -> str:
    """Return the configured EDGAR contact from the environment or local settings."""
    value = os.environ.get("EDGAR_CONTACT", "")
    if not value and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("EDGAR_CONTACT="):
                value = line.split("=", 1)[1].strip().strip("'\"")
    if "@" not in value:
        raise RuntimeError("EDGAR_CONTACT is missing: set it to a name and email address.")
    return value


class SecClient:
    """A file cache, refusal handling and a limiter shared by every process that uses the same cache folder."""

    def __init__(self, cache_dir: Path, contact: str | None = None, log: Any = print) -> None:
        self.cache_dir = cache_dir
        self.contact = contact or edgar_contact()
        self.log = log
        self.requests = 0

    def get(self, url: str, max_age: float | None = None, expect_json: bool = False) -> bytes:
        """Fetch a URL through the cache. max_age None means the cached copy never expires."""
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        path = self.cache_dir / key
        if path.exists() and (max_age is None or time.time() - path.stat().st_mtime < max_age):
            return path.read_bytes()
        for attempt in range(len(REFUSAL_WAITS) + 1):
            try:
                body = self._fetch(url, expect_json)
                break
            except SecRefused as exc:
                wait = REFUSAL_WAITS[min(attempt, len(REFUSAL_WAITS) - 1)]
                if attempt == len(REFUSAL_WAITS):  # give up, but leave the pause in place for other processes
                    self._with_gate(
                        lambda g, now, w=wait: g.update(refused_until=max(g.get("refused_until", 0.0), now + w))
                    )
                    raise
                self.log(f"SEC refused the request ({exc}); waiting {wait // 60} minutes before retrying.")
                self._gate(refused_for=wait)  # every process using this cache pauses too
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        (path.parent / (key + ".url")).write_text(url, encoding="utf-8")
        return body

    def _gate(self, refused_for: float = 0.0) -> None:
        """Wait for a request slot: at most 2 a second across processes, none during a refusal pause."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if refused_for:  # the longest pause asked for wins; nothing is sent until it ends
            self._with_gate(lambda g, now: g.update(refused_until=max(g.get("refused_until", 0.0), now + refused_for)))
        while True:  # a slot is granted only when it is due now, so a pause set while waiting is respected
            wait = self._with_gate(self._take_slot)
            if wait <= 0:
                return
            time.sleep(min(wait, 60.0))

    @staticmethod
    def _take_slot(gate: dict[str, float], now: float) -> float:
        wait = max(gate.get("refused_until", 0.0) - now, gate.get("last", 0.0) + MIN_INTERVAL - now, 0.0)
        if wait <= 0:
            gate["last"] = now
        return wait

    def _with_gate(self, change: Any) -> float:
        """Run change(gate, now) on the shared gate state under a lock file that every process respects."""
        lock, state = self.cache_dir / "_gate.lock", self.cache_dir / "_gate.json"
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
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
            tmp = state.with_name(state.name + ".tmp")
            tmp.write_text(json.dumps(gate), encoding="utf-8")
            tmp.replace(state)
        finally:
            os.close(fd)
            lock.unlink()
        return float(result or 0.0)

    def _fetch(self, url: str, expect_json: bool) -> bytes:
        self._gate()
        self.requests += 1
        req = urllib.request.Request(url, headers={"User-Agent": self.contact, "Accept-Encoding": "gzip, deflate"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = resp.read(60_000_000)
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = zlib.decompressobj(47).decompress(body, 200_000_000)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429, 503):
                raise SecRefused(f"HTTP {exc.code}") from exc
            raise
        if expect_json and body.lstrip()[:1] == b"<":
            raise SecRefused("an HTML page came back where data was expected")
        return body

    def get_json(self, url: str, max_age: float | None = 86400) -> Any:
        """Read the cached or remote SEC URL as JSON within the supplied freshness limit."""
        data = json.loads(self.get(url, max_age=max_age, expect_json=True))
        if (match := re.search(r"/CIK(\d{10})\.json$", url)) and int(data.get("cik", match[1])) != int(match[1]):
            raise ValueError("The saved SEC data belong to another issuer.")
        return data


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
        raw = client.get(f"{base}{self.accession}-index.htm")
        return parse_index(raw.decode("utf-8", errors="replace"))


def lookup_cik(client: SecClient, ticker: str) -> int:
    """Return the SEC issuer identifier for the supplied ticker."""
    data = client.get_json("https://www.sec.gov/files/company_tickers.json")
    for row in data.values():
        if row["ticker"].upper() == ticker.upper().replace(".", "-"):
            return int(row["cik_str"])
    raise RuntimeError(f"No company found for ticker {ticker}.")


def recent_filings(subs: dict[str, Any]) -> list[Filing]:
    """Return filing records from an issuer submissions response or one archived column block."""
    r = subs["filings"]["recent"] if "filings" in subs else subs
    items = r.get("items", [""] * len(r["form"]))
    return [
        Filing(r["form"][i], r["accessionNumber"][i], r["filingDate"][i], r["reportDate"][i],
               r["primaryDocument"][i], items[i])
        for i in range(len(r["form"]))
    ]  # fmt: skip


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
        raise RuntimeError("No supported annual report on Form 10-K or 20-F was found.")
    # A foreign annual anchors a separate series of amendments and interim reports.
    if annual.form == "20-F":
        return [
            annual,
            *(f for f in reversed(by_date) if f.form in ("6-K", "6-K/A", "20-F/A") and f.filed >= annual.filed),
        ]
    quarter = next((f for f in by_date if f.form in FORM_10Q), None)
    chosen = [annual, quarter] if quarter else [annual]
    proxies = [f for f in by_date if f.form in FORM_PROXY]
    floor = min(annual.filed, proxy_floor(as_of or by_date[0].filed))
    chosen.extend([f for f in proxies if f.filed >= floor] or proxies[:1])
    have = {f.accession for f in chosen}
    chosen += [
        f
        for f in reversed(by_date)
        if f.filed >= annual.filed and f.accession not in have and f.form in (*FORM_8K, *FORM_10Q, "10-K/A", "10-Q/A")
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
        path = href.group(1).split("doc=")[-1]
        kind = re.sub(r"<[^>]+>", "", cells[3]).strip()
        desc = re.sub(r"<[^>]+>", "", cells[1]).strip()
        rows.append((kind, desc, path))
    return rows


HEAD_RE = re.compile(
    r"^\s*(?:PART\s+(I{1,3}|IV)\b[\s.,:\-\u2014\u2013|]*)?ITEM\s*(\d{1,2}[A-C]?)\s*[.:\-\u2014\u2013|]", re.I
)
PART_RE = re.compile(r"^\s*PART\s+(I{1,3}|IV)\b", re.I)
PAGE_REFERENCE = re.compile(r"\bon pages?\s+\d+(?:\s*[-–—]\s*\d+)?\s+of (?:this|the) form\s+\S+\s+for\b", re.I)


Q_WORDS = [("financial statements", "I"), ("discussion and analysis", "I"), ("market risk", "I"),
           ("controls and procedures", "I"), ("legal proceedings", "II"), ("risk factors", "II"),
           ("unregistered sales", "II"), ("defaults", "II"), ("mine safety", "II"), ("other information", "II"),
           ("exhibits", "II")]  # fmt: skip


def _q_part(heading: str, item: str) -> str:
    """The part of a 10-Q an Item belongs to, read from its heading words; '' when they do not say."""
    low = heading.lower()
    return next((part for words, part in Q_WORDS if words in low and f"{part}-{item}" in ITEM_NAMES_10Q), "")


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
        heading = HEAD_RE.match(line)
        if heading is None:
            if standalone_part := PART_RE.match(line):
                part = standalone_part[1].upper()
            continue
        if PAGE_REFERENCE.search(line[heading.end() :]):
            continue
        part, item = (heading[1] or part).upper(), heading[2].upper()
        key = f"{_q_part(line, item) or part}-{item}" if quarterly else item
        if key in names:
            heads.append((start, key))
    if not heads:
        return [("full", "Full document", text)]
    best: dict[str, tuple[int, int]] = {}
    for (start, key), (end, _) in pairwise([*heads, (len(text), "")]):
        size = end - start
        if key not in best or size > best[key][1]:
            best[key] = (start, size)
    starts = sorted((start, key) for key, (start, _) in best.items())
    out: list[tuple[str, str, str]] = []
    if starts[0][0]:
        out.append(("cover", "Cover page and contents", text[: starts[0][0]]))
    for (start, key), (end, _) in pairwise([*starts, (len(text), "")]):
        item = "Part {}, Item {}".format(*key.split("-")) if "-" in key else f"Item {key}"
        out.append((key, f"{item}. {names[key]}", text[start:end]))
    return out


FORM_TITLES = {"10-K": "Annual report (10-K)", "10-Q": "Quarterly report (10-Q)",
               "DEF 14A": "Proxy statement (DEF 14A)", "8-K": "Current report (8-K)",
               "8-K/A": "Amended current report (8-K/A)"}  # fmt: skip


def _save_filing(client: SecClient, f: Filing, cik: int, run_dir: Path, index: list[FilingSource],
                 prefix: str = "", extra: FilingDetails | None = None, items: tuple[str, ...] = ()) -> None:  # fmt: skip
    """Save one filing as text: a 10-K or 10-Q split into Items (only `items` when given), others whole, and an
    8-K with its press-release exhibits."""
    base = f.directory(cik)
    acc = f.accession.replace("-", "")
    title = FORM_TITLES.get(f.form, f.form)
    stem = f"{prefix}{f.form.replace(' ', '').replace('/', '')}_{f.filed}"
    if f.form in (*FORM_8K, *FORM_PROXY, "6-K", "6-K/A"):
        stem += f"_{acc[-4:]}"
    meta: FilingDetails = {"form": f.form, "filed": f.filed, "period": f.report_date, "accession": f.accession}
    if extra:
        meta.update(extra)

    def save(suffix: str, body: str, url: str, title: str) -> None:
        """Write one filing part to the run and index it."""
        rel = f"sources/sec/{stem}_{suffix}.txt"
        (run_dir / rel).write_text(body, encoding="utf-8")
        index.append({"id": rel, "kind": "sec", "chars": len(body), **meta, "url": url, "title": title})

    url = base + f.primary
    text = html_to_text(client.get(url).decode("utf-8", errors="replace"))
    who = f"{extra['filer']}: " if extra and extra.get("filer") else ""
    if f.form in FORM_10K + FORM_10Q:
        parts = split_sections(text, f.form)
        found = {k for k, _, _ in parts}
        for key, sect_title, body in parts:  # a filing with none of the wanted Items found is kept whole
            if not items or key in items or not (found & set(items)):
                save(f"item-{key}", body, url, f"{who}{title} filed {f.filed}: {sect_title}")
        return
    label = f"{title} filed {f.filed}" + (f" (items {f.items})" if f.items else "")
    save("main", text, url, label)
    if f.form not in (*FORM_8K, "6-K", "6-K/A"):
        return
    for kind, desc, path in f.exhibits(client, base):
        extension = Path(path).suffix.lower()
        if extension in {".htm", ".html", ".txt"} and kind.upper().startswith("EX-99"):
            ex_url = "https://www.sec.gov" + path if path.startswith("/") else base + path
            raw = client.get(ex_url).decode("utf-8", errors="replace")
            save(
                kind.lower().replace(".", "-"),
                raw if extension == ".txt" else html_to_text(raw),
                ex_url,
                f"{label}, exhibit {kind}: {desc}",
            )


def _read_index(run_dir: Path) -> list[FilingSource]:
    path = run_dir / "sources" / "sec_index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _write_index(run_dir: Path, index: Sequence[FilingSource]) -> None:
    from .run_settings import write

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


NAME_SUFFIX = re.compile(r"\([^)]*\)|[,.&]|\b(inc|incorporated|corp|corporation|co|company|llc|ltd|plc|lp|the)\b", re.I)


def lookup_cik_by_name(client: SecClient, name: str) -> int | None:
    """Return a CIK only when a unique EDGAR issuer name matches after removing company suffixes."""
    words = NAME_SUFFIX.sub(" ", name).upper().split()
    if not words:
        return None
    q = urllib.parse.quote(" ".join(words))
    data = client.get_json(f"https://efts.sec.gov/LATEST/search-index?keysTyped={q}")
    found = {int(hit["_id"]) for hit in data.get("hits", {}).get("hits", [])
             if NAME_SUFFIX.sub(" ", hit.get("_source", {}).get("entity", "")).upper().split() == words}  # fmt: skip
    return found.pop() if len(found) == 1 else None


def add_rival(
    ticker: str, run_dir: Path, cache_dir: Path, log: Any = print, name: str = "", *, as_of: str = ""
) -> dict[str, Any] | None:
    """Save a rival's latest annual filing by ticker or name and return its filing metadata, if found."""
    client = SecClient(cache_dir, log=log)
    if ticker:
        try:
            cik = lookup_cik(client, ticker)
        except RuntimeError:
            return None
    else:
        found = lookup_cik_by_name(client, name)
        if found is None:
            return None
        cik, ticker = found, f"CIK{found}"
    subs = client.get_json(f"{SUBMISSIONS}CIK{cik:010d}.json")
    filings = filing_window(client, subs, as_of, 1)
    annual = max((f for f in filings if f.form in (*FORM_10K, "20-F", "40-F")), key=lambda f: f.filed, default=None)
    if annual is None:
        return None
    index = _read_index(run_dir)
    if not any(s.get("rival") == ticker.upper() and s.get("accession") == annual.accession for s in index):
        _save_filing(client, annual, cik, run_dir, index, prefix=f"rival-{ticker.upper()}_",
                     extra={"filer": subs.get("name", ticker), "rival": ticker.upper()}, items=("1", "7", "8"))  # fmt: skip
        _write_index(run_dir, index)
    try:
        client.get_json(COMPANY_FACTS.format(cik))
    except (OSError, ValueError, SecRefused) as exc:
        log(f"Company Facts unavailable for {ticker} ({type(exc).__name__}); using the saved annual filing.")
    return {"ticker": ticker.upper(), "name": subs.get("name", ticker), "cik": cik, "filed": annual.filed,
            "period": annual.report_date, "accession": annual.accession}  # fmt: skip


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
    index: list[FilingSource] = []
    for f in filings:
        _save_filing(client, f, cik, run_dir, index)
    company = {
        "ticker": ticker.upper(), "cik": cik, "name": subs.get("name", ""),
        "sic": str(subs.get("sic", "")), "sic_description": subs.get("sicDescription", ""),
        "fiscal_year_end": subs.get("fiscalYearEnd", ""), "exchanges": subs.get("exchanges", []),
        "listed_tickers": subs.get("tickers", []),
        "sec_requests": client.requests, "annual_form": filings[0].form,
    }  # fmt: skip
    _write_index(run_dir, index)
    log(f"Saved {len(index)} filing texts ({client.requests} SEC requests).")
    return company, history_filings(window)
