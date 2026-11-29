"""The interface: a small local web app served by this program. `python -m metis_lite.app` starts it and opens it
in the browser. Only this PC can reach it (127.0.0.1).

It starts the same pipeline as the command line (through metis_lite.runner) and reads the files each run
already saves. It holds no research logic of its own."""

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

from . import agents, brand, pipeline, run_settings, runlock, runner

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
PORT = 8642
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
RUN_RE = re.compile(r"^[A-Z0-9.\-]{1,10}-\d{4}-\d{2}-\d{2}$")


STATIC = {"index.html": "text/html; charset=utf-8", "app.css": "text/css; charset=utf-8",
          "app.js": "text/javascript; charset=utf-8", "icon.svg": "image/svg+xml"}  # fmt: skip

AGENTS = [("business", "Business"), ("sector", "Sector"), ("leadership", "Leadership"),
          ("financials", "Financial results"), ("risks", "Risks"), ("peers", "Peers"),
          ("rivals", "Rivals' filings")]  # fmt: skip
STEPS = [  # (marker in the progress log, plain words, file that shows the step is done)
    ("Step 1", "Downloading the company's filings from the SEC", "sources/sec_index.json"),
    ("Step 2:", "Researching the company", "agents/peers.json"),
    ("Step 2b", "Reading rivals' annual reports", "rivals.json"),
    ("Step 3", "Checking every claim against its source", "calcs.json"),
    ("Step 4", "Calculating growth, margins and the value range", "valuation.json"),
    ("Step 5:", "Writing the report", "writer.json"),
    ("Step 5b", "Reading every sentence against its sources", "writer_review.json"),
    ("Total:", "Laying out the finished report", "acceptance.json"),
]


def _attempt(status: dict[str, Any]) -> list[Any]:
    # Heartbeats leave the attempt unchanged. Process and terminal transitions invalidate old actions.
    return [status.get(key) for key in ("state", "started", "pid", "ended")]


@lru_cache(maxsize=96)
def _file_json(path: Path, modified: int, size: int) -> Any:
    """Cache parsed report files by their current modification time and size."""
    return json.loads(path.read_bytes())


def _json(path: Path, default: Any = None) -> Any:
    try:
        stat = path.stat()
        return _file_json(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return default


class App:
    """What the interface knows: where runs live, where settings live, and how to start a run."""

    def __init__(self, runs_root: Path, settings_file: Path, python: str | None = None) -> None:
        self.runs_root = runs_root
        self.settings_file = settings_file
        self.python = python or console_python()
        self._start_lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen[bytes]] = {}

    # settings and setup ------------------------------------------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        """Read the saved application settings from disk."""
        return run_settings.read(self.settings_file)

    def save_settings(self, body: dict[str, Any]) -> str:
        """Validate and persist a settings request and return an error message or an empty string."""
        with self._start_lock:
            data = self.settings()
            try:
                if "report" in body:
                    data["report"] = run_settings.validate(body["report"], partial=True)
                if "filing_reader_mode" in body:
                    data["filing_reader_mode"] = run_settings.reader_mode(body["filing_reader_mode"])
            except ValueError as exc:
                return str(exc)
            if "name" in body or "email" in body:
                name, email = str(body.get("name", "")).strip(), str(body.get("email", "")).strip()
                if name or email:
                    if (
                        not name
                        or any(ord(c) < 32 for c in name)
                        or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
                    ):
                        return "Type your name and a full email address, such as jane@example.com."
                    data["edgar_contact"] = f"{name} {email}"
                else:
                    data.pop("edgar_contact", None)
            run_settings.write(self.settings_file, data)
        return ""

    def settings_view(self) -> dict[str, Any]:
        """Return the saved contact, selected stage settings and available choices for the settings form."""
        data = self.settings()
        name, _, email = str(data.get("edgar_contact", "")).rpartition(" ")
        auth = run_settings.sign_in(ROOT)
        case = run_settings.sign_in_case(auth)
        settings = run_settings.initial(data, case)
        return {"report": settings["report"], "defaults": run_settings.defaults(case), "models": run_settings.REPORT_MODELS,
                "efforts": run_settings.EFFORTS, "contact": {"name": name, "email": email},
                "contact_configured": bool(settings["edgar_contact"]), "market_source": settings["market_source"],
                "sign_in": auth, "sign_in_case": case,
                "filing_reader": {"mode": data.get("filing_reader_mode", "automatic"),
                                  "policy": run_settings.reader_default(case),
                                  "alternatives": {name: {"policy": run_settings.reader_default(name),
                                                          "checker": run_settings.defaults(name)["checking"]["model"]}
                                                   for name in run_settings.FILING_MODELS}}}  # fmt: skip

    def setup(self) -> list[dict[str, str]]:
        """Return the missing prerequisites for the currently selected report defaults."""
        case = run_settings.sign_in_case(run_settings.sign_in(ROOT))
        return run_settings.readiness(run_settings.initial(self.settings(), case), ROOT)[0]

    # finding a company ---------------------------------------------------------------------------------------------
    def resolve(self, query: str) -> dict[str, Any]:
        """Return SEC-listed companies matching the input ticker or name."""
        from .sec import SecClient

        q = query.strip()
        if not q:
            return {"matches": []}
        try:
            client = SecClient(
                ROOT / "cache" / "sec", contact=run_settings.contact(self.settings()), log=lambda *_: None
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
        return {"matches": [{"ticker": t, "name": nice_name(title)} for _, _, t, title in scored[:6]]}

    # runs -------------------------------------------------------------------------------------------------------
    def run_dir(self, name: str) -> Path | None:
        """Resolve a run name to its directory, or return None if invalid or missing."""
        if not RUN_RE.match(name):
            return None
        path = self.runs_root / name
        return path if path.is_dir() else None

    def runs(self) -> list[dict[str, Any]]:
        """Return summaries for saved report runs in library order."""
        if not self.runs_root.exists():
            return []
        out = [self.summary(p) for p in self.runs_root.iterdir() if p.is_dir() and RUN_RE.match(p.name)]
        return sorted(out, key=lambda r: (r["state"] == "running", r["date"], r["updated"]), reverse=True)

    def _running_pid(self, directory: Path, status: dict[str, Any]) -> int | None:
        """Return the app PID, zero for an external/reserved run, or None for a stopped run."""
        proc = self._procs.get(directory.name)
        starting = status.get("state") == "starting"
        local_pid = proc.pid if proc and proc.poll() is None else None
        if not runlock.held(directory):
            if not starting or time.time() - float(status.get("started", 0)) >= runner.STARTING_SECONDS:
                return None
            if proc and local_pid is None:
                return None
        if local_pid is not None and (starting or status.get("pid") == local_pid):
            return local_pid
        if status.get("state") == "running" and time.time() - float(status.get("beat", 0)) < runner.STARTING_SECONDS:
            return int(status.get("pid") or 0)
        return 0

    def _settle(self, d: Path, error: str, wait: float = 0) -> bool:
        """A run that ended without saying so (cancelled, killed, the PC shut down): record that it stopped and
        keep the time it had spent. Done while holding the folder's lock, so no live run is ever touched."""
        lock = runlock.RunLock(d)
        if not lock.acquire(wait):
            return False
        try:
            status = runner.read_status(d)
            if status.get("state") not in ("running", "starting"):
                return True
            started, beat = float(status.get("started", 0)), float(status.get("beat", 0))
            if status.get("state") == "running" and beat > started:  # the pipeline never got to add this attempt
                state = run_settings.read(d / "state.json")
                state["wall_seconds"] = float(state.get("wall_seconds", 0)) + beat - started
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

    def _state(self, d: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read one attempt, reconciling abandoned app processes before exposing controls."""
        company = _json(d / "company.json", {}) or {}
        status = runner.read_status(d)
        pid = self._running_pid(d, status)
        if pid is None and status.get("state") in ("running", "starting"):
            with self._start_lock:  # not while a start or a cancel is half way
                if self._running_pid(d, runner.read_status(d)) is None:
                    self._settle(
                        d, "The program was closed while this report was being made. Press Resume to carry on."
                    )
                status = runner.read_status(d)
                pid = self._running_pid(d, status)
        alive = pid is not None
        date, ticker = d.name[-10:], d.name[:-11]
        claims = _json(d / "claims.json")
        checked = claims is not None
        claims = claims or []
        kept = sum(c.get("status") == "kept" for c in claims)
        integrity, report = pipeline.publication(d)
        if not alive and not report:
            marker = _json(d / pipeline.PUBLICATION, {}) or {}
            if isinstance(marker, dict) and marker.get("state") in ("verified", "partial"):
                integrity = "failed"
        state = "running" if alive else "finished" if report else "stopped"
        cancelled = state == "stopped" and str(status.get("error", "")).startswith("Cancelled.")
        labels = {"verified": "Completed", "partial": "Partial report", "failed": "Integrity failed"}
        label = "In progress" if alive else labels.get(integrity, "Cancelled" if cancelled else "Stopped")
        can_cancel = bool(pid)
        updated = d.stat().st_mtime
        for name in ("app_run.json", "usage.json", "acceptance.json"):
            with contextlib.suppress(FileNotFoundError):
                updated = max(updated, (d / name).stat().st_mtime)
        return {"id": d.name, "ticker": company.get("ticker", ticker), "name": nice_name(company.get("name", ticker)),
                "date": date, "state": state, "label": label, "claims": len(claims), "kept": kept, "checked": checked,
                "can_cancel": can_cancel, "integrity": "pending" if alive else integrity,
                "report": f"/runs/{d.name}/{report.name}" if report and state == "finished" else "",
                "updated": updated, "revision": [state, *_attempt(status)],
                "cancelled": cancelled}, status  # fmt: skip

    def detail(self, d: Path) -> dict[str, Any]:
        """Read the saved run directory and return its progress screen data."""
        base, status = self._state(d)
        running = base["state"] == "running"
        log = _current_log(d)
        usage = _json(d / "usage.json", []) or []
        state = _json(d / "state.json", {}) or {}
        elapsed = float(state.get("wall_seconds", 0.0))
        if running and status.get("state") in ("running", "starting"):  # this attempt is not in the saved total yet
            elapsed += max(0.0, time.time() - float(status.get("started", time.time())))
        reached = [i for i, (marker, _, _) in enumerate(STEPS) if any(line.startswith(marker) for line in log)]
        if base["state"] == "finished":
            current = len(STEPS)
        else:
            first_missing = next((i for i, (_, _, f) in enumerate(STEPS) if not (d / f).exists()), len(STEPS) - 1)
            current = max(reached, default=first_missing)
        steps = []
        for i, (_, label, _) in enumerate(STEPS):
            state_name = "done" if i < current else "waiting"
            if i == current:
                state_name = "active" if running else "stopped"
            steps.append({"label": label, "state": state_name})
        attempts = {entry.get("name"): entry for entry in usage}
        research = []
        found = base["claims"]
        for name, label in AGENTS:
            saved = _json(d / "agents" / f"{name}.json") or {}
            if not base["checked"]:
                found += len(saved.get("claims", [])) + len(saved.get("figures", []))
            if saved.get("failed") or attempts.get(name, {}).get("ok") is False:
                state_name = "failed"
            elif saved:
                state_name = "done"
            else:
                started = (d / "agents" / "logs" / f"{name}.prompt.md").exists()
                state_name = "running" if running and started else "waiting"
            research.append({"name": label, "state": state_name})
        if base["report"]:
            action = "open"
        elif running and status.get("state") == "starting":
            action = "starting"
        else:
            action = "resume" if not running else "cancel" if base["can_cancel"] else ""
        activity = [line.strip() for line in log if line.lstrip().startswith(("passage check:", "checker:", "sentences:", "SEC structured data:"))][-6:]  # fmt: skip
        return {**base, "activity": activity, "action": action, "steps": steps, "agents": research, "found": found, "elapsed": round(elapsed),
                "cost": agents.total_cost(usage), "error": "" if running else status.get("error", "")}  # fmt: skip

    # starting and stopping -----------------------------------------------------------------------------------------
    def start(self, ticker: str, run_name: str | None = None) -> dict[str, Any]:
        """Start a ticker report using the optional saved run name and return its run ID or an error."""
        ticker = ticker.strip().upper()
        if not TICKER_RE.match(ticker):
            return {"error": "That does not look like a ticker. Pick a company from the list."}
        name = run_name or f"{ticker}-{time.strftime('%Y-%m-%d')}"
        d = self.runs_root / name
        with self._start_lock:  # one start at a time: two clicks or two tabs never start two runs
            if self._running_pid(d, runner.read_status(d)) is not None:
                return {"id": name}  # already running: just show it
            if d.exists() and (run_name is None or pipeline.publication(d)[1]):
                return {"id": name}  # open existing work; only Resume starts a new attempt
            try:
                agents.require_history(d, resume=True)
                initial = run_settings.pin(d, self.settings_file, ROOT)
            except RuntimeError as error:
                return {"error": str(error)}
            except (OSError, ValueError):
                return {"error": "The report settings could not be loaded or saved."}
            if self._running_pid(d, runner.read_status(d)) is not None:
                return {"id": name}
            now = time.time()  # the reservation is written before the process exists; the process owns it after
            runner.write_status(d, {"ticker": ticker, "started": now, "beat": now, "state": "starting"})
            # Windows: no console window, and its own process group so Cancel can stop it and its agents
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                with (d / "app.stderr.log").open("ab") as err:
                    self._procs[name] = subprocess.Popen(  # noqa: S603  (a fixed command; the ticker was checked above)
                        [self.python, "-m", "metis_lite.runner", ticker, str(d)], cwd=ROOT, env=dict(os.environ, EDGAR_CONTACT=initial["edgar_contact"], PYTHONIOENCODING="utf-8"),
                        stdin=subprocess.DEVNULL, stdout=err, stderr=err, creationflags=flags,
                        start_new_session=os.name != "nt",
                    )  # fmt: skip
            except OSError:
                self._settle(d, "The report process could not start. Press Resume to try again.")
        return {"id": name}

    def resume(self, d: Path) -> dict[str, Any]:
        """Resume the report in the given directory and return its run ID or an error."""
        company = _json(d / "company.json", {}) or {}
        ticker = company.get("ticker") or d.name[:-11]
        return self.start(ticker, d.name)

    def cancel(self, d: Path, expected: list[Any] | None = None) -> dict[str, Any]:
        """Stop the matching report process in the given directory and return its run ID or an error."""
        cancelled = "Cancelled. Press Resume to carry on from where it stopped."
        with self._start_lock:
            status = runner.read_status(d)
            if expected is not None and expected != _attempt(status):
                return {"error": "The run changed. Review its current status and try again."}
            pid = self._running_pid(d, status)
            if pid is None:
                self._settle(d, cancelled)
                return {"id": d.name}
            if not pid:
                return {"error": "This report was started outside this window, from the command line. Stop it there."}
            if _attempt(runner.read_status(d)) != _attempt(status):
                return {"error": "The run changed. Review its current status and try again."}
            problem = kill_tree(pid)
            if not self._settle(d, cancelled, wait=15):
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
                return self.resume(d) if current["state"] == "stopped" else {"id": d.name}
            if not current["can_cancel"]:
                return {"error": "This run is no longer available to cancel."}
            return self.cancel(d, current["revision"][1:])


def nice_name(title: str) -> str:
    """Turn an SEC company name into a display name with conventional capitalization."""
    title = re.sub(r"\s*/[A-Z]{2,}/?$", "", title.strip())
    if title != title.upper():
        return title
    small = {"OF", "AND", "THE", "FOR"}

    def word(m: re.Match[str]) -> str:
        """Convert the matched name word to its display capitalization."""
        w = m.group(0)
        return w.lower() if w in small and m.start() else w.capitalize()

    return re.sub(r"[A-Z][A-Z']*", word, title)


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
        self.send_header("Cache-Control", "no-store")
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
                return self._send(200, page, STATIC["index.html"])
            case False, ["static", name] if name in STATIC:
                return self._send(200, (WEB / name).read_bytes(), STATIC[name])
            case False, ["api", "ping"]:
                return self._json_out({"app": "metis-lite"})
            case False, ["api", "settings"]:
                return self._json_out(app.settings_view())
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
            case False, ["runs", name, filename] if directory := app.run_dir(name):
                integrity, report = pipeline.publication(directory)
                if report and report.name == filename:
                    with contextlib.suppress(FileNotFoundError):
                        payload = report.read_bytes()
                        if pipeline.publication(directory) == (integrity, report):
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
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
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
