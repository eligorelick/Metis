"""The interface, driven in a real browser against saved runs: home, opening a report, clicking a sentence, the PDF
button, a stopped run showing Resume, a running one showing Cancel, and the setup notice. No AI call is made."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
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
from metis_lite import pipeline, report, runlock, runner, verify, writer, writer_review
from metis_lite.publication import partial_reason
from metis_lite.text import display_name


def test_company_search_and_filing_lookup_agree_on_share_classes(tmp_path, monkeypatch):
    app = app_mod.App(tmp_path, tmp_path / "settings.json")
    rows = {
        "0": None,
        "1": {"ticker": "BAD", "cik_str": False, "title": "Berks"},
        "2": {"ticker": "BRK-A", "cik_str": 1, "title": "Berkshire Hathaway Inc."},
        "3": {"ticker": "BRK-B", "cik_str": "0000000001", "title": "Berkshire Hathaway Inc."},
        "4": {"ticker": "BRK-C", "cik_str": 2, "title": "Berkshire Mining"},
        "5": {"ticker": "BRK-C", "cik_str": 3, "title": "Berkshire Construction"},
    }
    monkeypatch.setattr(app_mod.run_settings, "contact", lambda _: "Test fixture")
    monkeypatch.setattr(app_mod.sec.SecClient, "get_json", lambda *_: rows)
    assert [m["ticker"] for m in app.resolve("berks")["matches"]] == ["BRK-A", "BRK-B"]
    assert app.resolve("brk.b")["matches"][0]["ticker"] == "BRK-B"
    client = app_mod.sec.SecClient(tmp_path, contact="Test fixture")
    assert app_mod.sec.lookup_cik(client, "brk.b") == 1


FILING = (
    "Item 8. Financial Statements\n(In millions, except per share data) | 2025 | 2024\n"
    "Total revenue | 1,200 | 1,000\nOperating income | 300 | 240\n"
    "The company sells widgets to retailers in North America and Europe.\n"
)


@pytest.fixture(autouse=True)
def local_codex(monkeypatch):
    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: {"state": "disconnected", "models": {}})
    monkeypatch.setattr(
        app_mod.run_settings,
        "sign_in",
        lambda _cwd: "Signed in",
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
    review_sha = writer_review.review_digest(
        draft,
        *pipeline.review_context(
            pipeline._read(d / "company.json"),
            pipeline._read(d / "claims_for_writer.json"),
            [],
            {},
            verify.load_sources(d),
            [],
            {},
        ),
    )
    review = {"complete": True, "version": writer_review.REVIEW_VERSION, "draft_sha": review_sha, "rewrites": {},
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
    (d / "usage.json").write_text(
        json.dumps(
            [
                {
                    "name": "business",
                    "cost_usd": 0.42,
                    "ok": True,
                    "auth_tier": "max",
                    "billing_mode": "claude-subscription",
                    "included_usage": True,
                }
            ]
        ),
        encoding="utf-8",
    )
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


def local_page(browser: Any, **options: Any) -> Any:
    page = browser.new_page(**options)
    page.route("https://**", lambda route: route.abort())
    page.set_default_timeout(5000)
    return page


def test_case_evidence_shows_a_shared_filing_once_and_keeps_distinct_sources(browser: Any) -> None:
    from metis_lite.assumptions import parameter
    from metis_lite.report_presentation import _assumptions_table

    observations = [{"inputs": ["a", "b"], "end": "2025-12-31", "value": 5}]
    growth = parameter("growth", (3.0, 5.0, 8.0), "company", "Filed growth", "2025-12-31", observations)
    val = {"assumptions": {"growth": growth}, "scenarios": {}, "method": "discounted cash flow to the firm"}
    claims = [
        {"id": key, "source": "filed", "passage": passage, "text": passage, "checker": "Code"}
        for key, passage in (("a", "Current filing"), ("b", "Comparative filing"))
    ]
    ev = report._panel_evidence(claims, {"filed": {"kind": "sec"}}, {}, [], val)
    ev["summary"] = {"t": "judgment", "inputs": ["assumption:growth", "a"], "text": "Both", "label": "Model"}
    table = _assumptions_table(val, ev)
    page = local_page(browser)
    try:
        page.set_content(
            f'{table}<button data-c="summary">Details</button><dialog id="panel"></dialog>'
            f'<script type="application/json" id="ev">{report.script_json(ev)}</script><script>{report.JS}</script>'
        )
        panel = page.locator("#panel")
        for control in (page.locator("td [data-c]").first, page.get_by_text("Details", exact=True)):
            control.press("Enter")
            assert "worked out by code" in panel.inner_text()
            assert panel.locator("blockquote").all_text_contents() == [
                "Filed Current filing",
                "Filed Comparative filing",
            ]
            panel.get_by_role("button", name="Close").click()
    finally:
        page.close()


@pytest.fixture
def app(runs_root: Path, tmp_path: Path) -> app_mod.App:
    a = app_mod.App(runs_root, tmp_path / "settings.json")
    a.setup = lambda: []  # type: ignore[method-assign]  # this PC's sign-ins are not part of these tests
    return a


def test_home_lists_every_report_and_opens_one(app: app_mod.App, browser: Any) -> None:
    with serve(app) as base:
        page = local_page(browser)
        page.goto(base + "/")
        entries = page.locator(".entry")
        entries.first.wait_for()
        assert entries.count() == 3
        assert page.locator(".entry[data-state=running]").count() == 1  # the running one comes first
        assert "Example Widgets Corp" in page.locator(".entry[data-state=finished]").inner_text()
        assert "1 of 1 claims kept" in page.locator(".entry[data-state=finished]").inner_text()
        assert "Cancelled" in page.locator(".entry[data-state=stopped]").inner_text()

        page.locator(".entry[data-state=finished]").press("Enter")
        page.locator("#toc a").first.wait_for()
        assert "Business" in page.locator("#toc").inner_text()
        frame = page.frame_locator("#frame")
        frame.locator(".narrative .s").first.press("Enter")
        panel = frame.locator(".panel.open")
        panel.wait_for()
        assert "Exact passage confirmed" in panel.inner_text()
        assert "The company sells widgets to retailers in North America" in panel.inner_text()

        inner = page.locator("#frame").element_handle().content_frame()
        inner.evaluate("() => { window.__printed = false; window.print = () => { window.__printed = true } }")
        page.locator("#pdf").press("Enter")
        assert inner.evaluate("() => window.__printed") is True
        sync_api.expect(page.locator("#pdf")).to_be_focused()
        page.emulate_media(media="print")
        assert not page.locator(".rail").is_visible()
        assert frame.get_by_role("heading", level=1).is_visible()
        assert not panel.is_visible()
        page.close()


def test_stopped_run_shows_cancelled_checkpoint(app: app_mod.App, browser: Any) -> None:
    with serve(app) as base:
        page = local_page(browser)
        page.goto(base + "/#/run/STP-2026-11-16")
        page.locator("#resume").wait_for()
        text = page.locator("#run").inner_text()
        assert "Why it stopped" in text and "Cancelled" in text
        assert "Claims found" in text and "$0.42" in text
        assert page.locator(".steps li[data-state=stopped]").count() == 1
        page.close()


@pytest.mark.parametrize("extra", [{}, {"missing_checks": None}, {"missing_checks": 1}])
def test_partial_viewer_handles_an_incomplete_publication_record(app: app_mod.App, tmp_path: Path, extra):
    directory = shutil.copytree(app.runs_root / "EXM-2026-11-17", tmp_path / "EXM-2026-11-17")
    (directory / pipeline.PUBLICATION).write_text(
        json.dumps({"state": "partial", "file": "EXM-report.html", **extra}), encoding="utf8"
    )
    assert app.viewer(directory)["reason"] == "Some required evidence is missing."
    assert app.summary(directory)["report"] == ""


@pytest.mark.parametrize("claims", [[None], {"id": "not-a-list"}, [{"agent": []}]])
def test_malformed_reader_claims_do_not_hide_other_reports(runs_root: Path, tmp_path: Path, claims):
    saved = shutil.copytree(runs_root / "EXM-2026-11-17", tmp_path / "EXM-2026-11-17")
    broken = shutil.copytree(saved, tmp_path / "EXM-2026-11-18")
    marker = pipeline._read(broken / pipeline.PUBLICATION)
    pipeline._write(broken / pipeline.PUBLICATION, {**marker, "reader_ids": ["reader.1"]})
    pipeline._write(broken / "claims.json", claims)

    library = app_mod.App(tmp_path, tmp_path / "settings.json")
    entries = {entry["id"]: entry for entry in library.runs()}
    assert entries[saved.name]["report"]
    assert entries[broken.name]["label"] == "Integrity failed"
    assert not entries[broken.name]["report"]


def test_document_request_checks_the_exact_bytes_it_serves(app, monkeypatch):
    directory = app.runs_root / "EXM-2026-11-17"
    path = directory / "EXM-report.html"
    read = Path.read_bytes
    first = True

    def replaced_during_request(file):
        nonlocal first
        raw = read(file)
        if file == path and first:
            first = False
            return raw[:-1] + bytes([raw[-1] ^ 1])
        return raw

    monkeypatch.setattr(Path, "read_bytes", replaced_during_request)
    with serve(app) as base:
        url = f"{base}/runs/{directory.name}/{path.name}"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(url, timeout=5)
        assert exc.value.code == 404
        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.read() == read(path)


def test_partial_reason_prioritizes_the_missing_rate_over_dependent_forecasts() -> None:
    missing = ["valuation range computed in three scenarios"]
    problems = [
        "No evidence supports the long run reinvestment per added sales, which needs the discount rate.",
        "No evidence supports the discount rate, which needs a dated Treasury yield and beta.",
        "No evidence supports the terminal growth, which needs a dated Treasury yield.",
    ]
    assert partial_reason(missing, {"problems": problems}) == (
        "Valuation range unavailable. Métis could not establish the discount rate."
    )


def test_a_missing_outer_case_is_not_called_a_missing_valuation() -> None:
    why = "Bear case unavailable. The operating margin leaves no positive terminal cash flow."
    missing = ["valuation range computed in three scenarios"]
    valuation = {"scenarios": {"base": {}, "upper": {}}, "case_problems": {"lower": why}, "problems": []}
    assert partial_reason(missing, valuation) == why
    assert partial_reason(missing, {**valuation, "scenarios": {}}) == "Valuation range unavailable."


def test_the_report_list_gives_the_same_partial_reason_as_the_report(tmp_path: Path, app: app_mod.App) -> None:
    why = "Bear case unavailable. The operating margin leaves no positive terminal cash flow."
    saved = tmp_path / "EXM-2026-11-17"
    shutil.copytree(app.runs_root / saved.name, saved)
    files = {"valuation.json": {"scenarios": {"base": {}}, "case_problems": {"lower": why}, "problems": []},
             "publication.json": {"state": "partial", "file": "EXM-report.html",
                                  "missing_checks": ["valuation range computed in three scenarios"]}}  # fmt: skip
    for name, value in files.items():
        (saved / name).write_text(json.dumps(value), encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(app_mod.pipeline, "publication", lambda run, **_: ("partial", saved / "EXM-report.html"))
        assert app._state(saved)[0]["reason"] == why


@pytest.mark.parametrize(
    ("state", "label"),
    [
        ("verified", "Completed"),
        ("partial", "Partial report"),
        ("tampered", "Integrity failed"),
        ("inconsistent", "Integrity failed"),
    ],
)
def test_saved_report_states(tmp_path: Path, app: app_mod.App, browser: Any, state: str, label: str) -> None:
    saved = app.runs_root / "EXM-2026-11-17"
    app.runs_root = tmp_path / "runs"
    with serve(app) as base:
        page = local_page(browser, viewport={"width": 375, "height": 812})
        try:
            page.goto(base)
            page.get_by_text("No reports yet.", exact=False).wait_for()
            d = shutil.copytree(saved, app.runs_root / saved.name)
            marker = d / pipeline.PUBLICATION
            if state == "tampered":
                (d / "EXM-report.html").write_text("<h1>Invalid report</h1>", encoding="utf-8")
            else:
                publication = json.loads(marker.read_text(encoding="utf-8"))
                if state == "partial":
                    missing = "valuation range computed in three scenarios"
                    (d / "acceptance.json").write_text(json.dumps({missing: False}), encoding="utf8")
                    publication["missing_checks"] = [missing]
                    problem = "Métis could not establish the reinvestment per added sales. It needs a year of data."
                    (d / "valuation.json").write_text(json.dumps({"problems": [problem]}), encoding="utf8")
                if state == "verified":
                    (d / "acceptance.json").write_text(json.dumps({"every section is present": True}), encoding="utf8")
                    publication["missing_checks"] = []
                publication["state"] = "verified" if state == "inconsistent" else state
                marker.write_text(json.dumps(publication), encoding="utf-8")
            entry = page.get_by_role("link", name=f"Example Widgets Corp, {label}")
            if state == "partial":
                sync_api.expect(entry).to_contain_text("Valuation range unavailable.")
                why = (
                    "Valuation range unavailable. Métis could not establish the reinvestment per dollar of added sales."
                )
                sync_api.expect(entry).to_have_accessible_description(why)
            entry.press("Enter")
            if state in ("tampered", "inconsistent"):
                sync_api.expect(page.get_by_role("status").filter(has_text=label)).to_be_visible()
                assert page.locator("iframe").count() == 0
                assert page.request.get(base + f"/runs/{d.name}/EXM-report.html").status == 404
            else:
                page.get_by_text(label, exact=True).wait_for()
                if state == "partial":
                    sync_api.expect(page.locator(".rail")).to_contain_text("Valuation range unavailable.")
                    sync_api.expect(page.locator(".rail")).to_contain_text("reinvestment per dollar of added sales")
                frame = page.frame_locator("#frame")
                frame.get_by_role("heading", level=1).wait_for()
                toc_link = page.get_by_role("navigation", name="Report contents").get_by_role("link").first
                name = toc_link.inner_text()
                toc_link.press("Enter")
                sync_api.expect(frame.get_by_role("heading", name=name, exact=True)).to_be_focused()
                sync_api.expect(toc_link).to_have_attribute("aria-current", "true")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        finally:
            page.close()


def test_setup_notice_says_what_is_missing_and_saves_the_contact(
    runs_root: Path,
    tmp_path: Path,
    browser: Any,
    monkeypatch: pytest.MonkeyPatch,
    fake_clis: Path,
) -> None:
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
        for path in ("/", "/runs/EXM-2026-11-17/EXM-report.html"):
            with urllib.request.urlopen(base + path, timeout=5) as page:
                assert page.headers.get("Content-Security-Policy") == "frame-ancestors 'self'"
        assert status("/api/runs", headers={"Host": "evil.example"}) == 403  # another site pointing at this port
        assert (
            status("/api/start", b'{"ticker": "EXM"}', {"Content-Type": "application/json"}) == 403
        )  # no custom header
        assert status("/runs/EXM-2026-11-17/../../secret.html") == 404
        assert status("/runs/EXM-2026-11-17/claims.json") == 404  # only the report page is served
        (app.runs_root / "OUT-report.html").write_text("outside", encoding="utf-8")
        assert status(r"/runs/EXM-2026-11-17/..\OUT-report.html") == 404  # Windows path separators too
        assert status("/runs/EXM-2026-11-17/EXM-report.html") == 200


def test_app_shell_uses_report_identity_at_each_supported_url(app: app_mod.App) -> None:
    from metis_lite.brand import lockup_svg

    with serve(app) as base:
        for path in ("/", "/index.html", "/static/index.html"):
            with urllib.request.urlopen(base + path, timeout=5) as response:
                page = response.read()
                assert page.count(lockup_svg().encode()) == 1
            request = urllib.request.Request(base + path, method="HEAD")
            with urllib.request.urlopen(request, timeout=5) as response:
                assert int(response.headers["Content-Length"]) == len(page)
                assert response.read() == b""


def test_names() -> None:
    assert display_name("CULLEN/FROST BANKERS, INC.") == "Cullen/Frost Bankers, Inc."
    assert display_name("COSTCO WHOLESALE CORP /NEW") == "Costco Wholesale Corp"
    assert display_name("NIKE, Inc.") == "NIKE, Inc."
    # The company's own filing settles punctuation and capitals the SEC's name index drops.
    filing = "AMAZON.COM, INC.\nAmazon.com, Inc. was incorporated in 1994. References to Amazon.com, Inc. include"
    assert display_name("AMAZON COM INC", filing) == "Amazon.com, Inc."
    for name, printed in {
        "JPMORGAN CHASE & CO": "JPMorgan Chase & Co.",
        "US BANCORP \\DE\\": "U.S. Bancorp",
        "Rivian Automotive, Inc. / DE": "Rivian Automotive, Inc.",
        "NVIDIA CORP": "NVIDIA Corporation",
        "ELI LILLY & Co": "Eli Lilly and Company",
        "MCDONALDS CORP": "McDonald\u2019s Corporation",
        "SCHWAB CHARLES CORP": "Charles Schwab Corporation",  # the SEC puts a founder's surname first
        "PRICE T ROWE GROUP INC": "T. Rowe Price Group, Inc.",
    }.items():
        assert (
            display_name(name, f"{printed.upper()}\n{printed} is a holding company. In 2025 {printed} grew.") == printed
        )
    assert display_name("US BANCORP \\DE\\") == "Us Bancorp"
    assert display_name("EXAMPLE CORP", "Copyright 2026 Example Corporation. All rights") == "Example Corporation"
    assert display_name("PFIZER INC", "In 2022 it bought Arena Pharmaceuticals, Inc. Pfizer paid cash.") == "Pfizer Inc"


class FakeProcess:
    pid = 4242

    def poll(self) -> None:
        return None


def test_start_with_lost_reply_opens_one_run(
    tmp_path: Path, browser: Any, monkeypatch: pytest.MonkeyPatch, fake_clis: Path
) -> None:
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    monkeypatch.setenv("EDGAR_CONTACT", "Example example@example.com")
    monkeypatch.setattr(a, "resolve", lambda _: {"matches": [{"name": "Example Widgets", "ticker": "EXM"}]})
    launches: list[str] = []
    popen = subprocess.Popen

    def launch(command, *args, **kw):
        if command[1:3] != ["-m", "metis_lite.runner"]:
            return popen(command, *args, **kw)
        launches.append(command[-1])
        return FakeProcess()

    monkeypatch.setattr(app_mod.subprocess, "Popen", launch)
    with serve(a) as base:
        page = local_page(browser)
        try:
            page.goto(base)

            def lose_reply(route):
                assert route.fetch().json().get("id")
                route.abort()

            page.route("**/api/start", lose_reply, times=1)
            company = page.get_by_role("combobox", name="Company name or ticker")
            company.fill("EXM")
            company.press("Enter")
            sync_api.expect(page.locator("#hint")).to_contain_text("Connection lost")
            company.press("Enter")
            sync_api.expect(page.locator("#run-status")).to_contain_text("In progress")
            assert len(launches) == 1
        finally:
            page.close()


def test_one_run_per_folder_however_it_was_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_mod.run_settings, "sign_in", lambda _: "Signed in")
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    monkeypatch.setattr(app_mod.run_settings, "readiness", lambda *_: ([], {"claude": "fixture-account"}))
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

    today = f"EXM-{time.strftime('%Y-%m-%d')}"
    partial_run(tmp_path / today, "EXM", "stopped", time.time() - 600)
    assert a.start("EXM") == {"id": today}
    assert len(started) == 1  # retrying an unconfirmed launch opens its stopped run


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


@pytest.mark.parametrize(("action", "state"), [("cancel", "running"), ("resume", "stopped")])
def test_stale_action_cannot_affect_a_later_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, state: str
) -> None:
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    d = tmp_path / "STP-2026-11-16"
    partial_run(d, "STP", state, time.time())
    lock = runlock.RunLock(d)
    if state == "running":
        assert lock.acquire()
    status = runner.read_status(d)
    calls: list[str] = []
    monkeypatch.setattr(a, action, lambda *_: calls.append(action) or {"id": d.name})
    try:
        runner.write_status(d, {**status, "pid": 1234})
        revision = a.detail(d)["revision"]
        runner.write_status(d, {**status, "pid": 5678, "started": status["started"] + 1})
        with serve(a) as base:
            req = urllib.request.Request(
                f"{base}/api/runs/{d.name}/{action}",
                json.dumps({"revision": revision}).encode(),
                {"Content-Type": "application/json", "X-Metis": "1"},
            )
            assert "changed" in json.load(urllib.request.urlopen(req))["error"]
        assert not calls
    finally:
        lock.release()


def test_cancel_and_resume_after_disconnect(
    tmp_path: Path, browser: Any, monkeypatch: pytest.MonkeyPatch, fake_clis: Path
) -> None:
    app = app_mod.App(tmp_path, tmp_path / "settings.json")
    d = tmp_path / "RUN-2026-11-17"
    partial_run(d, "RUN", "stopped", time.time() - 600)
    processes: list[subprocess.Popen] = []
    popen = subprocess.Popen
    holder = HOLDER.replace(
        'print("held", flush=True)',
        """
from metis_lite import runner
import os
now = time.time()
runner.write_status(Path(sys.argv[1]), dict(pid=os.getpid(), state="running", started=now, beat=now))
""",
    )
    monkeypatch.setenv("EDGAR_CONTACT", "Example example@example.com")
    monkeypatch.delenv("METIS_MARKET_SOURCE", raising=False)
    settings = app_mod.run_settings.initial(app.settings())
    app_mod.run_settings.write(
        d / app_mod.run_settings.SNAPSHOT,
        {**settings, "billing": {"claude": "claude-subscription"}},
        immutable=True,
    )

    def launch(command, *args, **kw):
        if command[1:3] != ["-m", "metis_lite.runner"]:
            return popen(command, *args, **kw)
        proc = popen([sys.executable, "-c", holder, command[-1]], *args, **kw)
        processes.append(proc)
        return proc

    monkeypatch.setattr(app_mod.subprocess, "Popen", launch)
    with serve(app) as base:
        page = local_page(browser, viewport={"width": 390, "height": 844})
        try:
            page.goto(base + "/#/run/RUN-2026-11-17")
            status = page.locator("#run-status")
            assert status.get_attribute("role") == "status"
            resume = page.get_by_role("button", name="Resume")
            cancel = page.get_by_role("button", name="Cancel")
            resume.press("Enter")
            sync_api.expect(cancel).to_be_focused()
            sync_api.expect(status).to_contain_text("In progress")
            page.wait_for_function(
                "(path) => fetch(path).then(r => r.json()).then(r => r.revision[1] === 'running')",
                arg=f"/api/runs/{d.name}",
                polling=100,
            )
            cancel.focus()
            page.context.set_offline(True)
            sync_api.expect(status).to_contain_text("Disconnected")
            sync_api.expect(cancel).to_be_focused()
            sync_api.expect(cancel).to_have_attribute("aria-disabled", "true")
            cancel.press("Enter")
            sync_api.expect(page.get_by_role("heading", name="RUN Holdings, Inc.")).to_be_visible()
            page.context.set_offline(False)
            sync_api.expect(status).to_contain_text("Reconnected")
            sync_api.expect(cancel).to_be_focused()
            sync_api.expect(cancel).to_be_enabled()

            # Hold a pre-Cancel poll so it arrives after the server has accepted Cancel.
            delayed: list[tuple[Any, Any]] = []

            def hold_poll(route):
                delayed.append((route, route.fetch()))
                page.evaluate("window.oldPollIsWaiting = true")

            page.route(f"**/api/runs/{d.name}", hold_poll, times=1)
            page.evaluate("window.dispatchEvent(new Event('online'))")
            page.wait_for_function("window.oldPollIsWaiting")

            # The server processes Cancel, but the reply never reaches the browser.
            def drop_reply(route):
                assert route.fetch().ok
                route.abort()

            recovery: list[Any] = []

            def hold_recovery(route):
                recovery.append(route)
                page.evaluate("window.recoveryPollIsWaiting = true")

            page.route(f"**/api/runs/{d.name}", hold_recovery, times=1)
            page.route("**/cancel", drop_reply, times=1)
            page.once("dialog", lambda dialog: dialog.accept())
            cancel.press("Enter")
            sync_api.expect(status).to_contain_text("Disconnected")
            sync_api.expect(cancel).to_have_attribute("aria-disabled", "true")
            old_route, old_response = delayed.pop()
            assert old_response.json()["state"] == "running"
            old_route.fulfill(response=old_response)
            page.wait_for_function("window.recoveryPollIsWaiting")
            recovery.pop().continue_()
            sync_api.expect(status).to_contain_text("Cancelled")
            sync_api.expect(resume).to_be_focused()
            assert processes[0].wait(timeout=5) != 0
            snapshot = (d / app_mod.run_settings.SNAPSHOT).read_bytes()
            monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
            resume.press("Enter")
            sync_api.expect(status).to_contain_text("In progress")
            sync_api.expect(cancel).to_be_focused()
            assert len(processes) == 2
            assert (d / app_mod.run_settings.SNAPSHOT).read_bytes() == snapshot
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        finally:
            page.close()
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


def test_settings_restore_and_unknown_cost(
    runs_root: Path,
    tmp_path: Path,
    browser: Any,
    monkeypatch: pytest.MonkeyPatch,
    fake_clis: Path,
) -> None:
    from metis_lite import sec

    dotenv = tmp_path / ".env"
    dotenv.write_text("EDGAR_CONTACT=Dot Env dotenv@example.com\n", encoding="utf-8")
    monkeypatch.setattr(sec, "ENV_FILE", dotenv)
    monkeypatch.delenv("EDGAR_CONTACT", raising=False)
    monkeypatch.delenv("METIS_MARKET_SOURCE", raising=False)
    monkeypatch.setenv("FMP_API_KEY", "synthetic-fmp-key")
    a = app_mod.App(runs_root, tmp_path / "settings.json")
    stopped = tmp_path / "runs" / "ZZZ-2026-11-16"
    a.runs_root = stopped.parent
    partial_run(stopped, "ZZZ", "stopped", time.time() - 60)
    (stopped / "usage.json").write_text('[{"name":"business","cost_usd":null}]', encoding="utf-8")
    with serve(a) as base:
        page = browser.new_page()
        page.goto(base + "/")
        page.get_by_role("link", name="Settings").click()
        page.get_by_text("Market data source for new reports: Yahoo Finance.", exact=True).wait_for()
        assert "synthetic-fmp-key" not in page.content()
        assert "synthetic-fmp-key" not in page.request.get(base + "/api/settings").text()
        assert page.get_by_text("Contact configured outside Settings.").is_visible()
        reader_label = page.locator("#filing-reader-policy")
        assert page.get_by_text("Uses your local Claude Code sign-in with extra usage off.", exact=False).is_visible()
        page.locator('[name="research-model"]').select_option(app_mod.run_settings.SONNET)
        assert page.get_by_role("combobox", name="Provider", exact=True).count() == 3
        sync_api.expect(reader_label).to_contain_text(f"{app_mod.run_settings.FABLE} checks")
        page.get_by_label("SEC filing gap checks").select_option("disabled")
        page.locator('[name="checking-model"]').select_option("claude-opus-5-5")
        page.locator('[name="checking-effort"]').select_option("low")
        page.locator('[name="name"]').fill("Jane Example")
        page.locator('[name="email"]').fill("jane@example.com")
        page.get_by_role("button", name="Save settings").click()
        page.get_by_text("Settings saved.").wait_for()
        page.reload()
        page.get_by_text("Saved contact takes precedence.").wait_for()
        assert page.get_by_label("SEC filing gap checks").input_value() == "disabled"
        assert page.locator('[name="checking-model"]').input_value() == "claude-opus-5-5"
        assert page.locator('[name="checking-effort"]').input_value() == "low"
        assert app_mod.run_settings.contact(a.settings()) == "Jane Example jane@example.com"
        assert page.locator('[name="research-model"]').input_value() == app_mod.run_settings.SONNET
        page.get_by_role("button", name="Save settings").click()
        page.get_by_text("Settings saved.").wait_for()
        fake_clis.unlink(missing_ok=True)
        page.get_by_role("navigation", name="Main navigation").get_by_role("link", name="Reports").click()
        page.wait_for_function("() => document.querySelector('#setup') && !document.querySelector('.setup')")
        # Loading setup now checks only the selected Claude sign-in.
        deadline = time.monotonic() + 3
        while not fake_clis.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert {json.loads(line)["provider"] for line in fake_clis.read_text().splitlines()} == {"claude"}
        page.locator(".entry").first.click()
        page.get_by_text("Unknown", exact=True).wait_for()
        page.goto(base + "/#/settings")
        page.get_by_role("button", name="Restore report defaults").click()
        page.get_by_role("button", name="Save settings").click()
        page.get_by_text("Settings saved.").wait_for()
        assert a.settings()["report"] == app_mod.run_settings.defaults()
        page.close()


def test_settings_saves_claude_presets_and_custom_ids(tmp_path, browser):
    instance = app_mod.App(tmp_path, tmp_path / "settings.json")
    with serve(instance) as base:
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")

            def model(stage):
                return page.locator(f'[name="{stage}-model"]')

            model("research").select_option(label="Claude Haiku 5.5")
            model("writing").select_option(label="Claude Fable 5.2")
            model("checking").select_option(label="Custom model ID")
            custom = page.get_by_role("textbox", name="Claude model ID", exact=True)
            custom.fill("claude-sonnet-4-6[1m]")
            save = page.get_by_role("button", name="Save settings")
            save.click()
            sync_api.expect(page.locator("#settings-status")).to_have_text("Settings saved.")
            assert [choice["model"] for choice in instance.settings()["report"].values()] == [
                "claude-haiku-5-5",
                "claude-fable-5-2",
                "claude-sonnet-4-6[1m]",
            ]
            page.reload()
            sync_api.expect(model("research")).to_have_value("claude-haiku-5-5")
            sync_api.expect(model("writing")).to_have_value("claude-fable-5-2")
            sync_api.expect(custom).to_have_value("claude-sonnet-4-6[1m]")
            page.get_by_role("button", name="Restore report defaults").click()
            sync_api.expect(custom).to_have_count(0)
            save.click()
            sync_api.expect(page.locator("#settings-status")).to_have_text("Settings saved.")
            assert instance.settings()["report"] == app_mod.run_settings.defaults()
        finally:
            page.close()


def test_settings_opens_before_the_model_checks_and_offers_new_models(tmp_path, browser, monkeypatch):
    # The page waited for the Codex app-server, and a new Claude model needed a release of Metis Lite.
    answer = threading.Event()
    new, catalog = "claude-opus-9-1", {"gpt-new": ["low", "high"], "gpt-next": ["low"]}

    def after(result):
        assert answer.wait(20)
        return result

    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: after({"state": "connected", "models": catalog}))
    monkeypatch.setattr(app_mod.claude_transport, "models", lambda: after([new, app_mod.run_settings.FABLE]))
    instance = app_mod.App(tmp_path, tmp_path / "settings.json")
    plan = app_mod.run_settings.defaults()
    plan["research"] = {"provider": "codex", "model": "gpt-new", "effort": "high"}
    plan["checking"]["model"] = "claude-sonnet-9"
    app_mod.run_settings.write(instance.settings_file, {"report": plan})
    with serve(instance) as base:
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")
            expect = sync_api.expect
            research, writing = page.locator('[name="research-model"]'), page.locator('[name="writing-model"]')
            checking = page.locator('[name="checking-model"]')
            expect(page.locator("#codex-state")).to_have_text("Checking connection…")
            expect(research.locator(":checked")).to_have_text("gpt-new")  # not called unavailable before the answer
            expect(checking.locator(":checked")).to_have_text("Claude Sonnet 9")
            page.locator('[name="name"]').fill("Jane Example")
            answer.set()
            expect(page.locator("#codex-state")).to_have_text("Connected")
            expect(writing.locator("option")).to_have_text(["Claude Opus 9.1", "Claude Fable 5.2", "Custom model ID"])
            expect(page.get_by_role("textbox", name="Claude model ID", exact=True)).to_have_value("claude-sonnet-9")
            expect(page.locator('[name="name"]')).to_have_value("Jane Example")  # typing survives the update
            page.locator('[name="email"]').fill("jane@example.com")
            for box in (writing, checking):
                box.select_option(new)
            page.get_by_label("SEC filing gap checks").select_option("custom")
            page.locator('[name="reader-model"]').select_option(new)
            page.locator('[name="checker-model"]').select_option(app_mod.run_settings.FABLE)
            page.get_by_role("button", name="Save settings").click()
            expect(page.locator("#settings-status")).to_have_text("Settings saved.")
            assert [row["model"] for row in instance.settings()["report"].values()] == ["gpt-new", new, new]
            assert instance.settings()["filing_reader"]["reader"]["model"] == new
            answer.clear()  # coming back shows the last answers while it checks again
            page.get_by_role("link", name="Reports").click()
            page.get_by_role("link", name="Settings").click()
            expect(page.locator("#codex-state")).to_have_text("Connected")
            expect(writing.locator(":checked")).to_have_text("Claude Opus 9.1")
        finally:
            answer.set()
            page.close()


def test_settings_screen_recovers_an_invalid_saved_reader_choice(tmp_path, browser):
    settings = tmp_path / "settings.json"
    report = app_mod.run_settings.defaults()
    report["research"]["model"] = app_mod.run_settings.OPUS
    original = {"report": report, "filing_reader_mode": "unknown", "edgar_contact": "Example test@example.com"}
    app_mod.run_settings.write(settings, original)
    with serve(app_mod.App(tmp_path, settings)) as base:
        with urllib.request.urlopen(base + "/api/setup", timeout=5) as response:
            assert json.load(response)["problems"][0]["id"] == "settings"
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")
            sync_api.expect(page.locator("#settings-status")).to_contain_text("Choose Automatic or Disabled")
            assert app_mod.run_settings.read(settings) == original
            assert page.locator('[name="research-model"]').input_value() == app_mod.run_settings.OPUS
            page.get_by_label("SEC filing gap checks").select_option("disabled")
            page.get_by_role("button", name="Save settings").click()
            sync_api.expect(page.locator("#settings-status")).to_have_text("Settings saved.")
            assert app_mod.run_settings.read(settings) == {**original, "filing_reader_mode": "disabled"}
        finally:
            page.close()


def test_changing_writing_preserves_research_when_effort_becomes_unavailable(app, browser, monkeypatch):
    plan = app_mod.run_settings.defaults()
    plan["research"] = {"provider": "codex", "model": "test-model", "effort": "high"}
    app_mod.run_settings.write(app.settings_file, {"report": plan})
    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: {"state": "connected", "models": {"test-model": ["low"]}})
    with serve(app) as base:
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")
            effort = page.locator('[name="research-effort"]')
            sync_api.expect(effort.locator(":checked")).to_have_text("High (unavailable)")
            assert effort.input_value() == "high"
            page.locator('[name="writing-effort"]').select_option("low")
            save = page.get_by_role("button", name="Save settings")
            save.click()
            page.get_by_text("Codex model test-model does not offer high effort for this account.").wait_for()
            assert app.settings()["report"] == plan
            effort.select_option("low")
            save.click()
            page.get_by_text("Settings saved.").wait_for()
            assert app.settings()["report"] == {
                **plan,
                "writing": {**plan["writing"], "effort": "low"},
                "research": {**plan["research"], "effort": "low"},
            }
        finally:
            page.close()


@pytest.mark.parametrize(("width", "direction"), [(1440, "row"), (390, "column")])
def test_black_workspace_layout(app, browser, width, direction):
    with serve(app) as base:
        page = local_page(browser, viewport={"width": width, "height": 900}, color_scheme="light")
        try:
            page.goto(base)
            page.get_by_role("heading", name="All reports").wait_for()
            assert page.locator("body").evaluate("(node) => getComputedStyle(node).backgroundColor") == "rgb(0, 0, 0)"
            assert page.locator("#q").bounding_box()["x"] < page.locator("#go").bounding_box()["x"]
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.goto(base + "/#/run/RUN-2026-11-17")
            steps = page.locator(".steps")
            steps.wait_for()
            assert steps.locator("li").count() == 8
            assert steps.evaluate("(node) => getComputedStyle(node).flexDirection") == direction
            assert page.get_by_text("Step 2 of 8", exact=True).is_visible()
            assert (
                steps.locator("[aria-current=step]").evaluate("(node) => getComputedStyle(node).color")
                == "rgb(121, 162, 255)"
            )
            page.get_by_text("Research coverage", exact=False).first.click()
            assert page.locator("#research-coverage").get_attribute("open") is not None
            page.goto(base + "/#/report/EXM-2026-11-17")
            body = page.frame_locator("#frame").locator("body:has(h1)")
            body.wait_for()
            assert body.evaluate("(node) => getComputedStyle(node).backgroundColor") == "rgb(0, 0, 0)"
            page.emulate_media(media="print")
            assert body.evaluate("(node) => getComputedStyle(node).backgroundColor") == "rgb(255, 255, 255)"
        finally:
            page.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_theme_selection_applies_to_workspace_and_reader(app, browser, width):
    black, white = "rgb(0, 0, 0)", "rgb(255, 255, 255)"
    with serve(app) as base:
        page = local_page(browser, viewport={"width": width, "height": 860}, color_scheme="light")
        try:
            page.goto(base)
            theme = page.get_by_role("combobox", name="Colour theme")
            body = page.locator("body")
            expect = sync_api.expect
            expect(theme).to_have_value("dark")
            expect(body).to_have_css("background-color", black)
            theme.focus()
            theme.press("ArrowDown")
            expect(theme).to_have_value("light")
            expect(theme).to_have_css("outline-color", "rgb(23, 69, 173)")
            expect(body).to_have_css("background-color", white)
            page.reload()
            expect(theme).to_have_value("light")
            page.emulate_media(color_scheme="dark")
            expect(body).to_have_css("background-color", white)
            page.goto(base + "/#/report/EXM-2026-11-17")
            report = page.frame_locator("#frame").locator("main")
            reader = page.frame_locator("#frame").locator("body:has(h1)")
            expect(report).to_be_visible()
            expect(reader).to_have_css("background-color", white)
            theme.select_option("auto")
            expect(theme.locator("option:checked")).to_have_text("Auto (dark)")
            expect(body).to_have_css("background-color", black)
            expect(reader).to_have_css("background-color", black)
            page.emulate_media(color_scheme="light")
            expect(theme.locator("option:checked")).to_have_text("Auto (light)")
            expect(reader).to_have_css("background-color", white)
            expect(body).to_have_css("background-color", white)
            theme.select_option("dark")
            expect(reader).to_have_css("background-color", black)
            page.emulate_media(media="print")
            expect(reader).to_have_css("background-color", white)
            page.emulate_media(media="screen")
            page.goto(base + "/#/settings")
            expect(page.locator("h1")).to_have_text("Settings")
            expect(body).to_have_css("background-color", black)
            theme.select_option("light")
            page.goto(base + "/#/run/RUN-2026-11-17")
            expect(page.locator(".steps")).to_be_visible()
            expect(body).to_have_css("background-color", white)
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        finally:
            page.close()


def test_direct_reader_checks_the_document_once_and_uses_local_fonts(app, browser, monkeypatch):
    calls = []
    validate = pipeline.publication

    def counted(directory, *, body):
        assert body == (directory / "EXM-report.html").read_bytes()
        calls.append(directory.name)
        return validate(directory, body=body)

    monkeypatch.setattr(pipeline, "publication", counted)
    with serve(app) as base:
        page = local_page(browser)
        requested = []
        page.on("request", lambda req: requested.append(req.url))
        page.goto(base + "/#/report/EXM-2026-11-17")
        page.locator("#toc a").first.wait_for()
        assert calls == ["EXM-2026-11-17"]
        frame = page.locator("#frame").element_handle().content_frame()
        assert frame.locator('link[rel="stylesheet"]').get_attribute("href") == "/static/fonts.css"
        assert all(url.startswith(base + "/") for url in requested)
        sync_api.expect(page.locator("#pdf")).to_be_enabled()
        page.close()


def test_two_app_instances_share_one_start_reservation(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    first, second = (app_mod.App(tmp_path, settings) for _ in range(2))
    directory = tmp_path / "RUN-2026-11-17"
    partial_run(directory, "RUN", "stopped", time.time())
    monkeypatch.setattr(app_mod.run_settings, "pin", lambda *_: {"edgar_contact": "Example test@example.com"})
    launched = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *_a, **_kw: launched.append(True) or FakeProcess())
    writing, release = threading.Event(), threading.Event()
    write_status = runner.write_status

    def pause_first_reservation(path, data):
        if not writing.is_set():
            writing.set()
            assert release.wait(5)
        write_status(path, data)

    monkeypatch.setattr(runner, "write_status", pause_first_reservation)
    worker = threading.Thread(target=first.resume, args=(directory,))
    worker.start()
    try:
        assert writing.wait(5)
        assert second.resume(directory) == {"id": directory.name}
    finally:
        release.set()
        worker.join(timeout=5)
    assert launched == [True]


def test_agent_status_follows_the_resumed_attempt(tmp_path: Path) -> None:
    app = app_mod.App(tmp_path, tmp_path / "settings.json")
    run = tmp_path / "NVDA-2026-11-29"
    partial_run(run, "NVDA", "running", time.time())
    (run / "agents/business.json").unlink()
    usage = run / "usage.json"
    usage.write_text('[{"name":"business","ok":false}]')
    prompt = run / "agents/logs/business.prompt.md"
    prompt.parent.mkdir(exist_ok=True)
    prompt.touch()
    now = time.time()
    os.utime(usage, (now - 500, now - 500))
    os.utime(prompt, (now - 505, now - 505))
    lock = runlock.RunLock(run)
    assert lock.acquire()
    try:

        def business() -> str:
            return next(agent["state"] for agent in app.detail(run)["agents"] if agent["name"] == "Business")

        assert business() == "failed"
        os.utime(prompt, (now - 1, now - 1))
        assert business() == "running"
        usage.touch()
        assert business() == "failed"
        (run / "agents/business.json").write_text('{"claims":[]}')
        assert business() == "done"
    finally:
        lock.release()


def test_folder_identity_accepts_punctuation_alias_and_distinguishes_share_classes(tmp_path):
    d = tmp_path / "DEMO-B-2026-11-17"
    d.mkdir()
    for ticker, allowed in (("DEMO.B", True), ("DEMO-A", False), ("DEMO", False)):
        app_mod.run_settings.write(d / "company.json", {"ticker": ticker})
        os.utime(d / "company.json", (1_700_000_000, 1_700_000_000))  # same-size replacements on Windows
        assert (app_mod._issuer_error(d) == "") is allowed


def test_missing_company_can_restart_only_before_research_is_saved(tmp_path):
    d = tmp_path / "DEMO-2026-11-17"
    app_mod.run_settings.write(d / pipeline.PUBLICATION, {"state": "pending"})
    assert not app_mod._issuer_error(d)
    saved = {"claims": [], "notes": "completed for the original issuer"}
    app_mod.run_settings.write(d / "agents/sector.json", saved)
    assert app_mod._issuer_error(d)
    app = app_mod.App(tmp_path, tmp_path / "settings.json")
    assert "Restore the original folder" in app.resume(d)["error"]
    assert app_mod.run_settings.read(d / "agents/sector.json") == saved


@pytest.mark.parametrize(
    ("path", "malformed", "field", "expected"),
    [
        ("claims.json", {"status": "kept"}, "checked", False),
        ("usage.json", [None], "cost", None),
        ("company.json", {"name": 42, "ticker": None}, "ticker", "RUN"),
        ("agents/sector.json", {"claims": None, "figures": 5}, "found", 2),
        ("state.json", {"wall_seconds": "NaN"}, "elapsed", None),
        ("app_run.json", {"state": "running", "started": "unknown", "beat": 0}, "state", "stopped"),
    ],
)
def test_malformed_progress_checkpoint_keeps_report_available(tmp_path, path, malformed, field, expected):
    instance = app_mod.App(tmp_path, tmp_path / "settings.json")
    d = tmp_path / "RUN-2026-11-17"
    partial_run(d, "RUN", "stopped", time.time())
    app_mod.run_settings.write(d / path, malformed)
    with serve(instance) as base:
        with urllib.request.urlopen(base + "/api/runs", timeout=5) as response:
            assert json.load(response)["runs"][0]["id"] == d.name
        with urllib.request.urlopen(base + f"/api/runs/{d.name}", timeout=5) as response:
            progress = json.load(response)
            assert progress[field] == expected
            if path.startswith("agents/"):
                assert next(agent["state"] for agent in progress["agents"] if agent["name"] == "Sector") == "failed"


def test_copied_report_cannot_be_opened_or_resumed_as_another_ticker(tmp_path):
    d = tmp_path / "OTHER-2026-11-17"
    finished_run(d)  # the files and their publication hashes all belong to EXM
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    with serve(a) as base:
        url = base + "/api/runs/" + d.name
        detail = json.load(urllib.request.urlopen(url))
        assert (detail["ticker"], detail["integrity"], detail["report"], detail["action"]) == (
            "OTHER",
            "failed",
            "",
            "",
        )
        req = urllib.request.Request(url + "/resume", data=b"{}", headers={"X-Metis": "1"})
        assert "does not match" in json.load(urllib.request.urlopen(req))["error"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/runs/" + d.name + "/EXM-report.html")
        assert exc.value.code == 404
    assert not a._procs


def test_settings_persists_mixed_stage_and_filing_routes(app, browser, monkeypatch):
    catalog = {"first-codex": ["low", "high"], "second-codex": ["low"], "high-only": ["high"]}
    monkeypatch.setattr(app_mod.codex_auth, "status", lambda: {"state": "connected", "models": catalog})
    with serve(app) as base:
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")
            sync_api.expect(page.locator("#codex-state")).to_have_text("Connected")
            page.locator('[name="writing-provider"]').select_option("codex")
            page.locator('[name="writing-model"]').select_option("high-only")
            page.get_by_label("SEC filing gap checks").select_option("custom")
            page.locator('[name="reader-provider"]').select_option("codex")
            reader = page.locator('[name="reader-model"]')
            assert reader.locator("option").all_text_contents() == ["first-codex", "second-codex"]
            reader.select_option("second-codex")
            page.locator('[name="checker-model"]').select_option(app_mod.run_settings.FABLE)
            page.get_by_role("button", name="Save settings").click()
            sync_api.expect(page.locator("#settings-status")).to_have_text("Settings saved.")
            saved = app.settings()
            assert saved["report"]["writing"] == {"provider": "codex", "model": "high-only", "effort": "high"}
            assert saved["filing_reader"]["provider"] == "codex"
            assert saved["filing_reader"]["checker_provider"] == "claude"
            assert saved["filing_reader"]["reader"] == {"model": "second-codex", "effort": "low"}
            assert saved["filing_reader"]["checker"] == {"model": app_mod.run_settings.FABLE, "effort": "low"}
            page.reload()
            sync_api.expect(reader).to_have_value("second-codex")
            assert page.locator('[name="writing-model"]').input_value() == "high-only"
        finally:
            page.close()


def test_detail_claims_steps_coverage_activity_and_permanent_stop(tmp_path: Path, browser: Any) -> None:
    d = tmp_path / "EXM-2026-12-10"
    partial_run(d, "EXM", "stopped", time.time() - 60)
    (d / "agents" / "business.json").write_text(
        json.dumps({"claims": [{"id": "c1"}], "scorecard_findings": [{"id": "s1"}, {"id": "s2"}]}), encoding="utf-8"
    )
    (d / "rivals.json").write_text("[]", encoding="utf-8")
    (d / "writer_review.json").write_text(json.dumps({"complete": False}), encoding="utf-8")
    (d / "app.log").write_text(
        "--- started 2026-12-10 10:00:00 ---\nResuming the saved writer review.\n"
        "  Filing reader: 4 statement figures accepted.\n"
        "  targeted repair: 2 slots requested, 2 returned\n",
        encoding="utf-8",
    )
    a = app_mod.App(tmp_path, tmp_path / "settings.json")
    detail = a.detail(d)
    assert detail["found"] == 3  # 1 claim + 2 scorecard_findings before claims.json exists
    assert "Rivals' filings" not in {x["name"] for x in detail["agents"]}
    assert detail["steps"][6]["state"] == "stopped" and detail["steps"][7]["state"] == "waiting"
    assert detail["activity"][-2:] == [
        "Filing reader: 4 statement figures accepted.",
        "targeted repair: 2 slots requested, 2 returned",
    ]
    # Research claim counts ignore SEC/reader/filing figures once claims.json exists.
    (d / "claims.json").write_text(
        json.dumps(
            [
                {"id": "business.c1", "type": "claim", "agent": "business", "status": "kept"},
                {"id": "business.c2", "type": "claim", "agent": "business", "status": "dropped"},
                {"id": "sec_data.rev", "type": "figure", "agent": "sec_data", "status": "kept"},
                {"id": "reader:1", "type": "figure", "agent": "filing_reader", "status": "kept"},
                {"id": "filing:1", "type": "figure", "agent": "filing", "status": "kept"},
            ]
        ),
        encoding="utf-8",
    )
    detail = a.detail(d)
    assert (detail["claims"], detail["kept"], detail["found"]) == (2, 1, 2)
    # Permanent reader stop hides Resume and refuses resuming.
    app_mod.run_settings.write(
        d / ".reader-stop.json", {"fatal": "Claude reported overage.", "provider_stop": True, "subscription_stop": True}
    )
    detail = a.detail(d)
    assert detail["permanent_stop"] is True and detail["action"] == ""
    assert "permanently" in a.resume(d)["error"]

    # UI minutes() rounding and non-Fable automatic filing-reader preview.
    with serve(a) as base:
        page = local_page(browser)
        try:
            page.goto(base + "/#/settings")
            assert page.evaluate("[minutes(3590), minutes(7180)]") == ["1 h 0 min", "2 h 0 min"]
            page.locator('[name="writing-model"]').select_option(app_mod.run_settings.OPUS)
            page.locator('[name="checking-model"]').select_option(app_mod.run_settings.SONNET)
            sync_api.expect(page.locator("#filing-reader-policy")).to_contain_text(
                f"{app_mod.run_settings.OPUS} reads and {app_mod.run_settings.SONNET} checks."
            )
        finally:
            page.close()


def test_lock_probes_never_block_a_start_in_the_same_process(tmp_path):
    import threading

    stop = threading.Event()

    def probe() -> None:
        while not stop.is_set():
            runlock.held(tmp_path)

    lock = runlock.RunLock(tmp_path)
    assert lock.acquire() and (lock.release() is None)
    threads = [threading.Thread(target=probe) for _ in range(3)]
    for thread in threads:
        thread.start()
    try:
        failures = 0
        for _ in range(300):
            if lock.acquire():
                lock.release()
            else:
                failures += 1
    finally:
        stop.set()
        for thread in threads:
            thread.join()
    assert failures == 0
