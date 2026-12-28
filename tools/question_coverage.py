"""Count what became of each assigned research question in saved runs, without a model or the network.

python tools/question_coverage.py RUN_DIR [RUN_DIR ...]
Use the counts to decide whether an open important question should keep a report from being Final.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from metis_lite import research  # noqa: E402
from metis_lite.reference_data import company_playbook  # noqa: E402
from metis_lite.report_inputs import read  # noqa: E402


def measure(run_dir: Path) -> dict[str, Any] | None:
    """Count the answered and open questions and the claims of one run. None when it has no saved research."""
    company, claims = read(run_dir / "company.json", {}), read(run_dir / "claims.json", [])
    claims = [claim for claim in claims if claim.get("question")]
    kept = [claim for claim in claims if claim["status"] == "kept"]
    outcomes = research.question_outcomes(run_dir, company_playbook(company), kept)
    if not outcomes:
        return None
    still = {qid: why for qid, why in outcomes.items() if why not in ("answered", "closed")}
    return {
        "ticker": company.get("ticker", run_dir.name),
        "assigned": len(outcomes),
        "answered": list(outcomes.values()).count("answered"),
        "closed": list(outcomes.values()).count("closed"),
        "open": still,
        "important_open": [qid for qid in outcomes if qid in still and qid in research.OPEN["important"]],
        "kept_claims": len(kept),
        "dropped_claims": sum(claim["status"] == "dropped" for claim in claims),
    }


def main(run_dirs: list[Path]) -> int:
    """Print one line per run, then its open important questions. Return 1 when a run could not be counted."""
    failed = 0
    for run_dir in run_dirs:
        row = measure(run_dir)
        if row is None:
            print(f"{run_dir.name}: no saved research")
            failed = 1
            continue
        reasons = ", ".join(f"{count} {why}" for why, count in Counter(row["open"].values()).most_common())
        print(
            f"{row['ticker']}: {row['assigned']} questions, {row['answered']} answered, {row['closed']} closed as not applicable, "
            f"{len(row['open'])} open"
            f" ({reasons or 'none'}); claims {row['kept_claims']} kept, {row['dropped_claims']} dropped"
        )
        for qid in row["important_open"]:
            print(f"  {qid} {research.OPEN['important'][qid]}: {research.OPEN['reasons'][row['open'][qid]]}")
    return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dirs", nargs="+", type=Path)
    sys.exit(main(parser.parse_args().run_dirs))
