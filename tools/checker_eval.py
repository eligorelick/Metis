"""Checker test: 20 true claims the old checker dropped and 20 claims altered to be false, from ADBE's run.

python tools/checker_eval.py RUN_DIR MODEL     # MODEL: a supported Claude report model
The checker must keep at least 18 true claims and reject at least 19 false ones. Results are saved under
runs/checker-eval/.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metis_lite import run_settings, verify  # noqa: E402


def main(run_dir: Path, model: str) -> int:
    items = json.loads((ROOT / "tests" / "data" / "checker_eval_adbe.json").read_text(encoding="utf-8"))
    sources = verify.load_sources(run_dir)
    company = json.loads((run_dir / "company.json").read_text(encoding="utf-8"))["name"]
    for it in items:  # the same context code gives every claim in a real run
        src = sources[it["source"]]
        if src["kind"] == "sec":
            it["near"] = verify.context_for(it["passage"], (run_dir / src["id"]).read_text(encoding="utf-8"))
    out = ROOT / "runs" / "checker-eval" / model
    plan = run_settings.defaults()
    plan["checking"]["model"] = model
    run_settings.validate(plan)
    pinned = run_settings.snapshot(out)
    if pinned is None:
        run_settings.write(
            out / run_settings.SNAPSHOT,
            {"report": plan, "billing": {"claude": "claude-subscription"}, "edgar_contact": ""},
            immutable=True,
        )
    elif pinned["report"]["checking"] != plan["checking"]:
        raise ValueError("This evaluation directory has different saved checker settings.")
    jobs = [{"key": it["id"], "id": it["id"], "block": verify.item_block(it, sources, company)} for it in items]
    cache: dict[str, dict[str, object]] = {}
    runs = verify.judge(out / "check", jobs, verify.CHECKER_RULES, f"The filer is {company}. Judge each item.", cache, None,
                        tag="eval")  # only the model under test  # fmt: skip
    rows, kept_true, rejected_false = [], 0, 0
    for it in items:
        v = cache.get(it["id"], {"verdict": "none", "reason": ""})
        if v.get("model") != model:  # a missing verdict, or another model's, earns nothing
            v = {"verdict": "none", "reason": "no verdict from the model under test"}
        rejected = v["verdict"] in ("unsupported", "unclear")
        ok = v["verdict"] == "supported" if it["expect"] == "supported" else rejected
        kept_true += it["expect"] == "supported" and v["verdict"] == "supported"
        rejected_false += it["expect"] == "rejected" and rejected
        rows.append({**{k: it[k] for k in ("id", "base", "expect", "note", "text")}, "verdict": v["verdict"],
                     "reason": v.get("reason", ""), "model": v.get("model", ""), "right": ok})  # fmt: skip
    cost = sum(r.cost_usd for r in runs)
    summary = {"model": model, "true_kept": kept_true, "false_rejected": rejected_false, "cost_usd": round(cost, 3),
               "passes": kept_true >= 18 and rejected_false >= 19}  # fmt: skip
    (out / "results.json").write_text(json.dumps({"summary": summary, "items": rows}, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    for r in rows:
        if not r["right"]:
            print(f"  WRONG {r['id']} ({r['note']}): {r['verdict']} - {r['reason']}")
    return 0 if summary["passes"] else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2]))
