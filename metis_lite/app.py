"""The interface: a small local web app served by this program. `python -m metis_lite.app` starts it and opens it
in the browser. Only this PC can reach it (127.0.0.1).

It starts the same pipeline as the command line (through metis_lite.runner) and reads the files each run
already saves. It holds no research logic of its own."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import runlock, runner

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


class App:
    """What the interface knows: where runs live, where settings live, and how to start a run."""

    def __init__(self, runs_root: Path, settings_file: Path, python: str | None = None) -> None:
        self.runs_root = runs_root
        self.settings_file = settings_file
        self.python = python or console_python()
        self._cache: dict[Path, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._start_lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen[bytes]] = {}

    # settings and setup ------------------------------------------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        try:
            return dict(json.loads(self.settings_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}

    def save_contact(self, name: str, email: str) -> str:
        name, email = name.strip(), email.strip()
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return "Type your name and a full email address, such as jane@example.com."
        data = {**self.settings(), "edgar_contact": f"{name} {email}"}
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings_file.write_text(json.dumps(data, indent=1), encoding="utf-8")
        return ""

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        contact = self.settings().get("edgar_contact")
        if contact:
            env["EDGAR_CONTACT"] = contact
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def setup(self) -> list[dict[str, str]]:
        """What is missing before a report can be made, in plain words, with how to fix it."""
        problems = []
        home = Path.home()
        if not shutil.which("claude"):
            problems.append({"id": "claude", "title": "Claude Code is not installed on this PC",
                             "fix": "The research agents and the writer run in Claude Code. Install it from "
                                    "claude.com/claude-code, open it once and sign in with your Claude account."})  # fmt: skip
        elif not (home / ".claude" / ".credentials.json").exists() and not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
            problems.append({"id": "claude", "title": "Claude Code is not signed in",
                             "fix": "Open Claude Code once and sign in with your Claude account. Then press "
                                    "Check again."})  # fmt: skip
        codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
        if not shutil.which("codex"):
            problems.append({"id": "codex", "title": "Codex is not installed on this PC",
                             "fix": "The independent checker is ChatGPT, reached through Codex. Install Codex "
                                    "from openai.com/codex, open it once and choose Sign in with ChatGPT."})  # fmt: skip
        elif not (codex_home / "auth.json").exists():
            problems.append({"id": "codex", "title": "Codex is not signed in to ChatGPT",
                             "fix": "Open Codex once and choose Sign in with ChatGPT. Then press Check again."})  # fmt: skip
        from .sec import edgar_contact

        try:
            with _env(self.env()):
                edgar_contact()
        except RuntimeError:
            problems.append({"id": "contact", "title": "The SEC needs a contact name and email",
                             "fix": "The SEC asks every program that downloads filings to say who is asking. "
                                    "Type your name and email below. They are sent only to sec.gov."})  # fmt: skip
        return problems

    # finding a company ---------------------------------------------------------------------------------------------
    def resolve(self, query: str) -> dict[str, Any]:
        """Companies matching a ticker or a name, from the SEC's list of listed companies."""
        from .sec import SecClient

        q = query.strip()
        if not q:
            return {"matches": []}
        try:
            with _env(self.env()):
                client = SecClient(ROOT / "cache" / "sec", log=lambda *_: None)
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
        if not RUN_RE.match(name):
            return None
        path = self.runs_root / name
        return path if path.is_dir() else None

    def runs(self) -> list[dict[str, Any]]:
        if not self.runs_root.exists():
            return []
        out = [self.summary(p) for p in self.runs_root.iterdir() if p.is_dir() and RUN_RE.match(p.name)]
        running = [r for r in out if r["state"] == "running"]
        rest = sorted(
            (r for r in out if r["state"] != "running"), key=lambda r: (r["date"], r["updated"]), reverse=True
        )
        return running + rest

    def _json(self, path: Path, default: Any = None) -> Any:
        """A saved JSON file, re-read only when it changes (claims files are large)."""
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return default
        with self._lock:
            hit = self._cache.get(path)
            if hit and hit[0] == mtime:
                return hit[1]["v"]
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        with self._lock:
            self._cache[path] = (mtime, {"v": value})
        return value

    def _alive(self, d: Path, status: dict[str, Any]) -> bool:
        """Running: a live process holds the folder's lock (however it was started), or the interface started one
        moments ago and it is still loading."""
        if runlock.held(d):
            return True
        if status.get("state") != "starting":
            return False
        proc = self._procs.get(d.name)
        young = time.time() - float(status.get("started", 0)) < runner.STARTING_SECONDS
        return young and (proc is None or proc.poll() is None)

    def _settle(self, d: Path, error: str) -> None:
        """A run that ended without saying so (cancelled, killed, the PC shut down): record that it stopped and
        keep the time it had spent. Done while holding the folder's lock, so no live run is ever touched."""
        lock = runlock.RunLock(d)
        if not lock.acquire():
            return
        try:
            status = runner.read_status(d)
            if status.get("state") not in ("running", "starting"):
                return
            started, beat = float(status.get("started", 0)), float(status.get("beat", 0))
            if status.get("state") == "running" and beat > started:  # the pipeline never got to add this attempt
                try:
                    state = dict(json.loads((d / "state.json").read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    state = {"wall_seconds": 0.0, "failures": {}}
                state["wall_seconds"] = float(state.get("wall_seconds", 0.0)) + beat - started
                tmp = d / "state.app.tmp"
                tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
                os.replace(tmp, d / "state.json")
            status.update(state="stopped", error=error, ended=time.time())
            runner.write_status(d, status)
        finally:
            lock.release()

    def summary(self, d: Path) -> dict[str, Any]:
        company = self._json(d / "company.json", {}) or {}
        status = runner.read_status(d)
        alive = self._alive(d, status)
        if not alive and status.get("state") in ("running", "starting"):
            with self._start_lock:  # not while a start or a cancel is half way
                if not self._alive(d, runner.read_status(d)):
                    self._settle(
                        d, "The program was closed while this report was being made. Press Resume to carry on."
                    )
        date, ticker = d.name[-10:], d.name[:-11]
        claims = self._json(d / "claims.json", []) or []
        kept = sum(1 for c in claims if c.get("status") == "kept")
        report = next(iter(sorted(d.glob("*-report.html"))), None)
        accept = self._json(d / "acceptance.json")
        if alive:
            state = "running"
        elif isinstance(accept, dict) and report:
            state = "finished"
        else:
            state = "stopped"
        updated = max((p.stat().st_mtime for p in (d / "app_run.json", d / "usage.json", d / "acceptance.json")
                       if p.exists()), default=d.stat().st_mtime)  # fmt: skip
        return {"id": d.name, "ticker": company.get("ticker", ticker), "name": nice_name(company.get("name", ticker)),
                "date": date, "state": state, "claims": len(claims), "kept": kept,
                "checks_passed": bool(accept) and all(accept.values()) if isinstance(accept, dict) else False,
                "report": f"/runs/{d.name}/{report.name}" if report and state == "finished" else "",
                "updated": updated}  # fmt: skip

    def detail(self, d: Path) -> dict[str, Any]:
        """Everything the progress screen shows, read from the run's own files."""
        base = self.summary(d)
        status = runner.read_status(d)
        running = base["state"] == "running"
        log = _current_log(d)
        usage = self._json(d / "usage.json", []) or []
        state = self._json(d / "state.json", {}) or {}
        elapsed = float(state.get("wall_seconds", 0.0))
        if running and status.get("state") in ("running", "starting"):  # this attempt is not in the saved total yet
            elapsed += max(0.0, time.time() - float(status.get("started", time.time())))
        current = -1
        for i, (marker, _, _) in enumerate(STEPS):
            if any(line.startswith(marker) for line in log):
                current = i
        if current < 0 and base["state"] != "finished":  # started from the command line: go by the files it saved
            done = [(d / f).exists() for _, _, f in STEPS]
            current = done.index(False) if False in done else len(STEPS) - 1
        steps = []
        for i, (_, words, _) in enumerate(STEPS):
            if base["state"] == "finished" or i < current:
                st = "done"
            elif i == current:  # the latest step it reached is where it is, or where it stopped
                st = "active" if running else "stopped"
            else:
                st = "waiting"
            steps.append({"label": words, "state": st})
        agents = []
        for name, label in AGENTS:
            saved = self._json(d / "agents" / f"{name}.json")
            started = any(f"research agent '{name}'" in line for line in log)
            ended = [line for line in log if line.strip().startswith(f"{name}:")]
            failed = bool(ended) and not ended[-1].rstrip().endswith("ok")
            cost = sum(u.get("cost_usd", 0) for u in usage if u.get("name") in (name, f"{name}-more"))
            again = (any(f"'{name}' stopped after" in line for line in log)  # sent back for a second pass
                     and not any(line.strip().startswith(f"{name}-more:") for line in log))  # fmt: skip
            if isinstance(saved, dict) and saved.get("failed"):  # failed twice and was left out
                st = "failed"
            elif saved is not None and running and again:
                st = "running"
            elif saved is not None:
                st = "done"
            elif running and started:  # a failed first try is tried again
                st = "running"
            else:
                st = "failed" if failed else "waiting"
            agents.append({"name": label, "state": st, "cost": round(cost, 2)})
        claims = self._json(d / "claims.json", None)
        if claims is not None:
            found, kept, checked = len(claims), sum(c.get("status") == "kept" for c in claims), True
        else:
            found, kept, checked = 0, 0, False
            for name, _ in AGENTS:
                out = self._json(d / "agents" / f"{name}.json", {}) or {}
                found += len(out.get("claims", [])) + len(out.get("figures", []))
        activity = [_plain(line) for line in log if _plain(line)][-6:]
        own = status.get("state") in ("running", "starting") or not running  # False: started outside this window
        return {**base, "steps": steps, "agents": agents, "found": found, "kept": kept, "checked": checked,
                "elapsed": round(elapsed), "cost": round(sum(u.get("cost_usd", 0) for u in usage), 2),
                "activity": activity, "can_cancel": running and own,
                "error": status.get("error", "") if not running else ""}  # fmt: skip

    # starting and stopping -----------------------------------------------------------------------------------------
    def start(self, ticker: str, run_name: str | None = None) -> dict[str, Any]:
        ticker = ticker.strip().upper()
        if not TICKER_RE.match(ticker):
            return {"error": "That does not look like a ticker. Pick a company from the list."}
        if self.setup():
            return {"error": "Something needed is missing. Fix the items at the top of the home screen first."}
        name = run_name or f"{ticker}-{time.strftime('%Y-%m-%d')}"
        d = self.runs_root / name
        with self._start_lock:  # one start at a time: two clicks or two tabs never start two runs
            if self._alive(d, runner.read_status(d)):
                return {"id": name}  # already running: just show it
            d.mkdir(parents=True, exist_ok=True)
            now = time.time()  # the reservation is written before the process exists; the process owns it after
            runner.write_status(d, {"ticker": ticker, "started": now, "beat": now, "state": "starting"})
            # Windows: no console window, and its own process group so Cancel can stop it and its agents
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            with (d / "app.stderr.log").open("ab") as err:
                self._procs[name] = subprocess.Popen(  # noqa: S603  (a fixed command; the ticker was checked above)
                    [self.python, "-m", "metis_lite.runner", ticker, str(d)], cwd=ROOT, env=self.env(),
                    stdin=subprocess.DEVNULL, stdout=err, stderr=err, creationflags=flags,
                    start_new_session=os.name != "nt",
                )  # fmt: skip
        return {"id": name}

    def resume(self, d: Path) -> dict[str, Any]:
        company = self._json(d / "company.json", {}) or {}
        ticker = company.get("ticker") or d.name[:-11]
        return self.start(ticker, d.name)

    def cancel(self, d: Path) -> dict[str, Any]:
        cancelled = "Cancelled. Press Resume to carry on from where it stopped."
        with self._start_lock:
            status = runner.read_status(d)
            if not self._alive(d, status):
                self._settle(d, cancelled)
                return {"id": d.name}
            proc = self._procs.get(d.name)
            fresh = time.time() - float(status.get("beat", 0)) < 30
            if proc is not None and proc.poll() is None:
                pid = proc.pid
            elif status.get("state") == "running" and fresh:  # started by an earlier window of this program
                pid = int(status.get("pid", 0))
            else:
                pid = 0
            if not pid:
                return {"error": "This report was started outside this window, from the command line. Stop it there."}
            problem = kill_tree(pid)
            deadline = time.time() + 15
            while runlock.held(d) and time.time() < deadline:  # the lock goes when the process has really gone
                time.sleep(0.2)
            if runlock.held(d):
                return {
                    "error": "The report could not be stopped" + (f" ({problem})" if problem else "") + ". Try again."
                }
            self._settle(d, cancelled)
        return {"id": d.name}


def nice_name(title: str) -> str:
    """The SEC's list writes many names in capitals with suffixes such as /NEW; show them as people write them."""
    title = re.sub(r"\s*/[A-Z]{2,}/?$", "", title.strip())
    if title != title.upper():
        return title
    small = {"OF", "AND", "THE", "FOR"}

    def word(m: re.Match[str]) -> str:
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
    """python.exe rather than pythonw.exe, so the agents it starts share one hidden console."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


@contextlib.contextmanager
def _env(env: dict[str, str]) -> Any:
    old = os.environ.get("EDGAR_CONTACT")
    if "EDGAR_CONTACT" in env:
        os.environ["EDGAR_CONTACT"] = env["EDGAR_CONTACT"]
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("EDGAR_CONTACT", None)
        else:
            os.environ["EDGAR_CONTACT"] = old


def _current_log(d: Path) -> list[str]:
    """The progress lines of the latest start of this run."""
    try:
        lines = (d / "app.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    starts = [i for i, line in enumerate(lines) if line.startswith("--- started")]
    return lines[starts[-1] + 1 :] if starts else lines


PLAIN = [
    (re.compile(r"^Step 1: "), "Downloading filings from the SEC"),
    (re.compile(r"^Step 1b"), "Downloading the two earlier annual reports and last year's results"),
    (re.compile(r"^Step 1c"), "Reading the financial data the company filed with the SEC in structured form"),
    (re.compile(r"^Step 2: "), "Research agents started"),
    (re.compile(r"^Step 2b"), "Downloading rivals' annual reports"),
    (re.compile(r"^\s+'(\w+)' stopped after"), r"The \1 agent stopped early and was sent back to finish its research"),
    (re.compile(r"^Step 3: "), "Checking claims against their sources"),
    (re.compile(r"^Step 3b: (\d+)"), r"\1 rejected claims went back to their agents once"),
    (re.compile(r"^Step 4"), "Calculating"),
    (
        re.compile(r"^\s+SEC structured data: (\d+) of (\d+) quoted figures confirmed, (\d+) figures added"),
        r"\1 of \2 quoted figures confirmed against the SEC's structured data, \3 more read from it",
    ),
    (re.compile(r"^Step 5: "), "The writer started"),
    (re.compile(r"^Step 5b"), "The checker is reading every sentence"),
    (re.compile(r"^\s+passage check: (\d+) of (\d+)"), r"\1 of \2 passages found word for word in their sources"),
    (re.compile(r"^\s+checker: (\d+) kept, (\d+) dropped"), r"\1 claims kept, \2 dropped"),
    (re.compile(r"^\s+sentences: (\d+) checked, (\d+) marked"), r"\1 sentences read, \2 sent back for one rewrite"),
    (re.compile(r"^Report: "), "The report is ready"),
    (re.compile(r".*Run the same command again.*"), "The run paused part way"),
]


def _plain(line: str) -> str:
    for pat, words in PLAIN:
        m = pat.match(line)
        if m:
            return m.expand(words)
    return ""


class Handler(BaseHTTPRequestHandler):
    app: App
    port: int

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet: nothing to show the user here
        return

    def _host_ok(self) -> bool:  # refuse pages from other sites that point at this port
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json_out(self, data: Any, code: int = 200) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._send(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain")
        url = urllib.parse.urlparse(self.path)
        path, query = url.path, urllib.parse.parse_qs(url.query)
        app = self.app
        if path == "/" or path == "/index.html":
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/") :])
        if path == "/api/ping":
            return self._json_out({"app": "metis-lite"})
        if path == "/api/setup":
            return self._json_out({"problems": app.setup()})
        if path == "/api/runs":
            return self._json_out({"runs": app.runs()})
        if path == "/api/resolve":
            return self._json_out(app.resolve(query.get("q", [""])[0]))
        m = re.fullmatch(r"/api/runs/([^/]+)", path)
        if m:
            d = app.run_dir(m.group(1))
            return self._json_out(app.detail(d)) if d else self._json_out({"error": "No such report."}, 404)
        m = re.fullmatch(r"/runs/([^/]+)/([^/]+)", path)
        if m:
            d = app.run_dir(m.group(1))
            # only a report the folder itself lists is served: the name is compared, never joined to a path
            f = next((x for x in d.glob("*-report.html") if x.name == m.group(2) and x.is_file()), None) if d else None
            if f:
                return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
        return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        # A custom header and a JSON body: a page from another site cannot send this without the browser asking
        # first, and this server never says yes.
        if not self._host_ok() or self.headers.get("X-Metis") != "1":
            return self._send(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain")
        try:
            size = min(int(self.headers.get("Content-Length") or 0), 10_000)
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            body = {}
        app, path = self.app, urllib.parse.urlparse(self.path).path
        if path == "/api/start":
            return self._json_out(app.start(str(body.get("ticker", ""))))
        if path == "/api/contact":
            err = app.save_contact(str(body.get("name", "")), str(body.get("email", "")))
            return self._json_out({"error": err, "problems": app.setup()})
        m = re.fullmatch(r"/api/runs/([^/]+)/(resume|cancel)", path)
        if m:
            d = app.run_dir(m.group(1))
            if not d:
                return self._json_out({"error": "No such report."}, 404)
            return self._json_out(app.resume(d) if m.group(2) == "resume" else app.cancel(d))
        return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")

    def _static(self, name: str) -> None:
        if name not in STATIC:
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")
        self._send(200, (WEB / name).read_bytes(), STATIC[name])


def make_server(app: App, port: int = PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app, "port": port})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def already_running(port: int) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return bool(json.loads(r.read()).get("app") == "metis-lite")
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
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
