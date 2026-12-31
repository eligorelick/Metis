"""Serve the loopback report library and launch the CLI pipeline through metis_lite.runner."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import agents, brand, claude_transport, codex_auth, pipeline, run_settings, runlock, runner, sec
from .publication import partial_reason
from .reference_data import REPORT_LABELS
from .report import research_claims
from .text import company_name, display_name

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
PORT = 8642
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
RUN_RE = re.compile(r"^[A-Z0-9.\-]{1,10}-\d{4}-\d{2}-\d{2}$")

STATIC = {"index.html": "text/html; charset=utf-8", "app.css": "text/css; charset=utf-8",
          "app.js": "text/javascript; charset=utf-8", "icon.svg": "image/svg+xml"}  # fmt: skip
STATIC.update({"fonts.css": "text/css", **{p.name: "font/woff2" for p in WEB.glob("*.woff2")}})


def _build() -> str:
    kinds = ("*.py", "*.json", "prompts/*.md", "web/*.js", "web/*.css", "web/*.html", "web/*.svg", "web/*.woff2")
    files = sorted(path for kind in kinds for path in WEB.parent.glob(kind))  # a stray note or desktop.ini is no update
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()[:16]


# Read once at the start. An update on disk must not give this process a page written for newer code.
BUILD = _build()
PAGES = {name: (WEB / name).read_bytes() for name in STATIC}
for mark, text in {"<!-- brand lockup -->": brand.lockup_svg(), "/* shared palette */": brand.PALETTE,
                   'data-build=""': f'data-build="{BUILD}"'}.items():  # fmt: skip
    PAGES["index.html"] = PAGES["index.html"].replace(mark.encode(), text.encode())

AGENTS: list[tuple[str, str]] = list(REPORT_LABELS["research_agents"].items())
STEPS = [(tuple(markers), text, short) for markers, text, short in REPORT_LABELS["progress_steps"]]


def _step_done(d: Path, index: int) -> bool:
    if index == 1:
        return all((d / "agents" / f"{name}.json").exists() for name, _ in AGENTS if name != "rivals")
    if index == 2:
        rivals = _json(d / "rivals.json", list)
        return rivals is not None and (not rivals or (d / "agents/rivals.json").exists())
    if index == 6:
        return bool((_json(d / "writer_review.json") or {}).get("complete"))
    files = {0: "sources/sec_index.json", 3: "claims.json", 4: "valuation.json", 5: "writer.json"}
    return (d / files.get(index, "acceptance.json")).exists()


def _attempt(status: dict[str, Any]) -> list[Any]:
    # Heartbeats leave the attempt unchanged. Process and terminal transitions invalidate old actions.
    state, pid = status.get("state"), status.get("pid")
    return [state if isinstance(state, str) else None, _seconds(status.get("started")),
            pid if type(pid) is int else None, _seconds(status.get("ended"))]  # fmt: skip


def _seconds(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and 0 <= value <= sys.float_info.max else None


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return 0


_decode_json = lru_cache(maxsize=32)(json.loads)


def _json(path: Path, kind: type = dict) -> Any:
    try:
        data = _decode_json(path.read_bytes())
    except (OSError, ValueError):
        return None
    if isinstance(data, kind) and (not isinstance(data, list) or all(isinstance(row, dict) for row in data)):
        return data
    return None


def _label(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and value.strip() else fallback


def _issuer_error(directory: Path) -> str:
    company = _json(directory / "company.json") or {}
    ticker = _label(company.get("ticker"), "")
    marker = _json(directory / pipeline.PUBLICATION) or {}
    published = marker.get("state") in ("verified", "partial")
    matches = ticker and ticker.replace(".", "-") == directory.name[:-11].replace(".", "-")
    if matches and (not published or marker.get("file") == f"{ticker}-report.html"):
        return ""
    saved = ("company.json", "structured.json", "rivals.json", "claims.json", "writer.json", "writer_review.json")
    if published or any((directory / key).exists() for key in saved) or any((directory / "agents").glob("*.json")):
        return "The saved company does not match this report folder. Restore the original folder before resuming."
    return ""


class App:
    """What the interface knows: where runs live, where settings live, and how to start a run."""

    def __init__(self, runs_root: Path, settings_file: Path, python: str | None = None) -> None:
        self.runs_root = runs_root
        self.settings_file = settings_file
        self.python = python or console_python()
        self._start_lock = threading.RLock()
        self._procs: dict[str, tuple[float, subprocess.Popen[bytes]]] = {}

    def settings(self) -> dict[str, Any]:
        """Read the saved application settings from disk."""
        return run_settings.read_defaults(self.settings_file)

    def save_settings(self, body: dict[str, Any]) -> str:
        """Validate and persist a settings request and return an error message or an empty string."""
        with self._start_lock:
            try:
                data = self.settings()
                if "report" in body:
                    updates = run_settings.validate(body["report"], partial=True)
                    saved = {} if set(updates) == set(run_settings.STAGES) else data.get("report", {})
                    data["report"] = {**run_settings.validate(saved, partial=True), **updates}
                if "filing_reader" in body:
                    if body["filing_reader"] is None:
                        data.pop("filing_reader", None)
                    else:
                        data["filing_reader"] = run_settings.validate_policy(body["filing_reader"])
                if "filing_reader_mode" in body:
                    data["filing_reader_mode"] = run_settings.reader_mode(body["filing_reader_mode"])
                if {"report", "filing_reader", "filing_reader_mode"} & body.keys():
                    report = run_settings.validate(data.get("report", {}), partial=True)
                    reader = run_settings.validate_policy(data["filing_reader"]) if "filing_reader" in data else None
                    policy = None if data.get("filing_reader_mode") == "disabled" else reader
                    routes = run_settings.choices({"report": report, "filing_reader": policy})
                    codex = any(choice["provider"] == "codex" for choice in routes)
                    catalog = codex_auth.status()["models"] if codex else {}
                    run_settings.validate_catalog(run_settings.initial(data, catalog), catalog)
            except ValueError as exc:
                return str(exc)
            if "name" in body or "email" in body:
                name, email = str(body.get("name", "")).strip(), str(body.get("email", "")).strip()
                if name or email:
                    if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                        return "Type your name and a full email address, such as jane@example.com."
                    if not sec.header_safe(f"{name} {email}"):
                        return sec.HEADER_SAFE
                    data["edgar_contact"] = f"{name} {email}"
                else:
                    data.pop("edgar_contact", None)
            run_settings.write(self.settings_file, data)
        return ""

    def settings_view(self) -> dict[str, Any]:
        """Return the saved settings form. The page asks for the slower live model lists after it opens."""
        try:
            data = self.settings()
            run_settings.market_source()
        except ValueError as error:
            return {"error": str(error)}
        warnings = []
        validators = {"report": lambda plan: run_settings.validate(plan, partial=True), "filing_reader_mode": run_settings.reader_mode,
                      "filing_reader": run_settings.validate_policy}  # fmt: skip
        for key, validate in validators.items():
            if key in data:
                try:
                    validate(data[key])
                except ValueError as error:
                    warnings.append(str(error))
                    data.pop(key)
        name, _, email = str(data.get("edgar_contact", "")).rpartition(" ")
        try:
            settings = run_settings.initial(data)
        except ValueError:  # an all-Codex report picks its filing pair from the live model list
            settings = run_settings.initial({**data, "filing_reader_mode": "disabled"})
        return {"report": settings["report"], "defaults": run_settings.defaults(), "models": run_settings.MODELS,
                "sign_in": run_settings.sign_in(ROOT), "efforts": run_settings.EFFORTS, "contact": {"name": name, "email": email},
                "contact_configured": bool(settings["edgar_contact"]), "market_source": settings["market_source"], "warning": " ".join(warnings),
                "filing_reader": {"mode": data.get("filing_reader_mode", "automatic"),
                                  "custom": data.get("filing_reader"), "policy": settings.get("filing_reader"),
                                  "default": run_settings.reader_default()}}  # fmt: skip

    def setup(self) -> list[dict[str, str]]:
        """Return the missing prerequisites for the currently selected report defaults."""
        try:
            return run_settings.readiness(run_settings.configured(self.settings()), ROOT)[0]
        except ValueError as error:
            return [{"id": "settings", "title": "Report settings could not be loaded", "fix": str(error)}]

    def resolve(self, query: str) -> dict[str, Any]:
        """Return SEC-listed companies matching the input ticker or name."""
        if not (up := query.strip().upper()):
            return {"matches": []}
        try:
            client = sec.SecClient(
                ROOT / "cache" / "sec", contact=run_settings.contact(self.settings()), log=lambda *_: None, waits=()
            )
            rows = sec.ticker_directory(client)
        except Exception:
            return {"matches": [], "error": "The SEC's list of companies could not be loaded. Check the internet "
                                            "connection and the SEC contact, then try again."}  # fmt: skip
        words = [re.compile(rf"\b{w}") for w in re.findall(r"[A-Z0-9]+", up)]
        scored = []
        for t, (_, title) in rows.items():
            name = title.upper()
            all_words = bool(words) and all(w.search(name) for w in words)
            fits = (t == up.replace(".", "-"), name.startswith(up), all_words)
            if any(fits):  # the best kind of match first
                scored.append((fits.index(True), len(title), t, title))
        scored.sort()
        return {"matches": [{"ticker": t, "name": display_name(title)} for _, _, t, title in scored[:6]]}

    def run_dir(self, name: str) -> Path | None:
        """Resolve a run name to its directory, or return None if invalid or missing."""
        path = self.runs_root / name
        return path if RUN_RE.fullmatch(name) and path.is_dir() else None

    def runs(self) -> list[dict[str, Any]]:
        """Return summaries for saved report runs in library order."""
        if not self.runs_root.exists():
            return []
        out = [self.summary(p) for p in self.runs_root.iterdir() if p.is_dir() and RUN_RE.match(p.name)]
        return sorted(out, key=lambda r: (r["state"] == "running", r["date"], r["updated"]), reverse=True)

    def _running_pid(self, directory: Path, status: dict[str, Any], *, own_lock: bool = False) -> int | None:
        """Return the app PID, zero for an external/reserved run, or None for a stopped run."""
        reservation, proc = self._procs.get(directory.name, (None, None))
        starting = status.get("state") == "starting"
        local_reservation = starting and reservation == status.get("started") and proc is not None
        local_pid = proc.pid if proc and proc.poll() is None else None
        if own_lock or not runlock.held(directory):
            age = time.time() - (_seconds(status.get("started")) or 0)
            if not starting or age >= runner.STARTING_SECONDS or (local_reservation and local_pid is None):
                return None
        same_run = status.get("state") == "running" and status.get("pid") == local_pid
        if local_pid is not None and (local_reservation or same_run):
            return local_pid
        pid = status.get("pid")
        fresh = time.time() - (_seconds(status.get("beat")) or 0) < runner.STARTING_SECONDS
        return pid if fresh and status.get("state") == "running" and type(pid) is int and pid > 0 else 0

    def _settle(self, d: Path, error: str, expected: list[Any], wait: float = 0) -> bool:
        """A run that ended without saying so (cancelled, killed, the PC shut down): record that it stopped and
        keep the time it had spent. Done while holding the folder's lock, so no live run is ever touched."""
        lock = runlock.RunLock(d)
        if not lock.acquire(wait):
            return False
        try:
            status = runner.read_status(d)
            if status.get("state") not in ("running", "starting"):
                return True
            if _attempt(status) != expected:
                return False
            started, beat = _seconds(status.get("started")) or 0, _seconds(status.get("beat")) or 0
            if status.get("state") == "running" and 0 < started < beat:
                state = run_settings.read(d / "state.json")
                wall = _seconds(state.get("wall_seconds", 0))
                if wall is not None and state.get("accounted_app_start") != started:
                    state.update(wall_seconds=wall + beat - started, accounted_app_start=started)
                    state.setdefault("failures", {})
                    run_settings.write(d / "state.json", state)
            status.update(state="stopped", error=error, ended=time.time())
            runner.write_status(d, status)
            return True
        finally:
            lock.release()

    def summary(self, d: Path) -> dict[str, Any]:
        """Return the run's public library entry."""
        return self._state(d, listing=True)[0]

    def viewer(self, d: Path) -> dict[str, Any]:
        """Describe the reader shell. The document request verifies the report before serving it."""
        company, marker = _json(d / "company.json") or {}, _json(d / pipeline.PUBLICATION) or {}
        published = marker.get("state") in ("verified", "partial")
        if not published or not (ticker := company.get("ticker")) or _issuer_error(d):
            return {"report": ""}
        partial = marker["state"] == "partial"
        label = "Partial report" if partial else "Completed"
        reason = partial_reason(marker.get("missing_checks"), _json(d / "valuation.json")) if partial else ""
        return {"name": company_name(company) or ticker, "ticker": ticker, "label": label, "reason": reason,
                "date": d.name[-10:], "report": f"/runs/{d.name}/{ticker}-report.html"}  # fmt: skip

    def _state(self, d: Path, *, listing: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read one attempt, reconciling abandoned app processes before exposing controls."""
        company = _json(d / "company.json") or {}
        status = runner.read_status(d)
        pid = self._running_pid(d, status)
        if pid is None and status.get("state") in ("running", "starting"):
            with self._start_lock:  # not while a start or a cancel is half way
                status = runner.read_status(d)
                if self._running_pid(d, status) is None:
                    self._settle(d, REPORT_LABELS["closed_program"], _attempt(status))
                status = runner.read_status(d)
                pid = self._running_pid(d, status)
        alive = pid is not None
        date, ticker = d.name[-10:], d.name[:-11]
        raw_claims = _json(d / "claims.json", list)
        checked = raw_claims is not None
        claims = research_claims(raw_claims or [])
        kept = sum(c.get("status") == "kept" for c in claims)
        identity_error = _issuer_error(d)
        if identity_error:
            company, status = {}, {**status, "error": identity_error, "issuer_error": True}
        integrity, report = ("failed", None) if identity_error else pipeline.publication(d, listing=listing)
        marker = _json(d / pipeline.PUBLICATION) or {}
        if not alive and not report and marker.get("state") in ("verified", "partial"):
            integrity = "failed"
        state = "running" if alive else "finished" if report else "stopped"
        cancelled = state == "stopped" and str(status.get("error", "")).startswith("Cancelled.")
        labels = {"verified": "Completed", "partial": "Partial report", "failed": "Integrity failed"}
        label = "In progress" if alive else labels.get(integrity, "Cancelled" if cancelled else "Stopped")
        partial = integrity == "partial" and not alive
        reason = partial_reason(marker.get("missing_checks"), _json(d / "valuation.json")) if partial else ""
        updated = max(_modified(d / name) for name in ("", "app_run.json", "usage.json", "acceptance.json"))
        return {"id": d.name, "ticker": _label(company.get("ticker"), ticker), "name": company_name(company) or ticker,
                "date": date, "state": state, "label": label, "reason": reason, "claims": len(claims), "kept": kept, "checked": checked,
                "can_cancel": bool(pid), "integrity": "pending" if alive else integrity,
                "report": f"/runs/{d.name}/{report.name}" if report and state == "finished" else "",
                "updated": updated, "revision": [state, *_attempt(status)],
                "cancelled": cancelled}, status  # fmt: skip

    def detail(self, d: Path) -> dict[str, Any]:
        """Read the saved run directory and return its progress screen data."""
        base, status = self._state(d)
        running = base["state"] == "running"
        log = _current_log(d)
        usage = _json(d / "usage.json", list)
        state = _json(d / "state.json") or {}
        elapsed, started = _seconds(state.get("wall_seconds", 0)), _seconds(status.get("started"))
        if (elapsed is not None and started and running and status.get("state") in ("running", "starting")
                and state.get("accounted_app_start") != started):  # fmt: skip
            elapsed += max(0.0, time.time() - started)
        reached = [i for i, (markers, *_) in enumerate(STEPS) if any(line.startswith(markers) for line in log)]
        first_missing = next((i for i in range(len(STEPS)) if not _step_done(d, i)), len(STEPS) - 1)
        current = len(STEPS) if base["state"] == "finished" else max(reached, default=first_missing)
        states = ["done"] * current + ["active" if running else "stopped"] + ["waiting"] * len(STEPS)
        steps = [
            {"label": label, "short": short, "state": state}
            for (_, label, short), state in zip(STEPS, states, strict=False)
        ]
        attempts = {entry["name"]: entry for entry in usage or [] if isinstance(entry.get("name"), str)}
        latest_usage = _modified(d / "usage.json")
        rivals_list = _json(d / "rivals.json", list)
        research = []
        found = base["claims"]
        for name, label in AGENTS:
            if name == "rivals" and rivals_list == []:
                continue
            saved = _json(d / "agents" / f"{name}.json") or {}
            claims, figures = saved.get("claims"), saved.get("figures", [])
            if not base["checked"]:
                groups = (claims, figures, saved.get("scorecard_findings", []))
                found += sum(isinstance(row, dict) for rows in groups if isinstance(rows, list) for row in rows)
            prompt_time = _modified(d / "agents" / "logs" / f"{name}.prompt.md") if running else 0
            if saved:
                complete = not saved.get("failed") and isinstance(claims, list) and isinstance(figures, list)
                state_name = "done" if complete else "failed"
            elif prompt_time > latest_usage and prompt_time >= (started or 0):
                state_name = "running"
            else:
                state_name = "failed" if attempts.get(name, {}).get("ok") is False else "waiting"
            research.append({"name": label, "state": state_name})
        permanent_stop = not running and (d / ".reader-stop.json").is_file()
        if base["report"]:
            action = "open"
        elif (status.get("issuer_error") or permanent_stop) and not running:
            action = ""
        elif running and status.get("state") == "starting":
            action = "starting"
        else:
            action = "resume" if not running else "cancel" if base["can_cancel"] else ""
        prefixes = ("passage check:", "checker:", "SEC structured data:", "Filing reader:", "targeted repair:")
        activity = [line.strip() for line in log if line.lstrip().startswith(prefixes)][-6:]
        error_text = "" if running else _label(status.get("error"), "")
        if permanent_stop and not error_text:
            fatal = _label(run_settings.read(d / ".reader-stop.json").get("fatal"), "")
            error_text = f"The filing reader previously stopped. {fatal}".strip()
        return {**base, "activity": activity, "action": action, "steps": steps, "agents": research, "found": found,
                "elapsed": round(elapsed) if elapsed is not None else None, "cost": agents.total_cost(usage) if usage is not None else None,
                "permanent_stop": permanent_stop, "error": error_text}  # fmt: skip

    def start(self, ticker: str, run_name: str | None = None, *, expected: list[Any] | None = None) -> dict[str, Any]:
        """Start a ticker report using the optional saved run name and return its run ID or an error."""
        ticker = ticker.strip().upper()
        if not TICKER_RE.match(ticker):
            return {"error": "That does not look like a ticker. Pick a company from the list."}
        name = run_name or f"{ticker}-{time.strftime('%Y-%m-%d')}"
        d = self.runs_root / name
        with self._start_lock:  # one start at a time: two clicks or two tabs never start two runs
            if problem := _issuer_error(d):
                return {"error": problem}
            if run_name is not None and (d / ".reader-stop.json").is_file():
                return {"error": "The filing reader stopped permanently on this run. Start a new report instead."}
            running = self._running_pid(d, runner.read_status(d)) is not None
            if running or d.exists() and (run_name is None or pipeline.publication(d)[1]):
                return {"id": name}  # show a live run or existing work; only Resume starts a new attempt
            if _build() != BUILD:  # the report would run the new code under this old app
                return {"error": "Metis Lite was updated. Open it again before starting a report."}
            try:
                agents.require_history(d, resume=True)
                initial = run_settings.pin(d, self.settings_file, ROOT)
            except (RuntimeError, ValueError) as error:
                return {"error": str(error)}
            except OSError:
                return {"error": "The report settings could not be loaded or saved."}
            lock = runlock.RunLock(d)
            if not lock.acquire():
                return {"id": name}
            try:
                status = runner.read_status(d)
                if self._running_pid(d, status, own_lock=True) is not None:
                    return {"id": name}
                if expected is not None and _attempt(status) != expected:
                    return {"error": "The run changed. Review its current status and try again."}
                now = time.time()
                reservation = {"ticker": ticker, "started": now, "beat": now, "state": "starting"}
                runner.write_status(d, reservation)
            finally:
                lock.release()
            # Windows: no console window, and its own process group so Cancel can stop it and its agents
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                with (d / "app.stderr.log").open("ab") as err:
                    proc = subprocess.Popen(  # noqa: S603  (a fixed command; the ticker was checked above)
                        [self.python, "-m", "metis_lite.runner", ticker, str(d)], cwd=ROOT, env=dict(os.environ, EDGAR_CONTACT=initial["edgar_contact"], PYTHONIOENCODING="utf-8"),
                        stdin=subprocess.DEVNULL, stdout=err, stderr=err, creationflags=flags,
                        start_new_session=os.name != "nt",
                    )  # fmt: skip
                self._procs[name] = (now, proc)
            except OSError:
                self._settle(d, "The report process could not start. Press Resume to try again.", _attempt(reservation))
        return {"id": name}

    def resume(self, d: Path, expected: list[Any] | None = None) -> dict[str, Any]:
        """Resume the report in the given directory and return its run ID or an error."""
        ticker = _label((_json(d / "company.json") or {}).get("ticker"), d.name[:-11])
        return self.start(ticker, d.name, expected=expected)

    def cancel(self, d: Path, expected: list[Any] | None = None) -> dict[str, Any]:
        """Stop the matching report process in the given directory and return its run ID or an error."""
        cancelled = "Cancelled. Press Resume to carry on from where it stopped."
        changed = {"error": "The run changed. Review its current status and try again."}
        with self._start_lock:
            status = runner.read_status(d)
            if expected is not None and expected != _attempt(status):
                return changed
            pid = self._running_pid(d, status)
            if pid is None:
                return {"id": d.name} if self._settle(d, cancelled, _attempt(status)) else changed
            if not pid:
                return {"error": "This report was started outside this window, from the command line. Stop it there."}
            if _attempt(runner.read_status(d)) != _attempt(status):
                return changed
            problem = kill_tree(pid)
            if not self._settle(d, cancelled, _attempt(status), wait=15):
                detail = f" ({problem})" if problem else ""
                return {"error": f"The report could not be stopped{detail}. Try again."}
        return {"id": d.name}

    def run_action(self, d: Path, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """Apply a run action from the request body and return the run ID or an error."""
        with self._start_lock:
            current, _ = self._state(d)
            if "revision" in body and body["revision"] != current["revision"]:
                return {"error": "The run changed. Review its current status and try again."}
            if action == "resume":
                return self.resume(d, current["revision"][1:]) if current["state"] == "stopped" else {"id": d.name}
            if not current["can_cancel"]:
                return {"error": "This run is no longer available to cancel."}
            return self.cancel(d, current["revision"][1:])


def kill_tree(pid: int) -> str:
    """Stop a run and every agent it started. Returns what went wrong, or ''."""
    if sys.platform == "win32":
        r = subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)  # noqa: S607
        return "" if r.returncode == 0 else (r.stderr or r.stdout).decode(errors="replace").strip()[:200]
    try:
        os.killpg(os.getpgid(pid), 9)
    except OSError as exc:
        return str(exc)
    return ""


def console_python() -> str:
    """Return the console Python executable so the run and its agents share a hidden console."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if exe.name.lower() == "pythonw.exe" and console.exists() else exe)


def _current_log(d: Path) -> list[str]:
    """The progress lines of the latest start of this run."""
    try:
        lines = (d / "app.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    starts = [i for i, line in enumerate(lines) if line.startswith("--- started")]
    return lines[starts[-1] + 1 :] if starts else lines


class Handler(BaseHTTPRequestHandler):
    """Loopback HTTP requests for the local research library and run controls."""

    app: App

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet: nothing to show the user here
        """Suppress the HTTP handler's default request logging."""

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if ctype == "font/woff2" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Metis-Build", BUILD)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json_out(self, data: Any, code: int = 200) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        """Serve allowlisted local files, reports and controls on loopback."""
        post = self.command == "POST"
        host = (self.headers.get("Host") or "").partition(":")[0]
        trusted = host in ("127.0.0.1", "localhost") and (not post or self.headers.get("X-Metis") == "1")
        try:
            size = int(self.headers.get("Content-Length") or 0) if post else 0
            if not 0 <= size <= 10_000:
                raise ValueError
            raw = self.rfile.read(size)
            if not trusted:
                return self._send(403, b"Forbidden", "text/plain")
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json_out({"error": "Expected a JSON object."}, 400)
        url, app = urllib.parse.urlsplit(self.path), self.app
        match post, url.path.split("/")[1:]:
            case False, ["" | "index.html" as name] | ["static", name] if (file := name or "index.html") in STATIC:
                return self._send(200, PAGES[file], STATIC[file])
            case False, ["api", "ping"]:
                return self._json_out({"app": "metis-lite", "build": BUILD})
            case True, ["api", "quit"] if body.get("build") == BUILD:  # a running report is its own process
                with app._start_lock:  # a report that is being started or settings being saved come first
                    self._json_out({})
                    return self.server.shutdown()
            case False, ["api", "runs", name, "viewer"] if directory := app.run_dir(name):
                return self._json_out(app.viewer(directory))
            case False, ["api", "settings"]:
                return self._json_out(app.settings_view())
            case False, ["api", "connections", "claude"]:
                return self._json_out({"models": claude_transport.models()})
            case False, ["api", "connections", "codex"]:
                return self._json_out(codex_auth.status())
            case True, ["api", "connections", "codex", action]:
                return self._json_out(codex_auth.connection(action))
            case False, ["api", "setup"]:
                return self._json_out({"problems": app.setup()})
            case False, ["api", "runs"]:
                return self._json_out({"runs": app.runs()})
            case False, ["api", "resolve"]:
                return self._json_out(app.resolve(urllib.parse.parse_qs(url.query).get("q", [""])[0]))
            case True, ["api", "start"]:
                return self._json_out(app.start(str(body.get("ticker", ""))))
            case True, ["api", "settings"]:
                return self._json_out({"error": app.save_settings(body)})
            case _, ["api", "runs", name, *tail] if tail in ((["resume"], ["cancel"]) if post else ([],)):
                if not (directory := app.run_dir(name)):
                    return self._json_out({"error": "No such report."}, 404)
                return self._json_out(app.run_action(directory, tail[0], body) if post else app.detail(directory))
            case False, ["runs", name, filename] if (directory := app.run_dir(name)) and not _issuer_error(directory):
                if report := next((p for p in directory.glob("*-report.html") if p.name == filename), None):
                    with contextlib.suppress(FileNotFoundError):
                        payload = report.read_bytes()
                        if pipeline.publication(directory, body=payload)[1] == report:
                            if url.query == "viewer":
                                fonts = rb'<link [^>]*href="https://fonts\.(?:googleapis|gstatic)\.com[^"]*"[^>]*>'
                                css = f'<link rel="stylesheet" href="/static/fonts.css"><style>{brand.PALETTE}</style>'
                                head, end, rest = payload.partition(b"</head>")
                                payload = re.sub(fonts, b"", head) + css.encode() + end + rest
                            return self._send(200, payload, "text/html; charset=utf-8")
        self._send(404, b"Not found", "text/plain")

    do_HEAD = do_GET
    do_POST = do_GET


class Server(ThreadingHTTPServer):
    """The local server. On Windows, address reuse would let two copies share one port."""

    allow_reuse_address = os.name != "nt"


def make_server(app: App, port: int = PORT) -> Server:
    """Bind the local research library to the loopback interface."""
    return Server(("127.0.0.1", port), type("BoundHandler", (Handler,), {"app": app}))


def ask(port: int, path: str, body: bytes | None = None, timeout: int = 2) -> dict[str, Any]:
    """Call the app that answers on a local port. Empty when there is none."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/{path}", body, {"X-Metis": "1"})
    with contextlib.suppress(Exception), opener.open(request, timeout=timeout) as reply:
        answer: dict[str, Any] = json.loads(reply.read())
        return answer if answer.get("app") == "metis-lite" else {}
    return {}


def main(argv: list[str] | None = None) -> int:
    """Parse app options from argv, serve the local UI and return an exit status."""
    argv = sys.argv[1:] if argv is None else argv
    browser = "--no-browser" not in argv
    port = int(next((a for a in argv if a.isdigit()), PORT))
    server = None
    while not server and (running := ask(port, "ping")).get("build") != BUILD:
        if "build" in running:  # started before an update: ask that version to make room
            ask(port, "quit", json.dumps(running).encode())
            time.sleep(0.1)
        elif running:  # too old to be asked, so leave it alone and use the next address
            port += 1
        else:
            try:
                server = make_server(App(ROOT / "runs", ROOT / "settings.json"), port)
            except OSError:  # another launch was first, or another program has the port
                port += not ask(port, "ping", timeout=10)  # a launch on a busy computer can be slow to answer
    url = f"http://127.0.0.1:{port}/"
    if browser:
        threading.Timer(0.6 if server else 0, lambda: webbrowser.open(url)).start()
    if server:  # otherwise a second double-click just opened the window again
        with contextlib.suppress(KeyboardInterrupt), server:
            server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
