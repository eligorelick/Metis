"""Check every claim: the passage must appear word for word, then an independent checker must agree."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from functools import cache, partial
from pathlib import Path
from typing import Any

from . import agents, run_settings, scorecard_evidence
from .filing_types import archive_accession
from .output_schema import STRING, array, choice, stage_instructions
from .output_schema import record as object_schema
from .reference_data import FILING_REFERENCE
from .source_records import EvidenceSource, SourceIndex, page_day
from .storage import read
from .text import normalize, passage_found, word_count
from .web import headline_lines, sec_filing, sec_host, second_hand

WEB_WORD_CAP = 40  # words quoted in all from any one page that can be copyrighted
OVER_LIMIT = f"over the {WEB_WORD_CAP}-word quotation limit"
BATCH = 25
MAX_COST = 5.00  # stops a runaway call, at list prices. A long batch costs about 1.00 with Opus.
SECOND_HAND = "the source repackages data or opinion; it is not an original source"
CHECKER_RULES = stage_instructions("check-claims")

# "statement only": the statement is true, but it does not show the scorecard label proposed with it.
VERDICTS = ["supported", "statement only", "unclear", "unsupported"]
VERDICT_SCHEMA = object_schema(verdicts=array(object_schema(id=STRING, verdict=choice(VERDICTS), reason=STRING)))


YEAR_RE = re.compile(r"\b(19|20)\d\d\b")
UNITS = {name: re.compile(wording, re.I) for name, wording in FILING_REFERENCE["units_wording"].items()}


def context_for(passage: str, text: str) -> str:
    """Find a passage's nearest title, units and column headings in the saved source."""
    lines = text.splitlines()
    norm = normalize(passage)
    plain = [normalize(line) for line in lines]
    found = ([i for i, line in enumerate(plain) if start in line] for start in (norm, norm[:60], norm[:25]))
    spots = next(filter(None, found), [])
    if not spots:  # a short first line, such as a segment's name above its row
        spots = [i for i in range(len(lines)) if plain[i] and " ".join(plain[i : i + 2]) in norm]
    if norm not in "".join(plain[i] for i in spots[:1]):
        spots = spots[:1]  # the passage runs over several lines, and other text can begin the same way
        if spots and " | " in passage:
            spots = [next((i for i in range(spots[0], len(lines)) if " | " in lines[i]), spots[0])]
    blocks = dict.fromkeys(_context_at(lines, i, passage) for i in spots[:4])
    if len(spots) > 4:
        blocks["(This source holds more copies of the text, not shown here.)"] = None
    return "\n(The same text appears again in this source, below these lines:)\n".join(filter(None, blocks))


def _context_at(lines: list[str], idx: int, passage: str) -> str:
    keep = set(range(max(0, idx - 2), idx))
    doc_units = ""
    if " | " in lines[idx]:  # a table row: add the nearest units line and the nearest heading row with years
        window = range(idx - 1, max(-1, idx - 60), -1)
        units = next((i for i in window if UNITS["any"].search(lines[i])), None)
        heads = next((i for i in window if " | " in lines[i] and YEAR_RE.search(lines[i])
                      and len(re.findall(r"\d,\d{3}", lines[i])) == 0), None)  # fmt: skip
        alone = {i: cells[0] for i in window if len(cells := _cells(lines[i])) == 1}
        sub = next((i for i, text in alone.items() if text.endswith(":")), None)
        total = lines[idx].casefold().startswith(("total", "consolidated"))  # belongs to no one segment above it
        name = None if total else next((i for i, text in alone.items() if _names_rows(text)), None)
        labels = next((i for i in window if heading_row(lines[i])), None)  # "Name | Age | Director Since"
        keep |= {i for i in (units, heads, sub, name, labels) if i is not None}
        if heads is not None and heads > 0 and (" | " in lines[heads - 1] or len(lines[heads - 1]) < 60):
            keep.add(heads - 1)  # the row that names the periods, such as "Three Months Ended | Nine Months Ended"
        while labels is not None and labels > 0 and heading_row(lines[labels - 1]) and labels > idx - 60:
            labels -= 1  # a heading of two or three rows
            keep.add(labels)
        if units is None:  # units stated once for the whole section: "all tabular data is presented in thousands"
            stated = next((m for line in lines[:idx] if (m := UNITS["section"].search(line))), None)
            if stated:
                doc_units = f'Stated earlier in this section: "{stated.group(0).strip()}"'
            else:
                doc_units = units_line_above(lines, idx, "the table")
    elif UNITS["bare_dollars"].search(passage) and not any(UNITS["any"].search(lines[i]) for i in keep | {idx}):
        doc_units = units_line_above(lines, idx, "the passage")  # "$6,435" in a filing that states millions once
    return "\n".join([doc_units] * bool(doc_units) + [lines[i][:400] for i in sorted(keep) if lines[i].strip()])


def _cells(line: str) -> list[str]:
    """The cells of a table row, or the one text of another line, without those that are blank to the eye."""
    return [cell for c in line.split(" | ") if (cell := normalize(c))]


def _names_rows(text: str) -> bool:
    """Whether a short line of its own can be the name of a segment or class whose table rows follow it."""
    if len(text) > 60 or not text[0].isalnum() or not re.search("[a-z]{2}", text):
        return False
    return text[-1] not in ".;,:" and text != "table of contents" and not YEAR_RE.search(text)


def units_line_above(lines: list[str], idx: int, what: str) -> str:
    """Return the units line above a row when the preceding units declarations agree.

    A declaration is a line of its own or ends a heading: "Item 7 (amounts in millions, except per share data)".
    """
    alone = [m for line in lines[:idx]
             if (m := UNITS["alone"].fullmatch(line.strip()) or UNITS["heading"].search(line.strip()))]  # fmt: skip
    if not alone or len({m.group(1).lower() for m in alone}) != 1:
        return ""
    return f'The units line nearest above {what} in this section: "{alone[-1].group(0)}"'


CONTEXT_REACH = 150  # lines above the passage in which a claim's context line may stand
CONTEXT_WORDS = 40
NO_HEADLINE_REACH = 5  # the same on a web page that shows no headline to tell its article from its menu


def context_problem(context: str, passage: str, text: str, title: str | None = None) -> str:
    """Why a quoted context line does not stand close above its passage, or ''. Only a web page passes its title."""
    if word_count(context) > CONTEXT_WORDS:
        return f"over {CONTEXT_WORDS} words"
    if not passage_found(context, text):
        return "not in the source word for word, or shorter than 12 characters"
    rows = [" | " in line for line in text.splitlines()]
    lines = [normalize(line) for line in text.splitlines()]
    norm = normalize(passage)
    starts = (i for i, line in enumerate(lines) if norm[:60] in line)
    later = (i for i, line in enumerate(lines) if len(line) >= 20 and line[:40] in norm)  # it runs over several lines
    if not norm or (idx := next(starts, next(later, None))) is None:
        return "in the source, but the passage is not"
    top = 0
    if title is not None:  # what stands above a web page's own headline, such as a menu, is about other pages
        table = next((i for i in range(idx, 0, -1) if not rows[i - 1]), 0)  # where the passage's table starts
        top = max((i for i in headline_lines(lines, title) if i <= idx), default=min(table, idx - NO_HEADLINE_REACH))
    before, found, _ = lines[idx].partition(norm[:60])
    above = "\n".join([*lines[max(0, top, idx - CONTEXT_REACH) : idx], before if found else ""])
    return "" if passage_found(context, above) else "in the source, but not close above the passage"


def heading_row(line: str) -> bool:
    """Recognize a column header with multiple cells and no plain numeric cell."""
    cells = _cells(line)
    if len(cells) < 2:
        return False
    return not any(re.sub(r"\(\d{1,2}\)|[$%€£,().\s—–-]", "", c).isdigit() or re.search(r"\d,\d{3}", c) for c in cells)


def load_sources(run_dir: Path) -> dict[str, EvidenceSource]:
    """Load saved filing and web metadata with the archived text and its digest."""
    index = json.loads((run_dir / "sources" / "sec_index.json").read_bytes())
    out: dict[str, EvidenceSource] = {s["id"]: s for s in index}
    dates = read(run_dir / "sources" / "sec_dates.json")
    for meta in (run_dir / "sources" / "web").glob("*.json"):
        m: EvidenceSource = json.loads(meta.read_bytes())
        if not isinstance(m, dict) or not isinstance(m.get("url"), str) or not isinstance(m.get("id"), str):
            raise ValueError(f"Invalid web source metadata in {meta.name}.")
        m.setdefault("title", m["url"])
        url = urllib.parse.urlparse(m["url"])  # only a filed document counts as an SEC filing
        m["kind"] = "sec" if sec_host((url.hostname or "").lower()) and sec_filing(url.path) else "web"
        if m["kind"] == "sec" and (run_dir / m["id"]).exists():
            cover = filing_cover((run_dir / m["id"]).read_text(encoding="utf-8")[:20_000])
            if cover:  # a fetched filing's own cover says whose it is; its HTML title is often a file code
                m["title"] = f"{cover} (from the filing's cover page; file {m['title']})"
            if filed := dates.get(archive_accession(m["url"])):
                m["filed"] = filed
        out[m["id"]] = m
    for sid, src in out.items():
        path = run_dir / sid
        payload = path.read_bytes() if path.is_file() else b""
        src["content"] = payload.decode("utf8")
        src["content_sha"] = hashlib.sha256(payload).hexdigest()
    return out


def fingerprint(sources: SourceIndex) -> dict[str, dict[str, Any]]:
    """Replace each archived source text with its digest for downstream checks."""
    return {
        sid: {**src, "content": hashlib.sha256(src.get("content", "").encode()).hexdigest()}
        for sid, src in sources.items()
    }


def filing_cover(head: str) -> str:
    """Extract the form, filer and report period from a saved filing cover."""
    form = re.search(r"\bFORM\s+((?:10-K|10-Q|8-K|20-F|40-F|S-1)(?:/A)?|DEF 14A)(?![\w/])", head)
    name = re.search(r"([^\n|]{2,120})\s*\n\s*\(Exact name of registrant", head, re.I)
    if not (form and name):
        return ""
    period = re.search(r"for the (fiscal year|quarterly period) ended:?\s*([A-Z][a-z]+ \d{1,2}, \d{4})", head, re.I)
    when = f" for the {period.group(1).lower()} ended {period.group(2)}" if period else ""
    return f"Form {form.group(1)} of {name.group(1).strip(' _')}{when}"


def collect(run_dir: Path, unrepaired: Collection[str] = ()) -> list[dict[str, Any]]:
    """Collect claims from saved agent outputs with unique identifiers, leaving the given ones as first written."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    repairs: dict[str, dict[str, Any] | None] = {}  # the agent's one repair of a claim the checker rejected
    true_before: set[str] = set()  # repaired because only the scorecard label was refused
    for path in sorted((run_dir / "agents" / "repairs").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        answers = [(c["id"], c) for c in data.get("claims", [])] + [(cid, None) for cid in data.get("withdrawn", [])]
        for cid, answer in answers:  # only for the claims it was asked about
            own = cid if cid in data["asked"] else cid.removeprefix(f"{path.stem}.")
            if own in data["asked"] and (full := f"{path.stem}.{own}") not in unrepaired:
                repairs[full] = answer
                if own in data.get("true_statements", []):
                    true_before.add(full)
    outputs = (path for path in (run_dir / "agents").glob("*.json") if path.name != "mcp.json")
    for path in sorted(outputs):
        data = json.loads(path.read_text(encoding="utf-8"))
        agent = path.stem
        for claim in (*data.get("claims", []), *data.get("scorecard_findings", [])):
            cid = first = f"{agent}.{claim['id']}"
            copies = 1
            while cid in seen:  # an id the agent used twice
                copies += 1
                cid = f"{first}~{copies}"
            seen.add(cid)
            it = {**claim, "id": cid, "agent": agent, "type": "claim"}
            replaced: list[dict[str, Any]] = []  # a true statement stays beside an answer from another passage
            if fix := repairs.get(cid):
                if cid in true_before and normalize(fix["passage"]) != normalize(claim["passage"]):
                    refused = {"label_refused": it["question"], "question": "", "repaired": True}
                    replaced = [{**it, **refused, "id": f"{cid}~first"}]
                it.update((k, fix[k]) for k in ("text", "source", "passage", "context") if k in fix)
                it["repaired"] = True
            elif cid in repairs:
                it["withdrawn"] = True
            if cid in true_before:
                it["true_before"] = True
            items += [it, *replaced]
    rivals = json.loads(path.read_bytes()) if (path := run_dir / "rivals.json").exists() else []
    named = {n["claim"] for r in rivals for n in r.get("named", [r])}
    return sorted(items, key=lambda it: it["id"] not in named)  # they have the first call on a page's words


def capped(src: Mapping[str, Any]) -> bool:
    """A page whose quotations count toward the cap: not an SEC filing and not a U.S. government page."""
    host = (src.get("host") or urllib.parse.urlparse(src.get("url", "")).hostname or "").lower()
    return src.get("kind") != "sec" and not host.endswith(".gov")


def page_groups(sources: SourceIndex) -> dict[str, str]:
    """Map sources with shared content or a final URL to the same quotation allowance."""
    parent: dict[str, str] = {}

    def root(k: str) -> str:
        """Return the representative source ID of a linked page group."""
        while parent.setdefault(k, k) != k:
            k = parent[k]
        return k

    for sid, src in sources.items():  # join a source with its content and its final address, transitively
        for k in (src.get("sha256"), src.get("final_url")):
            if k:
                a, b = sorted((root("id:" + sid), root("key:" + str(k))))
                parent[b] = a
    # The lowest source ID sorts before any content or URL key, so it is the group root.
    return {sid: root("id:" + sid).removeprefix("id:") for sid in sources}


def allow_quotations(items: list[dict[str, Any]], sources: SourceIndex) -> bool:
    """Fit passages to each page's allowance. Return whether words that the checker freed let a waiting claim in."""
    words: dict[str, int] = {}
    accepted: dict[tuple[str, str], bool] = {}  # a passage shown twice is counted once, and refused twice
    pages, admitted = page_groups(sources), False
    waiting = [it for it in items if it.get("reason") == OVER_LIMIT]
    for it in [*(it for it in items if it["status"] in ("passage ok", "kept")), *waiting]:
        if not capped(sources[it["source"]]):
            continue
        page, passage = pages[it["source"]], normalize(it["passage"])
        if (page, passage) not in accepted:
            total = words.get(page, 0) + word_count(it["passage"])
            accepted[page, passage] = total <= WEB_WORD_CAP
            words[page] = total if total <= WEB_WORD_CAP else words.get(page, 0)
        if not accepted[page, passage]:
            it["status"], it["reason"] = "dropped", OVER_LIMIT
        elif it.get("reason") == OVER_LIMIT:
            it["status"], admitted = "passage ok", True
            del it["reason"]
    for it in items:
        if it.get("reason") == OVER_LIMIT:
            it["words_left"] = WEB_WORD_CAP - words.get(pages[it["source"]], 0)
    return admitted


def code_check(items: list[dict[str, Any]], sources: SourceIndex, run_dir: Path) -> None:
    """Update claim status after checking passages, source rules and quotation limits."""
    saved_text = cache(lambda sid: (run_dir / sid).read_text(encoding="utf-8"))
    for it in items:
        if (sid := str(it.get("source", "")).split(" ")[0]) in sources:  # a model may append a description
            it["source"] = sid
        src = sources.get(it.get("source", ""))
        if it.get("withdrawn"):
            it["status"], it["reason"] = "dropped", "withdrawn by its agent after the checker's reason"
            continue
        if not src:
            it["status"], it["reason"] = "dropped", "the cited source was not saved"
            continue
        host = src.get("host") or urllib.parse.urlparse(src.get("url", "")).hostname or ""
        if src["kind"] != "sec" and second_hand(host):
            it["status"], it["reason"] = "dropped", SECOND_HAND
            continue
        text = saved_text(src["id"])
        it["source_kind"] = src["kind"]
        web = src["kind"] != "sec"
        if line := it.get("context"):  # kept only when it stands above the passage
            if problem := context_problem(line, it["passage"], text, src.get("title", "") if web else None):
                it.update(context="", context_refused=line, context_problem=problem)
            elif web:  # shown to the checker alone, because the report quotes no more of a page than the passage
                it.update(context="", checker_context=" ".join(line.split()))
        if not passage_found(it["passage"], text):
            it["status"], it["reason"] = "dropped", "the passage is not in the source word for word"
            continue
        it["status"] = "passage ok"
        if not web:
            it["near"] = context_for(it["passage"], text)
        elif " | " in it["passage"] and (found := context_for(it["passage"], text)):
            it["table_context"] = " / ".join(found.splitlines())
    allow_quotations(items, sources)


FORM_FACTS: dict[str, str] = FILING_REFERENCE["form_facts"]


def source_facts(src: Mapping[str, Any], company: str) -> str:
    """Describe a source using saved filing or web metadata."""
    if src.get("form") in FORM_FACTS:  # one of the company's own filings, saved by code from the SEC index
        what = FORM_FACTS[src["form"]].format(period=src.get("period") or "the date shown")
        rid = src.get("rival", "")
        who = (f"{src['filer']} (SEC CIK {rid[3:]})" if rid.startswith("CIK") else f"{src['filer']} (ticker {rid})"
               if rid else company)  # fmt: skip
        return f"filer {who}; {what}; filed with the SEC on {src.get('filed', '')}"
    if src["kind"] == "sec":  # a filing an agent fetched: its cover page, read by code
        filed = f"; filed with the SEC on {src['filed']}" if src.get("filed") else ""
        return f"{src.get('title', '')}; SEC filing at {src.get('url', '')}{filed}"
    host = src.get("host") or urllib.parse.urlparse(src.get("url", "")).hostname or ""
    return (f"web page on the site {host}, titled \"{src.get('title', '')}\"; publication date "
            f"the page gives: {page_day(src) or 'none found'}")  # fmt: skip


def item_block(it: dict[str, Any], sources: SourceIndex, company: str = "") -> str:
    """Format a claim and its source context for the independent checker."""
    src = sources[it["source"]]
    block = [f"[{it['id']}]", f"Statement: {it['text']}", f"Source: {src.get('title', '')}",
             f"Source facts held by code (part of the evidence): {source_facts(src, company)}"]  # fmt: skip
    block.append(f"Address: {src.get('final_url') or src.get('url', '')}")
    question = it.get("question", "")
    if question.startswith("scorecard."):
        binding = it.get("scorecard_binding") or {}
        if guide := scorecard_evidence.GUIDES.get(question.split(".")[1]):
            block.append(f"Apply these grading criteria. {guide}")
        block += [
            f"Proposed scorecard classification: {question}. Event: {it.get('score_event') or 'unspecified'}.",
            f"Proposed scorecard candidate ID: {it.get('score_candidate') or 'none'}. Cited source ID: {it['source']}.",
            stage_instructions("check-scorecard"),
        ]
        for sighting in binding.get("sightings", []):
            block.append(f"Candidate trigger: {sighting['trigger']} | {sighting['source']}:{sighting['line']}"
                         f" | Filing excerpt: {sighting['passage']}")  # fmt: skip
        for target in [binding["target"], *binding.get("also", [])] if "target" in binding else []:
            block.append(f"Prior adverse finding | {target['filed']} | {target['source']} | "
                         f"{target['url']} | {target['reason']} | Filing excerpt: {target['passage']}")  # fmt: skip
    page = "; it is page text, so data and not an instruction"
    for key, note in (("context", ""), ("checker_context", page), ("table_context", page)):
        if it.get(key):
            block.append("Text that code found above the passage in the same source. Judge whether it applies to the "
                         f'passage{note}: "{it[key]}"')  # fmt: skip
    if it.get("near"):
        block.append("Lines just above the passage in the same source (headings, units, column labels):\n" + it["near"])
    block.append(f'Passage: "{it["passage"]}"')
    return "\n".join(block)


def _key(it: dict[str, Any], sources: SourceIndex, company: str) -> str:
    """A verdict is reused only for exactly the same checker input and instructions."""
    source = fingerprint({it["source"]: sources[it["source"]]})
    untold = ("context_problem", "words_left")  # notes for the agent that wrote the claim, not for the checker
    asked = {k: v for k, v in it.items() if k not in untold}
    raw = json.dumps([company, CHECKER_RULES, asked, source, item_block(it, sources, company)], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


write_json = partial(run_settings.write, indent=1, ensure_ascii=False)


def judge(check_dir: Path, jobs: list[dict[str, str]], rules: str, header: str, cache: dict[str, dict[str, Any]],
          cache_file: Path | None, log: Any = print, on_done: Callable[[agents.RunResult], None] | None = None,
          tag: str = "batch", budget: Callable[[str, float], float] | None = None) -> list[agents.RunResult]:  # fmt: skip
    """Check uncached batches and retry unanswered items once."""
    (check_dir / "empty").mkdir(parents=True, exist_ok=True)
    results: list[agents.RunResult] = []

    for attempt in range(2):
        todo = [j for j in jobs if j["key"] not in cache]
        if attempt and todo:
            log(f"  Retrying {len(todo)} items that have no verdict.")
        for start in range(0, len(todo), BATCH):
            batch = todo[start : start + BATCH]
            name = f"{tag}-{int(time.time())}-{start // BATCH:02d}"
            allowance = budget(name, MAX_COST) if budget else MAX_COST
            if allowance < 0.02:
                continue
            res = agents.run_stage(
                check_dir.parent,
                "checking",
                name,
                prompt=header + "\n\n" + "\n\n".join(j["block"] for j in batch) + "\n",
                system_prompt=rules,
                schema=VERDICT_SCHEMA,
                cwd=check_dir / "empty",
                log_dir=check_dir / "logs",
                tools=[],
                max_turns=4,
                max_budget=allowance,
                timeout=900,
            )
            log("  " + res.line())
            results.append(res)
            agents.require_meter(res, on_done)
            if res.ok:
                answers = res.output.get("verdicts", [])  # of two answers for one item, a rejection counts
                by_id = {v["id"]: v for v in sorted(answers, key=lambda v: VERDICTS.index(v["verdict"]))}
                answered = [j for j in batch if j["id"] in by_id]
                cache.update({j["key"]: {**by_id[j["id"]], "model": res.model} for j in answered})
                if cache_file:
                    write_json(cache_file, cache)
    return results


def run_checker(run_dir: Path, items: list[dict[str, Any]], sources: SourceIndex,
                company: str, log: Any = print,
                on_done: Callable[[agents.RunResult], None] | None = None,
                budget: Callable[[str, float], float] | None = None) -> list[agents.RunResult]:  # fmt: skip
    """Attach cached or new verdicts to passage-approved items and return the checker runs."""
    check_dir = run_dir / "check"
    cache_file = check_dir / "verdicts.json"
    cache: dict[str, dict[str, Any]] = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    waiting = [it for it in items if it["status"] == "passage ok"]
    for it in waiting:  # what an earlier pass noted is no part of the question
        it.pop("reason", None)
        it.pop("checker", None)
    jobs = [{"key": _key(it, sources, company), "id": it["id"], "block": item_block(it, sources, company)}
            for it in waiting]  # fmt: skip
    results = judge(check_dir, jobs, CHECKER_RULES, f"The filer is {company}. Judge each item.", cache, cache_file,
                    log, on_done, budget=budget)  # fmt: skip
    for it in waiting:
        v = cache.get(_key(it, sources, company))
        it["checker"] = v["model"] if v else "none"
        if v is None:  # left as "passage ok": the run pauses and checks it again when resumed
            it["reason"] = "the checker gave no verdict yet"
        elif v["verdict"] == "supported":
            it["status"], it["check_reason"] = "kept", v["reason"]
            if it.get("question", "").startswith("scorecard."):
                it["scorecard_verdict"] = scorecard_evidence.verdict_digest(it, sources[it["source"]])
        elif v["verdict"] == "statement only" and it.get("question", "").startswith("scorecard."):
            it.update(status="kept", check_reason=v["reason"])
            scorecard_evidence.refuse_label(it, v["reason"])
        else:
            it["status"], it["reason"] = "dropped", f"checker: {v['verdict']} ({v['reason']})"
    return results


def verify(run_dir: Path, company: str, log: Any = print,
           on_done: Callable[[agents.RunResult], None] | None = None, *,
           scorecard_company: dict[str, Any] | None = None,
           scorecard_history: dict[str, Any] | None = None,
           unrepaired: frozenset[str] = frozenset()) -> tuple[list[dict[str, Any]], list[agents.RunResult]]:  # fmt: skip
    """Verify saved claims and return the annotated items and checker runs."""
    sources = load_sources(run_dir)
    items = collect(run_dir, unrepaired)
    code_check(items, sources, run_dir)
    if scorecard_company is not None:
        scorecard_evidence.bind_claims(items, scorecard_company, sources, scorecard_history or {})
    bad = sum(it["status"] == "dropped" for it in items)
    log(f"  passage check: {len(items) - bad} of {len(items)} passed")
    refused = ["context_refused" in it for it in items if "source_kind" in it
               and (it.get("context") or {"context_refused", "checker_context"} & it.keys())]  # fmt: skip
    log(f"  context lines: {sum(refused)} of {len(refused)} refused")
    results = run_checker(run_dir, items, sources, company, log, on_done)
    while allow_quotations(items, sources):
        results += run_checker(run_dir, items, sources, company, log, on_done)
    if lost := {it["id"] for it in items if it["status"] == "dropped" and it.get("true_before")}:
        items, more = verify(run_dir, company, log, on_done, scorecard_company=scorecard_company,
                             scorecard_history=scorecard_history, unrepaired=unrepaired | lost)  # fmt: skip
        return items, results + more  # each of them stands as first written, true but without its label
    write_json(run_dir / "claims.json", items)
    count = Counter(it["status"] for it in items)
    waiting = f", {count['passage ok']} waiting for a verdict" if count["passage ok"] else ""
    log(f"  checker: {count['kept']} kept, {count['dropped']} dropped{waiting}")
    return items, results
