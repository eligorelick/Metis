"""Exercise independent subscription routes through the report settings and stage runner."""

from pathlib import Path

import pytest

from metis_lite import agents, app, codex_auth, codex_transport, provider_auth, run_settings

CATALOG = {"codex-research": ["low", "high"], "codex-check": ["low", "medium"]}


@pytest.mark.parametrize("providers", [("claude",) * 3, ("codex",) * 3, ("codex", "claude", "codex")])
def test_saved_stage_routes(tmp_path, monkeypatch, providers):
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    directory = settings.runs_root / "EXM-2026-11-17"
    calls = []
    auth = {"codex": "account-a", "claude": "account-b"}

    def claude_auth(*_):
        assert "claude" in providers
        return auth["claude"]

    def codex_catalog():
        assert "codex" in providers
        return auth["codex"], CATALOG

    monkeypatch.setattr(provider_auth, "validation_auth", claude_auth)
    monkeypatch.setattr(codex_transport, "account_catalog", codex_catalog)
    monkeypatch.setattr(codex_auth, "status", lambda: {"state": "connected", "models": CATALOG})

    def claude(name, *, model, effort, **_):
        calls.append(("claude", model, effort))
        return agents.RunResult(name, model, True, 0, 0, models_used=[model])

    def codex(*, model, effort, pin, **_):
        pin(auth["codex"])
        calls.append(("codex", model, effort))
        return codex_transport.Result(model, {"summary": "fixture"}, {"input_tokens": 1, "output_tokens": 2})

    monkeypatch.setattr(agents, "_run_stage", claude)
    monkeypatch.setattr(codex_transport, "launch", codex)
    report = run_settings.defaults()
    for stage, provider in zip(run_settings.STAGES, providers, strict=True):
        if provider == "codex":
            report[stage] = {"provider": provider, "model": "codex-check" if stage == "checking" else "codex-research",
                             "effort": "medium" if stage == "checking" else "high"}  # fmt: skip
    assert settings.save_settings({"report": report, "name": "Test User", "email": "me@example.test"}) == ""
    saved = run_settings.pin(directory, settings.settings_file, tmp_path)
    if providers == ("codex",) * 3:
        assert saved["filing_reader"] == {
            "provider": "codex",
            "reader": {"model": "codex-research", "effort": "low"},
            "checker": {"model": "codex-check", "effort": "low"},
        }
    if "codex" in providers:
        bad = {**report, "checking": {"provider": "codex", "model": "codex-check", "effort": "high"}}
        assert "does not offer high effort" in settings.save_settings({"report": bad})
    assert settings.save_settings({"report": run_settings.defaults(), "filing_reader_mode": "disabled"}) == ""
    assert run_settings.pin(directory, settings.settings_file, tmp_path) == saved
    for stage in run_settings.STAGES:
        result = agents.run_stage(
            directory, stage, stage, prompt="fixture", system_prompt="fixture", schema={}, cwd=directory
        )
        assert result.ok
    assert calls == [(row["provider"], row["model"], row["effort"]) for row in report.values()]
    for provider in set(providers):
        (directory / run_settings.ACCOUNT_FILES[provider]).unlink()
        original = auth[provider]
        auth[provider] = "another-account"
        with pytest.raises(provider_auth.IncludedUsageError, match="sign-in changed"):
            run_settings.pin(directory, settings.settings_file, tmp_path)
        auth[provider] = original
        assert run_settings.pin(directory, settings.settings_file, tmp_path) == saved
    (directory / run_settings.SNAPSHOT).unlink()
    with pytest.raises(ValueError, match="pinned report settings are missing"):
        run_settings.pin(directory, settings.settings_file, tmp_path)


def test_invalid_defaults_block_start_and_save_without_overwriting_file(tmp_path):
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    settings.settings_file.write_text("{", encoding="utf-8")
    assert "could not be read" in settings.settings_view()["error"]
    assert "could not be read" in settings.save_settings({"filing_reader_mode": "disabled"})
    with pytest.raises(ValueError, match="could not be read"):
        run_settings.pin(tmp_path / "report", settings.settings_file, tmp_path)
    assert settings.settings_file.read_text(encoding="utf-8") == "{"
    assert not (tmp_path / "report").exists()


def test_partial_save_preserves_legacy_stage_choices(tmp_path):
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    legacy = run_settings.defaults()
    legacy["research"]["model"] = run_settings.OPUS
    for choice in legacy.values():
        del choice["provider"]
    run_settings.write(settings.settings_file, {"report": legacy})
    assert settings.save_settings({"filing_reader_mode": "disabled"}) == ""
    assert run_settings.validate(settings.settings()["report"]) == run_settings.validate(legacy)


def test_invalid_market_source_returns_settings_error(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MARKET_SOURCE", "invalid")
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    assert "METIS_MARKET_SOURCE" in settings.settings_view()["error"]


@pytest.mark.parametrize("broken_policy", [{}, "codex"])
def test_invalid_saved_filing_policy_cannot_fall_back_to_a_different_pair(tmp_path, broken_policy):
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    run_settings.write(settings.settings_file, {"filing_reader": broken_policy})
    assert "both filing roles" in settings.save_settings({"filing_reader_mode": "automatic"})
    with pytest.raises(ValueError, match="both filing roles"):
        run_settings.pin(tmp_path / "report", settings.settings_file, tmp_path)
    assert settings.settings()["filing_reader"] == broken_policy


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        ([("commentary", "{}"), ("partial_answer", "{}")], ""),
        ([("commentary", "progress"), ("final_answer", "final")], "final"),
        ([(None, "legacy")], "legacy"),
        ([(None, "previous"), ("final_answer", "")], ""),
    ],
)
def test_only_completed_codex_answers_enter_the_report(messages, expected):
    events = [
        {
            "method": "item/completed",
            "params": {"threadId": "t", "turnId": "u", "item": {"type": "agentMessage", "phase": phase, "text": text}},
        }
        for phase, text in messages
    ]
    events.append({"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "u", "status": "completed"}}})

    class Client:
        def wait(self, predicate):
            event = events.pop(0)
            assert predicate(event)
            return event

    assert (
        codex_transport._collect(Client(), "fixture", codex_transport.Result("test"), "t", "u", False, False)
        == expected
    )


def test_codex_rejects_server_request_while_waiting_for_rpc_response():
    import io
    from types import SimpleNamespace

    proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO('{"method":"approval/request","id":10}\n'))
    with pytest.raises(provider_auth.IncludedUsageError, match="interactive action"):
        codex_auth.Server(proc).call("turn/start")


@pytest.mark.parametrize("outcome", ["ready", "denied", "account changed"])
def test_chatgpt_signin_checks_inference_and_supports_refresh_and_disconnect(tmp_path, monkeypatch, outcome):
    import threading
    from contextlib import nullcontext

    calls = []

    class Server:
        def call(self, method, **params):
            calls.append((method, params))
            if method == "account/login/start":
                return {"authUrl": "https://auth.openai.com/authorize", "loginId": "test"}
            if method == "account/read":
                return {"account": {"type": "chatgpt", "planType": "pro"}, "requiresOpenaiAuth": True}
            assert method == "account/logout"
            return {}

        def wait(self, predicate):
            event = {"method": "account/login/completed", "params": {"loginId": "test", "success": True}}
            assert predicate(event)
            return event

    def infer(*, pin, model, effort, **_):
        calls.append(("inference", (model, effort)))
        pin("other" if outcome == "account changed" else "user")
        answer = {"status": "ready"} if outcome == "ready" else None
        return codex_transport.Result(model, answer, {"input_tokens": 8, "output_tokens": 3})

    monkeypatch.setattr(codex_auth, "server", lambda **_: nullcontext(Server()))
    monkeypatch.setattr(codex_transport, "_identity", lambda _: "user")
    monkeypatch.setattr(codex_auth, "models", lambda _: CATALOG)
    monkeypatch.setattr(codex_transport, "launch", infer)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(codex_auth, "_login_error", "")
    monkeypatch.setattr(codex_auth, "_pending", True)
    ready = threading.Event()
    result = {}
    codex_auth._login(ready, result)
    assert ready.is_set() and result == {"url": "https://auth.openai.com/authorize"}
    assert len([method for method, _ in calls if method == "inference"]) == 1
    assert ("inference", ("codex-research", "low")) in calls
    error = codex_auth.status().get("error")
    if outcome == "ready":
        assert not error
    else:
        assert ("inference check failed" if outcome == "denied" else "account changed") in error
    refresh = codex_auth.connection("refresh")
    if outcome == "ready":
        assert refresh == {"error": ""} and ("account/read", {"refreshToken": True}) in calls
    else:
        assert refresh["error"] and codex_auth.status()["state"] == "disconnected"
    assert codex_auth.connection("disconnect") == {"error": ""}
    assert calls[-1] == ("account/logout", {})


def test_codex_billing_change_before_turn_blocks_inference(tmp_path, monkeypatch):
    from contextlib import nullcontext

    class Server:
        events = [{"method": "account/rateLimits/updated", "params": {"rateLimits": {"usingCredits": True}}}]

        def call(self, method, **params):
            assert method == "thread/start"
            return {"model": params["model"], "modelProvider": "openai", "thread": {"id": "t"}}

    monkeypatch.setattr(codex_auth, "server", lambda **_: nullcontext(Server()))
    monkeypatch.setattr(codex_auth, "models", lambda _: CATALOG)
    monkeypatch.setattr(codex_transport, "_identity", lambda _: "fixture")
    with pytest.raises(provider_auth.IncludedUsageError, match="paid credits"):
        codex_transport.launch(model="codex-check", effort="low", prompt="", system_prompt="", schema={}, cwd=tmp_path,
                               timeout=10, pin=lambda _: None)  # fmt: skip


@pytest.mark.parametrize(
    ("notice", "accounts", "error"),
    [
        # Codex 0.172 announces workspace routing for the signed-in account right after startup.
        ({"authMode": "chatgpt", "planType": "pro", "reason": "workspaceRoutingReady"}, ["fixture"] * 3, ""),
        ({"authMode": None, "planType": None}, ["fixture"], "paid credits"),
        ({"authMode": "apikey", "planType": None}, ["fixture"], "paid credits"),
        ({"authMode": "chatgpt", "planType": "pro"}, ["fixture", "another"], "account changed"),
    ],
)
def test_codex_account_notice_is_reverified_not_assumed_changed(tmp_path, monkeypatch, notice, accounts, error):
    from contextlib import nullcontext

    calls = []
    identities = iter(accounts)

    class Server:
        events = [{"method": "account/updated", "params": notice}]

        def call(self, method, **params):
            calls.append(method)
            if method == "thread/start":
                return {"model": params["model"], "modelProvider": "openai", "thread": {"id": "t"}}
            assert method == "turn/start"
            return {"turn": {"id": "u"}}

        def wait(self, predicate):
            event = {
                "method": "turn/completed",
                "params": {"threadId": "t", "turn": {"id": "u", "status": "completed"}},
            }
            assert predicate(event)
            return event

    monkeypatch.setattr(codex_auth, "server", lambda **_: nullcontext(Server()))
    monkeypatch.setattr(codex_auth, "models", lambda _: CATALOG)
    monkeypatch.setattr(codex_transport, "_identity", lambda _: next(identities))

    def launch():
        return codex_transport.launch(model="codex-check", effort="low", prompt="", system_prompt="", schema={},
                                      cwd=tmp_path, timeout=10, pin=lambda _: None)  # fmt: skip

    if error:
        with pytest.raises(provider_auth.IncludedUsageError, match=error):
            launch()
        assert calls == ["thread/start"]
    else:
        assert launch().error
        assert calls == ["thread/start", "turn/start"]
        assert next(identities, None) is None
    assert Server.events == []


def test_codex_account_notice_during_turn_is_reverified(monkeypatch):
    events = [
        {"method": "account/updated", "params": {"authMode": "chatgpt", "reason": "workspaceRoutingReady"}},
        {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "u", "status": "completed"}}},
    ]

    class Client:
        def wait(self, predicate):
            event = events.pop(0)
            assert predicate(event)
            return event

    monkeypatch.setattr(codex_transport, "_identity", lambda _: "another")
    with pytest.raises(provider_auth.IncludedUsageError, match="account changed"):
        codex_transport._collect(Client(), "fixture", codex_transport.Result("test"), "t", "u", False, False)


def test_oversized_filing_remains_intact_in_user_message(tmp_path, monkeypatch):
    from contextlib import nullcontext

    packet = "example " * 140000
    calls = []

    class Server:
        events = []

        def call(self, method, **params):
            calls.append(method)
            if method == "thread/start":
                assert params["developerInstructions"] == "stage instructions"
                return {"model": params["model"], "modelProvider": "openai", "thread": {"id": "t"}}
            if method == "thread/inject_items":
                assert params == {
                    "threadId": "t",
                    "items": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": packet}]}],
                }
                return {}
            assert method == "turn/start" and len(params["input"][0]["text"]) < 100
            return {"turn": {"id": "u"}}

        def wait(self, predicate):
            event = {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "u", "status": "failed"}}}
            assert predicate(event)
            return event

    monkeypatch.setattr(codex_auth, "server", lambda **_: nullcontext(Server()))
    monkeypatch.setattr(codex_auth, "models", lambda _: CATALOG)
    monkeypatch.setattr(codex_transport, "_identity", lambda _: "fixture")
    result = codex_transport.launch(model="codex-check", effort="low", prompt=packet, system_prompt="stage instructions",
                                    schema={}, cwd=tmp_path, timeout=10, pin=lambda _: None)  # fmt: skip
    assert result.error
    assert calls == ["thread/start", "thread/inject_items", "turn/start"]


def test_codex_turn_rejects_expired_oauth_without_attempting_inference(monkeypatch):
    from contextlib import contextmanager

    observed = []

    class Server:
        def call(self, method, **_):
            observed.append(method)
            return {"account": None, "requiresOpenaiAuth": True}

    @contextmanager
    def server(**_):
        yield Server()

    monkeypatch.setattr(codex_auth, "server", server)
    with pytest.raises(provider_auth.IncludedUsageError, match="session expired"):
        codex_transport.launch(model="codex-research", effort="low", prompt="fixture", system_prompt="fixture",
                               schema={}, cwd=Path.cwd(), timeout=10, pin=lambda _: None)  # fmt: skip
    assert observed == ["account/read"]


@pytest.mark.parametrize("route", ["claude", "codex", "mixed"])
def test_subscription_report_through_publication(tmp_path, monkeypatch, fake_clis, route):
    import json
    import sys

    from metis_lite import pipeline, research

    # The provider subprocess speaks stdio and emits one metered turn for the real stage contracts.
    fixture = tmp_path / "codex.py"
    fixture.write_text(
        """
import json, os, re, sys

assert sys.argv[1] == "app-server"
assert "OPENAI_API_KEY" not in os.environ
assert 'cli_auth_credentials_store="keyring"' in sys.argv
assert os.path.basename(os.environ["CODEX_HOME"]) == "codex"

def send(row):
    print(json.dumps(row), flush=True)

for line in sys.stdin:
    event = json.loads(line)
    method, params = event["method"], event["params"]
    if "id" not in event:
        continue
    result = {}
    if method == "account/read":
        result = {"account": {"type": "chatgpt", "planType": "pro"}, "requiresOpenaiAuth": True, "userId": "fixture-user"}
    elif method == "account/rateLimits/read":
        result = {"accountId": "fixture", "ordinaryUsageAllowed": True,
                  "rateLimits": {"planType": "pro", "primary": {"usedPercent": 2},
                                 "credits": {"hasCredits": False, "unlimited": False, "balance": "0"}}}
    elif method == "model/list":
        result = {"data": [{"model": model, "supportedReasoningEfforts": [{"reasoningEffort": effort}]}
                           for model, effort in [("codex-research", "high"), ("codex-writer", "medium"),
                                                 ("codex-check", "low")]]}
    elif method == "thread/start":
        send({"method": "account/updated", "params": {"authMode": "chatgpt", "reason": "workspaceRoutingReady"}})
        assert params["allowProviderModelFallback"] is False
        assert params["modelProvider"] == "openai" and params["ephemeral"]
        result = {"thread": {"id": "thread"}, "model": params["model"], "modelProvider": "openai"}
    elif method == "turn/start":
        send({"method": "account/updated", "params": {"authMode": "chatgpt"}})
        model = params["model"]
        expected = {"codex-research": "high", "codex-writer": "medium", "codex-check": "low"}
        assert expected[model] == params["effort"]
        fields = params["outputSchema"]["properties"]
        answers = {name: "" if field["type"] == "string" else [] for name, field in fields.items()}
        passage = "Example sells widgets to retailers."
        if "claims" in fields:
            claim = dict.fromkeys(fields["claims"]["items"]["required"], "")
            claim.update(id="c1", question="G01.03", text=passage, passage=passage, source="sources/sec/10-K_item-1.txt")
            answers["claims"] = [claim]
        if "sections" in fields:
            answers["sections"] = [{"key":"summary","paragraphs":[{"heading":"","sentences":[
                {"text":passage,"cites":["business.c1"]}]}],"meaning":{"heading":"","sentences":[]},"tables":[]}]
        if "verdicts" in fields:
            keys = re.findall(r"^\\[([\\w.~:-]+)\\]$", params["input"][0]["text"], re.M)
            answers["verdicts"] = [{"id": key, "verdict": "supported", "reason": "fixture"} for key in keys]
        context = {"threadId": "thread", "turnId": "turn"}
        send({"method": "item/completed", "params": {**context, "item": {
            "type": "agentMessage", "text": json.dumps(answers)}}})
        send({"method": "thread/tokenUsage/updated", "params": {**context,
              "tokenUsage": {"total": {"inputTokens": 8, "outputTokens": 3}}}})
        send({"method": "turn/completed", "params": {**context,
              "turn": {"id": "turn", "status": "completed"}}})
        result = {"turn": {"id": "turn"}}
    send({"id": event["id"], "result": result})
""",
        encoding="utf-8",
    )
    command = provider_auth.command
    monkeypatch.setattr(provider_auth, "command", lambda provider: (
        [sys.executable, str(fixture)] if provider == "codex" else command(provider)
    ))  # fmt: skip
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-api-key-must-not-be-passed")
    report = {
        stage: {"provider": "codex", "model": f"codex-{model}", "effort": effort}
        for stage, model, effort in zip(run_settings.STAGES, ("research", "writer", "check"), ("high", "medium", "low"), strict=True)
    }  # fmt: skip
    if route == "claude":
        report = run_settings.defaults()
    if route == "mixed":
        report["writing"] = {**run_settings.defaults()["writing"], "model": run_settings.OPUS}
    settings = app.App(tmp_path / "runs", tmp_path / "settings.json")
    setup = {"report": report, "filing_reader_mode": "disabled", "name": "Test", "email": "test@example.test"}
    assert settings.save_settings(setup) == ""
    run = settings.runs_root / "EXM-2026-11-17"
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    monkeypatch.setattr(research, "SPECS", [research.SPECS[0]])
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *_: [])
    # Supply a saved SEC filing. Everything from research through publication runs normally.
    source = "sources/sec/10-K_item-1.txt"
    passage = "Example sells widgets to retailers."
    (run / source).parent.mkdir(parents=True)
    (run / source).write_text(passage, encoding="utf-8")
    monkeypatch.setenv("METIS_FAKE_RESEARCH_SOURCE", source)
    run_settings.write(run / "sources/sec_index.json", [{"id": source, "kind": "sec", "title": "Annual report",
                       "filed": "2026-01-01", "form": "10-K", "period": "2025-12-31", "chars": len(passage),
                       "url": "https://www.sec.gov/Archives/edgar/data/1/0001/report.htm"}])  # fmt: skip
    run_settings.write(run / "company.json", dict(name="Example", ticker="EXM", cik="1", sic_description="Widgets",
                       fiscal_year_end="1231", as_of="2026-11-17", history=True, structured=True, playbook=None))  # fmt: skip
    assert pipeline.run("EXM", run) == run
    assert pipeline.publication(run)[1] == run / "EXM-report.html"
    kept = json.loads((run / "claims_for_writer.json").read_text())
    assert any(row["passage"] == passage and row["status"] == "kept" for row in kept)
    usage = json.loads((run / "usage.json").read_text())
    assert {row["validation_stage"] for row in usage} == set(report)
    for row in usage:
        choice = report[row["validation_stage"]]
        assert row["ok"] and row["model"] == choice["model"]
        assert row["billing_mode"] == run_settings.BILLING[choice["provider"]]
        assert row["models_used"] == [choice["model"]]
    if route == "codex":
        assert not fake_clis.exists()


@pytest.mark.parametrize("observed", [[], ["other"], ["selected", "other"], ["selected"]])
def test_claude_accepts_only_the_attested_stage_model(observed):
    from metis_lite import claude_transport

    events = [{"type": "assistant", "message": {"model": model}} for model in observed]
    events.append({"type": "result", "structured_output": {}})
    result = agents._report_result(
        agents.RunResult("stage", "selected", False, 0, None), claude_transport.Stream(events=events, code=0)
    )
    assert result.ok == (observed == ["selected"])
    assert result.models_used == observed
