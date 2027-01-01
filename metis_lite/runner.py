"""Run the local app's report while publishing a heartbeat and progress log."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from functools import partial
from pathlib import Path
from typing import Any

from . import run_settings, runlock
from .reference_data import REPORT_LABELS

BEAT_SECONDS = 3
STARTING_SECONDS = 30  # how long a just-started process may take to load and take the lock


def read_status(run_dir: Path) -> dict[str, Any]:
    """Read the latest app-run status."""
    return run_settings.read(run_dir / "app_run.json")


def write_status(run_dir: Path, data: dict[str, Any]) -> None:
    """Atomically publish a run transition or heartbeat."""
    run_settings.write(run_dir / "app_run.json", data)


STOP_PREFIXES = tuple(REPORT_LABELS["stop_messages"])


def main(argv: list[str]) -> int:
    """Run the ticker and directory supplied in argv and return the runner exit status."""
    from . import pipeline  # imported here so the interface can read statuses without loading the pipeline

    ticker, run_dir = argv[0], Path(argv[1]).resolve()
    with runlock.writing(run_dir, wait=5) as acquired:
        if not acquired:
            print("Another process is already making this report.", file=sys.stderr)
            return 3  # the status file belongs to that process: leave it alone
        status = {"pid": os.getpid(), "ticker": ticker.upper(), "started": time.time(), "beat": time.time(),
                  "state": "running"}  # fmt: skip
        write_status(run_dir, status)
        done = threading.Event()

        def beat() -> None:
            """Refresh liveness until the report ends."""
            while not done.wait(BEAT_SECONDS):
                write_status(run_dir, {**status, "beat": time.time()})

        heartbeat = threading.Thread(target=beat, daemon=True)
        ending, error = "stopped", ""
        last_stop = ""
        with (run_dir / "app.log").open("a", encoding="utf-8") as stream:
            write_line = partial(print, file=stream, flush=True)

            def log(*args: Any, **kwargs: Any) -> None:
                """Keep only the latest stop reason as the log grows."""
                nonlocal last_stop
                text = " ".join(map(str, args)).strip()
                if text.startswith(STOP_PREFIXES):
                    last_stop = text.removesuffix(" Run the same command again to resume.")
                write_line(*args, **kwargs)

            log(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
            heartbeat.start()
            try:
                pipeline.run_held(ticker, run_dir, log)
                ending = "finished" if pipeline.publication(run_dir)[0] in ("verified", "partial") else "stopped"
                if ending == "stopped":
                    error = last_stop
            except Exception as exc:
                ending, error = "stopped", f"{type(exc).__name__}: {exc}"
                log(traceback.format_exc())
            finally:
                done.set()
                heartbeat.join()
        now = time.time()
        write_status(run_dir, dict(status, state=ending, ended=now, beat=now, error=error))
        return 0 if ending == "finished" else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
