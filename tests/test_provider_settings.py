"""Synthetic provider status, launch and accounting cases."""

import json
import subprocess
from pathlib import Path

import pytest

from metis_lite import agents, claude_transport, provider_auth, run_settings, verify
from metis_lite.claude_transport import models as claude_models


def test_a_save_waits_while_another_program_reads_the_file(tmp_path, monkeypatch):
    replace, refusals = run_settings.Path.replace, []

    def busy(self, target):  # Windows: the desktop app has usage.json open for a moment
        if len(refusals) < 2:
            refusals.append(target)
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return replace(self, target)

    monkeypatch.setattr(run_settings.Path, "replace", busy)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    run_settings.write(tmp_path / "usage.json", [{"name": "research"}])
    assert json.loads((tmp_path / "usage.json").read_text()) == [{"name": "research"}]
    assert len(refusals) == 2 and [p.name for p in tmp_path.iterdir()] == ["usage.json"]


def test_report_defaults_are_validated():
    plan = run_settings.defaults()
    assert run_settings.validate(plan) == plan
    plan["checking"]["effort"] = "made-up"
    try:
        run_settings.validate(plan)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid effort accepted")


def test_default_plan_and_a_filing_pair_on_two_subscriptions():
    plan = run_settings.initial({})
    models = (run_settings.OPUS, run_settings.FABLE, run_settings.OPUS)
    assert [plan["report"][stage]["model"] for stage in run_settings.STAGES] == list(models)
    assert run_settings._billing(plan) == {"claude": "claude-subscription"}
    pair = {**run_settings.reader_default(), "checker_provider": "codex"}
    pair["checker"] = {"model": "gpt-6.2-astra", "effort": "low"}
    mixed = run_settings.initial({"filing_reader": pair})
    assert mixed["filing_reader"] == pair
    assert run_settings._billing(mixed) == {"claude": "claude-subscription", "codex": "chatgpt"}
    assert "filing_reader" not in run_settings.initial({"filing_reader": pair, "filing_reader_mode": "disabled"})


def test_retired_saved_choice_cannot_silently_replace_a_provider():
    settings = {
        "report": {
            "research": {"model": "retired-model", "effort": "medium"},
            "checking": {"model": run_settings.FABLE, "effort": "low"},
        }
    }
    with pytest.raises(ValueError, match="research"):
        run_settings.initial(settings)
    del settings["report"]["research"]
    report = run_settings.initial(settings)["report"]
    assert report["research"] == run_settings.defaults()["research"]
    assert report["checking"] == {"provider": "claude", "model": run_settings.FABLE, "effort": "low"}


def test_cost_is_unknown_when_any_meter_is_missing():
    assert agents.total_cost([{"cost_usd": 0.15}, {"cost_usd": None}]) is None
    assert agents.total_cost([{"cost_usd": 0.15}, {"cost_usd": 0}]) == 0.15


def trace_rows(trace):
    import json

    return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]


def snapshot(path, plan, billing):
    run_settings.write(
        path / run_settings.SNAPSHOT,
        {
            "report": plan,
            "billing": billing,
            "edgar_contact": "Example test@example.com",
        },
        immutable=True,
    )


def stage(run, stage="writing"):
    return agents.run_stage(
        run,
        stage,
        "test-stage",
        prompt="fixture",
        system_prompt="fixture",
        schema={},
        cwd=run,
        log_dir=run / "logs",
        tools=[],
        max_turns=2,
        max_budget=1.0,
    )


def test_claude_only_actual_research_writer_and_checker(fake_clis, tmp_path, monkeypatch):
    from metis_lite import research, writer

    monkeypatch.setenv(provider_auth.OAUTH_TOKEN, "synthetic-only-oauth-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai")
    monkeypatch.setenv("OPENAI_IDENTITY_TOKEN_FILE", "synthetic-path")
    monkeypatch.setenv("FMP_API_KEY", "synthetic-fmp")
    report = run_settings.defaults()
    report["research"].update(model=run_settings.OPUS, effort="medium")
    report["writing"].update(model=run_settings.FABLE, effort="low")
    report["checking"].update(provider="claude", model=run_settings.OPUS, effort="high")
    run = tmp_path / "report"
    snapshot(run, report, {"claude": "claude-subscription"})
    (run / "sources").mkdir()
    (run / "sources" / "sec_index.json").write_text("[]", encoding="utf-8")
    company = dict(
        name="Example", ticker="EXM", cik="1", sic_description="Widgets", fiscal_year_end="1231", as_of="2026-11-25"
    )
    research_runs = research.run_all(run, tmp_path, company, specs=[research.SPECS[0]])
    assert all(result.ok for result in research_runs.values())
    monkeypatch.setattr(writer, "judgment_context", lambda *a, **kw: {})
    monkeypatch.setattr(writer, "task", lambda *_, **__: "synthetic writer input")
    result = writer.write(run, company, [], [], {}, {})
    assert result.ok and result.cost_usd == 0.12 and result.billing_mode == "claude-subscription"
    verdicts = {}
    verify.judge(run / "check", [{"key": "k", "id": "c1", "block": "synthetic"}], "rules", "header", verdicts, None)
    assert verdicts["k"]["verdict"] == "supported"

    rows = trace_rows(fake_clis)
    assert {row["provider"] for row in rows} == {"claude"}
    assert not any(row["token"] for row in rows)
    launches = [row["args"] for row in rows if "--print" in row["args"]]
    assert len([row for row in rows if row["args"][:2] == ["auth", "status"]]) == 2 * len(launches)
    assert [(args[args.index("--model") + 1], args[args.index("--effort") + 1]) for args in launches] == [
        (run_settings.OPUS, "medium"),
        (run_settings.FABLE, "low"),
        (run_settings.OPUS, "high"),
    ]
    assert "--mcp-config" in launches[0]
    for log in run.rglob("*.err"):
        assert "synthetic-only-oauth-token" not in log.read_text(encoding="utf-8")


def test_a_long_check_is_not_cut_off_after_its_answer(fake_clis, tmp_path):
    """Eight checks in seven live reports passed a $0.50 stop, and their finished answers were thrown away."""
    snapshot(tmp_path, run_settings.defaults(), {"claude": "claude-subscription"})
    verify.judge(tmp_path / "check", [{"key": "k", "id": "c1", "block": "fixture"}], "rules", "header", {}, None)
    [launch] = [row["args"] for row in trace_rows(fake_clis) if "--print" in row["args"]]
    assert float(launch[launch.index("--max-budget-usd") + 1]) >= 2 * 0.96  # the largest of them cost $0.96
    ended = {
        "type": "result",
        "subtype": "error_max_budget_usd",
        "is_error": True,
        "errors": ["Reached maximum budget"],
    }
    stream = claude_transport.Stream(events=[ended], code=1)
    result = agents._report_result(agents.RunResult("sentences", "m", False, 1.0, None), stream)
    assert not result.ok and result.error == "Reached maximum budget"


def test_unknown_tokens_observed_cost_and_supported_verdict(fake_clis, tmp_path, monkeypatch):
    snapshot(tmp_path, run_settings.defaults(), {"claude": "claude-subscription"})
    monkeypatch.setenv("METIS_FAKE_NO_METER", "claude")
    usage, cache = [], {}
    verify.judge(
        tmp_path / "check",
        [{"key": "k", "id": "c1", "block": "fixture"}],
        "rules",
        "header",
        cache,
        None,
        on_done=lambda r: usage.append(r.to_json()),
    )
    assert cache["k"]["verdict"] == "supported"
    assert len(usage) == 1 and usage[0]["tokens"] is None and usage[0]["cost_usd"] == 0.12


def test_nonzero_cli_exit_keeps_known_usage_and_failure(fake_clis, tmp_path, monkeypatch):
    snapshot(tmp_path, run_settings.defaults(), {"claude": "claude-subscription"})
    monkeypatch.setenv("METIS_FAKE_EXIT", "claude")
    result = stage(tmp_path)
    assert not result.ok and result.cost_usd == 0.12 and "7" in result.error
    assert len(trace_rows(fake_clis)) == 3


def test_api_key_status_never_launches(fake_clis, tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_FAKE_KEY_MODE", "claude")
    snapshot(tmp_path, run_settings.defaults(), {"claude": "claude-subscription"})
    with pytest.raises(provider_auth.IncludedUsageError, match="sign-in"):
        stage(tmp_path)
    assert len(trace_rows(fake_clis)) == 1


def test_app_resume_pins_settings_and_billing(fake_clis, tmp_path, monkeypatch):
    from metis_lite import app, runner

    a = app.App(tmp_path, tmp_path / "settings.json")
    plan = run_settings.defaults()
    plan["checking"].update(provider="claude", model=run_settings.OPUS, effort="low")
    assert not a.save_settings({"report": plan, "name": "Original", "email": "original@example.com"})
    real_popen = app.subprocess.Popen
    contacts = []

    def popen(command, **kwargs):
        if command[1:3] == ["-m", "metis_lite.runner"]:
            contacts.append(kwargs["env"]["EDGAR_CONTACT"])
            return FinishedProcess()
        return real_popen(command, **kwargs)

    class FinishedProcess:
        def poll(self):
            return 0

    monkeypatch.setattr(app.subprocess, "Popen", popen)
    name = "EXM-2026-11-25"
    assert a.start("EXM", name) == {"id": name}
    path = tmp_path / name
    initial = run_settings.snapshot(path)
    assert initial["report"] == plan
    assert initial["billing"] == {"claude": "claude-subscription"}
    assert not a.save_settings({"report": run_settings.defaults(), "name": "New", "email": "new@example.com"})
    runner.write_status(path, {"state": "stopped"})
    assert a.resume(path) == {"id": name}
    assert run_settings.snapshot(path) == initial
    assert contacts == ["Original original@example.com", "Original original@example.com"]
    second = "NEW-2026-11-25"
    assert a.start("NEW", second) == {"id": second}
    assert run_settings.snapshot(tmp_path / second)["report"] == run_settings.defaults()
    assert contacts[-1] == "New new@example.com"
    assert {row["provider"] for row in trace_rows(fake_clis)} == {"claude"}
    monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", "other@example.com")
    assert "sign-in could not be verified" in a.resume(path)["error"]
    with pytest.raises(provider_auth.IncludedUsageError):
        stage(path)
    assert len(contacts) == 3


def test_research_pipeline_keeps_exact_citations(fake_clis, tmp_path, monkeypatch):
    import json

    from metis_lite import pipeline, research

    run = tmp_path / "report"
    plan = run_settings.defaults()
    plan["checking"].update(provider="claude", model=run_settings.FABLE)
    billing = {"claude": "claude-subscription"}
    snapshot(run, plan, billing)
    source = "sources/sec/10-K_item-1.txt"
    passage = "The company sells widgets to retailers in North America and Europe."
    (run / "sources/sec").mkdir(parents=True)
    (run / source).write_text(passage + "\n", encoding="utf-8")
    (run / "sources/sec_index.json").write_text(
        json.dumps(
            [
                {
                    "id": source,
                    "kind": "sec",
                    "title": "Annual report",
                    "filed": "2026-01-01",
                    "period": "2025-12-31",
                    "form": "10-K",
                    "chars": len(passage),
                    "url": "https://www.sec.gov/Archives/edgar/data/1/0001/report.htm",
                },
            ]
        ),
        encoding="utf-8",
    )
    company = {
        "name": "Example",
        "ticker": "EXM",
        "cik": "1",
        "sic_description": "Widgets",
        "fiscal_year_end": "1231",
        "as_of": "2026-11-25",
        "history": True,
        "structured": True,
        "playbook": None,
    }
    (run / "company.json").write_text(json.dumps(company), encoding="utf-8")
    monkeypatch.setenv("METIS_FAKE_RESEARCH_SOURCE", source)
    monkeypatch.setattr(research, "SPECS", [research.SPECS[0]])
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *_: [])

    # Stop after real research and checking so the synthetic case never renders a report.
    def stop_after_checking(*args, scorecard_history_root):
        assert scorecard_history_root == run.parent
        return False

    monkeypatch.setattr(pipeline, "finish", stop_after_checking)
    assert pipeline.run("EXM", run) == run
    checked = json.loads((run / "claims.json").read_text(encoding="utf-8"))
    assert [(item["source"], item["passage"], item["status"]) for item in checked] == [
        (source, passage, "kept"),
    ]
    usage = json.loads((run / "usage.json").read_text(encoding="utf-8"))
    research_usage = [result for result in usage if result["name"].startswith("business")]
    assert research_usage and {result["billing_mode"] for result in research_usage} == {"claude-subscription"}
    assert usage[-1]["billing_mode"] == "claude-subscription"
    rows = trace_rows(fake_clis)
    assert {row["provider"] for row in rows} == set(billing)


def test_fable_checks_filing_figures_but_never_every_sentence(claude_reader_pair):
    plan = run_settings.initial({})
    assert plan["filing_reader"]["checker"]["model"] == run_settings.FABLE
    assert plan["report"]["checking"]["model"] == run_settings.OPUS
    assert plan["report"]["writing"]["model"] == run_settings.FABLE


def test_automatic_claude_filing_reader_avoids_fable_when_report_does(claude_reader_pair):
    report = {
        "research": {"provider": "claude", "model": run_settings.OPUS, "effort": "high"},
        "writing": {"provider": "claude", "model": run_settings.OPUS, "effort": "high"},
        "checking": {"provider": "claude", "model": run_settings.SONNET, "effort": "medium"},
    }
    plan = run_settings.initial({"report": report})
    assert plan["filing_reader"]["reader"]["model"] == run_settings.OPUS
    assert plan["filing_reader"]["checker"]["model"] == run_settings.SONNET
    # Single non-Fable Claude model across all stages still pairs with Sonnet without touching Fable.
    opus_only = {
        stage: {"provider": "claude", "model": run_settings.OPUS, "effort": "high"} for stage in run_settings.STAGES
    }
    plan_opus = run_settings.initial({"report": opus_only})
    assert plan_opus["filing_reader"]["reader"]["model"] == run_settings.OPUS
    assert plan_opus["filing_reader"]["checker"]["model"] == run_settings.SONNET


@pytest.mark.parametrize("other", [["workspace", "other-user"], ["other-workspace", "user"]])
def test_another_chatgpt_user_or_workspace_cannot_continue_a_report(tmp_path, other):
    run_settings.pin_account(tmp_path, '["workspace","user"]', "codex")
    run_settings.pin_account(tmp_path, '["workspace","user"]', "codex", create=False)
    with pytest.raises(provider_auth.IncludedUsageError, match="ChatGPT sign-in changed"):
        run_settings.pin_account(tmp_path, json.dumps(other), "codex", create=False)


@pytest.mark.parametrize(
    ("content", "declined"),
    [(None, False), (b"{}", False), (b' {"env": {}} ', True), (b"not json", True), (b"[]", True)],
)
def test_only_an_empty_remote_settings_file_is_accepted(fake_clis, tmp_path, content, declined):
    home = provider_auth.Path.home()
    if content is not None:
        (home / ".claude").mkdir()
        (home / ".claude" / "remote-settings.json").write_bytes(content)
    cli, env = provider_auth.command("claude"), provider_auth.environment()
    if declined:
        with pytest.raises(provider_auth.IncludedUsageError):
            provider_auth.validation_auth(cli, env, tmp_path)
    else:
        assert provider_auth.validation_auth(cli, env, tmp_path) == "fixture@example.test"


def test_cli_can_resolve_windows_cache_paths_without_inheriting_credentials(monkeypatch):
    monkeypatch.setenv("SYSTEMDRIVE", "D:")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture")
    child = provider_auth.environment()
    assert child["SYSTEMDRIVE"] == "D:"
    assert "OPENAI_API_KEY" not in child and "ANTHROPIC_API_KEY" not in child


def test_a_contact_the_sec_header_cannot_carry_is_refused(tmp_path, monkeypatch):
    from metis_lite import app, sec

    a = app.App(tmp_path, tmp_path / "settings.json")
    for name, email in (("Łukasz Nowak", "lukasz@example.com"), ("Jane Doe", "李@example.com")):
        assert "Latin letters" in a.save_settings({"name": name, "email": email})
    assert not a.save_settings({"name": "José Núñez", "email": "jose@example.com"})
    monkeypatch.setenv("EDGAR_CONTACT", "Łukasz Nowak lukasz@example.com")
    with pytest.raises(RuntimeError, match="Latin letters"):
        sec.edgar_contact()


def test_a_started_report_can_move_one_stage_to_another_model_of_the_same_subscription(tmp_path):
    # When one model reaches its own usage limit, an unfinished report can finish its stages on another.
    with pytest.raises(ValueError, match="hasn't started"):
        run_settings.switch_model(tmp_path, "research", run_settings.SONNET)
    policy = run_settings.reader_default()
    run_settings.write(tmp_path / run_settings.SNAPSHOT, {
        "report": run_settings.defaults(), "billing": {"claude": "claude-subscription"},
        "edgar_contact": "Example test@example.com", "filing_reader": policy,
        "filing_reader_access": run_settings.reader_access(policy)}, immutable=True)  # fmt: skip
    pinned = run_settings.snapshot(tmp_path)
    moved = run_settings.switch_model(tmp_path, "research", run_settings.SONNET, "usage limit")
    assert moved["report"]["research"]["model"] == run_settings.SONNET and moved["filing_reader"] == policy
    assert moved["switches"][0] | {"at": ""} == {"role": "research", "from": pinned["report"]["research"]["model"],
                                                "to": run_settings.SONNET, "at": "", "reason": "usage limit"}  # fmt: skip
    assert run_settings.snapshot(tmp_path) == moved
    for role, model, message in [("checker", run_settings.SONNET, "sealed"), ("writing", "gpt-5", "Choose one"),
                                 ("research", run_settings.SONNET, "already uses"), ("editor", run_settings.OPUS, "no editor")]:  # fmt: skip
        with pytest.raises(ValueError, match=message):
            run_settings.switch_model(tmp_path, role, model)
    assert run_settings.snapshot(tmp_path) == moved  # a refused switch changes nothing
    writing = run_settings.switch_model(tmp_path, "writing", run_settings.OPUS)
    assert writing["report"]["writing"]["model"] == run_settings.OPUS and len(writing["switches"]) == 2
    assert run_settings.stage_models(writing, "research") == {
        run_settings.SONNET,
        pinned["report"]["research"]["model"],
    }
    # A hand-edited switch can't move the filing reader, repeat a model, or skip the recorded order.
    saved = json.loads((tmp_path / run_settings.SWITCHES).read_text(encoding="utf-8"))
    for bad in ({"role": "reader", "from": policy["reader"]["model"], "to": run_settings.SONNET},
                {"role": "writing", "from": run_settings.OPUS, "to": run_settings.OPUS}, "writing", [saved[0], saved[0]]):  # fmt: skip
        run_settings.write(tmp_path / run_settings.SWITCHES, bad if isinstance(bad, list) else [*saved, bad])
        with pytest.raises(ValueError, match="invalid"):
            run_settings.snapshot(tmp_path)


def test_claude_models_come_from_the_installed_cli(fake_clis, monkeypatch):
    efforts = ["low", "medium", "high", "max"]
    rows = [{"value": "default", "resolvedModel": "claude-opus-9-1", "supportedEffortLevels": efforts},
            {"value": "opus", "resolvedModel": "claude-opus-9-1", "supportedEffortLevels": efforts},
            {"value": "claude-sonnet-9", "supportedEffortLevels": efforts},
            {"value": "sonnet", "supportedEffortLevels": efforts},
            {"value": "claude-haiku-4-5", "resolvedModel": "claude-haiku-4-5"}]  # fmt: skip
    reply = {"type": "control_response", "response": {"subtype": "success", "response": {"models": rows}}}
    monkeypatch.setenv("METIS_FAKE_MODELS", json.dumps(reply))
    assert claude_models() == ["claude-opus-9-1", "claude-sonnet-9"]  # an alias or a model without efforts is left out
    for broken in (
        "",
        "not json",
        "[]",
        "{}",
        '{"type": "control_response", "response": {"response": {"models": [1]}}}',
    ):
        monkeypatch.setenv("METIS_FAKE_MODELS", broken)
        assert claude_models() == []
    monkeypatch.setattr(provider_auth, "command", lambda _: [])
    assert claude_models() == []


def test_a_started_report_can_move_to_a_model_released_after_this_version(tmp_path, monkeypatch):
    run_settings.write(tmp_path / run_settings.SNAPSHOT, {
        "report": run_settings.defaults(), "billing": {"claude": "claude-subscription"},
        "edgar_contact": "Example test@example.com"}, immutable=True)  # fmt: skip
    monkeypatch.setattr(run_settings.claude_transport, "models", lambda: ["claude-opus-9-1"])
    with pytest.raises(ValueError, match=r"Choose one of: claude-opus-9-1\."):
        run_settings.switch_model(tmp_path, "research", "claude-opus-9-2")
    moved = run_settings.switch_model(tmp_path, "research", "claude-opus-9-1")
    assert moved["report"]["research"]["model"] == "claude-opus-9-1"


def test_a_started_report_cannot_move_to_a_codex_model_without_its_effort(tmp_path, monkeypatch):
    plan = {role: {"provider": "codex", "model": "gpt-6.3-astra", "effort": "ultra"} for role in run_settings.STAGES}
    run_settings.write(tmp_path / run_settings.SNAPSHOT, {
        "report": plan, "billing": {"codex": run_settings.BILLING["codex"]},
        "edgar_contact": "Example test@example.com"}, immutable=True)  # fmt: skip
    offered = {"gpt-9-small": ["low"], "gpt-9-large": ["low", "ultra"]}
    monkeypatch.setattr(run_settings.codex_auth, "status", lambda: {"state": "connected", "models": offered})
    with pytest.raises(ValueError, match="gpt-9-small does not offer ultra effort"):
        run_settings.switch_model(tmp_path, "research", "gpt-9-small")
    assert not (tmp_path / run_settings.SWITCHES).exists()
    moved = run_settings.switch_model(tmp_path, "research", "gpt-9-large")
    assert moved["report"]["research"] == {"provider": "codex", "model": "gpt-9-large", "effort": "ultra"}


def test_the_model_list_survives_a_file_left_in_its_folder(monkeypatch):
    left, row = [], {"value": "claude-opus-9-1", "supportedEffortLevels": ["high"]}
    answer = {"type": "control_response", "response": {"response": {"models": [row]}}}

    def leave_a_file_open(args, cwd, **_):
        left.append((Path(cwd) / "log.txt").open("w"))  # Windows can't delete it while it is open
        return subprocess.CompletedProcess(args, 0, json.dumps(answer).encode(), b"")

    monkeypatch.setattr(run_settings.claude_transport.subprocess, "run", leave_a_file_open)
    assert claude_models() == ["claude-opus-9-1"]
    left[0].close()
