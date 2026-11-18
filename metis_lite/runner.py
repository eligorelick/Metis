"""Runs one report for the interface: `python -m metis_lite.runner TICKER RUN_DIR`.

It calls the same pipeline as the command line and adds only what the interface needs to follow it: every
progress line goes to RUN_DIR/app.log, and RUN_DIR/app_run.json holds the process id, when this start began, a
heartbeat refreshed every few seconds, and how the run ended. It holds the run folder's lock from before its
first status until after its last, so "the lock is free" always means this process has finished writing.
No research logic lives here."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from . import runlock

BEAT_SECONDS = 3
STARTING_SECONDS = 30  # how long a just-started process may take to load and take the lock


def status_file(run_dir: Path) -> Path:
    return run_dir / "app_run.json"


def read_status(run_dir: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(status_file(run_dir).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def write_status(run_dir: Path, data: dict[str, Any]) -> None:
    tmp = run_dir / f"app_run.{os.getpid()}.{threading.get_ident()}.tmp"  # never shared with another writer
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, status_file(run_dir))


def main(argv: list[str]) -> int:
    from . import pipeline  # imported here so the interface can read statuses without loading the pipeline

    ticker, run_dir = argv[0], Path(argv[1]).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    lock = runlock.RunLock(run_dir)
    if not lock.acquire(wait=5):
        print("Another process is already making this report.", file=sys.stderr)
        return 3  # the status file belongs to that process: leave it alone
    status = {"pid": os.getpid(), "ticker": ticker.upper(), "started": time.time(), "beat": time.time(),
              "state": "running"}  # fmt: skip
    write_status(run_dir, status)
    guard = threading.Lock()
    done = threading.Event()

    def beat() -> None:
        while not done.wait(BEAT_SECONDS):
            with guard:
                if not done.is_set():
                    status["beat"] = time.time()
                    write_status(run_dir, status)

    threading.Thread(target=beat, daemon=True).start()
    log_file = (run_dir / "app.log").open("a", encoding="utf-8")

    def log(message: str) -> None:
        log_file.write(f"{message}\n")
        log_file.flush()

    log(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
    try:
        pipeline.run_held(ticker, run_dir, log)
        ending = "finished" if (run_dir / "acceptance.json").exists() else "stopped"
        error = ""
    except Exception as exc:  # the interface shows the reason and offers Resume
        ending, error = "stopped", f"{type(exc).__name__}: {exc}"
        log(traceback.format_exc())
    with guard:
        done.set()
        status.update(state=ending, ended=time.time(), error=error, beat=time.time())
        write_status(run_dir, status)
    log(f"--- {ending} {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
    log_file.close()
    lock.release()
    return 0 if ending == "finished" else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
