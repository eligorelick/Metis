"""Ordinary faults and usage limits keep finished work and leave a run resumable. Only billing evidence ends it."""

import json
import os
import sys

import pytest
import test_codex_transport
import test_open_questions
from test_pipeline import make_run

from metis_lite import (
    agents,
    app,
    claude_transport,
    cli,
    pipeline,
    provider_auth,
    reader,
    reader_provider,
    research,
    run_settings,
    runlock,
    runner,
    sec,
    structured,
    verify,
    web,
)

ALL_SPECS = research.SPECS
codex_report, fake_codex = test_codex_transport.codex_report, test_codex_transport.fake_codex
OVERAGE = '{"type":"rate_limit_event","rate_limit_info":{"isUsingOverage":'


def stream(tmp_path, tail, *, hang=True):
    """Run a stand-in CLI that prints one good event and the given tail, then ends or outlasts its timeout."""
    good = json.dumps({"type": "assistant", "message": {"model": "m", "content": []}})
    code = f"import sys,time; print({good!r}, flush=True); sys.stdout.write({tail!r}); sys.stdout.flush()"
    command = [sys.executable, "-c", code + "; time.sleep(20)" * hang]
    log = tmp_path / "logs" / "x.jsonl"
    log.parent.mkdir(exist_ok=True)
    inspect = claude_transport.violation
    return claude_transport.execute(command, "", dict(os.environ), tmp_path, 1.5, log, inspect, "Claude")


@pytest.mark.parametrize(
    ("tail", "hang", "error"),
    [('{"type":"assistant","mess', True, "timed out"), ("not json\n", False, "could not be read"), ("[]\n", False, "could not be read")],
    ids=["timeout-inside-a-line", "stray-line", "not-an-object"],
)  # fmt: skip
def test_unreadable_output_is_an_ordinary_failure(tmp_path, tail, hang, error):
    result = stream(tmp_path, tail, hang=hang)
    assert error in result.error and result.policy == ""
    row = agents.RunResult("sector", "m", False, 1.0, None, included_usage=True, billing_mode="claude-subscription",
                           auth_tier="max", validation_stage="research")  # fmt: skip
    row = agents._report_result(row, result)
    assert not row.ok
    run_settings.write(tmp_path / "usage.json", [row.to_json()])
    agents.require_history(tmp_path, resume=True)  # the saved log stays readable, so the run can carry on


@pytest.mark.parametrize(
    "tail",
    [OVERAGE + "true}}\n", OVERAGE + "true", '{"type":"x","isUsingOverage":true,"type":"assistant"}\n', '{"error":"billing_error"'],
    ids=["event", "cut-off-event", "repeated-key", "cut-off-billing-error"],
)  # fmt: skip
def test_evidence_of_paid_use_still_ends_the_run(tmp_path, tail):
    result = stream(tmp_path, tail)
    assert result.policy and not agents._report_result(agents.RunResult("x", "m", False, 1.0, None), result).ok


def test_a_cut_off_event_without_overage_is_an_ordinary_failure(tmp_path):
    assert stream(tmp_path, OVERAGE + "false").policy == stream(tmp_path, OVERAGE).policy == ""


@pytest.mark.parametrize("behavior", ["cut-off", "cut-off-paid"])
def test_codex_unreadable_output_follows_the_same_rule(tmp_path, monkeypatch, fake_codex, behavior):
    route, _ = fake_codex
    lines = {"cut-off": '{"method":"item/comp', "cut-off-paid": '{"method":"x","params":{"hasCredits":true'}
    script = tmp_path / "fake_codex.py"
    marker = 'if behavior == "rerouted":'
    code = (
        f'if behavior == "{behavior}":\n            print({lines[behavior]!r}, flush=True)\n            sys.exit(1)\n'
    )
    script.write_text(script.read_text("utf-8").replace(marker, f"{code}        {marker}"), "utf-8")
    route(behavior)
    result = test_codex_transport.run(tmp_path)
    assert not result.ok and result.output is None and result.error
    assert bool(result.policy_violation) == (behavior == "cut-off-paid")


def test_filing_reader_can_be_asked_again_after_unreadable_output(tmp_path, monkeypatch):
    unreadable = claude_transport.Stream(error="Claude output could not be read.")
    monkeypatch.setattr(claude_transport, "launch", lambda *a, **k: unreadable)
    with pytest.raises(reader_provider.ReaderResponseError, match="could not be read"):
        reader_provider._claude([], {}, tmp_path, "m", "", lambda _: None)
    monkeypatch.setattr(
        claude_transport, "launch", lambda *a, **k: claude_transport.Stream(policy="Claude reported overage.")
    )
    with pytest.raises(reader_provider.SubscriptionStop):
        reader_provider._claude([], {}, tmp_path, "m", "", lambda _: None)


@pytest.fixture
def full(tmp_path, monkeypatch, fake_clis):
    """A run folder that pipeline.run can finish with the fake Claude CLI and one research agent."""
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    setup = {"report": run_settings.defaults(), "filing_reader_mode": "disabled", "name": "Test", "email": "test@example.test"}  # fmt: skip
    assert settings.save_settings(setup) == ""
    run, source = settings.runs_root / "EXM-2026-11-17", "sources/sec/10-K_item-1.txt"
    passage = "Example sells widgets to retailers."
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    monkeypatch.setattr(research, "SPECS", [research.SPECS[0]])
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *_: [])
    (run / source).parent.mkdir(parents=True)
    (run / source).write_text(passage, encoding="utf-8")
    monkeypatch.setenv("METIS_FAKE_RESEARCH_SOURCE", source)
    filing = dict(id=source, kind="sec", title="Annual report", filed="2026-01-01", form="10-K", period="2025-12-31",
                  chars=len(passage), url="https://www.sec.gov/Archives/edgar/data/1/0001/report.htm")  # fmt: skip
    run_settings.write(run / "sources/sec_index.json", [filing])
    company = dict(name="Example", ticker="EXM", cik="1", sic_description="Widgets", fiscal_year_end="1231",
                   as_of="2026-11-17", history=True, structured=True, playbook=None)  # fmt: skip
    run_settings.write(run / "company.json", company)
    return run


def attempt(name, model, text, limit=False, blocked=0, error=""):
    """A research attempt that used tools, then ended with the given message."""
    last = [{"type": "assistant", "error": "rate_limit", "message": {"model": model, "content": []}}] if limit else []
    tool = {"type": "assistant", "message": {"model": model, "content": [{"type": "tool_use", "name": "Read"}]}}
    final = {"type": "result", "is_error": True, "result": text, "num_turns": 9, "total_cost_usd": 1.4,
             "usage": {"input_tokens": 10, "output_tokens": 900}, "modelUsage": {model: {}}}  # fmt: skip
    row = agents.RunResult(name, model, False, 600.0, None, included_usage=True, billing_mode="claude-subscription",
                           auth_tier="max", validation_stage="research", blocked_items=["x"] * blocked)  # fmt: skip
    return agents._report_result(row, claude_transport.Stream(events=[tool, *last, final], code=1, error=error))


FAILED = "The model returned no valid result."


@pytest.mark.parametrize(
    ("ending", "strikes"),
    [
        ({"text": "You've hit your limit, resets 5pm", "limit": True}, {}),
        ({"text": "", "error": provider_auth.SIGNED_OUT}, {}),
        ({"text": FAILED}, {"business": 1}),
        ({"text": FAILED, "blocked": 2}, {"business": 1}),
    ],
    ids=["usage-limit", "signed-out", "failure", "failure-with-two-blocked-tools"],
)
def test_only_the_agents_own_failure_counts_as_one_strike(full, monkeypatch, ending, strikes):
    real = agents.run_provider

    def provider(kind, stage, name, **options):
        if stage != "research":
            return real(kind, stage, name, **options)
        return attempt(name, options["model"], **ending)

    monkeypatch.setattr(agents, "run_provider", provider)
    pipeline.run("EXM", full, lambda _: None)
    assert json.loads((full / "state.json").read_text())["failures"] == strikes


def test_switching_the_research_model_gives_its_agents_a_clean_start(full, monkeypatch):
    real, model = agents.run_provider, run_settings.defaults()["research"]["model"]

    def provider(kind, stage, name, **options):
        if stage == "research" and options["model"] == model:
            return attempt(name, options["model"], FAILED)
        return real(kind, stage, name, **options)

    monkeypatch.setattr(agents, "run_provider", provider)
    for _ in range(3):
        pipeline.run("EXM", full, lambda _: None)
    marker = full / "agents" / "business.json"
    assert json.loads(marker.read_text())["failed"]
    (full / "agents" / "sector.json").write_text('{"claims": [], "notes": "a real answer"}')
    state = json.loads((full / "state.json").read_text())
    other = next(m for m in run_settings.REPORT_MODELS["claude"] if m != model)
    run_settings.switch_model(full, "writing", run_settings.SONNET, "usage limit")
    assert marker.exists()  # moving another stage leaves the research record alone
    assert json.loads((full / "state.json").read_text()) == state and state["failures"] == {"business": 2}
    run_settings.switch_model(full, "research", other, "usage limit")
    assert json.loads(marker.read_text())["failed"]  # still missing until the new model has answered
    assert json.loads((full / "state.json").read_text()) == {**state, "failures": {}}
    pipeline.run("EXM", full, lambda _: None)
    assert json.loads(marker.read_text())["claims"] and (full / "agents" / "sector.json").exists()


def pinned(run):
    """The report's settings, pinned as they are when a run starts."""
    return run_settings.snapshot(run) or run_settings.pin(run, run.parent.parent / "settings.json", run.parent.parent)


def switch_after_two_failures(run, area):
    """Record that a research area was left out after two failures, then move research to another model."""
    run_settings.write(run / f"agents/{area}.json", {"claims": [], "notes": "failed twice", "failed": True})
    run_settings.write(run / "state.json", {"wall_seconds": 1.0, "failures": {area: 2}})
    model = pinned(run)["report"]["research"]["model"]
    other = next(m for m in run_settings.REPORT_MODELS["claude"] if m != model)
    run_settings.switch_model(run, "research", other, "usage limit")


@pytest.mark.parametrize("area", ["risks", "rivals"])
def test_a_report_with_a_missing_area_stays_partial_after_a_model_switch(tmp_path, area):
    test_open_questions.finished_run(tmp_path)
    pipeline.layout(tmp_path)
    assert pipeline.publication(tmp_path)[0] == "verified"
    setup = {"report": run_settings.defaults(), "billing": {"claude": "claude-subscription"}, "edgar_contact": ""}
    run_settings.write(tmp_path / run_settings.SNAPSHOT, setup)
    switch_after_two_failures(tmp_path, area)
    pipeline.layout(tmp_path)
    assert pipeline.publication(tmp_path)[0] == "partial"


def test_the_rivals_area_is_asked_again_after_a_model_switch(full, monkeypatch):
    rival = dict(ticker="RVL", name="Rival", basis="named", report=None, claim="peers.c1")
    run_settings.write(full / "rivals.json", [rival])
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *_: [rival])
    asked, real, model = [], agents.run_provider, pinned(full)["report"]["research"]["model"]

    def provider(kind, stage, name, **options):
        asked.append(name)
        if name == "rivals" and options["model"] == model:
            return attempt(name, model, FAILED)
        return real(kind, stage, name, **options)

    monkeypatch.setattr(agents, "run_provider", provider)
    for _ in range(4):
        pipeline.run("EXM", full, lambda _: None)
    assert (full / "writer_review.json").exists() and asked.count("rivals") == 2  # finished without the rivals
    other = next(m for m in run_settings.REPORT_MODELS["claude"] if m != model)
    run_settings.switch_model(full, "research", other, "usage limit")
    pipeline.run("EXM", full, lambda _: None)
    assert asked.count("rivals") == 3 and not json.loads((full / "agents/rivals.json").read_text()).get("failed")


def saved_by_earlier_rules(run, name, field):
    """Mark a saved step 4 file as the work of an earlier version."""
    run_settings.write(run / name, {**json.loads((run / name).read_text(encoding="utf8")), field: "earlier"})


STEP_4_VERSIONS = [("scorecard.json", "rubric_version"), ("valuation.json", "schema_version")]


@pytest.mark.parametrize(("name", "field"), STEP_4_VERSIONS)
def test_a_finished_report_graded_by_earlier_rules_keeps_its_published_file(full, name, field):
    pipeline.run("EXM", full, lambda _: None)
    published, page = pipeline.publication(full), pipeline.publication(full)[1].read_bytes()
    saved_by_earlier_rules(full, name, field)
    for again in (lambda: pipeline.run("EXM", full, lambda _: None), lambda: pipeline.layout(full)):
        with pytest.raises(RuntimeError, match="earlier .*The published report is unchanged. Use a new directory"):
            again()
        assert pipeline.publication(full) == published and published[1].read_bytes() == page


@pytest.mark.parametrize(("name", "field"), STEP_4_VERSIONS)
def test_an_unfinished_report_graded_by_earlier_rules_is_graded_again(full, name, field):
    pipeline.run("EXM", full, lambda _: None)
    current = json.loads((full / name).read_text(encoding="utf8"))[field]
    pipeline.invalidate_publication(full)
    review = json.loads((full / "writer_review.json").read_text(encoding="utf8"))
    run_settings.write(full / "writer_review.json", {**review, "complete": False})
    saved_by_earlier_rules(full, name, field)
    with pytest.raises(RuntimeError, match="earlier .*Run the report again"):
        pipeline.layout(full)
    pipeline.run("EXM", full, lambda _: None)
    assert json.loads((full / name).read_text(encoding="utf8"))[field] == current
    assert pipeline.publication(full)[1]


def test_an_unfinished_report_is_not_graded_against_tables_an_earlier_version_made(full, monkeypatch):
    monkeypatch.setattr(pipeline.structured, "download", lambda *a, **k: 1)
    pipeline.run("EXM", full, lambda _: None)
    pipeline.invalidate_publication(full)
    card = json.loads((full / "scorecard.json").read_text(encoding="utf8"))
    slots = [slot for factor in card["factors"] for slot in factor.get("slots", [])]
    for slot in slots:
        slot["inventory_history"]["sources/sec/primary-table-0000000001-26-000001.txt"] = "earlier"
    run_settings.write(full / "scorecard.json", card)
    saved_by_earlier_rules(full, "company.json", "statement_method")
    pipeline.run("EXM", full, lambda _: None)
    graded = json.loads((full / "scorecard.json").read_text(encoding="utf8"))["factors"]
    assert slots and not [
        gap for factor in graded for slot in factor.get("slots", []) for gap in slot["inventory_gaps"]
    ]
    assert pipeline.publication(full)[1]


def finished(run):
    """Mark a run folder as holding a finished report."""
    run.mkdir(exist_ok=True)
    (run / "FIX-report.html").write_text("finished report")
    return run


def test_a_rerun_that_cannot_start_keeps_the_finished_report(tmp_path, monkeypatch):
    run = finished(tmp_path / "FIX-2026-11-27")
    monkeypatch.setattr(pipeline, "_uses_earlier_method", lambda *a, **k: False)
    monkeypatch.setattr(reader, "check_stop", lambda *a, **k: None)

    def signed_out(*_args, **_kwargs):
        raise RuntimeError("provider signed out")

    monkeypatch.setattr(agents, "require_history", signed_out)
    with pytest.raises(RuntimeError, match="signed out"):
        pipeline.run_held("FIX", run, print)
    assert (run / "FIX-report.html").exists()
    monkeypatch.setattr(agents, "require_history", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "_resume_writer_review", signed_out)
    for spec in research.SPECS:
        run_settings.write(run / "agents" / f"{spec.name}.json", {"claims": [], "notes": ""})
    with pytest.raises(RuntimeError, match="signed out"):
        pipeline.run_held("FIX", run, print)
    assert (run / "FIX-report.html").exists()


@pytest.mark.parametrize(
    ("method", "answer"), [("earlier", "signed out"), (structured.METHOD, "Filing reader stopped")]
)
def test_answers_that_will_be_read_again_need_not_match_the_earlier_reading(tmp_path, monkeypatch, method, answer):
    for name, saved in ("company.json", {"statement_method": method}), (reader.QUESTIONS, {}), (reader.DECISIONS, {}):
        run_settings.write(tmp_path / name, saved)

    def changed(*_args, **_kwargs):
        raise ValueError("The completed filing decisions differ from the sealed responses.")

    def signed_out(*_args, **_kwargs):
        raise RuntimeError("provider signed out")

    monkeypatch.setattr(reader, "_replay", changed)
    monkeypatch.setattr(agents, "require_history", signed_out)
    with pytest.raises(RuntimeError, match=answer):
        pipeline.run_held("FIX", tmp_path, print)


def test_the_finished_report_goes_before_its_inputs_change(tmp_path, monkeypatch):
    run = finished(tmp_path / "FIX-2026-11-27")
    monkeypatch.setattr(reader, "check_stop", lambda *a, **k: None)
    seen = []

    def prepare(*_):
        seen.append(((run / "FIX-report.html").exists(), pipeline.publication(run)[0]))
        raise ConnectionError("SEC unavailable")

    monkeypatch.setattr(pipeline, "_prepare_filings", prepare)
    with pytest.raises(ConnectionError):
        pipeline.run_held("FIX", run, lambda _: None)
    assert seen == [(False, "pending")]


def test_a_paid_codex_answer_survives_a_refused_page(codex_report, monkeypatch):
    route, trace, run, _, _ = codex_report
    route("research-web")
    refused = [True]

    def fetch(url, *_):
        if refused:
            raise sec.SecRefused("HTTP 429")
        return {"id": "sources/web/" + ("a" if url.endswith("release") else "b") * 12 + ".txt"}

    monkeypatch.setattr(web, "fetch_page", fetch)
    with pytest.raises(sec.SecRefused):
        test_codex_transport.research_run(codex_report)
    assert not verify.collect(run)  # an answer whose pages are not archived yet is no evidence
    refused.clear()
    monkeypatch.setattr(agents, "run_stage", lambda *a, **k: pytest.fail("The paid answer was asked for again."))
    spec = next(spec for spec in research.SPECS if spec.name == "sector")
    research.run_all(run, run, codex_report[-1], specs=[spec])
    assert {item["id"]: item["source"][:11] for item in verify.collect(run)} == {
        "sector.filing": "sources/sec", "sector.saved": "sources/web", "sector.invented": "sources/web",
        "sector.missing": "sources/web"}  # fmt: skip
    assert not list((run / "agents").glob("*/sector.json"))


def test_a_claim_repair_that_keeps_failing_is_tried_twice(tmp_path, monkeypatch):
    run, paid, logged = make_run(tmp_path), [], []
    state = {"failures": {}}

    def stage(_run_dir, stage_, name, **options):
        if stage_ == "research":
            paid.append(name)
            return agents.RunResult(name, "m", False, 1.0, 0.1, error=FAILED, tokens={"output_tokens": 5})
        ids = [line[1:-1] for line in options["prompt"].splitlines() if line.startswith("[business.")]
        rows = [dict(id=cid, verdict="supported", reason="fixture") for cid in ids]
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=dict(verdicts=rows), tokens={"output_tokens": 5})

    def record(result):
        if not result.ok:
            state["failures"][result.name] = state["failures"].get(result.name, 0) + 1
            run_settings.write(run / "state.json", state)

    monkeypatch.setattr(agents, "run_stage", stage)
    company = dict(name="Example", ticker="EXM", cik=1, as_of="2026-11-17")
    results = [pipeline._check_research(run, company, {}, logged.append, record) for _ in range(4)]
    assert paid == ["repair-business"] * 2 and results[0] is None
    for items in results[1:]:
        status = {item["id"]: (item["status"], item.get("reason", "")) for item in items}
        assert status["business.c1"][0] == "kept" and status["business.c2"][0] == "dropped"
        assert "word for word" in status["business.c2"][1]  # the original reason stands
    assert not any(line.startswith(runner.STOP_PREFIXES) for line in logged[-1:])


@pytest.mark.parametrize(
    ("line", "paid"),
    [
        ('{"type":"system","apiProvider":"bedrock"', True),
        ('{"loggedIn":true,"authMethod":"api_key"', True),
        ('{"rate_limit_info":{"isUsingOverage":null', True),
        ('{"type":"system","apiKeySource":null', True),
        ('{"type":"x","credits":{"hasCredits":false,"balance":"12.50"', True),
        ('{"type":"assistant","error":"billing_err', True),
        ('{"params":{"error":{"codexErrorInfo":"usageLimitExceeded"', True),
        ('{"type":"system","apiKeySource":"no', False),
        ('{"type":"system","apiKeySource":"none","apiProvider":"firstPar', False),
        ('{"type":"x","credits":{"hasCredits":false,"balance":"0.00"', False),
        ('{"type":"assistant","message":{"content":[{"text":"The \\"apiProvider\\":\\"bedrock\\" setting', False),
    ],
)
def test_a_damaged_line_is_read_by_the_same_rules_as_a_complete_one(line, paid):
    assert provider_auth.paid_text(line.encode()) == paid


REJECTED = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour"}}


@pytest.mark.parametrize(
    ("events", "error", "attempts", "strikes"),
    [([], "timed out", 2, {"business": 2}), ([REJECTED], "timed out", 4, {}), ([REJECTED], "", 4, {})],
    ids=["timeout-without-a-tool", "limit-then-timeout", "limit-then-exit"],
)
def test_a_timeout_counts_as_a_failure_and_a_usage_limit_does_not(full, monkeypatch, events, error, attempts, strikes):
    real, asked = agents.run_provider, []

    def provider(kind, stage, name, **options):
        if stage != "research":
            return real(kind, stage, name, **options)
        asked.append(name)
        said = {"type": "assistant", "message": {"model": options["model"], "content": [{"type": "text"}]}}
        if events:
            said["message"]["content"] = [{"type": "tool_use", "name": "Read"}]
        row = agents.RunResult(name, options["model"], False, 1800.0, None, included_usage=True, auth_tier="max",
                               billing_mode="claude-subscription", validation_stage="research")  # fmt: skip
        return agents._report_result(row, claude_transport.Stream(events=[said, *events], code=1, error=error))

    monkeypatch.setattr(agents, "run_provider", provider)
    for _ in range(4):
        pipeline.run("EXM", full, lambda _: None)
    assert len(asked) == attempts and json.loads((full / "state.json").read_text())["failures"] == strikes


def test_rivals_are_picked_again_once_their_missing_agent_answers(full, monkeypatch):
    peers = next(spec for spec in ALL_SPECS if spec.name == "peers")
    monkeypatch.setattr(research, "SPECS", [*research.SPECS, peers])
    run_settings.write(full / "rivals.json", [])
    run_settings.write(full / "agents/business.json", {"claims": [], "notes": ""})
    switch_after_two_failures(full, "peers")
    saved = []
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *_: saved.append((full / "rivals.json").exists()) or [])
    pipeline.run("EXM", full, lambda _: None)
    assert saved == [False] and not json.loads((full / "agents/peers.json").read_text()).get("failed")


def test_a_model_is_not_switched_while_the_report_is_running(full, capsys):
    switch_after_two_failures(full, "business")
    before = {p.name: p.read_bytes() for p in full.glob("*.json")}
    lock = runlock.RunLock(full)
    assert lock.acquire()
    try:
        current = run_settings.snapshot(full)["report"]["research"]["model"]
        other = next(m for m in run_settings.REPORT_MODELS["claude"] if m != current)
        assert cli.main(["switch-model", str(full), "research", other]) == 2
    finally:
        lock.release()
    assert "running" in capsys.readouterr().out and {p.name: p.read_bytes() for p in full.glob("*.json")} == before
    assert cli.main(["switch-model", str(full), "research", other]) == 0


def test_wrong_ticker_cannot_change_a_saved_report(full):
    report_file = full / "EXM-report.html"
    report_file.write_bytes(b"existing")
    run_settings.write(full / pipeline.PUBLICATION, {"state": "verified"})
    before = {p.name: p.read_bytes() for p in full.iterdir() if p.is_file() and p.name != "run.lock"}
    with pytest.raises(RuntimeError, match="is for EXM"):
        pipeline.run("OTHER", full, lambda _: None)
    assert report_file.read_bytes() == b"existing"
    assert before == {p.name: p.read_bytes() for p in full.iterdir() if p.is_file() and p.name != "run.lock"}


def test_exclusive_lock_during_the_switch_itself(full, monkeypatch):
    def switch(directory, *_):
        assert runlock.held(directory)
        raise ValueError("Rejected")

    monkeypatch.setattr(run_settings, "switch_model", switch)
    assert cli.main(["switch-model", str(full), "research", "other"]) == 2
    assert not runlock.held(full)
