"""Check a fresh comparison against the frozen public v0.1 panel."""

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def panel_gate(baseline: dict[str, Any], comparison: dict[str, Any]) -> list[str]:
    expected = {(r["ticker"], r["figure"], r["period"]): r["reference"] for r in baseline["entries"]}
    observed = {(r["ticker"], r["figure"], r["period"]): r["expected"] for r in comparison["entries"]}
    if len(expected) != 535 or len(comparison["entries"]) != len(expected) or expected != observed:
        return ["The comparison must cover all 535 frozen requests with identical reference values."]
    counts = Counter(r["status"] for r in comparison["entries"] if r["expected"] is not None)
    if counts.total() != 375:
        return ["The established reference set must contain 375 numbers."]
    print(f"{counts['match']}/375 matched. " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()) if k != "match"))
    errors = []
    if counts["match"] < 322:
        errors.append("Fewer than 322 numbers matched.")
    if counts["not produced"] >= 28:
        errors.append("Missing rows must fall below 28.")
    if counts["different period"] >= 12:
        errors.append("Wrong-period rows must fall below 12.")
    if set(counts) - {"match", "differs", "not produced", "different period"}:
        errors.append("An established row has an unrecognized or unscored outcome.")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path, help="Fresh row-level output from tools.accuracy.compare")
    args = parser.parse_args()
    errors = panel_gate(
        json.loads((ROOT / "docs/accuracy-panel.json").read_bytes()), json.loads(args.comparison.read_bytes())
    )
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
