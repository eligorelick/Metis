"""An update on disk while the app is open: the page keeps matching its server, and the next launch replaces it."""

from __future__ import annotations

import contextlib
import json
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from playwright import sync_api

from metis_lite import app as app_mod

OLD = "import sys; from metis_lite import app; app.BUILD = 'old'; sys.exit(app.main(sys.argv[1:]))"


def get(port: int, path: str) -> bytes:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as reply:
        return bytes(reply.read())


def build(port: int) -> str:
    """The build that answers on a port, or an empty string while none does."""
    with contextlib.suppress(OSError):
        return str(json.loads(get(port, "/api/ping")).get("build", "none"))
    return ""


def wait_for(port: int, expected: str) -> None:
    deadline = time.monotonic() + 30
    while build(port) != expected:
        assert time.monotonic() < deadline, f"{port} answers {build(port)!r}, not {expected!r}"
        time.sleep(0.05)


@pytest.fixture
def port() -> int:
    """A free local port whose successor is free too, below the range that outgoing connections are given."""
    for number in random.sample(range(20_000, 32_000), 50):
        with contextlib.suppress(OSError), socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", number))
            second.bind(("127.0.0.1", number + 1))
            return number
    pytest.fail("No two free ports in a row.")


@pytest.fixture
def launch() -> Iterator[Any]:
    """Start the app as its own process, as the launcher does, and stop whatever is left at the end."""
    started = []

    def start(port: int, *command: str) -> subprocess.Popen[bytes]:
        args = [sys.executable, *(command or ("-m", "metis_lite.app")), str(port), "--no-browser"]
        started.append(subprocess.Popen(args, cwd=app_mod.ROOT))
        return started[-1]

    yield start
    for proc in started:
        proc.kill()
        proc.wait()


@contextlib.contextmanager
def serving(server: HTTPServer) -> Iterator[int]:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_a_running_app_keeps_the_page_it_started_with(tmp_path, monkeypatch):
    before = {name: (app_mod.WEB / name).read_bytes() for name in ("app.js", "app.css")}
    with serving(app_mod.make_server(app_mod.App(tmp_path, tmp_path / "settings.json"), 0)) as port:
        index = get(port, "/")
        for name in app_mod.STATIC:
            (tmp_path / name).write_bytes(b"from a newer version")
        monkeypatch.setattr(app_mod, "WEB", tmp_path)
        assert {name: get(port, f"/static/{name}") for name in before} == before
        assert get(port, "/") == index and b"<!doctype html>" in index


def test_launching_after_an_update_replaces_the_running_app(port, launch):
    old = launch(port, "-c", OLD)
    wait_for(port, "old")
    new = launch(port)
    wait_for(port, app_mod.BUILD)
    assert old.wait(20) == 0
    assert new.poll() is None
    assert launch(port).wait(30) == 0  # the same version only shows the window again
    assert new.poll() is None and build(port) == app_mod.BUILD


@pytest.mark.parametrize("updated", [False, True])
def test_launches_at_the_same_moment_leave_one_app(port, launch, updated):
    if updated:
        launch(port, "-c", OLD)
        wait_for(port, "old")
    launches = [launch(port) for _ in range(4)]
    deadline = time.monotonic() + 30
    while len(running := [proc for proc in launches if proc.poll() is None]) > 1:
        assert time.monotonic() < deadline, f"{len(running)} copies are still running"
        time.sleep(0.1)
    wait_for(port, app_mod.BUILD)
    assert len(running) == 1 and {proc.returncode for proc in launches if proc not in running} == {0}
    assert build(port + 1) == ""


def test_a_copy_that_is_slow_to_answer_is_not_taken_for_another_program(port, launch, tmp_path):
    first = app_mod.make_server(app_mod.App(tmp_path, tmp_path / "settings.json"), port)
    second = launch(port)
    time.sleep(6)  # the first copy has the address but does not answer yet, as on a busy computer
    with serving(first):
        assert second.wait(20) == 0
        assert build(port) == app_mod.BUILD and build(port + 1) == ""


def test_another_program_on_the_address_moves_the_app_to_the_next(port, launch):
    class Other(BaseHTTPRequestHandler):
        """A program that is not Metis."""

        def log_message(self, *_: Any) -> None:
            return

    with serving(HTTPServer(("127.0.0.1", port), Other)):
        launch(port)
        wait_for(port + 1, app_mod.BUILD)


def test_every_launch_opens_the_window_at_the_address_in_use(port, launch, tmp_path):
    # A file for each launch: Windows can lose a line when two programs add to one file at the same moment.
    show = f"app.webbrowser.open = lambda url: open({str(tmp_path / 'opened')!r} + str(os.getpid()), 'w').write(url)"
    command = f"import os, sys; from metis_lite import app; {show}; sys.exit(app.main(sys.argv[1:2]))"
    with serving(HTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)):  # another program has the first address
        first = launch(port, "-c", command)
        wait_for(port + 1, app_mod.BUILD)
        assert launch(port, "-c", command).wait(30) == 0 and first.poll() is None
        expected, opened, deadline = [f"http://127.0.0.1:{port + 1}/"] * 2, [""], time.monotonic() + 30
        while opened != expected:  # the first launch opens its window a moment after it answers
            assert time.monotonic() < deadline, opened
            time.sleep(0.1)
            opened = [page.read_text() for page in tmp_path.glob("opened*")]


def test_an_app_too_old_to_be_replaced_is_left_alone(port, launch):
    class Before(BaseHTTPRequestHandler):
        """The app as it was before it could be asked to quit."""

        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/api/ping" else 404)
            self.end_headers()
            self.wfile.write(b'{"app": "metis-lite"}' if self.path == "/api/ping" else b"Not found")

        do_POST = do_GET

        def log_message(self, *_: Any) -> None:
            return

    with serving(HTTPServer(("127.0.0.1", port), Before)):
        new = launch(port)
        wait_for(port + 1, app_mod.BUILD)
        assert new.poll() is None and build(port) == "none"


def test_only_a_launch_that_saw_this_version_can_ask_it_to_quit(tmp_path):
    this, other = (json.dumps({"build": value}).encode() for value in (app_mod.BUILD, "another version"))
    with serving(app_mod.make_server(app_mod.App(tmp_path, tmp_path / "settings.json"), 0)) as port:
        for body, headers in (
            (None, {"X-Metis": "1"}),
            (this, {}),
            (this, {"X-Metis": "1", "Host": "evil.example"}),
            (other, {"X-Metis": "1"}),
        ):
            request = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", body, headers)
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(request, timeout=5)
        assert build(port) == app_mod.BUILD


@pytest.fixture
def app(tmp_path) -> app_mod.App:
    return app_mod.App(tmp_path / "runs", tmp_path / "settings.json")


@pytest.fixture
def page() -> Iterator[Any]:
    with sync_api.sync_playwright() as p:
        tab = p.chromium.launch().new_page()
        tab.set_default_timeout(10_000)
        tab.errors = []
        tab.on("pageerror", lambda error: tab.errors.append(str(error)))
        yield tab


def update(monkeypatch) -> None:
    """Make the server answer as another version, page included."""
    index = app_mod.PAGES["index.html"].replace(app_mod.BUILD.encode(), b"newer")
    monkeypatch.setitem(app_mod.PAGES, "index.html", index)
    monkeypatch.setattr(app_mod, "BUILD", "newer")


def test_an_open_page_reloads_when_a_newer_app_answers(app, page, monkeypatch):
    with serving(app_mod.make_server(app, 0)) as port:
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_load_state("networkidle")
        page.evaluate("window.opened = 'before'")
        update(monkeypatch)
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_function("window.opened === undefined")
        page.wait_for_load_state("networkidle")
        page.evaluate("window.opened = 'after'")
        page.evaluate("location.hash = '#/'")
        page.wait_for_load_state("networkidle")
        assert page.evaluate("window.opened") == "after"  # the reloaded page belongs to the newer app


def test_a_page_whose_first_answer_is_from_a_newer_app_reloads(app, page, monkeypatch):
    pages = []
    page.on("request", lambda request: request.is_navigation_request() and pages.append(request.url))
    with serving(app_mod.make_server(app, 0)) as port:
        replace = lambda route: (update(monkeypatch) if app_mod.BUILD != "newer" else None, route.continue_())  # noqa: E731
        page.route("**/api/**", replace)  # the app is replaced after the page arrives and before it asks anything
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("document.documentElement.dataset.build === 'newer'")
        page.wait_for_load_state("networkidle")
        assert len(pages) == 2  # the page as first opened, then once more from the newer app


def test_a_rejected_save_after_an_update_keeps_the_edits_and_says_why(app, page, monkeypatch):
    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: {"state": "disconnected", "models": {}})
    monkeypatch.setattr(app_mod.claude_transport, "models", lambda: ["claude-opus-9-1", "claude-opus-5-5"])
    monkeypatch.setattr(app_mod.run_settings, "sign_in", lambda _: "Signed in")
    with serving(app_mod.make_server(app, 0)) as port:
        page.goto(f"http://127.0.0.1:{port}/#/settings")
        page.wait_for_function("document.querySelector('[name=writing-model] option[value=claude-opus-9-1]')")
        page.wait_for_load_state("networkidle")
        update(monkeypatch)
        page.select_option("[name=writing-model]", "claude-opus-9-1")
        page.fill("[name=email]", "someone@example.com")  # without a name
        page.get_by_role("button", name="Save settings").click()
        sync_api.expect(page.get_by_text("Type your name and a full email address")).to_be_visible()
        assert page.input_value("[name=writing-model]") == "claude-opus-9-1"
        page.fill("[name=name]", "Someone")
        page.get_by_role("button", name="Save settings").click()
        page.wait_for_function("document.documentElement.dataset.build === 'newer'")
        page.wait_for_function("document.querySelector('[name=writing-model]')?.value === 'claude-opus-9-1'")
    assert app.settings()["report"]["writing"]["model"] == "claude-opus-9-1"


def test_settings_on_an_app_too_old_for_its_page_says_what_to_do(app, page, monkeypatch):
    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: {"state": "disconnected", "models": {}})
    monkeypatch.setattr(app_mod.claude_transport, "models", lambda: ["claude-opus-9-1"])
    monkeypatch.setattr(app_mod.run_settings, "sign_in", lambda _: "Signed in")
    before = (app_mod.WEB / "index.html").read_bytes()  # an old server reads the new files and adds nothing to them
    send = app_mod.Handler.send_header
    view = {"report": {}, "models": {"claude": [], "codex": []}, "sign_in": {"claude": "Signed in"}}
    with serving(app_mod.make_server(app, 0)) as port:
        with monkeypatch.context() as old:
            old.setitem(app_mod.PAGES, "index.html", before)
            old.setattr(app_mod.Handler, "send_header", lambda h, k, v: k == "X-Metis-Build" or send(h, k, v))
            old.setattr(app, "settings_view", lambda: view)
            page.goto(f"http://127.0.0.1:{port}/#/settings")
            sync_api.expect(page.get_by_text("An older version of Métis is still running")).to_be_visible()
        page.get_by_role("button", name="Try again").click()  # by now the new app has taken the address
        page.wait_for_function("document.querySelector('[name=writing-model] option[value=claude-opus-9-1]')")
    assert page.errors == []


def test_replacing_the_app_waits_for_a_report_that_is_being_started(app):
    server = app_mod.make_server(app, 0)
    with serving(server) as port, app._start_lock:  # held while a start checks the sign-in
        body = json.dumps({"build": app_mod.BUILD}).encode()
        asking = threading.Thread(target=app_mod.ask, args=(port, "quit", body))
        asking.start()
        time.sleep(1)
        assert build(port) == app_mod.BUILD


def test_an_updated_app_must_be_opened_again_before_it_starts_a_report(app, monkeypatch):
    monkeypatch.setattr(app_mod.run_settings, "pin", lambda *_: pytest.fail("The report was started."))
    monkeypatch.setattr(app_mod, "BUILD", "before the update")
    assert "Open it again" in app.start("EXM")["error"]
    assert not app.runs_root.exists()


def test_only_the_files_of_the_app_make_a_version(tmp_path, monkeypatch):
    (tmp_path / "web").mkdir()
    (tmp_path / "prompts").mkdir()
    (tmp_path / "app.py").write_text("1", encoding="utf-8")
    monkeypatch.setattr(app_mod, "WEB", tmp_path / "web")
    seen = {app_mod._build()}
    for stray in (
        "web/desktop.ini",
        "web/Thumbs.db",
        ".DS_Store",
        "app.cpython-312.pyc",
        "app.pyc.140",
        "app.py~",
        "CLAUDE.md",
        "web/a.json",
    ):
        (tmp_path / stray).write_text("stray", encoding="utf-8")
        assert app_mod._build() in seen
    for changed in ("app.py", "web/app.js", "report_labels.json", "prompts/write-report.md", "web/index.html"):
        (tmp_path / changed).write_text("changed", encoding="utf-8")
        assert app_mod._build() not in seen
        seen.add(app_mod._build())


def test_a_sign_in_in_progress_survives_a_failed_check(app, page, monkeypatch):
    states = iter(["pending", None, "connected"])
    monkeypatch.setattr(app_mod.claude_transport, "models", list)
    monkeypatch.setattr(app_mod.run_settings, "sign_in", lambda _: "Signed in")

    def answer(route: Any) -> None:
        state = next(states, "connected")
        headers = {"X-Metis-Build": app_mod.BUILD}
        route.fulfill(json={"state": state, "models": {}}, headers=headers) if state else route.abort()

    page.route("**/api/connections/codex", answer)
    with serving(app_mod.make_server(app, 0)) as port:
        page.goto(f"http://127.0.0.1:{port}/#/settings")
        for text in ("Waiting for ChatGPT sign-in…", "The connection status is unavailable.", "Connected"):
            sync_api.expect(page.locator("#codex-state")).to_have_text(text)


def test_a_failed_connection_check_does_not_stay_at_checking(app, page, monkeypatch):
    plan = {
        role: {"provider": "codex", "model": "gpt-6.3-astra", "effort": "high"}
        for role in ("research", "writing", "checking")
    }
    app.settings_file.write_text(json.dumps({"report": plan}), encoding="utf-8")
    monkeypatch.setattr(app_mod.claude_transport, "models", list)
    monkeypatch.setattr(app_mod.run_settings, "sign_in", lambda _: "Signed in")
    page.route("**/api/connections/codex", lambda route: route.abort())
    with serving(app_mod.make_server(app, 0)) as port:
        page.goto(f"http://127.0.0.1:{port}/#/settings")
        sync_api.expect(page.locator("#codex-state")).to_have_text("The connection status is unavailable.")
        sync_api.expect(page.get_by_text("Checking connected Codex models")).to_have_count(0)
        assert page.input_value("[name=research-model]") == "gpt-6.3-astra"
        sync_api.expect(page.get_by_role("button", name="Continue with ChatGPT")).to_be_enabled()


def test_public_name_is_consistent_in_the_local_interface():
    for file in ("index.html", "app.js", "icon.svg"):
        page = app_mod.PAGES[file].decode()
        assert "Métis" in page and "Metis Lite" not in page
    assert b'class="lite"' not in app_mod.PAGES["index.html"]
