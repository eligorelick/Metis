"""One process at a time may make a report in a run folder. The process holds an operating-system lock on
RUN_DIR/run.lock for as long as it lives; the lock goes away by itself when the process ends, however it ends.
The command line and the interface both use it, so neither starts a second run on top of a live one."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

# A probe briefly takes the real lock, so probes and acquires in this process take turns: two browser tabs
# polling one folder must never see each other's probe as a live run, or make a start fail.
_PROBES = threading.RLock()


class RunLock:
    """Exclusive ownership of a saved report directory during writes."""

    def __init__(self, run_dir: Path) -> None:
        self.path = run_dir / "run.lock"
        self._file: IO[bytes] | None = None

    def _try_locked(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = self.path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._file = f
        return True

    def acquire(self, wait: float = 0.0) -> bool:
        """Try to acquire this run's lock for up to wait seconds and return whether it was acquired."""
        deadline = time.monotonic() + wait
        while True:
            with _PROBES:
                if self._try_locked():
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def release(self) -> None:
        """Release this run's lock if this instance owns it."""
        if self._file is not None:
            if sys.platform == "win32":  # Windows may keep a closed file's lock for a while: give it back first
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            self._file.close()  # closing the file gives the lock back
            self._file = None


def held(run_dir: Path) -> bool:
    """Return whether another process holds the lock for run_dir."""
    if not (run_dir / "run.lock").exists():
        return False
    with _PROBES, writing(run_dir) as acquired:
        return not acquired


@contextmanager
def writing(run_dir: Path, wait: float = 0) -> Iterator[bool]:
    """Hold the folder until the caller finishes its update, even on failure."""
    lock = RunLock(run_dir)
    try:
        yield lock.acquire(wait)
    finally:
        lock.release()
