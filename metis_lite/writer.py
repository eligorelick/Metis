"""One writer agent writes the report from the surviving claims only; code checks every sentence."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import agents, scorecard, verify
from .figures import Row, cik, fmt
from .narrative_checks import (
    BLANK_CELL,
    HEADING,
    REPEAT,
    SECTIONS,
    _display_key,
    _paragraphs,
    _review_reason,
    _units,
    bad_headings,
    cell_where,
    check_sentence,
    evidence,
    repeats,
    scenarios_shown,
    style_amounts,
    typed_statement,
    unit_key,
)
from .narrative_checks import MISSING as MISSING
from .narrative_checks import check_report as check_report
from .output_schema import STRING, array, choice, stage_instructions
from .output_schema import record as object_schema
from .report_presentation import _plain_reason
from .source_records import SourceIndex, page_day
from .text import normalize

RULES = stage_instructions("write-report")
REPAIR_RULES = RULES + stage_instructions("writer-repair")
SENTENCE_RULES = stage_instructions("check-sentences")
JUDGMENT_CHECK_RULES = stage_instructions("checking-judgments")
JUDGMENT_RULES = stage_instructions("writing-judgments")
SENTENCE = object_schema(text=STRING, cites=array(STRING))
PARAGRAPH = object_schema(heading=STRING, sentences=array(SENTENCE))


def schema() -> Row:
    """Return the JSON schema for a report draft."""
    table = object_schema(title=STRING, columns=array(STRING), rows=array(object_schema(cells=array(SENTENCE))))
    section = object_schema(
        key=choice([k for k, _ in SECTIONS]), paragraphs=array(PARAGRAPH), tables=array(table), meaning=PARAGRAPH
    )
    return object_schema(sections=array(section))


def _selected(row: Row, *keys: str) -> Row:
    return {key: row[key] for key in keys if key in row}


def _grade_records(saved: Mapping[str, Any]) -> Iterator[tuple[str, str, Row]]:
    factors = saved["factors"]
    for name in ("business", "fundamentals"):
        ids = [f"grade:factor:{f['id']}" for f in factors if name == "business" or "slots" not in f]
        yield name, name.title(), {"grade": saved[name], "factors": ids}
    for factor in factors:
        # Qualitative slots expose their reason and checked findings, not the search and scoring behind them.
        record = {k: v for k, v in factor.items() if k not in ("label", "notes", "knots", "score_cap")}
        reasons = record.pop("unavailable", [])
        if reasons and factor["grade"]["status"] != "graded":  # as the report words it
            record["reason"] = _plain_reason([factor["reason"], *reasons] if "slots" in factor else reasons)
        if "slots" in factor:
            record["slots"] = [
                {**_selected(slot, "id", "reason"), "findings": [
                    _selected(f, "id", "stance", "source", "filed", "passage", "reason", "developments")
                    for f in [*slot["findings"], *slot["adverse"]]]}
                for slot in factor["slots"]
            ]  # fmt: skip
        elif "evidence" in record:
            record["evidence"] = [{k: v for k, v in row.items() if k != "fingerprint"} for row in record["evidence"]]
        yield "factor:" + factor["id"], factor["label"], record
    for name, row in saved.get("market", {}).items():
        if not row.get("unbound"):
            record = {k: v for k, v in row.items() if k not in ("source_url", "instrument")}
            yield "market:" + name, "Market " + name.replace("_", " "), record


def judgment_context(
    run_dir: Path, company: Row, val: Row, *, score: Mapping[str, Any] | None = None
) -> dict[str, Row]:
    """Project the saved, issuer-specific code results into stable writer evidence IDs."""
    result: dict[str, Row] = {}
    saved: Mapping[str, Any] = score or {}
    if score is None and (run_dir / scorecard.FILENAME).is_file():
        saved = scorecard.load(run_dir)
    ticker, as_of, cutoff = company.get("ticker"), company.get("as_of"), company.get("cutoff") or company.get("as_of")
    if (
        saved.get("status") == "calculated"
        and cik(saved.get("cik")) == cik(company.get("cik")) != ""
        and (saved.get("ticker"), saved.get("as_of"), saved.get("cutoff")) == (ticker, as_of, cutoff)
    ):
        for name, label, record in _grade_records(saved):
            result["grade:" + name] = {"kind": "grade", "label": label, "record": record}
    letter = (saved.get("market") or {}).get("valuation") or {}
    expected = {"ticker": ticker, "report_date": as_of, "knowledge_cutoff": cutoff}
    # The report shows no scenario when it withholds the valuation letter.
    if letter.get("status") != "graded" or any(val.get(key, value) != value for key, value in expected.items()):
        return result
    for case in ("lower", "base", "upper"):
        if not (outcome := (val.get("scenarios") or {}).get(case)):
            continue
        parameters = {
            f"assumption:{name}": {
                "reason": assumption["reason"],
                **assumption["cases"][case],
                "value": fmt(assumption[case], "percent"),
            }
            for name, assumption in (val.get("assumptions") or {}).items()
        }
        effects = {
            name: f"{'adds' if effect > 0 else 'removes'} {fmt(abs(effect), 'usd_per_share')} per share"
            for name, effect in outcome.get("value_effects", {}).items()
            if abs(effect) >= 0.005
        }
        record = {
            "per_share": fmt(outcome["per_share"], "usd_per_share"),
            "each_input_alone_against_the_base_value": effects,
            "assumptions": parameters,
            "limitations": _selected(val, "method", "problems", "market_status", "estimates"),
        }
        label = f"{case.title()} scenario"
        result[f"scenario:{case}"] = {"kind": "scenario", "case": case, "label": label, "record": record}
    return result


def sentence_rules(judgments: dict[str, Row] | None = None) -> str:
    """Include code outcome checks for drafts written with judgment evidence."""
    return SENTENCE_RULES + "\n\n" + JUDGMENT_CHECK_RULES if judgments else SENTENCE_RULES


def _evidence_text(cid: str, item: Row, sources: SourceIndex, *, checking: bool) -> str:
    kind = item["kind"]
    if kind in ("grade", "scenario"):
        judgment = {k: v for k, v in item.items() if k != "text"}
        return f"{cid} (precomputed by code): {json.dumps(judgment, sort_keys=True)}"
    if kind == "assumption":
        a = item["record"]
        values = ", ".join(f"{case} {value}" for case, value in item["shown"].items())
        return f"{cid} (assumption worked out by code): {values}. Method: {a['reason']}. Inputs: {a['evidence']}"
    if kind == "calc":
        k = item["atom"]
        statement = f"{cid}: {typed_statement(item)}"
        if checking:
            statement += f"; formula: {k['formula']}; filed input IDs: {', '.join(k['lineage']['leaves'])}"
        return statement

    claim = item["claim"]
    source = sources.get(claim.get("source", ""), {})
    if source.get("kind") == "sec":
        origin = f"{source.get('title', '')}, filed {source.get('filed') or 'date unavailable'}"
    else:
        origin = f"Web publisher: {source.get('host', '')}. Published: {page_day(source) or 'date unavailable'}"
    statement = typed_statement(item) or claim["text"]
    display = f" [display: {claim['display']}]" if "atom" not in item and claim.get("display") else ""
    parts = [f"{cid} | {claim.get('agent', '')} | {origin} | {statement}{display}"]
    if item.get("filed_as"):
        parts.append(f"The company's own filings give the same amount here: {item['filed_as']}")
    if checking:
        parts.extend(filter(None, (claim.get("near"), claim.get("context"), f'Passage: "{claim["passage"]}"')))
    return "\n".join(parts)


def bound_review_jobs(report: Row, bound: Row, sources: SourceIndex, digest: str, rules: str) -> list[dict[str, str]]:
    """Build a checker job for each distinct cited sentence or scoped cell."""
    units = ((x, where) for sec in report["sections"] for _, x, where in _units(sec))
    jobs = {}
    for x, where in units:
        unit = unit_key(x, where)
        if unit in jobs or not x.get("cites"):
            continue
        cited = "\n".join(
            "  - "
            + (_evidence_text(cid, bound[cid], sources, checking=True) if cid in bound else f"{cid}: (not found)")
            for cid in x["cites"]
        )
        place = "Paragraph heading" if where == HEADING else f"Table cell ({where})" if where else "Sentence"
        body = f'{place}: "{x["text"]}"\nCited items:\n{cited}'
        key = hashlib.sha256(json.dumps([rules, digest, body]).encode()).hexdigest()[:20]
        jobs[unit] = {"key": key, "unit": unit, "id": "s" + key[:10], "block": f"[s{key[:10]}]\n{body}"}
    return list(jobs.values())


def repair_targets(draft: Row, clean: Row, ev: Row, review: Row, dropped: list[dict[str, str]]) -> list[Row]:
    """Locate deficiencies in the original draft, using the checked report as the preservation baseline."""
    baseline = {s["key"]: s for s in clean["sections"]}
    original = {s["key"]: s for s in draft["sections"]}
    targets: list[Row] = []
    verdicts = review.get("verdicts", {})
    used = {cid for sec in clean["sections"] for _, x, _ in _units(sec) for cid in x.get("cites", [])}
    for key, _ in SECTIONS:
        sec = original.get(key, {})
        rendered = {unit_key(x, where) for _, x, where in _units(baseline.get(key, {}))}
        repeated = {d["text"] for d in dropped if d["reason"] == REPEAT and d["section"] == key}  # these need no repair

        def add(kind: str, path: list[Any], old: Any, reason: str, *, key: str = key, **placement: Any) -> None:
            """Register the location and reason for one requested repair."""
            target = {"id": f"{key}.{len(targets)}", "section": key, "kind": kind, "path": path, "original": old}
            units = old.get("sentences", [old]) if isinstance(old, dict) else []
            cited = dict.fromkeys(cid for x in units for cid in x.get("cites", []) if cid in ev and cid not in used)
            if lost := [cid for cid in cited if not ev[cid].get("late")]:
                reason = f"{reason.rstrip('.')}. Only this carried {', '.join(lost)}: keep those facts, with their names and amounts."
            targets.append({**target, "reason": reason, **placement})

        if not sec.get("paragraphs"):
            add("paragraph", ["paragraphs", 0], {}, "The required section body is missing.")
        for path, para in _paragraphs(sec):
            sentences = para.get("sentences", [])
            rejected = {i: why for i, x in enumerate(sentences) if x["text"] not in repeated
                        and (why := check_sentence(x, ev) or _review_reason(verdicts, x))}  # fmt: skip
            if not any(i not in rejected and _display_key(x) in rendered for i, x in enumerate(sentences)):
                kind = "ending" if path == ["meaning"] else "paragraph"
                add(kind, path, para, "No checked sentences remain here.", rejected=rejected)
                continue
            for i, reason in rejected.items():
                add("sentence", [*path, "sentences", i], sentences[i], reason, heading=para.get("heading", ""))
        if key == "competitors":
            continue
        labels = {d["text"]: d["why"] for d in dropped if "why" in d and d["section"] == key}
        for t, table in enumerate(sec.get("tables", [])):
            faults = list(bad_headings(table, ev))  # the table goes with its heading, whatever its cells say
            for path, text, reason in faults:
                add("heading", ["tables", t, *path], text, reason, columns=table["columns"])
            for r, row in enumerate([] if faults else table["rows"]):
                for i, cell in enumerate(row["cells"]):
                    where = cell_where(table, row, i)
                    reason = check_sentence(cell, ev) or _review_reason(verdicts, cell, where)
                    if i == 0:  # a sound cell is left alone when only its row's label failed
                        reason = labels.get(cell["text"], "")
                    if not reason:
                        continue
                    if i and not cell["cites"] and BLANK_CELL.fullmatch(cell["text"].strip()):  # the writer abstained
                        reason = "Fill only if verified evidence supplies this exact value."
                    add("cell", ["tables", t, "rows", r, "cells", i], cell, reason, where=where, row=row["cells"])
    return sorted(targets, key=lambda target: target["kind"] not in ("ending", "paragraph"))


def apply_repairs(draft: Row, baseline: Row, targets: list[Row], repairs: Row) -> tuple[Row, set[str]]:
    """Return a patched draft and the sentence keys requiring independent review."""
    patched = deepcopy(draft)
    sections = {s["key"]: s for s in patched["sections"]}
    existing_prose = {
        sec["key"]: {normalize(x["text"]) for kind, x, _ in _units(sec) if kind not in ("cell", HEADING)}
        for sec in baseline["sections"]
    }
    proposed: set[str] = set()
    for target in targets:
        fragment = repairs.get(target["id"])
        if fragment and target["kind"] == "heading" and fragment["heading"]:  # the new wording may come in either field
            fragment = {**fragment, "sentences": [{"text": fragment["heading"], "cites": []}]}
        if not fragment or not fragment["sentences"]:
            continue
        key = target["section"]
        if target["kind"] in ("paragraph", "ending"):
            # A restatement of existing prose or an abstention cannot make a missing paragraph complete.
            seen = existing_prose.setdefault(key, set())
            sentences = [x for x in fragment["sentences"] if normalize(style_amounts(x["text"])) not in seen]
            sentences = [x for x in sentences if not BLANK_CELL.fullmatch(x["text"].strip().rstrip("."))]
            if not sentences:
                continue
            seen.update(normalize(style_amounts(x["text"])) for x in sentences)
            value = fragment = {**fragment, "sentences": sentences}
        elif len(fragment["sentences"]) != 1:
            continue
        else:
            value = fragment["sentences"][0]
        if target["kind"] == "heading":
            value = value["text"]
        if target["kind"] == "cell" and (not value["cites"] or BLANK_CELL.fullmatch(value["text"].strip())):
            continue
        proposed.update(_display_key(x, target.get("where", "")) for x in fragment["sentences"])
        if key not in sections:
            sections[key] = {"key": key, "paragraphs": [], "tables": [], "meaning": {"sentences": []}}
            patched["sections"].append(sections[key])
        parent = sections[key]
        for part in target["path"][:-1]:
            parent = parent[part]
        final = target["path"][-1]
        if isinstance(parent, list) and final == len(parent):
            parent.append(value)
        else:
            parent[final] = value
    return patched, proposed


def retain_verified(draft: Row, patched: Row, before: Row, after: Row) -> Row:
    """Reject a section's patch if it displaces checked prose or cells, unless new prose holds what it displaced."""

    def units(section: Row) -> Counter[tuple[str, str, str]]:
        """Count checked units by kind, placement and wording within a section."""
        return Counter(
            (k, unit_key(x, where), x["text"]) for k, x, where in _units(section) if x["cites"] and k != HEADING
        )

    prior = {s["key"]: units(s) for s in before["sections"]}
    current = {s["key"]: units(s) for s in after["sections"]}
    originals = {s["key"]: s for s in draft["sections"]}
    result = []
    for sec in patched["sections"]:
        survived = current.get(sec["key"], Counter())
        lost = prior.get(sec["key"], Counter()) - survived
        prose = [text for kind, _, text in survived if kind == "paragraph"]
        if survived and all(kind == "paragraph" and any(repeats(text, x) for x in prose) for kind, _, text in lost):
            result.append(sec)
        elif sec["key"] in originals:
            result.append(originals[sec["key"]])
    return {**draft, "sections": result}


def _run_writer(run_dir: Path, name: str, **options: Any) -> agents.RunResult:
    """Run a writing stage, which gets its evidence in the prompt: no tools and an empty working folder."""
    folders = {"cwd": run_dir / "check" / "empty", "log_dir": run_dir / "agents" / "logs"}
    return agents.run_stage(run_dir, "writing", name, tools=[], max_budget=10.00, **folders, **options)


def request_repairs(
    run_dir: Path, targets: list[Row], context: str, baseline: Row, log: Any, record: Any
) -> Row | None:
    """Request one patch against the checked draft, using only the supplied evidence."""
    output = object_schema(repairs=array(object_schema(id=STRING, **PARAGRAPH["properties"])))
    slots = [{k: v for k, v in t.items() if k != "path"} for t in targets]
    prompt = (
        context
        + "\nChecked report for context:\n"
        + json.dumps(baseline, ensure_ascii=False)
        + "\nComplete missing paragraphs first. For endings, connect cited facts in qualitative prose.\nRepair slots:\n"
        + json.dumps(slots, ensure_ascii=False)
    )
    res = _run_writer(
        run_dir, "writer-repair", prompt=prompt, system_prompt=REPAIR_RULES, schema=output, max_turns=4, timeout=30 * 60
    )
    agents.require_meter(res, record)
    log("  " + res.line())
    if not res.ok:
        return None
    return {r["id"]: {"heading": r["heading"], "sentences": r["sentences"]} for r in res.output["repairs"]}


def task(company: Row, claims: list[Row], calcs: list[Row],
         val: Row, sources: SourceIndex,
         rivals: list[Row] | None = None, *,
         judgments: dict[str, Row] | None = None,
         bound: dict[str, Row] | None = None) -> str:  # fmt: skip
    """Build the writer prompt from the company's checked evidence and calculations."""
    lines = [f"Company: {company['name']} ({company['ticker']}). Report date: {company['as_of']}.", "",
             "Verified claims (id | agent | source | statement):"]  # fmt: skip
    if bound is None:
        bound = evidence(
            claims, calcs, sources, val.get("assumptions"), company=company, rivals=rivals, judgments=judgments
        )
    if judgments:
        lines.append(JUDGMENT_RULES)
    lines.extend("- " + _evidence_text(cid, item, sources, checking=False) for cid, item in bound.items())
    if rivals:
        lines.append("Named rivals (ticker | name | how named | claim):")
        lines.extend(f"- {r['ticker'] or '-'} | {r['name']} | {r['basis']} | {r['claim']}" for r in rivals)
    lines.append(f"Valuation method (judgment): {val.get('method', '')}.")
    if not scenarios_shown(judgments):
        reasons = val.get("problems") or [val.get("research_only") or "the valuation letter is withheld."]
        lines.append(
            "Valuation not available, so describe no scenario and state no value per share: " + "; ".join(reasons)
        )
    return "\n".join(lines) + "\n"


def write(run_dir: Path, company: Row, claims: list[Row], calcs: list[Row],
          val: Row, sources: SourceIndex, log: Any = print,
          rivals: list[Row] | None = None) -> agents.RunResult | None:  # fmt: skip
    """Write a report draft from the bound inputs or reuse the matching saved draft."""
    out = run_dir / "writer.json"
    judgments = judgment_context(run_dir, company, val)
    prompt = task(company, claims, calcs, val, sources, rivals, judgments=judgments)
    key = hashlib.sha256(json.dumps([RULES, prompt, schema()]).encode()).hexdigest()[:24]
    if out.exists() and json.loads(out.read_text(encoding="utf-8")).get("input_sha") == key:
        return None  # the saved draft was written from exactly this evidence
    (run_dir / "check" / "empty").mkdir(parents=True, exist_ok=True)
    res = _run_writer(
        run_dir, "writer", prompt=prompt, system_prompt=RULES, schema=schema(), max_turns=6, timeout=60 * 60
    )
    log("  " + res.line())
    if res.ok:
        verify.write_json(out, {"input_sha": key, **res.output})
    return res
