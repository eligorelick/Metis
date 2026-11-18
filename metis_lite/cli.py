"""Command line: `python -m metis_lite TICKER` writes a report; `python -m metis_lite layout RUN_DIR` lays it out again."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import accuracy, figures_run, forecast, pipeline, refresh


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    p = argparse.ArgumentParser(
        prog="metis-lite", description="Write a sourced research report on a US-listed company."
    )
    p.add_argument("ticker", help="a ticker such as ABCD, or 'layout' followed by a run folder")
    p.add_argument("run_dir", nargs="?", help="run folder to resume or lay out again")
    a = p.parse_args(argv)
    if a.ticker == "figures":
        if not a.run_dir:
            p.error("figures needs the panel reference JSON path")
        figures_run.panel(Path(a.run_dir), pipeline.ROOT / "runs/accuracy")
        result = accuracy.compare(
            Path(a.run_dir), pipeline.ROOT / "runs/accuracy", pipeline.ROOT / "runs/accuracy/comparison.json"
        )
        print(json.dumps(result["counts"], indent=2))
        return 0
    if a.ticker in ("compare", "refresh", "formulas"):
        if not a.run_dir:
            p.error("supply a forecast JSON file for compare, or a saved run folder for refresh/formulas")
        if a.ticker == "compare":
            print(json.dumps(forecast.compare_file(Path(a.run_dir), pipeline.ROOT / "cache/sec"), indent=2))
            return 0
        return 0 if refresh.refresh(Path(a.run_dir), formula_only=a.ticker == "formulas") else 1
    if a.ticker == "layout":
        if not a.run_dir:
            p.error("layout needs a run folder")
        print(pipeline.layout(Path(a.run_dir)))
        return pipeline.print_acceptance(Path(a.run_dir))
    run_dir = pipeline.run(a.ticker, Path(a.run_dir) if a.run_dir else None, lambda m: print(m, flush=True))
    if not (run_dir / "acceptance.json").exists():  # the run paused part way; an older report is not this run's
        print("The report is not finished. Run the same command again to resume.")
        return 1
    return pipeline.print_acceptance(run_dir)


if __name__ == "__main__":
    sys.exit(main())
