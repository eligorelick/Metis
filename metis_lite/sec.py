"""Download filings from SEC EDGAR: rate limited, cached, and patient when refused."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .text import html_to_text

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # optional settings file in the program folder
MIN_INTERVAL = 0.5  # at most 2 requests a second
REFUSAL_WAITS = [600, 1200, 2400]  # seconds: wait at least 10 minutes, then longer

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
    pass


def edgar_contact() -> str:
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

    _lock = threading.Lock()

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
        with SecClient._lock:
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
        return json.loads(self.get(url, max_age=max_age, expect_json=True))


@dataclass
class Filing:
    form: str
    accession: str
    filed: str
    report_date: str
    primary: str
    items: str


def lookup_cik(client: SecClient, ticker: str) -> int:
    data = client.get_json("https://www.sec.gov/files/company_tickers.json")
    for row in data.values():
        if row["ticker"].upper() == ticker.upper().replace(".", "-"):
            return int(row["cik_str"])
    raise RuntimeError(f"No company found for ticker {ticker}.")


def recent_filings(subs: dict[str, Any]) -> list[Filing]:
    r = subs["filings"]["recent"]
    return [
        Filing(r["form"][i], r["accessionNumber"][i], r["filingDate"][i], r["reportDate"][i],
               r["primaryDocument"][i], r.get("items", [""] * len(r["form"]))[i])
        for i in range(len(r["form"]))
    ]  # fmt: skip


def select_filings(filings: list[Filing]) -> list[Filing]:
    """The latest annual report, latest quarterly report, latest proxy and the 8-Ks since the 10-K."""
    by_date = sorted(filings, key=lambda f: f.filed, reverse=True)
    annual = next((f for f in by_date if f.form in (*FORM_10K, "20-F", "40-F")), None)
    if annual is None or annual.form == "40-F":
        raise RuntimeError("No supported annual report on Form 10-K or 20-F was found.")
    if annual.form == "20-F":
        return [annual, *(f for f in reversed(by_date) if f.form in ("6-K", "6-K/A") and f.filed >= annual.filed)]
    chosen = [annual]
    for forms in (FORM_10Q, FORM_PROXY):
        hit = next((f for f in by_date if f.form in forms), None)
        if hit:
            chosen.append(hit)
    chosen += sorted((f for f in by_date if f.form in FORM_8K and f.filed >= annual.filed), key=lambda f: f.filed)
    return chosen


def history_filings(filings: list[Filing]) -> list[Filing]:
    """The two annual reports before the latest one, and the results releases (8-K Item 2.02) of the previous
    fiscal year: those filed between the previous annual report and the latest one."""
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
        if len(cells) < 4:
            continue
        href = re.search(r'href="([^"]+)"', cells[2])
        if not href:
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


Q_WORDS = [("financial statements", "I"), ("discussion and analysis", "I"), ("market risk", "I"),
           ("controls and procedures", "I"), ("legal proceedings", "II"), ("risk factors", "II"),
           ("unregistered sales", "II"), ("defaults", "II"), ("mine safety", "II"), ("other information", "II"),
           ("exhibits", "II")]  # fmt: skip


def _q_part(heading: str, item: str) -> str:
    """The part of a 10-Q an Item belongs to, read from its heading words; '' when they do not say."""
    low = heading.lower()
    for words, part in Q_WORDS:
        if words in low and f"{part}-{item}" in ITEM_NAMES_10Q:
            return part
    return ""


def split_sections(text: str, form: str) -> list[tuple[str, str, str]]:
    """Split a 10-K or 10-Q into Items. Returns (key, title, text) in document order.

    Each Item heading may occur several times (contents page, cross references); the occurrence
    that starts the longest stretch of text is taken as the real one.
    """
    lines = text.splitlines(keepends=True)
    names = ITEM_NAMES_10Q if form in FORM_10Q else ITEM_NAMES_10K
    heads: list[tuple[int, str]] = []
    part = "I"
    for i, line in enumerate(lines):
        pm = PART_RE.match(line)
        if pm:
            part = pm.group(1).upper()
        m = HEAD_RE.match(line)
        if m:
            if m.group(1):
                part = m.group(1).upper()
            item = m.group(2).upper()
            key = f"{_q_part(line, item) or part}-{item}" if form in FORM_10Q else item
            if key in names:
                heads.append((i, key))
    if not heads:
        return [("full", "Full document", text)]
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    best: dict[str, tuple[int, int]] = {}
    for n, (i, key) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        size = offsets[end] - offsets[i]
        if key not in best or size > best[key][1]:
            best[key] = (i, size)
    starts = sorted((i, key) for key, (i, _) in best.items())
    out: list[tuple[str, str, str]] = []
    if starts[0][0] > 0:
        out.append(("cover", "Cover page and contents", "".join(lines[: starts[0][0]])))
    for n, (i, key) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        out.append((key, (f"Part {key.split('-')[0]}, Item {key.split('-')[1]}" if "-" in key else f"Item {key}") + f". {names[key]}",
                    "".join(lines[i:end])))  # fmt: skip
    return out


def _save(run_dir: Path, name: str, text: str, meta: dict[str, Any], index: list[dict[str, Any]]) -> None:
    rel = f"sources/sec/{name}.txt"
    (run_dir / rel).write_text(text, encoding="utf-8")
    index.append({"id": rel, "kind": "sec", "chars": len(text), **meta})


FORM_TITLES = {"10-K": "Annual report (10-K)", "10-Q": "Quarterly report (10-Q)",
               "DEF 14A": "Proxy statement (DEF 14A)", "8-K": "Current report (8-K)",
               "8-K/A": "Amended current report (8-K/A)"}  # fmt: skip


def _save_filing(client: SecClient, f: Filing, cik: int, run_dir: Path, index: list[dict[str, Any]],
                 prefix: str = "", extra: dict[str, Any] | None = None, items: tuple[str, ...] = ()) -> None:  # fmt: skip
    """Save one filing as text: a 10-K or 10-Q split into Items (only `items` when given), others whole, and an
    8-K with its press-release exhibits."""
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}"
    acc = f.accession.replace("-", "")
    title = FORM_TITLES.get(f.form, f.form)
    stem = (
        prefix
        + f"{f.form.replace(' ', '').replace('/', '')}_{f.filed}"
        + (f"_{acc[-4:]}" if f.form in (*FORM_8K, "6-K", "6-K/A") else "")
    )
    meta = {"form": f.form, "filed": f.filed, "period": f.report_date, "accession": f.accession, **(extra or {})}
    url = f"{base}/{acc}/{f.primary}"
    text = html_to_text(client.get(url).decode("utf-8", errors="replace"))
    who = f"{extra['filer']}: " if extra and extra.get("filer") else ""
    if f.form in FORM_10K + FORM_10Q:
        parts = split_sections(text, f.form)
        found = {k for k, _, _ in parts}
        for key, sect_title, body in parts:  # a filing with none of the wanted Items found is kept whole
            if not items or key in items or not (found & set(items)):
                _save(run_dir, f"{stem}_item-{key}", body,
                      {**meta, "url": url, "title": f"{who}{title} filed {f.filed}: {sect_title}"}, index)  # fmt: skip
        return
    label = f"{title} filed {f.filed}" + (f" (items {f.items})" if f.items else "")
    _save(run_dir, stem + "_main", text, {**meta, "url": url, "title": label}, index)
    if f.form in (*FORM_8K, "6-K", "6-K/A"):
        page = client.get(f"{base}/{acc}/{f.accession}-index.htm").decode("utf-8", errors="replace")
        for kind, desc, path in parse_index(page):
            if kind.upper().startswith("EX-99") and path.lower().endswith((".htm", ".html", ".txt")):
                ex_url = "https://www.sec.gov" + path if path.startswith("/") else f"{base}/{acc}/{path}"
                raw = client.get(ex_url).decode("utf-8", errors="replace")
                ex_text = html_to_text(raw) if not path.lower().endswith(".txt") else raw
                ex_name = kind.lower().replace(".", "-")
                _save(run_dir, f"{stem}_{ex_name}", ex_text,
                      {**meta, "url": ex_url, "title": f"{label}, exhibit {kind}: {desc}"}, index)  # fmt: skip


def _read_index(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "sources" / "sec_index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _write_index(run_dir: Path, index: list[dict[str, Any]]) -> None:
    path = run_dir / "sources" / "sec_index.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(index, indent=1), encoding="utf-8")
    tmp.replace(path)


def add_history(cik: int, run_dir: Path, cache_dir: Path, log: Any = print) -> int:
    """Add the two earlier annual reports and the previous fiscal year's results releases. Returns how many
    filings were added; filings already saved are skipped, so it can run on an older run folder."""
    client = SecClient(cache_dir, log=log)
    subs = client.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    index = _read_index(run_dir)
    have = {s.get("accession") for s in index}
    new = [f for f in history_filings(recent_filings(subs)) if f.accession not in have]
    for f in new:
        _save_filing(client, f, cik, run_dir, index, extra={"history": True})
    _write_index(run_dir, index)
    log(f"Saved {len(new)} earlier filings (annual reports and results releases).")
    return len(new)


NAME_SUFFIX = re.compile(r"\([^)]*\)|[,.&]|\b(inc|incorporated|corp|corporation|co|company|llc|ltd|plc|lp|the)\b", re.I)


def lookup_cik_by_name(client: SecClient, name: str) -> int | None:
    """An SEC filer without a ticker (a subsidiary that still files a 10-K), found by EDGAR's company search. Only
    a single hit whose name has the same words as the given name (ignoring forms such as Inc. or LLC) is taken;
    two such hits are ambiguous and give None."""
    words = NAME_SUFFIX.sub(" ", name).upper().split()
    if not words:
        return None
    q = urllib.parse.quote(" ".join(words))
    data = client.get_json(f"https://efts.sec.gov/LATEST/search-index?keysTyped={q}")
    found = {int(hit["_id"]) for hit in data.get("hits", {}).get("hits", [])
             if NAME_SUFFIX.sub(" ", hit.get("_source", {}).get("entity", "")).upper().split() == words}  # fmt: skip
    return found.pop() if len(found) == 1 else None


def add_rival(ticker: str, run_dir: Path, cache_dir: Path, log: Any = print, name: str = "") -> dict[str, Any] | None:
    """Save a rival's latest annual report (business, results discussion and statements). Without a ticker the
    rival is looked up by name and labelled CIK<number>. None when the rival has no 10-K on EDGAR (a private or
    foreign company)."""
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
    subs = client.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    annual = next((f for f in sorted(recent_filings(subs), key=lambda f: f.filed, reverse=True) if f.form in FORM_10K),
                  None)  # fmt: skip
    if annual is None:
        return None
    index = _read_index(run_dir)
    rel = f"sources/sec/rival-{ticker.upper()}_"
    if not any(s["id"].startswith(rel) for s in index):
        _save_filing(client, annual, cik, run_dir, index, prefix=f"rival-{ticker.upper()}_",
                     extra={"filer": subs.get("name", ticker), "rival": ticker.upper()}, items=("1", "7", "8"))  # fmt: skip
        _write_index(run_dir, index)
    return {"ticker": ticker.upper(), "name": subs.get("name", ticker), "cik": cik, "filed": annual.filed,
            "period": annual.report_date}  # fmt: skip


def download(ticker: str, run_dir: Path, cache_dir: Path, log: Any = print) -> dict[str, Any]:
    """Save the filings as text under run_dir/sources/sec and return the company record."""
    client = SecClient(cache_dir, log=log)
    cik = lookup_cik(client, ticker)
    subs = client.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    filings = select_filings(recent_filings(subs))
    (run_dir / "sources" / "sec").mkdir(parents=True, exist_ok=True)
    index: list[dict[str, Any]] = []
    for f in filings:
        _save_filing(client, f, cik, run_dir, index)
    company = {
        "ticker": ticker.upper(), "cik": cik, "name": subs.get("name", ""),
        "sic": str(subs.get("sic", "")), "sic_description": subs.get("sicDescription", ""),
        "fiscal_year_end": subs.get("fiscalYearEnd", ""), "exchanges": subs.get("exchanges", []),
        "sec_requests": client.requests, "annual_form": filings[0].form,
    }  # fmt: skip
    (run_dir / "sources" / "sec_index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    log(f"Saved {len(index)} filing texts ({client.requests} SEC requests).")
    return company
