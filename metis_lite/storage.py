"""Atomic publication of local files shared by app, workers and data clients."""

import contextlib
import json
import os
import time
from pathlib import Path
from tempfile import mkstemp
from typing import Any


def write(path: Path, data: Any, *, immutable: bool = False, indent: int = 2, ensure_ascii: bool = True) -> None:
    """Atomically write data as JSON to path, requiring a new file when immutable is set."""
    write_bytes(path, json.dumps(data, indent=indent, ensure_ascii=ensure_ascii).encode(), immutable=immutable)


def write_evidence(path: Path, text: str) -> None:
    """Keep the reviewed bytes when regenerating an unchanged excerpt with legacy Windows line endings."""
    previous = path.read_bytes() if path.is_file() else None
    newline = "\r\n" if previous and b"\r\n" in previous else "\n"
    data = text.replace("\r\n", "\n").replace("\n", newline).encode()
    if previous != data:
        write_bytes(path, data)


def write_bytes(path: Path, data: bytes, *, immutable: bool = False) -> None:
    """Publish a complete local file without exposing a partial write to other readers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            if immutable:
                handle.flush()
                os.fsync(fd)
        if immutable:
            os.link(tmp, path)
        else:
            for wait in (0.05, 0.1, 0.2, 0.4):  # Windows refuses the replace while another program reads the file
                with contextlib.suppress(PermissionError):
                    tmp.replace(path)
                    break
                time.sleep(wait)
            else:
                tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path: Path) -> dict[str, Any]:
    """Load a JSON object from path, or return an empty dictionary if it is unavailable or invalid."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
