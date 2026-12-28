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


def test_another_program_on_the_address_moves_the_app_to_the_next(port, launch):
    class Other(BaseHTTPRequestHandler):
        """A program that is not Metis."""

        def log_message(self, *_: Any) -> None:
            return

    with serving(HTTPServer(("127.0.0.1", port), Other)):
        launch(port)
        wait_for(port + 1, app_mod.BUILD)


def test_every_launch_opens_the_window_at_the_address_in_use(port, launch, tmp_path):
    show = f"app.webbrowser.open = lambda url: open({str(tmp_path / 'opened')!r}, 'a').write(url + ' ')"
    command = f"import sys; from metis_lite import app; {show}; sys.exit(app.main(sys.argv[1:2]))"
    with serving(HTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)):  # another program has the first address
        first = launch(port, "-c", command)
        wait_for(port + 1, app_mod.BUILD)
        assert launch(port, "-c", command).wait(30) == 0 and first.poll() is None
    assert (tmp_path / "opened").read_text() == f"http://127.0.0.1:{port + 1}/ " * 2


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


def test_an_open_page_reloads_when_a_newer_app_answers(tmp_path, monkeypatch):
    with (
        serving(app_mod.make_server(app_mod.App(tmp_path, tmp_path / "settings.json"), 0)) as port,
        sync_api.sync_playwright() as p,
    ):
        page = p.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_load_state("networkidle")
        page.evaluate("window.opened = 'before'")
        monkeypatch.setattr(app_mod, "BUILD", "newer")
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_function("window.opened === undefined", timeout=10_000)
        page.wait_for_load_state("networkidle")
        page.evaluate("window.opened = 'after'")
        page.evaluate("location.hash = '#/'")
        page.wait_for_load_state("networkidle")
        assert page.evaluate("window.opened") == "after"  # the reloaded page belongs to the newer app
