"""Review a report draft and independently check one localized repair."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import reader, verify, writer
from .report_inputs import named_rivals
from .report_inputs import read as _read
from .source_records import SourceIndex
from .verify import write_json as _write

REVIEW_VERSION = 6


def _names(company: dict[str, Any]) -> tuple[str, ...]:
    short = re.sub(r"[,.]?\s+(inc|corp|corporation|co|ltd|plc|company)\.?$", "", company["name"], flags=re.I)
    return (company["name"], company["ticker"], short)


def review_digest(draft: dict[str, Any], *context: Any) -> str:
    """Hash the draft together with the evidence and review context."""
    data = [REVIEW_VERSION, writer.RULES, writer.SENTENCE_RULES, writer.REPAIR_RULES, draft, *context]
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def review_matches(rv: dict[str, Any], draft: dict[str, Any], *context: Any) -> bool:
    """A finished sentence review of exactly these saved inputs."""
    return bool(
        rv.get("complete")
        and rv.get("version") == REVIEW_VERSION
        and rv.get("draft_sha") == review_digest(draft, *context)
    )


def review_context(company: Any, kept: Any, calcs: Any, val: Any, sources: Any, rivals: Any) -> tuple[Any, ...]:
    """Return the evidence and format inputs used to identify a writer review."""
    return company, kept, calcs, val, verify.fingerprint(sources), rivals


def named_to_writer(company: dict[str, Any], rivals: list[dict[str, Any]], kept: Any) -> list[dict[str, Any]]:
    """Leave out a rival whose naming claim was refused. Older runs keep the list their finished review read."""
    return list(named_rivals(company, rivals, kept)) if any("named" in r for r in rivals) else rivals


def _judgment_review_context(
    inputs: tuple[Any, ...], draft: dict[str, Any], judgments: dict[str, Any]
) -> tuple[Any, ...]:
    if draft.get("judgment_version") == writer.JUDGMENT_VERSION:
        return (*inputs, judgments, writer.sentence_rules(judgments))
    return inputs


def _resume_writer_review(ticker: str, run_dir: Path, log: Any, record: Any) -> bool | None:
    """Resume a saved review using its exact evidence, including its bound judgments."""
    saved = _read(run_dir / "writer_review.json", {})
    pending = _read(run_dir / "writer_repair.json", {})
    digests = {r["draft_sha"] for r in (saved, pending) if r.get("draft_sha")}
    if not digests:
        return None
    company = _read(run_dir / "company.json", {})
    if company.get("ticker") != ticker.upper():
        return None
    items = _read(run_dir / "claims.json", [])
    kept = _read(run_dir / "claims_for_writer.json", [])
    by_id = {x["id"]: x for x in items}
    if any(by_id.get(x["id"]) != x for x in kept):
        return None
    val = _read(run_dir / "valuation.json", {})
    calcs = _read(run_dir / "calcs.json", []) + val.get("calcs", [])
    rivals = named_to_writer(company, _read(run_dir / "rivals.json", []), kept)
    sources = reader.publication_sources(run_dir, company, items, verify.load_sources(run_dir))
    return review(run_dir, company, kept, calcs, val, sources, rivals, log, record, resume_digests=digests)


def review(run_dir: Path, company: dict[str, Any], kept: list[dict[str, Any]], calcs: list[dict[str, Any]],
           val: dict[str, Any], sources: SourceIndex, rivals: list[dict[str, Any]], log: Any,
           record: Any, *, resume_digests: set[str] | None = None) -> bool | None:  # fmt: skip
    """Verify the original, then request and independently check at most one targeted patch."""
    draft = _read(run_dir / "writer.json", {})
    out = run_dir / "writer_review.json"
    old = _read(out, {})
    judgments = writer.draft_judgments(draft, run_dir, company, val)
    inputs = _judgment_review_context(review_context(company, kept, calcs, val, sources, rivals), draft, judgments)
    digest = review_digest(draft, *inputs)
    if resume_digests is not None:
        if digest not in resume_digests:
            return None
        log("Resuming the saved writer review.")
    if old.get("complete") and old.get("version") == REVIEW_VERSION and old.get("draft_sha") == digest:
        return True
    ev = writer.evidence(
        kept, calcs, sources, val.get("assumptions"), company=company, rivals=rivals, judgments=judgments
    )
    names = _names(company)
    cache_file = run_dir / "check" / "sentence_verdicts.json"
    cache: dict[str, dict[str, Any]] = _read(cache_file, {})
    header = f"The report is about {company['name']}. Judge each sentence. For a date cell, check the date against the exact row subject and column scope."
    rules = writer.sentence_rules(judgments)

    def judge(candidate: dict[str, Any], verdicts: dict[str, Any], tag: str, proposed: set[str] | None = None) -> bool:
        """Fill missing verdicts for this draft and return whether all requested checks finished."""
        clean, _ = writer.check_report(candidate, ev, names)
        jobs = writer.bound_review_jobs(clean, ev, sources, f"{digest}:{tag}", rules)
        # A repair gives its paragraph's heading other evidence and its row's cells another label: judge those too.
        wanted = [j for j in jobs if proposed is None or j["unit"] in proposed or j["unit"] not in verdicts]
        pending = [j for j in wanted if verdicts.get(j["unit"], {}).get("verdict") != "supported"]
        if missing := [j for j in pending if j["key"] not in cache]:
            verify.judge(run_dir / "check", missing, rules, header, cache, cache_file, log, record, tag=tag)
        if any(j["key"] not in cache for j in pending):
            return False
        verdicts.update({j["unit"]: cache[j["key"]] for j in pending})
        return True

    checkpoint_path = run_dir / "writer_repair.json"
    checkpoint = _read(checkpoint_path, {})
    resuming_patch = checkpoint.get("draft_sha") == digest
    initial = checkpoint["initial"] if resuming_patch else {"verdicts": {}}
    if not resuming_patch:
        if old.get("draft_sha") != digest:
            _write(out, {"draft_sha": digest, "version": REVIEW_VERSION, "complete": False})
        if not judge(draft, initial["verdicts"], "sentences"):
            return False
    baseline, dropped = writer.check_report(draft, ev, names, initial)
    if not resuming_patch:
        targets = writer.repair_targets(draft, baseline, ev, initial, dropped)
        repairs: dict[str, Any] | None = {}
        if targets:
            context = writer.task(company, kept, calcs, val, sources, rivals, judgments=judgments, bound=ev)
            if (repairs := writer.request_repairs(run_dir, targets, context, baseline, log, record)) is None:
                return False
        checkpoint = {"draft_sha": digest, "initial": initial, "targets": targets, "repairs": repairs}
        _write(checkpoint_path, checkpoint)

    patched, proposed = writer.apply_repairs(draft, baseline, checkpoint["targets"], checkpoint["repairs"])
    final: dict[str, Any] = {"draft_sha": digest, "version": REVIEW_VERSION, "complete": True, "targeted_repair": True}
    final["verdicts"] = dict(initial["verdicts"])
    if proposed:
        if not judge(patched, final["verdicts"], "targeted-repair", proposed):
            return False
        checked, _ = writer.check_report(patched, ev, names, final)
        final["repaired_draft"] = writer.retain_verified(draft, patched, baseline, checked)
    _write(out, final)
    log(f"  targeted repair: {len(checkpoint['targets'])} slots requested, {len(checkpoint['repairs'])} returned")
    return True
