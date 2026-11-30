"""One writer agent writes the report from the surviving claims only; code checks every sentence."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import agents, binding, scorecard, verify
from .narrative_checks import (
    BLANK_CELL,
    SECTIONS,
    _display_key,
    _paragraphs,
    _review_reason,
    _units,
    cell_where,
    check_sentence,
    evidence,
    style_amounts,
    unit_key,
)
from .narrative_checks import MISSING as MISSING
from .narrative_checks import check_report as check_report
from .output_schema import STRING, array, choice, stage_instructions
from .output_schema import record as object_schema
from .source_records import SourceIndex
from .text import normalize

RULES = stage_instructions("write-report")


SENTENCE = object_schema(text=STRING, cites=array(STRING))
PARAGRAPH = object_schema(heading=STRING, sentences=array(SENTENCE))


def schema() -> dict[str, Any]:
    """Return the JSON schema for a report draft."""
    table = object_schema(title=STRING, columns=array(STRING), rows=array(object_schema(cells=array(SENTENCE))))
    section = object_schema(
        key=choice([k for k, _ in SECTIONS]), paragraphs=array(PARAGRAPH), tables=array(table), meaning=PARAGRAPH
    )
    return object_schema(sections=array(section))


JUDGMENT_VERSION = 1
JUDGMENT_RULES = stage_instructions("writing-judgments")


def _selected(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: row[key] for key in keys if key in row}


def _grade_records(saved: Mapping[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    factors = saved["factors"]
    for name in ("business", "fundamentals"):
        ids = [f"grade:factor:{f['id']}" for f in factors if name == "business" or "slots" not in f]
        yield name, name.title(), {"grade": saved[name], "factors": ids}
    for factor in factors:
        # Qualitative slots expose checked findings, excluding the raw candidate search.
        record = {k: v for k, v in factor.items() if k not in ("label", "notes", "knots", "score_cap")}
        if "slots" in factor:
            slots = []
            for slot in factor["slots"]:
                checked = _selected(
                    slot,
                    "id",
                    "score",
                    "weight",
                    "reason",
                    "conflict",
                    "inventory_gaps",
                    "unresolved_hits",
                    "resolved_findings",
                )
                checked["findings"] = [
                    _selected(f, "id", "stance", "source", "filed", "passage", "reason")
                    for f in [*slot["findings"], *slot["adverse"]]
                ]
                slots.append(checked)
            record["slots"] = slots
        elif "evidence" in record:
            record["evidence"] = [{k: v for k, v in row.items() if k != "fingerprint"} for row in record["evidence"]]
        yield "factor:" + factor["id"], factor["label"], record
    for name, row in saved.get("market", {}).items():
        if not row.get("unbound"):
            record = {k: v for k, v in row.items() if k not in ("source_url", "instrument")}
            yield "market:" + name, "Market " + name.replace("_", " "), record


def judgment_context(
    run_dir: Path,
    company: dict[str, Any],
    val: dict[str, Any],
    *,
    score: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Project the saved, issuer-specific code results into stable writer evidence IDs."""
    result: dict[str, dict[str, Any]] = {}
    saved: Mapping[str, Any] = scorecard.load(run_dir) if score is None else score
    if (
        saved.get("status") == "calculated"
        and str(saved.get("cik", "")).lstrip("0") == str(company.get("cik", "")).lstrip("0")
        and saved.get("ticker") == company.get("ticker")
        and saved.get("as_of") == company.get("as_of")
        and saved.get("cutoff") == company.get("cutoff", company.get("as_of"))
    ):
        for name, label, record in _grade_records(saved):
            result["grade:" + name] = {"kind": "grade", "label": label, "record": record}

    if any(
        val.get(key, expected) != expected
        for key, expected in (
            ("ticker", company.get("ticker")),
            ("report_date", company.get("as_of")),
            ("knowledge_cutoff", company.get("cutoff", company.get("as_of"))),
        )
    ):
        return result
    for case in ("lower", "base", "upper"):
        outcome = (val.get("scenarios") or {}).get(case)
        if not outcome:
            continue
        parameters = {}
        for name, assumption in (val.get("assumptions") or {}).items():
            if case not in assumption:
                continue
            case_basis = (assumption.get("cases") or {}).get(case)
            parameters[f"assumption:{name}"] = {
                **_selected(assumption, "reason", "convention", "evidence_gap"),
                **(case_basis or {"inputs": assumption.get("evidence", [])}),
                "value": assumption[case],
            }
        result[f"scenario:{case}"] = {
            "kind": "scenario",
            "cik": company.get("cik"),
            "as_of": min(company.get("cutoff") or company["as_of"], company["as_of"]),
            "excluded_accessions": company.get("excluded_accessions", []),
            "case": case,
            "label": f"{case.title()} scenario",
            "record": {
                **_selected(outcome, "per_share", "primary_driver", "driver_delta_from_base", "invalidation"),
                "assumptions": parameters,
                "limitations": _selected(val, "method", "problems", "assumption_coverage", "market_status"),
            },
        }
    return result


def draft_judgments(
    draft: dict[str, Any],
    run_dir: Path,
    company: dict[str, Any],
    val: dict[str, Any],
    *,
    score: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Legacy and code-only drafts do not require writer judgment evidence."""
    return (
        judgment_context(run_dir, company, val, score=score)
        if draft.get("judgment_version") == JUDGMENT_VERSION
        else {}
    )


SENTENCE_RULES = stage_instructions("check-sentences")

JUDGMENT_CHECK_RULES = stage_instructions("checking-judgments")


def sentence_rules(judgments: dict[str, dict[str, Any]] | None = None) -> str:
    """Include code outcome checks for drafts written with judgment evidence."""
    return SENTENCE_RULES + "\n\n" + JUDGMENT_CHECK_RULES if judgments else SENTENCE_RULES


def _evidence_text(cid: str, item: dict[str, Any], sources: SourceIndex, *, checking: bool) -> str:
    kind = item["kind"]
    if kind in ("grade", "scenario"):
        judgment = {k: v for k, v in item.items() if k != "text"}
        return f"{cid} (precomputed by code): {json.dumps(judgment, sort_keys=True)}"
    if kind == "assumption":
        a = item["record"]
        values = ", ".join(f"{case} {a[case]}%" for case in ("lower", "base", "upper"))
        basis = "stated convention" if a.get("convention") else "analyst judgment"
        return (
            f"{cid} ({basis}): {values}. Rationale (judgment): {a.get('reason', '')}. Inputs: {a.get('evidence', [])}"
        )
    if kind == "calc":
        k = item["atom"]
        statement = f"{cid}: {binding.calc_phrase(k)}"
        if checking:
            statement += f"; formula: {k['formula']}; filed input IDs: {', '.join(k['lineage']['leaves'])}"
        return statement

    claim = item["claim"]
    source = sources.get(claim.get("source", ""), {})
    if source.get("kind") == "sec":
        origin = f"{source.get('title', '')}, filed {source.get('filed') or 'date unavailable'}"
    else:
        origin = f"Web publisher: {source.get('host', '')}. Published: {source.get('published') or 'date unavailable'}"
    statement = binding.figure_phrase(item["atom"], item["issuer"]) if "atom" in item else claim["text"]
    display = f" [display: {claim['display']}]" if "atom" not in item and claim.get("display") else ""
    parts = [f"{cid} | {claim.get('agent', '')} | {origin} | {statement}{display}"]
    if checking:
        parts.extend(
            part for part in (claim.get("near"), claim.get("context"), f'Passage: "{claim["passage"]}"') if part
        )
    return "\n".join(parts)


def bound_review_jobs(report: dict[str, Any], bound: dict[str, Any], sources: SourceIndex, digest: str,
                      rules: str) -> list[dict[str, str]]:  # fmt: skip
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
        place = f"Table cell ({where})" if where else "Sentence"
        body = f'{place}: "{x["text"]}"\nCited items:\n{cited}'
        key = hashlib.sha256(json.dumps([rules, digest, body]).encode()).hexdigest()[:20]
        jobs[unit] = {"key": key, "unit": unit, "id": "s" + key[:10], "block": f"[s{key[:10]}]\n{body}"}
    return list(jobs.values())


REPAIR_RULES = RULES + stage_instructions("writer-repair")


def repair_targets(
    draft: dict[str, Any], clean: dict[str, Any], ev: dict[str, Any], review: dict[str, Any]
) -> list[dict[str, Any]]:
    """Locate deficiencies in the original draft, using the checked report as the preservation baseline."""
    baseline = {s["key"]: s for s in clean["sections"]}
    original = {s["key"]: s for s in draft["sections"]}
    targets: list[dict[str, Any]] = []
    verdicts = review.get("verdicts", {})
    for key, _ in SECTIONS:
        sec = original.get(key, {})
        kept = baseline.get(key, {})
        rendered = {unit_key(x, where) for _, x, where in _units(kept)}

        def add(kind: str, path: list[Any], old: Any, reason: str, *, key: str = key, **placement: Any) -> None:
            """Register the location and reason for one requested repair."""
            targets.append(
                {
                    "id": f"{key}.{len(targets)}",
                    "section": key,
                    "kind": kind,
                    "path": path,
                    "original": old,
                    "reason": reason,
                    **placement,
                }
            )

        if not sec.get("paragraphs"):
            add("paragraph", ["paragraphs", 0], {}, "The required section body is missing.")
        for path, para in _paragraphs(sec):
            sentences = para.get("sentences", [])
            rejected = {
                i: why for i, x in enumerate(sentences) if (why := check_sentence(x, ev) or _review_reason(verdicts, x))
            }
            if not any(i not in rejected and _display_key(x) in rendered for i, x in enumerate(sentences)):
                kind = "ending" if path == ["meaning"] else "paragraph"
                add(kind, path, para, "No checked sentences remain here.", rejected=rejected)
                continue
            for i, reason in rejected.items():
                add("sentence", [*path, "sentences", i], sentences[i], reason, heading=para.get("heading", ""))
        if key == "competitors":
            continue
        for t, table in enumerate(sec.get("tables", [])):
            for r, row in enumerate(table["rows"]):
                for i, cell in enumerate(row["cells"][1:], start=1):
                    where = cell_where(table, row, i)
                    if _display_key(cell, where) in rendered and not _review_reason(verdicts, cell, where):
                        continue
                    abstained = not cell["cites"] and BLANK_CELL.fullmatch(cell["text"].strip())
                    add(
                        "cell",
                        ["tables", t, "rows", r, "cells", i],
                        cell,
                        "Fill only if verified evidence supplies this exact value."
                        if abstained
                        else "The cell did not survive checking.",
                        where=where,
                        row=row["cells"],
                    )
    return sorted(targets, key=lambda target: target["kind"] not in ("ending", "paragraph"))


def apply_repairs(
    draft: dict[str, Any],
    baseline: dict[str, Any],
    targets: list[dict[str, Any]],
    repairs: dict[str, Any],
) -> tuple[dict[str, Any], set[str]]:
    """Return a patched draft and the sentence keys requiring independent review."""
    patched = deepcopy(draft)
    sections = {s["key"]: s for s in patched["sections"]}
    existing_prose = {
        sec["key"]: {normalize(x["text"]) for kind, x, _ in _units(sec) if kind != "cell"}
        for sec in baseline["sections"]
    }
    proposed: set[str] = set()
    for target in targets:
        fragment = repairs.get(target["id"])
        if not fragment or not fragment["sentences"]:
            continue
        key = target["section"]
        if target["kind"] in ("paragraph", "ending"):
            # A restatement of existing prose or an abstention cannot make a missing paragraph complete.
            seen = existing_prose.setdefault(key, set())
            sentences = [
                x
                for x in fragment["sentences"]
                if normalize(style_amounts(x["text"])) not in seen
                and not BLANK_CELL.fullmatch(x["text"].strip().rstrip("."))
            ]
            if not sentences:
                continue
            seen.update(normalize(style_amounts(x["text"])) for x in sentences)
            fragment = {**fragment, "sentences": sentences}
        value = fragment
        if target["kind"] in ("sentence", "cell"):
            if len(fragment["sentences"]) != 1:
                continue
            value = fragment["sentences"][0]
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


def retain_verified(
    draft: dict[str, Any],
    patched: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
) -> dict[str, Any]:
    """Reject a section's patch if it displaces checked prose or cells through a structural check."""

    def units(section: dict[str, Any]) -> Counter[tuple[str, str]]:
        """Count checked units by content and placement within a section."""
        return Counter((kind, unit_key(x, where)) for kind, x, where in _units(section) if x["cites"])

    prior = {s["key"]: units(s) for s in before["sections"]}
    current = {s["key"]: units(s) for s in after["sections"]}
    originals = {s["key"]: s for s in draft["sections"]}
    result = []
    for sec in patched["sections"]:
        key = sec["key"]
        survived = current.get(key, Counter())
        if prior.get(key, Counter()) - survived or not survived:
            if key in originals:
                result.append(originals[key])
        else:
            result.append(sec)
    return {**draft, "sections": result}


def request_repairs(
    run_dir: Path,
    targets: list[dict[str, Any]],
    context: str,
    baseline: dict[str, Any],
    log: Any,
    record: Any,
) -> dict[str, Any] | None:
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
    res = agents.run_stage(
        run_dir,
        "writing",
        "writer-repair",
        prompt=prompt,
        system_prompt=REPAIR_RULES,
        schema=output,
        cwd=run_dir / "check" / "empty",
        log_dir=run_dir / "agents" / "logs",
        tools=[],
        max_turns=4,
        max_budget=10.00,
        timeout=30 * 60,
    )
    agents.require_meter(res, record)
    log("  " + res.line())
    if not res.ok:
        return None
    return {r["id"]: {"heading": r["heading"], "sentences": r["sentences"]} for r in res.output["repairs"]}


def task(company: dict[str, Any], claims: list[dict[str, Any]], calcs: list[dict[str, Any]],
         val: dict[str, Any], sources: SourceIndex,
         rivals: list[dict[str, Any]] | None = None, *,
         judgments: dict[str, dict[str, Any]] | None = None,
         bound: dict[str, dict[str, Any]] | None = None) -> str:  # fmt: skip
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
    if val.get("research_only"):
        lines.append(
            "Research-only report. Discuss verified operating evidence without a per-share valuation. "
            + val["research_only"]
        )
    if val.get("problems"):
        lines.append(("The valuation letter is withheld; present the case values only as illustrations: " if val.get("scenarios") else "The valuation could not be computed: ") + "; ".join(val["problems"]))  # fmt: skip
    return "\n".join(lines) + "\n"


def write(run_dir: Path, company: dict[str, Any], claims: list[dict[str, Any]], calcs: list[dict[str, Any]],
          val: dict[str, Any], sources: SourceIndex, log: Any = print,
          rivals: list[dict[str, Any]] | None = None) -> agents.RunResult | None:  # fmt: skip
    """Write a report draft from the bound inputs or reuse the matching saved draft."""
    out = run_dir / "writer.json"
    judgments = judgment_context(run_dir, company, val)
    prompt = task(company, claims, calcs, val, sources, rivals, judgments=judgments)
    key = hashlib.sha256(json.dumps([RULES, prompt, schema()]).encode()).hexdigest()[:24]
    if out.exists() and json.loads(out.read_text(encoding="utf-8")).get("input_sha") == key:
        return None  # the saved draft was written from exactly this evidence
    (run_dir / "check" / "empty").mkdir(parents=True, exist_ok=True)
    res = agents.run_stage(run_dir, "writing", "writer", prompt=prompt,
                            system_prompt=RULES, schema=schema(), cwd=run_dir / "check" / "empty",
                            log_dir=run_dir / "agents" / "logs", tools=[], max_turns=6, max_budget=10.00,
                            timeout=60 * 60)  # fmt: skip
    log("  " + res.line())
    if res.ok:
        marker = {"judgment_version": JUDGMENT_VERSION} if judgments else {}
        verify.write_json(out, {"input_sha": key, **res.output, **marker})
    return res
