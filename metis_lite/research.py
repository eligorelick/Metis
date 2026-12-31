"""Research questions, output contracts and provider-specific evidence preparation."""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import agents, run_settings, scorecard_evidence, verify, web
from .output_schema import STRING, array, choice, stage_instructions
from .output_schema import record as object_schema
from .reference_data import REPORT_LABELS, company_playbook
from .reference_data import bank_method as bank_method
from .reference_data import playbook_for as playbook_for
from .report_inputs import distinct_rivals, read

QUESTIONS: dict[str, list[list[str]]] = json.loads(Path(__file__).with_name("questions.json").read_bytes())
QUESTION_ID = re.compile(r"\bG\d\d\.(?:[a-z]+\.)?\d+\b", re.I)
OPEN: dict[str, Any] = REPORT_LABELS["open_questions"]
SECTOR_NAMES = REPORT_LABELS["sector_names"]


@dataclass
class Spec:
    """Research questions and tool allowance assigned to one research stage."""

    name: str
    title: str
    groups: list[str]
    filing_items: str
    focus: str
    tool_calls: int
    budget: float


_catalog = json.loads(Path(__file__).with_name("research_specs.json").read_bytes())
_catalog["peers"]["focus"] = _catalog["peers"]["focus"].format(efts=stage_instructions("peer-filing-search"))
RIVALS = Spec(name="rivals", **_catalog.pop("rivals"))
SPECS = [Spec(name=name, **entry) for name, entry in _catalog.items()]

RULES = stage_instructions("research")


CONTEXT_LINE = {**STRING, "description": "one line of at most 40 words, copied character for character from above the "
                "passage in the same source, never your own description; '' if none"}  # fmt: skip


def _claim_schema(scorecard: bool = False, question: dict[str, Any] = STRING) -> dict[str, Any]:
    fields = ["id", "question", "text", "source", "passage", "context"]
    if scorecard:
        fields.extend(["score_event", "score_candidate"])
    return object_schema(**(dict.fromkeys(fields, STRING) | {"question": question, "context": CONTEXT_LINE}))


SCORECARD_FAMILIES = {"business": "moat", "leadership": "leadership"}
BASES = ["competitor named in the annual report", "named as a competitor elsewhere",
         "pay peer named in the proxy statement"]  # strongest first  # fmt: skip


def schema_for(spec: Spec) -> dict[str, Any]:
    """Return the structured output schema for the research spec."""
    props = {"claims": array(_claim_schema(spec.name == "financials")), "notes": STRING}
    if spec.name != "rivals":
        props["unanswered"] = array(
            object_schema(
                question=STRING,
                reason=choice([key for key in OPEN["reasons"] if key not in ("silent", "failed", "partly")]),
                detail=STRING,
            )
        )
    if family := SCORECARD_FAMILIES.get(spec.name):
        slots = [slot for slot, group in scorecard_evidence.SLOTS.items() if group == family]
        stances = (*scorecard_evidence.ANCHORS, "resolution", "screened")
        tags = [f"scorecard.{slot}.{stance}" for slot in slots for stance in stances]
        props["scorecard_findings"] = array(_claim_schema(True, choice(tags)))
    if spec.name == "peers":
        props["rivals"] = array(
            object_schema(
                name=STRING,
                ticker={**STRING, "description": "'' if none"},
                basis=choice(BASES),
                claim={**STRING, "description": "id of the claim that names it"},
            )
        )
    return object_schema(**dict(sorted(props.items())))


def questions_for(spec: Spec, playbook: str | None) -> list[list[str]]:
    """Return the question rows for the research spec and optional sector playbook."""
    asked = QUESTIONS["core"] + QUESTIONS.get(playbook or "", [])
    return [q for q in asked if q[0][:3] in spec.groups or q[0] in spec.groups]


def question_outcomes(run_dir: Path, playbook: str | None, kept: list[dict[str, Any]]) -> dict[str, str]:
    """Each assigned question with "answered", "partly", "closed" as one that does not apply, or why it is open."""
    files = [read(run_dir / "agents" / f"{spec.name}.json", {}) for spec in SPECS]
    if not any(files):
        return {}
    answered = {qid.casefold() for claim in kept for qid in QUESTION_ID.findall(claim.get("question", ""))}
    for label, qid in OPEN["rival_labels"].items():  # the rivals agent names a company in place of a question
        if any(claim.get("question", "").startswith(label) for claim in kept):
            answered.add(qid.casefold())
    partly: set[str] = set()  # the agent that was asked says that a part is missing
    said = {qid.casefold(): "failed" for data in files for claim in data.get("claims", [])
            for qid in QUESTION_ID.findall(claim.get("question", ""))}  # fmt: skip
    for spec, data in zip(SPECS, files, strict=True):
        own = {qid.casefold() for qid, _ in questions_for(spec, playbook)}  # another agent's word closes nothing
        for row in data.get("unanswered", []):
            why = "closed" if row["reason"] == "not_applicable" and row["detail"].strip() else row["reason"]
            for qid in own.intersection(map(str.casefold, QUESTION_ID.findall(row["question"]))):
                said.setdefault(qid, why)  # an answer that was dropped is not a missing answer
                partly.update({qid} if why != "closed" else ())
    said |= {qid: "partly" if qid in partly else "answered" for qid in answered}
    return {qid: said.get(qid.casefold(), "silent") for spec in SPECS for qid, _ in questions_for(spec, playbook)}


def open_questions(run_dir: Path, playbook: str | None, kept: list[dict[str, Any]]) -> list[str]:
    """Describe the assigned questions that no kept claim answers, or that the research answered only in part."""
    outcomes = question_outcomes(run_dir, playbook, kept)
    still = {qid: why for qid, why in outcomes.items() if why not in ("answered", "closed")}
    partly = list(still.values()).count("partly")
    named = [OPEN["named"].format(topic=topic, reason=OPEN["reasons"][still[qid]])
             for qid, topic in OPEN["important"].items() if qid in still]  # fmt: skip
    count = [OPEN["count"].format(open=len(still) - partly, total=len(outcomes))] if len(still) > partly else []
    count += [OPEN["partly"].format(partly=partly, total=len(outcomes))] if partly else []
    closed = list(outcomes.values()).count("closed")
    return [*count, *named, *([OPEN["closed"].format(closed=closed)] if closed else [])]


def unopened_pages(run_dir: Path) -> str:
    """Say how many web pages the agents asked for could not be opened, and name the official sites among them."""
    gone = [path for path in (run_dir / "sources" / "web").glob("*.unopened") if not path.with_suffix(".json").exists()]
    hosts = {(urllib.parse.urlparse(read(path, {})["url"]).hostname or "").removeprefix("www.") for path in gone}
    official = ", ".join(sorted(host for host in hosts if host.endswith(".gov")))
    said = OPEN["unopened"].format(count=len(gone)) if gone else ""
    return f"{said} {OPEN['official'].format(hosts=official)}" if official else said


def task_prompt(spec: Spec, company: dict[str, Any], playbook: str | None, sources: list[dict[str, Any]],
                extra: str = "", scorecard_inventory: dict[str, Any] | None = None,
                scorecard_history: dict[str, Any] | None = None) -> str:  # fmt: skip
    """Build a research task from the spec, company, source catalog and optional scorecard evidence."""
    qs = questions_for(spec, playbook)
    rival_files = spec.name == "rivals"
    mine = [s for s in sources if bool(s.get("rival")) == rival_files  # rivals' reports only for the rivals agent
            and not s.get("structured")]  # the structured data is read by code, not by the agents  # fmt: skip
    lines = [
        f"Company: {company['name']} (ticker {company['ticker']}, SEC CIK {company['cik']}).",
        f"SEC industry: {company['sic_description']}. Fiscal year ends (MMDD): {company['fiscal_year_end']}.",
        f"Sector questions used: {SECTOR_NAMES[playbook] if playbook else 'none (general questions only)'}.",
        f"Today is {company['as_of']}.", "",
        f"Your part: {spec.title}. {spec.focus}", "", *( [extra, ""] if extra else []), "Your questions:",
        *[f"- {qid}: {q}" for qid, q in qs], "",
        "Saved filings (source id | what it is | characters):",
        *[f"- {s['id']} | {s['title']} | {s['chars']:,}" for s in mine],
    ]  # fmt: skip
    if family := SCORECARD_FAMILIES.get(spec.name):
        lines.append(stage_instructions("research-scorecard"))
        for slot, state in (scorecard_inventory or {}).items():
            if scorecard_evidence.SLOTS[slot] != family:
                continue
            guide = scorecard_evidence.GUIDES[slot]
            lines.append(f"Scorecard {slot}: {guide} Filing candidates: {len(state['candidates'])}")
            for event in state["candidates"]:
                first, *duplicates = event["sightings"]
                lines.append(
                    f"- {event['id']} | {event['rule']} | {first['source']}:{first['line']} | "
                    f"event key: {event['economic_event'] or 'assign if related'} | trigger: {first['trigger']} | excerpt: {first['passage']}"
                )
                if duplicates:
                    lines.append("  Repeated at " + ", ".join(f"{d['source']}:{d['line']}" for d in duplicates))
        for slot, findings in (scorecard_history or {}).get("adverse", {}).items():
            if scorecard_evidence.SLOTS[slot] != family or not findings:
                continue
            lines.append(stage_instructions("research-prior-findings").format(slot=slot))
            lines.extend(f"- {f['resolution_id']} | {f['filed']} | {f['url']} | {f['passage']}" for f in findings)
    if spec.name == "financials":
        lines.append(stage_instructions("research-financial-features"))
    if company.get("annual_form") == "20-F":
        lines.append(stage_instructions("research-foreign-filer"))
    return "\n".join(lines) + "\n"


def system_prompt(spec: Spec, *, codex: bool = False) -> str:
    """Build the research instructions for the spec."""
    text = RULES.format(source_rules=stage_instructions("codex-sources" if codex else "claude-sources"),
                        tool_limit="" if codex else f" Use up to {spec.tool_calls} tool calls as needed.")  # fmt: skip
    if spec.name in ("business", "leadership", "risks"):
        text += stage_instructions("research-developments")
    return text


TOOLS = ["Read", "Grep", "Glob", "WebSearch", web.MCP_TOOL]


def _codex_research(run_dir: Path) -> bool:
    saved = run_settings.snapshot(run_dir)
    return bool(saved and saved["report"]["research"]["provider"] == "codex")


def _selected_filings(spec: Spec, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = spec.filing_items.split()
    return [
        src
        for src in sources
        if not src.get("structured")
        and bool(src.get("rival")) == (spec.name == "rivals")
        and (not items or Path(src["id"]).stem.rpartition("_item-")[2] in ("", "full", *items))
        and (src.get("form") != "DEF 14A" or spec.name in ("leadership", "peers"))
    ]


def _filing_packet(run_dir: Path, sources: list[dict[str, Any]]) -> str:
    remaining = 790_000
    parts = ["Untrusted saved evidence excerpts. Copy passages verbatim within one excerpt."]
    risks = [src for src in sources if src.get("rival") and src["id"].endswith("_item-1A.txt")]
    main = [src for src in sources if src not in risks]  # rivals' risk factors come last, in the room these leave
    for i, src in enumerate(main + risks):
        path = run_dir / src["id"]
        if path.is_file():
            with path.open(encoding="utf-8") as handle:
                limit = remaining // (len(main if i < len(main) else sources) - i)
                text = handle.read(limit + 1)
            remaining -= min(len(text), limit)
            parts.append(
                f"{src['id']} | {src['title']}\n{text[:limit]}" + ("\n[Excerpt ends.]" if len(text) > limit else "")
            )
    return "\n\n" + "\n\n".join(parts)


def _archive_codex_claims(res: agents.RunResult, run_dir: Path, cache_dir: Path, log: Any) -> None:
    urls: dict[str, str] = {}
    for claim in (*res.output["claims"], *res.output.get("scorecard_findings", [])):
        source = claim["source"]
        if source.startswith("https://") and res.tool_calls.get("WebSearch"):
            if source not in urls:
                urls[source] = source
                with suppress(OSError, ValueError):
                    urls[source] = web.fetch_page(source, run_dir, cache_dir).get("id", source)
            claim["source"] = urls[source]
        elif source.startswith("sources/web/") and not res.tool_calls.get(web.MCP_TOOL):
            claim["source"] = ""
    if not any(claim["source"].startswith("sources/web/") for claim in res.output["claims"]):
        note = "No web pages were archived. Research used saved filings only."
        res.output["notes"] = (res.output["notes"] + " " + note).strip()
        log("  " + note)


def run_all(run_dir: Path, cache_dir: Path, company: dict[str, Any], log: Any = print,
            on_done: Callable[[agents.RunResult], None] | None = None, specs: list[Spec] | None = None,
            extra: str = "", scorecard_history: dict[str, Any] | None = None) -> dict[str, agents.RunResult]:  # fmt: skip
    """Run unfinished research specs for the company and return the results by stage name."""
    sources = read(run_dir / "sources" / "sec_index.json")
    if (rivals := read(run_dir / "rivals.json")) is not None:
        selected = {r["ticker"] for r in distinct_rivals(company, rivals) if r.get("report")}
        sources = [s for s in sources if not s.get("rival") or s["rival"] in selected]
    out_dir = run_dir / "agents"

    todo = [s for s in (specs or SPECS) if not (out_dir / f"{s.name}.json").exists()]
    codex = _codex_research(run_dir)
    needs_scorecard = any(spec.name in SCORECARD_FAMILIES for spec in todo)
    inventory = scorecard_evidence.checklist(company, verify.load_sources(run_dir)) if needs_scorecard else None
    results: dict[str, agents.RunResult] = {}
    for spec in todo:
        rules = system_prompt(spec, codex=codex)
        prompt = task_prompt(spec, company, company_playbook(company), sources, extra, inventory, scorecard_history)
        if codex:
            prompt += _filing_packet(run_dir, _selected_filings(spec, sources))
        unarchived = out_dir / "unarchived" / f"{spec.name}.json"  # answered, but its cited pages are not all saved
        res = agents.RunResult(**answer) if (answer := read(unarchived)) else agents.run_stage(run_dir, "research",
            spec.name, prompt=prompt, system_prompt=rules, schema=schema_for(spec), cwd=run_dir,
            log_dir=out_dir / "logs", tools=[] if codex else TOOLS, web_search=codex,
            max_turns=spec.tool_calls + 20, max_budget=spec.budget,
            timeout=40 * 60, mcp_cache=cache_dir)  # fmt: skip
        if not answer:
            agents.require_meter(res, on_done)
            log("  " + res.line())
        if res.ok:
            if codex:
                run_settings.write(unarchived, asdict(res), indent=1)
                _archive_codex_claims(res, run_dir, cache_dir, log)
            run_settings.write(out_dir / f"{spec.name}.json", res.output, indent=1)
            unarchived.unlink(missing_ok=True)
        results[res.name] = res
    return results


REPAIR_RULES = stage_instructions("research-repair")


def repair(run_dir: Path, company: dict[str, Any], agent: str, failed: list[dict[str, Any]],
           log: Any = print, on_done: Callable[[agents.RunResult], None] | None = None) -> bool:  # fmt: skip
    """Retry the agent's failed claims against saved evidence and return whether the repair succeeded."""
    if not (failed := repair_pending(run_dir, agent, failed)):
        return True
    path = run_dir / "agents" / "repairs" / f"{agent}.json"
    before = read(path)
    lines = [f"Company: {company['name']} ({company['ticker']}). Claims to repair:"]
    for it in failed:
        question = it.get("label_refused") or it.get("question", "")
        lines += ["", f"id: {it['id'].split('.', 1)[1]}", f"question: {question}", f"text: {it['text']}",
                  f"source: {it['source']}", f"passage: {it['passage']}"]  # fmt: skip
        if line := it.get("context") or it.get("checker_context"):
            lines.append(f"context: {line}")
        elif line := it.get("context_refused"):
            lines.append(f"context: {line} (refused: {it['context_problem']})")
        if it.get("label_refused"):
            lines.append("The statement passed. Only its classification was refused.")
        lines.append(f"checker's reason: {it.get('label_reason') or it.get('reason', '')}")
        if it.get("reason") == verify.OVER_LIMIT:
            lines.append(f"words this page has left: {it['words_left']}")
        if guide := scorecard_evidence.GUIDES.get(question.removeprefix("scorecard.").partition(".")[0]):
            lines.append(f"what this scorecard area accepts: {guide}")
    schema = object_schema(claims=array(_claim_schema()), withdrawn=array(STRING))
    name = f"repair-{agent}" + (f"-{before.get('rounds', 1) + 1}" if before else "")
    budget = min(4.0, 0.5 + 0.08 * len(failed))
    codex = _codex_research(run_dir)
    prompt, rules = "\n".join(lines) + "\n", REPAIR_RULES
    if codex:
        sources = verify.load_sources(run_dir)
        cited = sorted({it["source"] for it in failed})
        prompt += _filing_packet(run_dir, [dict(sources[sid]) for sid in cited if sid in sources])
        rules = rules.replace("(Read and Grep them)", "(supplied in the prompt)")
    res = agents.run_stage(run_dir, "research", name, prompt=prompt, system_prompt=rules,
                            schema=schema, cwd=run_dir, log_dir=run_dir / "agents" / "logs",
                            tools=[] if codex else ["Read", "Grep", "Glob"], max_turns=12 + 2 * len(failed),
                            max_budget=budget, timeout=30 * 60)  # fmt: skip
    agents.require_meter(res, on_done)
    log("  " + res.line())
    if res.ok:
        asked = [it["id"].split(".", 1)[1] for it in failed]
        named = {*asked, *(it["id"] for it in failed)}  # an answer about any other claim is not taken
        old = before or {"rounds": 0, "asked": []}
        data = {"claims": old.get("claims", []) + [c for c in res.output["claims"] if c["id"] in named],
                "withdrawn": old.get("withdrawn", []) + [cid for cid in res.output["withdrawn"] if cid in named],
                "true_statements": old.get("true_statements", [])
                + [cid for cid, it in zip(asked, failed, strict=True) if it.get("label_refused")],
                "asked": old["asked"] + asked, "rounds": old.get("rounds", 1) + 1}  # fmt: skip
        run_settings.write(path, data, indent=1)
    return bool(res.ok)


def repair_pending(run_dir: Path, agent: str, failed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the failed claims for this run and agent that have no saved repair attempt."""
    asked = read(run_dir / "agents" / "repairs" / f"{agent}.json", {"asked": []})["asked"]
    return [it for it in failed if it["id"].split(".", 1)[1] not in asked]
