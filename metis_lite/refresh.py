"""Revalue a saved report, keeping the original assumptions for the formula-only comparison."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
from pathlib import Path
from typing import Any

from . import pipeline, runlock, structured, verify, writer
from .agents import RunResult


def complete_layout(run: Path, log: Any, record: Any) -> bool:
    pipeline.layout(run)
    clean = pipeline._read(run / "writer_checked.json")["report"]
    missing = [s for s in clean["sections"] if not s["meaning"]["sentences"]]
    if missing:
        company = pipeline._read(run / "company.json")
        kept = pipeline._read(run / "claims_for_writer.json")
        val = pipeline._read(run / "valuation.json")
        calcs = pipeline._read(run / "calcs.json") + val["calcs"]
        sources = verify.load_sources(run)
        rivals = pipeline._read(run / "rivals.json", [])
        jobs = [
            dict(
                key=s["key"],
                text=f"What this means for {s['key']} at {company['name']}",
                cites=[],
                reason="The original judgment lost its supporting evidence. Write one new, specific interpretation of a verified fact for this section. Cite that fact. Avoid rankings.",
            )
            for s in missing
        ]
        context = writer.task(company, kept, calcs, val, sources, rivals)
        new = writer.rewrite(run, jobs, context, log, record)
        if any(s["key"] not in new for s in missing):
            return False
        draft = pipeline._read(run / "writer.json")
        for section in draft["sections"]:
            if section["key"] in new:
                section["meaning"]["sentences"] = [new[section["key"]]]
        draft["revision_of"] = draft.get("revision_of", draft["input_sha"])
        draft["input_sha"] = hashlib.sha256(json.dumps(draft["sections"]).encode()).hexdigest()
        pipeline._write(run / "writer.json", draft)
        if not pipeline.review(run, company, kept, calcs, val, sources, rivals, log, record):
            return False
        pipeline.layout(run)
    return all(pipeline._read(run / "acceptance.json").values())


def refresh(run: Path, formula_only: bool = False, log: Any = print) -> bool:
    run = run.resolve()
    lock = runlock.RunLock(run)
    if not lock.acquire(wait=2):
        raise RuntimeError("Report is already in use")
    try:
        original = run / "followup-3-before"
        if not original.exists():
            original.mkdir()
            for name in ("claims", "data_checks", "valuation", "assumptions", "writer_checked"):
                src = run / f"{name}.json"
                if src.exists():
                    shutil.copyfile(src, original / src.name)
        before = run / "followup-4-before"
        before.mkdir(exist_ok=True)
        for name in ("valuation", "writer_checked", "usage"):
            snapshot = before / f"{name}.json"
            if not snapshot.exists():
                shutil.copyfile(run / f"{name}.json", snapshot)
        company = pipeline._read(run / "company.json")
        rows = structured.download(
            company["cik"], company["name"], company["as_of"], run, pipeline.ROOT / "cache/sec", log, cached_only=True
        )
        if rows and not company.get("structured") and not formula_only:
            company["structured"] = True
            pipeline._write(run / "company.json", company)
        items = [c for c in pipeline._read(run / "claims.json") if c.get("agent") not in ("filing", "sec_data")]
        rivals = pipeline._read(run / "rivals.json", [])
        guard = threading.Lock()

        def record(r: RunResult) -> None:
            with guard:
                path = run / "usage.json"
                pipeline._write(path, [*pipeline._read(path, []), r.to_json()])

        if not pipeline.finish(run, company, items, rivals, log, record, refresh=True, formula_only=formula_only):
            return False
        return formula_only or complete_layout(run, log, record)
    finally:
        lock.release()
