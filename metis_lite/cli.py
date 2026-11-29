"""Command line: `python -m metis_lite report TICKER RUN_DIR` writes a report; `python -m metis_lite layout RUN_DIR` lays it out again."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import pipeline


def main(argv: list[str] | None = None) -> int:
    """Dispatch the report command from argv and return its exit status."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    p = argparse.ArgumentParser(
        prog="metis-lite", description="Write a sourced research report on a US-listed company."
    )
    commands = p.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report")
    report.add_argument("ticker")
    report.add_argument("run_dir", nargs="?")
    layout = commands.add_parser("layout")
    layout.add_argument("run_dir")
    a = p.parse_args(argv)
    if a.command == "layout":
        print(pipeline.layout(Path(a.run_dir)))
        return pipeline.print_acceptance(Path(a.run_dir))
    run_dir = pipeline.run(a.ticker, Path(a.run_dir) if a.run_dir else None, lambda m: print(m, flush=True))
    if pipeline.publication(run_dir)[0] == "pending":
        print("The report is not finished. Run the same command again to resume.")
        return 1
    return pipeline.print_acceptance(run_dir)


if __name__ == "__main__":
    sys.exit(main())
