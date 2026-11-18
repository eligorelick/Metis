"""Keep factual comparisons with available anchors even when a proposed assumption lacks support."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import agents, verify

DRIVERS = ("revenue_growth", "operating_margin")
RULES = """You are the valuation analyst. Compare each fixed base assumption to three anchors: cited company
guidance, the dated external consensus, and filed history. Give the position and a concise reason. A year-five
operating margin and a five-year growth rate differ in horizon from next-year estimates. EBIT margin is a
proxy. Limit guidance claims to the supplied evidence; distinguish a sales target from a companywide revenue
forecast. Explicitly identify missing anchors. When no specific basis was established for the chosen number,
say that the size of the difference remains a judgment. Never supply a causal explanation without evidence.
Write one short paragraph per driver. List exact claim IDs for business facts or guidance used."""
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(DRIVERS),
    "properties": {
        k: {
            "type": "object",
            "additionalProperties": False,
            "required": ["text", "claims"],
            "properties": {"text": {"type": "string"}, "claims": {"type": "array", "items": {"type": "string"}}},
        }
        for k in DRIVERS
    },
}


def explain(run: Path, val: dict[str, Any], guidance: list[dict[str, Any]], log: Any, record: Any) -> None:
    todo = {n: a for n, a in val["assumptions"].items() if n in DRIVERS and not a.get("comparison")}
    if not todo:
        return
    anchors = {
        n: {"base": a["base"], "reason": a["reason"], "history": val["history"].get(n, [])} for n, a in todo.items()
    }
    facts = {c["id"]: c["text"] for c in guidance}
    context = json.dumps(
        {"assumptions": anchors, "consensus": val["consensus"], "verified_company_facts": facts}, ensure_ascii=False
    )

    # The supplied history includes evidence IDs, which the analyst may cite alongside filing claims.
    for name, anchor in anchors.items():
        for row in anchor["history"]:
            facts[row["id"]] = f"{name.replace('_', ' ')} for the year ended {row['year_end']}: {row['display']}"

    def draft(prompt: str, suffix: str) -> dict[str, Any]:
        key = hashlib.sha256((RULES + prompt).encode()).hexdigest()
        path = run / "check" / f"forecast-comparisons{suffix}.json"
        saved = json.loads(path.read_text("utf8")) if path.exists() else {}
        if saved.get("key") == key:
            return saved["answer"]
        res = agents.run_claude(
            "forecast-comparisons" + suffix,
            model=agents.OPUS,
            prompt=prompt,
            system_prompt=RULES,
            schema=SCHEMA,
            cwd=run / "check/empty",
            log_dir=run / "agents/logs",
            tools=[],
            max_turns=4,
            max_budget=0.75,
            timeout=600,
        )
        record(res)
        log("  " + res.line())
        if not res.ok:
            raise RuntimeError("The valuation agent did not return the forecast comparisons.")
        verify.write_json(path, {"key": key, "answer": res.output})
        return res.output

    rules = (
        "Check a valuation analyst's comparison, independent of whether the chosen assumption has a basis. "
        "Verify base rate, direction relative to history and available consensus, horizon, guidance and explanation. "
        "Absence may be stated only for the supplied record. EBIT is a margin proxy. "
        "Acknowledge uncertainty where appropriate. Decide supported or unsupported."
    )
    cache_file = run / "check" / "forecast-comparison-verdicts.json"
    verdicts = json.loads(cache_file.read_text("utf8")) if cache_file.exists() else {}
    prompt = context
    for suffix in ("", "-revision", "-short"):
        if suffix == "-short":
            prompt += (
                "\nUse at most 75 words per comparison. Include only the requested rate, historical range, "
                "the two consensus rates and whether comparable company guidance exists in the supplied record. "
                "Omit anecdotes, segments and amounts outside those anchors. State when the chosen rate is judgment."
            )
        answers = draft(prompt, suffix)
        jobs = []
        rejected = {}
        for name, a in todo.items():
            if a.get("comparison"):
                continue
            answer = answers[name]
            cites = answer["claims"]
            if any(cid not in facts for cid in cites):
                rejected[name] = "Use only the exact supplied claim IDs."
                continue
            block = json.dumps(
                [name, answer["text"], anchors[name], val["consensus"], [facts[c] for c in cites]], ensure_ascii=False
            )
            jobs.append(
                {"id": name, "block": f"[{name}] {block}", "key": hashlib.sha256((rules + block).encode()).hexdigest()}
            )
        verify.judge(
            run / "check",
            jobs,
            rules,
            "Evaluate each comparison on its own evidence.",
            verdicts,
            cache_file,
            log,
            record,
            tag="forecast-comparison",
        )
        for j in jobs:
            verdict = verdicts.get(j["key"])
            if verdict is None:
                raise RuntimeError("A forecast comparison is awaiting an independent verdict.")
            name = j["id"]
            if verdict["verdict"] == "supported":
                answer = answers[name]
                todo[name]["comparison"] = answer["text"]
                todo[name]["comparison_facts"] = [facts[c] for c in answer["claims"]]
            else:
                rejected[name] = verdict["reason"]
        if not rejected:
            break
        prompt = (
            context
            + "\nRevise the following comparisons. Address the checker and remove unsupported claims.\n"
            + json.dumps(
                {n: {"draft": answers[n], "issue": reason} for n, reason in rejected.items()}, ensure_ascii=False
            )
        )
    for name, a in todo.items():
        if a.get("comparison"):
            continue
        field = "revenue_growth_pct" if name == "revenue_growth" else "ebit_margin_pct"
        rows = [f"{r['fiscal_end']}: {r[field]:g}%" for r in val["consensus"]["rows"] if field in r]
        a["comparison"] = (
            f"Base {a['base']:g}%. Filed history is shown alongside this assumption. "
            + (
                "External "
                + ("revenue growth" if name == "revenue_growth" else "EBIT margin proxy")
                + " — "
                + ", ".join(rows)
                + ". "
                if rows
                else "A comparable consensus measure is unavailable. "
            )
            + "The comparison with company guidance and the explanation for this choice could not be substantiated."
        )
