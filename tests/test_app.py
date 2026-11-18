"""The interface, driven in a real browser against saved runs: home, opening a report, clicking a sentence, the PDF
button, a stopped run showing Resume, a running one showing Cancel, and the setup notice. No AI call is made."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright import sync_api

from metis_lite import app as app_mod
from metis_lite import pipeline, runlock, runner, verify, writer

FILING = (
    "Item 8. Financial Statements\n(In millions, except per share data) | 2025 | 2024\n"
    "Total revenue | 1,200 | 1,000\nOperating income | 300 | 240\n"
    "The company sells widgets to retailers in North America and Europe.\n"
)


def finished_run(d: Path) -> None:
    """A small finished report, made by the real layout step from saved files."""
    (d / "sources" / "sec").mkdir(parents=True)
    (d / "agents").mkdir()
    (d / "sources" / "sec" / "10-K_item-8.txt").write_text(FILING, encoding="utf-8")
    (d / "sources" / "sec_index.json").write_text(json.dumps([{
        "id": "sources/sec/10-K_item-8.txt", "kind": "sec", "title": "Annual report: Item 8",
        "url": "https://sec.gov/x", "chars": len(FILING)}]), encoding="utf-8")  # fmt: skip
    claims = [{"id": "c1", "question": "G01.03", "text": "The company sells widgets to retailers.",
               "source": "sources/sec/10-K_item-8.txt", "passage": "The company sells widgets to retailers in North America"}]  # fmt: skip
    (d / "agents" / "business.json").write_text(json.dumps({"claims": claims, "notes": ""}), encoding="utf-8")
    items = verify.collect(d)
    verify.code_check(items, verify.load_sources(d), d)
    for it in items:
        it["status"], it["checker"] = "kept", "gpt-6.2-sol"
    (d / "claims.json").write_text(json.dumps(items), encoding="utf-8")
    (d / "claims_for_writer.json").write_text(json.dumps(items), encoding="utf-8")
    (d / "company.json").write_text(json.dumps({"name": "EXAMPLE WIDGETS CORP", "ticker": "EXM", "as_of": "2026-11-17",
        "sic_description": "Widgets", "fiscal_year_end": "1231", "playbook": None, "exchanges": ["NYSE"]}), encoding="utf-8")  # fmt: skip
    first = {"text": "The company sells widgets to retailers.", "cites": ["business.c1"]}
    draft = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [first]}]}]}
    (d / "writer.json").write_text(json.dumps(draft), encoding="utf-8")
    review = {"complete": True, "version": pipeline.REVIEW_VERSION, "draft_sha": None, "rewrites": {},
              "verdicts": {writer.unit_key(first): {"verdict": "supported", "reason": "ok"}}}  # fmt: skip
    (d / "writer_review.json").write_text(json.dumps(review), encoding="utf-8")
    pipeline.layout(d)


def partial_run(d: Path, ticker: str, state: str, beat: float) -> None:
    """A run that stopped (or is still running) part way through research."""
    (d / "agents").mkdir(parents=True)
    (d / "sources").mkdir()
    (d / "sources" / "sec_index.json").write_text("[]", encoding="utf-8")
    (d / "company.json").write_text(
        json.dumps({"name": f"{ticker} Holdings, Inc.", "ticker": ticker}), encoding="utf-8"
    )
    (d / "agents" / "business.json").write_text(json.dumps({"claims": [{"id": "c1"}, {"id": "c2"}]}), encoding="utf-8")
    (d / "usage.json").write_text(json.dumps([{"name": "business", "cost_usd": 0.42, "ok": True}]), encoding="utf-8")
    (d / "app.log").write_text("--- started 2026-11-16 09:00:00 ---\nStep 1: downloading filings from the SEC\n"
                               "Step 2: research agents at once\n  starting research agent 'sector' on claude\n",
                               encoding="utf-8")  # fmt: skip
    runner.write_status(d, {"pid": 0, "ticker": ticker, "started": time.time() - 300, "beat": beat, "state": state,
                            "error": "Cancelled. Press Resume to carry on from where it stopped." if state == "stopped" else ""})  # fmt: skip


@pytest.fixture(scope="module")
def runs_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("runs")
    finished_run(root / "EXM-2026-11-17")
    partial_run(root / "STP-2026-11-16", "STP", "stopped", time.time() - 600)
    partial_run(root / "RUN-2026-11-17", "RUN", "running", time.time())
    lock = runlock.RunLock(root / "RUN-2026-11-17")  # what a live run holds for as long as it lives
    assert lock.acquire()
    yield root
    lock.release()


@contextlib.contextmanager
def serve(app: app_mod.App) -> Iterator[str]:
    server = app_mod.make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def app(runs_root: Path, tmp_path: Path) -> app_mod.App:
    a = app_mod.App(runs_root, tmp_path / "settings.json")
    a.setup = lambda: []  # type: ignore[method-assign]  # this PC's sign-ins are not part of these tests
    return a


def test_home_lists_every_report_and_opens_one(app: app_mod.App, browser: Any) -> None:
    with serve(app) as base:
        page = browser.new_page()
        page.goto(base + "/")
        entries = page.locator(".entry")
        entries.first.wait_for()
        assert entries.count() == 3
        assert page.locator(".entry[data-state=running]").count() == 1  # the running one comes first
        assert "Example Widgets Corp" in page.locator(".entry[data-state=finished]").inner_text()
        assert "1 of 1 claims kept" in page.locator(".entry[data-state=finished]").inner_text()
        assert "Stopped" in page.locator(".entry[data-state=stopped]").inner_text()

        page.locator(".entry[data-state=finished]").click()  # the report screen
        page.locator("#toc a").first.wait_for()
        assert "Business" in page.locator("#toc").inner_text()
        frame = page.frame_locator("#frame")
        frame.locator(".s").first.click()  # a sentence opens its source and exact passage
        panel = frame.locator(".panel.open")
        panel.wait_for()
        assert "Exact passage confirmed" in panel.inner_text()
        assert "The company sells widgets to retailers in North America" in panel.inner_text()

        inner = next(f for f in page.frames if f.url.endswith("-report.html"))
        inner.evaluate("() => { window.__printed = false; window.print = () => { window.__printed = true } }")
        page.click("#pdf")  # Save as PDF opens the print window for the report itself
        assert inner.evaluate("() => window.__printed") is True
        page.close()


def test_stopped_run_shows_resume_and_running_run_shows_cancel(app: app_mod.App, browser: Any) -> None:
    calls: list[tuple[str, str | None]] = []
    app.start = lambda ticker, run_name=None: calls.append((ticker, run_name)) or {"id": run_name}  # type: ignore[method-assign]
    with serve(app) as base:
        page = browser.new_page()
        page.goto(base + "/#/run/STP-2026-11-16")
        page.locator("#resume").wait_for()
        text = page.locator("#run").inner_text()
        assert "Why it stopped" in text and "Cancelled" in text
        assert "Claims found" in text and "$0.42" in text
        assert page.locator(".steps li[data-state=stopped]").count() == 1
        page.click("#resume")
        page.wait_for_function("() => document.getElementById('toast').textContent === 'Resumed'")
        assert calls == [("STP", "STP-2026-11-16")]

        page.goto(base + "/#/run/RUN-2026-11-17")
        page.locator("#cancel").wait_for()
        assert page.locator(".steps li[data-state=active]").count() == 1
        assert "Running" in page.locator(".agents").inner_text()  # the sector agent was started
        page.close()


def test_setup_notice_says_what_is_missing_and_saves_the_contact(
    runs_root: Path, tmp_path: Path, browser: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    (home / ".codex").mkdir()
    (home / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(app_mod.Path, "home", lambda: home)
    monkeypatch.setattr(app_mod.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.delenv("EDGAR_CONTACT", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    from metis_lite import sec

    monkeypatch.setattr(sec, "ENV_FILE", tmp_path / "missing.env")
    a = app_mod.App(runs_root, tmp_path / "settings.json")
    with serve(a) as base:
        page = browser.new_page()
        page.goto(base + "/")
        page.locator(".setup").wait_for()
        assert "The SEC needs a contact name and email" in page.locator(".setup").inner_text()
        page.fill("#contact input[name=name]", "Jane Example")
        page.fill("#contact input[name=email]", "jane@example.com")
        page.click("#contact button")
        page.wait_for_function("() => !document.querySelector('.setup')")
        page.close()
    assert (
        json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["edgar_contact"]
        == "Jane Example jane@example.com"
    )


def test_only_this_pc_and_this_page_can_drive_it(app: app_mod.App) -> None:
    with serve(app) as base:

        def status(path: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> int:
            req = urllib.request.Request(base + path, data=data, headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return int(r.status)
            except urllib.error.HTTPError as e:
                return int(e.code)

        assert status("/api/runs") == 200
        assert status("/api/runs", headers={"Host": "evil.example"}) == 403  # another site pointing at this port
        assert (
            status("/api/start", b'{"ticker": "EXM"}', {"Content-Type": "application/json"}) == 403
        )  # no custom header
        assert status("/runs/EXM-2026-11-17/../../secret.html") == 404
        assert status("/runs/EXM-2026-11-17/claims.json") == 404  # only the report page is served
        (app.runs_root / "OUT-report.html").write_text("outside", encoding="utf-8")
        assert status(r"/runs/EXM-2026-11-17/..\OUT-report.html") == 404  # Windows path separators too
        assert status("/runs/EXM-2026-11-17/EXM-report.html") == 200


def test_names() -> None:
    assert app_mod.nice_name("CULLEN/FROST BANKERS, INC.") == "Cullen/Frost Bankers, Inc."
    assert app_mod.nice_name("COSTCO WHOLESALE CORP /NEW") == "Costco Wholesale Corp"
    assert app_mod.nice_name("NIKE, Inc.") == "NIKE, Inc."


class FakeProcess:
    pid = 4242

    def poll(self) -> None:
        return None


def test_one_run_per_folder_however_it_was_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    a.setup = lambda: []  # type: ignore[method-assign]
    started: list[list[str]] = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or FakeProcess())
    assert a.start("EXM", "EXM-2026-11-17") == a.start("EXM", "EXM-2026-11-17") == {"id": "EXM-2026-11-17"}
    assert len(started) == 1  # the second click finds the first still starting
    d = tmp_path / "EXM-2026-11-17"
    assert a.summary(d)["state"] == "running" and runner.read_status(d)["state"] == "starting"

    other = tmp_path / "CLI-2026-11-17"  # a run started from the command line holds the same lock
    other.mkdir()
    lock = runlock.RunLock(other)
    assert lock.acquire() and runlock.held(other)
    assert a.summary(other)["state"] == "running"
    assert a.start("CLI", "CLI-2026-11-17") == {"id": "CLI-2026-11-17"} and len(started) == 1
    assert "outside this window" in a.cancel(other)["error"] and a.detail(other)["can_cancel"] is False
    assert not runlock.RunLock(other).acquire()  # a second process is refused
    lock.release()
    assert not runlock.held(other) and a.summary(other)["state"] == "stopped"


def test_a_run_that_died_keeps_its_time_and_shows_where_it_stopped(tmp_path: Path) -> None:
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    d = tmp_path / "DED-2026-11-17"
    partial_run(d, "DED", "running", time.time() - 3600)  # the status says running, but nothing holds the lock
    status = runner.read_status(d)
    runner.write_status(d, {**status, "started": status["beat"] - 120})
    (d / "agents" / "sector.json").write_text(json.dumps({"claims": [], "failed": True}), encoding="utf-8")
    got = a.detail(d)
    assert got["state"] == "stopped" and "closed while" in got["error"]
    assert got["elapsed"] == 120  # the two minutes it had worked are kept
    assert [s["state"] for s in got["steps"]][:3] == ["done", "stopped", "waiting"]  # the latest step in its log
    assert {x["name"]: x["state"] for x in got["agents"]}["Sector"] == "failed"  # failed twice: not shown as done
    assert a.detail(d)["elapsed"] == 120  # counted once


HOLDER = """import sys, time
from pathlib import Path
from metis_lite import runlock
lock = runlock.RunLock(Path(sys.argv[1]))
assert lock.acquire()
print("held", flush=True)
time.sleep(600)
"""


def test_cancel_really_stops_the_process_and_frees_the_folder(tmp_path: Path) -> None:
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    d = tmp_path / "LIV-2026-11-17"
    d.mkdir()
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(d)], cwd=app_mod.ROOT, stdout=subprocess.PIPE,
                            creationflags=flags, start_new_session=os.name != "nt")  # fmt: skip
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == b"held"
        now = time.time()
        runner.write_status(d, {"pid": proc.pid, "ticker": "LIV", "started": now - 90, "beat": now, "state": "running"})
        assert a.summary(d)["state"] == "running" and a.detail(d)["can_cancel"] is True
        assert a.cancel(d) == {"id": d.name}
        assert proc.wait(timeout=10) != 0 and not runlock.held(d)
        got = a.detail(d)
        assert got["state"] == "stopped" and got["error"].startswith("Cancelled") and got["elapsed"] == 90
    finally:
        proc.kill()
        proc.stdout.close() if proc.stdout else None
