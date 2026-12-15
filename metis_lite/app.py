"""Serve the loopback report library and launch the CLI pipeline through metis_lite.runner."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import agents, brand, codex_auth, pipeline, reader, run_settings, runlock, runner, sec
from .publication import partial_reason
from .reader_provider import validate_policy
from .text import company_name, display_name

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
PORT = 8642
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
RUN_RE = re.compile(r"^[A-Z0-9.\-]{1,10}-\d{4}-\d{2}-\d{2}$")


STATIC = {"index.html": "text/html; charset=utf-8", "app.css": "text/css; charset=utf-8",
          "app.js": "text/javascript; charset=utf-8", "icon.svg": "image/svg+xml"}  # fmt: skip
STATIC.update({"fonts.css": "text/css", **{p.name: "font/woff2" for p in WEB.glob("*.woff2")}})

AGENTS = [("business", "Business"), ("sector", "Sector"), ("leadership", "Leadership"),
          ("financials", "Financial results"), ("risks", "Risks"), ("peers", "Peers"),
          ("rivals", "Rivals' filings")]  # fmt: skip
STEPS = [  # (markers in the progress log, plain words)
    (("Step 1",), "Downloading the company's filings from the SEC"),
    (("Step 2:",), "Researching the company"),
    (("Step 2b",), "Reading rivals' annual reports"),
    (("Step 3",), "Checking every claim against its source"),
    (("Step 4",), "Calculating growth, margins and the value range"),
    (("Step 5:",), "Writing the report"),
    (("Step 5b", "Resuming the saved writer review."), "Reading every sentence against its sources"),
    (("Step 6:", "Total:"), "Laying out the finished report"),
]


def _research_claim(row: dict[str, Any]) -> bool:
    return row.get("type") != "figure" and row.get("agent") not in ("sec_data", "filing_reader", "code", "filing")


def _permanent_reader_stop(d: Path) -> bool:
    return (d / ".reader-stop.json").is_file() and not reader.legacy_limit_stop(d)


def _step_done(d: Path, index: int) -> bool:
    if index == 0:
        return (d / "sources/sec_index.json").exists()
    if index == 1:
        return all((d / "agents" / f"{name}.json").exists() for name, _ in AGENTS if name != "rivals")
    if index == 2:
        rivals = _json(d / "rivals.json", list)
        return rivals is not None and (not rivals or (d / "agents/rivals.json").exists())
    if index == 3:
        return (d / "claims.json").exists()
    if index == 4:
        return (d / "valuation.json").exists()
    if index == 5:
        return (d / "writer.json").exists()
    if index == 6:
        return bool((_json(d / "writer_review.json") or {}).get("complete"))
    return (d / "acceptance.json").exists()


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
    checkpoints = ("structured.json", "rivals.json", "claims.json", "writer.json", "writer_review.json")
    if (
        (directory / "company.json").exists()
        or published
        or any((directory / key).exists() for key in checkpoints)
        or any((directory / "agents").glob("*.json"))
    ):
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
                    if set(updates) == set(run_settings.STAGES):
                        data["report"] = updates
                    else:
                        saved = run_settings.validate(data.get("report", {}), partial=True)
                        data["report"] = {**saved, **updates}
                if "filing_reader" in body:
                    if body["filing_reader"] is None:
                        data.pop("filing_reader", None)
                    else:
                        data["filing_reader"] = validate_policy(body["filing_reader"])
                if "filing_reader_mode" in body:
                    data["filing_reader_mode"] = run_settings.reader_mode(body["filing_reader_mode"])
                if {"report", "filing_reader", "filing_reader_mode"} & body.keys():
                    report = {**run_settings.defaults(), **run_settings.validate(data.get("report", {}), partial=True)}
                    policy = validate_policy(data["filing_reader"]) if "filing_reader" in data else {}
                    codex = any(choice["provider"] == "codex" for choice in report.values()) or (
                        data.get("filing_reader_mode", "automatic") == "automatic"
                        and "codex" in (policy.get("provider"), policy.get("checker_provider"))
                    )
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
        """Return the saved contact, selected stage settings and available choices for the settings form."""
        try:
            data = self.settings()
            run_settings.market_source()
        except ValueError as error:
            return {"error": str(error)}
        warnings = []
        validators = {"report": lambda plan: run_settings.validate(plan, partial=True), "filing_reader_mode": run_settings.reader_mode,
                      "filing_reader": validate_policy}  # fmt: skip
        for key, validate in validators.items():
            if key in data:
                try:
                    validate(data[key])
                except ValueError as error:
                    warnings.append(str(error))
                    data.pop(key)
        name, _, email = str(data.get("edgar_contact", "")).rpartition(" ")
        codex = codex_auth.status()
        try:
            settings = run_settings.initial(data, codex["models"])
        except ValueError as error:
            warnings.append(str(error))
            settings = run_settings.initial({**data, "filing_reader_mode": "disabled"})
        auth = run_settings.sign_in(ROOT, codex_state=codex["state"])
        alternatives = {}
        for case in run_settings.FILING_MODELS:
            policy = run_settings.reader_default(case)
            if policy:
                for role in ("reader", "checker"):
                    provider = (
                        policy.get("checker_provider", policy["provider"]) if role == "checker" else policy["provider"]
                    )
                    available = auth[provider] == "Signed in" and (
                        provider == "claude" or "low" in codex["models"].get(policy[role]["model"], ())
                    )
                    if not available:
                        policy = None
                        break
            checker = (
                run_settings.defaults(case)["checking"]["model"] if policy else settings["report"]["checking"]["model"]
            )
            alternatives[case] = {"policy": policy, "checker": checker}
        return {"report": settings["report"], "defaults": run_settings.defaults(),
                "models": {"claude": run_settings.MODELS, "codex": list(codex["models"])},
                "sign_in": auth, "sign_in_case": run_settings.sign_in_case(auth),
                "efforts": run_settings.EFFORTS, "contact": {"name": name, "email": email},
                "contact_configured": bool(settings["edgar_contact"]), "market_source": settings["market_source"],
                "warning": " ".join(warnings), "codex": codex,
                "filing_reader": {"mode": data.get("filing_reader_mode", "automatic"),
                                  "custom": data.get("filing_reader"), "policy": settings.get("filing_reader"),
                                  "default": run_settings.reader_default("claude"), "alternatives": alternatives,
                                  "models": run_settings.MODELS}}  # fmt: skip

    def setup(self) -> list[dict[str, str]]:
        """Return the missing prerequisites for the currently selected report defaults."""
        try:
            return run_settings.readiness(run_settings.configured(self.settings()), ROOT)[0]
        except ValueError as error:
            return [{"id": "settings", "title": "Report settings could not be loaded", "fix": str(error)}]

    def resolve(self, query: str) -> dict[str, Any]:
        """Return SEC-listed companies matching the input ticker or name."""
        from .sec import SecClient

        q = query.strip()
        if not q:
            return {"matches": []}
        try:
            client = SecClient(
                ROOT / "cache" / "sec", contact=run_settings.contact(self.settings()), log=lambda *_: None, waits=()
            )
            rows = list(client.get_json("https://www.sec.gov/files/company_tickers.json").values())
        except Exception:
            return {"matches": [], "error": "The SEC's list of companies could not be loaded. Check the internet "
                                            "connection and the SEC contact, then try again."}  # fmt: skip
        up = q.upper()
        words = re.findall(r"[A-Z0-9]+", up)
        scored = []
        for r in rows:
            t, title = str(r["ticker"]).upper(), str(r["title"])
            if t == up.replace(".", "-"):
                score = 0
            elif title.upper().startswith(up):
                score = 1
            elif words and all(re.search(rf"\b{re.escape(w)}", title.upper()) for w in words):
                score = 2
            else:
                continue
            scored.append((score, len(title), t, title))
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
            if not starting or time.time() - (_seconds(status.get("started")) or 0) >= runner.STARTING_SECONDS:
                return None
            if local_reservation and local_pid is None:
                return None
        if local_pid is not None and (
            local_reservation or status.get("state") == "running" and status.get("pid") == local_pid
        ):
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
        return self._state(d)[0]

    def viewer(self, d: Path) -> dict[str, Any]:
        """Describe the reader shell. The document request verifies the report before serving it."""
        company, marker = _json(d / "company.json") or {}, _json(d / pipeline.PUBLICATION) or {}
        if (
            marker.get("state") not in ("verified", "partial")
            or not (ticker := company.get("ticker"))
            or _issuer_error(d)
        ):
            return {"report": ""}
        partial = marker["state"] == "partial"
        label = "Partial report" if partial else "Completed"
        reason = partial_reason(marker.get("missing_checks"), _json(d / "valuation.json")) if partial else ""
        return {"name": company_name(company) or ticker, "ticker": ticker, "label": label,
                "reason": reason,
                "date": d.name[-10:], "report": f"/runs/{d.name}/{ticker}-report.html"}  # fmt: skip

    def _state(self, d: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read one attempt, reconciling abandoned app processes before exposing controls."""
        company = _json(d / "company.json") or {}
        status = runner.read_status(d)
        pid = self._running_pid(d, status)
        if pid is None and status.get("state") in ("running", "starting"):
            with self._start_lock:  # not while a start or a cancel is half way
                status = runner.read_status(d)
                if self._running_pid(d, status) is None:
                    self._settle(
                        d,
                        "The program was closed while this report was being made. Press Resume to carry on.",
                        _attempt(status),
                    )
                status = runner.read_status(d)
                pid = self._running_pid(d, status)
        alive = pid is not None
        date, ticker = d.name[-10:], d.name[:-11]
        raw_claims = _json(d / "claims.json", list)
        checked = raw_claims is not None
        claims = [c for c in raw_claims or [] if _research_claim(c)]
        kept = sum(c.get("status") == "kept" for c in claims)
        identity_error = _issuer_error(d)
        if identity_error:
            company, status = {}, {**status, "error": identity_error, "issuer_error": True}
        integrity, report = ("failed", None) if identity_error else pipeline.publication(d)
        marker = _json(d / pipeline.PUBLICATION) or {}
        if not alive and not report and marker.get("state") in ("verified", "partial"):
            integrity = "failed"
        state = "running" if alive else "finished" if report else "stopped"
        cancelled = state == "stopped" and str(status.get("error", "")).startswith("Cancelled.")
        labels = {"verified": "Completed", "partial": "Partial report", "failed": "Integrity failed"}
        label = "In progress" if alive else labels.get(integrity, "Cancelled" if cancelled else "Stopped")
        reason = partial_reason(marker.get("missing_checks")) if integrity == "partial" and not alive else ""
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
        reached = [i for i, (markers, _) in enumerate(STEPS) if any(line.startswith(markers) for line in log)]
        if base["state"] == "finished":
            current = len(STEPS)
        else:
            first_missing = next((i for i in range(len(STEPS)) if not _step_done(d, i)), len(STEPS) - 1)
            current = max(reached, default=first_missing)
        steps = []
        for i, (_, label) in enumerate(STEPS):
            state_name = "done" if i < current else "waiting"
            if i == current:
                state_name = "active" if running else "stopped"
            steps.append({"label": label, "state": state_name})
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
        permanent_stop = not running and _permanent_reader_stop(d)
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
            if run_name is not None and _permanent_reader_stop(d):
                return {"error": "The filing reader stopped permanently on this run. Start a new report instead."}
            if self._running_pid(d, runner.read_status(d)) is not None:
                return {"id": name}  # already running: just show it
            if d.exists() and (run_name is None or pipeline.publication(d)[1]):
                return {"id": name}  # open existing work; only Resume starts a new attempt
            try:
                agents.require_history(d, resume=True)
                initial = run_settings.pin(d, self.settings_file, ROOT)
            except RuntimeError as error:
                return {"error": str(error)}
            except ValueError as error:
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
        with self._start_lock:
            status = runner.read_status(d)
            if expected is not None and expected != _attempt(status):
                return {"error": "The run changed. Review its current status and try again."}
            pid = self._running_pid(d, status)
            if pid is None:
                if self._settle(d, cancelled, _attempt(status)):
                    return {"id": d.name}
                return {"error": "The run changed. Review its current status and try again."}
            if not pid:
                return {"error": "This report was started outside this window, from the command line. Stop it there."}
            if _attempt(runner.read_status(d)) != _attempt(status):
                return {"error": "The run changed. Review its current status and try again."}
            problem = kill_tree(pid)
            if not self._settle(d, cancelled, _attempt(status), wait=15):
                return {
                    "error": "The report could not be stopped" + (f" ({problem})" if problem else "") + ". Try again."
                }
        return {"id": d.name}

    def run_action(self, d: Path, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """Apply a run action from the request body and return the run ID or an error."""
        with self._start_lock:
            current = self.summary(d)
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
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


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
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if ctype == "font/woff2" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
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
        url = urllib.parse.urlsplit(self.path)
        app = self.app
        match post, url.path.split("/")[1:]:
            case False, ["" | "index.html"] | ["static", "index.html"]:
                page = (WEB / "index.html").read_bytes().replace(b"<!-- brand lockup -->", brand.lockup_svg().encode())
                return self._send(
                    200, page.replace(b"/* shared palette */", brand.PALETTE.encode()), STATIC["index.html"]
                )
            case False, ["static", name] if name in STATIC:
                return self._send(200, (WEB / name).read_bytes(), STATIC[name])
            case False, ["api", "ping"]:
                return self._json_out({"app": "metis-lite"})
            case False, ["api", "runs", name, "viewer"] if directory := app.run_dir(name):
                return self._json_out(app.viewer(directory))
            case False, ["api", "settings"]:
                return self._json_out(app.settings_view())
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
            case _, ["api", "runs", name, *tail] if (not post and not tail) or (
                post and tail in (["resume"], ["cancel"])
            ):
                directory = app.run_dir(name)
                if not directory:
                    return self._json_out({"error": "No such report."}, 404)
                return self._json_out(app.run_action(directory, tail[0], body) if post else app.detail(directory))
            case False, ["runs", name, filename] if (directory := app.run_dir(name)) and not _issuer_error(directory):
                if report := next((p for p in directory.glob("*-report.html") if p.name == filename), None):
                    with contextlib.suppress(FileNotFoundError):
                        payload = report.read_bytes()
                        if pipeline.publication(directory, body=payload)[1] == report:
                            if url.query == "viewer":
                                head, end, body = payload.partition(b"</head>")
                                head = re.sub(
                                    rb'<link [^>]*href="https://fonts\.(?:googleapis|gstatic)\.com[^"]*"[^>]*>',
                                    b"",
                                    head,
                                )
                                payload = (
                                    head
                                    + b'<link rel="stylesheet" href="/static/fonts.css"><style>'
                                    + brand.PALETTE.encode()
                                    + b"</style>"
                                    + end
                                    + body
                                )
                            return self._send(200, payload, "text/html; charset=utf-8")
        self._send(404, b"Not found", "text/plain")

    do_HEAD = do_GET
    do_POST = do_GET


def make_server(app: App, port: int = PORT) -> ThreadingHTTPServer:
    """Bind the local research library to the loopback interface."""
    return ThreadingHTTPServer(("127.0.0.1", port), type("BoundHandler", (Handler,), {"app": app}))


def already_running(port: int) -> bool:
    """Return whether the local port already answers as this app."""
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return bool(json.loads(r.read()).get("app") == "metis-lite")
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    """Parse app options from argv, serve the local UI and return an exit status."""
    argv = sys.argv[1:] if argv is None else argv
    browser = "--no-browser" not in argv
    nums = [a for a in argv if a.isdigit()]
    port = int(nums[0]) if nums else PORT
    url = f"http://127.0.0.1:{port}/"
    if already_running(port):  # a second double-click just opens the window again
        if browser:
            webbrowser.open(url)
        return 0
    app = App(ROOT / "runs", ROOT / "settings.json")
    server = make_server(app, port)
    if browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
