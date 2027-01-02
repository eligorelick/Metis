"""Command line: `python -m metis_lite report TICKER RUN_DIR` writes a report; `python -m metis_lite layout RUN_DIR` lays it out again."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import pipeline, publication, run_settings, runlock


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
    switch = commands.add_parser("switch-model", help="move one role of an unfinished report to another model")
    switch.add_argument("run_dir")
    switch.add_argument("role", help="research, writing or checking")
    switch.add_argument("model")
    a = p.parse_args(argv)
    if a.command == "switch-model":
        run = Path(a.run_dir)
        if not run.is_dir():
            print("Choose an existing report folder.")
            return 2
        with runlock.writing(run) as acquired:
            if not acquired:
                print("This report is running. Stop it before switching a model.")
                return 2
            try:
                run_settings.switch_model(run, a.role, a.model, "usage limit")
            except ValueError as error:
                print(error)
                return 2
        print(f"The {a.role} role now uses {a.model}. Run the report command again to resume.")
        return 0
    if a.command == "layout":
        try:
            print(pipeline.layout(Path(a.run_dir)))
            return publication.print_acceptance(Path(a.run_dir))
        except (OSError, RuntimeError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
    run_dir = pipeline.run(a.ticker, Path(a.run_dir) if a.run_dir else None, lambda m: print(m, flush=True))
    if pipeline.publication(run_dir)[0] == "pending":
        print(
            "The report is not finished. Run the same command again to resume. If a model reached its usage limit, "
            "you can finish on another one now: python -m metis_lite switch-model RUN_DIR ROLE MODEL."
        )
        return 1
    return publication.print_acceptance(run_dir)


if __name__ == "__main__":
    sys.exit(main())
