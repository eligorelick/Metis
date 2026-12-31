"""Offline contracts for the tool-free Claude subscription reader."""

import json

import pytest

from metis_lite import reader_provider as rp
from metis_lite import run_settings

pytestmark = pytest.mark.usefixtures("claude_reader_pair")


def fixture():
    end = "2025-12-31"
    request = {"id": "assets", "metric": "total_assets", "start": "", "end": end}
    packet = {"requests": [request], "sections": ["Total assets | 1,000"]}
    answer = {
        "request_id": "assets",
        "status": "located",
        "value": "1000",
        "scale": "millions",
        "quote": "Total assets",
        "start": "",
        "end": end,
    }
    checker = {"checker_provider": "codex", "checker": {"model": "gpt-6.2-astra", "effort": "low"}}
    return rp._Batch(packet, {**run_settings.reader_default(), **checker}), answer


def events(model, response, usage=None):
    return [
        {"type": "system", "subtype": "init", "apiKeySource": "none", "model": model, "tools": [], "mcp_servers": []},
        {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": json.dumps(response)}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(response), "usage": usage},
    ]


@pytest.mark.parametrize("bad", ["malformed", "extra", "duplicate", "foreign", "missing"])
def test_responses_require_one_transcription_per_field(bad):
    batch, answer = fixture()
    output = {"answers": [answer]}
    assert batch.answers("reader", " ```json\n" + json.dumps(output) + "\n```", None)[0][0] == answer
    # JPM and AAPL, December 2026: a reader that explained itself after the block had its whole filing thrown away.
    noted = "```json\n" + json.dumps(output) + "\n```\n\n- **CET1 ratio:** the Standardized approach binds."
    assert batch.answers("reader", noted, None)[0][0] == answer
    invalid = {
        "malformed": "...",
        "extra": {"answers": [{**answer, "table_cell": "1"}]},
        "duplicate": {"answers": [answer, answer]},
        "foreign": {"answers": [{**answer, "request_id": "not-in-this-packet"}]},
        "missing": {"answers": []},
    }[bad]
    assert batch.answers("reader", invalid, None) == []


def test_omitted_field_does_not_discard_other_transcriptions():
    batch, answer = fixture()
    request = {**batch.packet["requests"][0], "id": "debt", "metric": "total_debt"}
    batch = rp._Batch({**batch.packet, "requests": [*batch.packet["requests"], request]}, batch.policy)
    assert [row for row, _ in batch.answers("reader", {"answers": [answer]}, None)] == [answer]
    # U.S. Bancorp, December 2026: one question answered twice, or a sentence before the JSON, lost a whole filing.
    twice = [{**answer, "request_id": "debt", "value": value} for value in ("2442", "226")]
    said = "The equity statement gives no total.\n" + json.dumps({"answers": [answer]})
    for output in ({"answers": [answer, *twice]}, said):
        assert [row for row, _ in batch.answers("reader", output, None)] == [answer]


def test_blind_pinned_pair_uses_identical_inputs_and_reopens_immutable_records(tmp_path, monkeypatch):
    batch, answer = fixture()
    calls = []

    def run(provider, stage, role, *, model, prompt, pin, **kwargs):
        pin("fixture-codex" if provider == "codex" else "a" * 64)
        calls.append((provider, role, model, prompt))
        return rp.agents.RunResult(role, model, True, 0, None, output={"answers": [answer]}, tokens=None)

    monkeypatch.setattr(rp.agents, "run_provider", run)
    first = rp.responses(tmp_path, [batch], generate=True)
    assert [c[:2] for c in calls] == [("claude", "reader"), ("codex", "checker")]
    assert calls[0][3] == calls[1][3]
    assert rp.responses(tmp_path, [batch], generate=True) == first
    assert rp.responses(tmp_path, [batch], generate=False) == first
    assert len(calls) == 2
    path = tmp_path / ".paired-reader" / batch.key / "reader.json"
    path.write_text(path.read_text().replace("located", "missing"))
    with pytest.raises(rp.ReaderProviderError, match="Saved reader response"):
        rp.responses(tmp_path, [batch], generate=False)


def test_reader_process_is_isolated_and_does_not_receive_api_credentials(tmp_path, monkeypatch, fake_clis):
    batch, answer = fixture()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("METIS_FAKE_READER_ANSWER", json.dumps({"answers": [answer]}))
    with pytest.raises(rp.ReaderProviderError, match="credential"), rp._session():
        pass
    with rp.report_environment(), rp._session() as (cli, env, isolated):
        assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} & env.keys()
        rp._claude(cli, env, isolated, run_settings.OPUS, batch.prompt, lambda _: None)
    trace = [json.loads(line) for line in fake_clis.read_text().splitlines()]
    assert [row["args"][0] for row in trace] == ["auth", "--print", "auth"]
    assert trace[1]["cwd"] != str(tmp_path)
    args = trace[1]["args"]
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--disallowedTools") + 1] == "*"
    assert json.loads(args[args.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert {"--strict-mcp-config", "--no-session-persistence"} <= set(args)


@pytest.mark.parametrize("failure", ["overage", "credential", "fallback", "extra-tool", "tool-use", "mcp"])
def test_stream_rejects_unverified_route_or_execution(failure, monkeypatch, fake_clis, tmp_path):
    model = "claude-opus-5-5"
    init, assistant, result = events(model, {"answers": []})
    rate = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}
    if failure == "overage":
        rate["rate_limit_info"]["isUsingOverage"] = True
    elif failure == "credential":
        init["apiKeySource"] = "ANTHROPIC_API_KEY"
    elif failure == "fallback":
        result["modelUsage"] = {"a-different-model": {}}
    elif failure == "extra-tool":
        init["tools"] = ["Bash"]
    elif failure == "tool-use":
        assistant["message"]["content"] = [{"type": "tool_use", "name": "Read"}]
    elif failure == "mcp":
        init["mcp_servers"] = [{"name": "other", "status": "connected"}]
    monkeypatch.setenv("METIS_FAKE_READER_STREAM", json.dumps([init, rate, assistant, result]))
    with pytest.raises(rp.ReaderProviderError):
        rp._claude(
            rp.provider_auth.command("claude"),
            rp.provider_auth.environment(),
            tmp_path,
            model,
            "fixture",
            lambda _: None,
        )


@pytest.mark.parametrize("phase", ["before", "after", "changed"])
def test_account_failure_prevents_completed_response(tmp_path, monkeypatch, phase, fake_clis):
    batch, _ = fixture()
    monkeypatch.setenv("METIS_FAKE_READER_ANSWER", json.dumps({"answers": []}))
    states = iter(
        ["fixture", "different"] if phase == "changed" else (["fixture", None] if phase == "after" else [None])
    )

    def auth(*args):
        state = next(states)
        if state is None:
            raise RuntimeError("extra usage not verified")
        return state

    monkeypatch.setattr(rp.provider_auth, "validation_auth", auth)
    with rp.report_environment(), pytest.raises(rp.ReaderProviderError):
        rp.responses(tmp_path, [batch], generate=True)
    sent = fake_clis.read_text().splitlines() if fake_clis.exists() else []
    assert len(sent) == int(phase != "before")
    assert rp.responses(tmp_path, [batch], generate=False) == ([], [])


def test_unrecognized_reservation_cannot_restart_generation(tmp_path):
    batch, _ = fixture()
    state = tmp_path / ".paired-reader" / batch.key
    state.mkdir(parents=True)
    (state / "unknown.json").touch()
    with pytest.raises(rp.ReaderProviderError, match="Unrecognized reader state"):
        rp.responses(tmp_path, [batch], generate=True)


@pytest.mark.parametrize("recovers", [False, True])
@pytest.mark.parametrize("failure", ["tool", "transport"])
def test_reader_retries_a_stop_once_and_continues(tmp_path, monkeypatch, recovers, failure):
    batch, answer = fixture()
    next_batch = rp._Batch({**batch.packet, "sections": ["Other filing"]}, batch.policy)
    calls = []

    def run(provider, stage, role, *, model, prompt, pin, cwd, **kwargs):
        pin("fixture-codex" if provider == "codex" else "a" * 64)
        calls.append((cwd.name, role))
        count = calls.count((batch.key, "checker"))
        if cwd.name == batch.key and role == "checker" and (count == 1 or not recovers):
            return rp.agents.RunResult(
                role,
                model,
                False,
                0,
                None,
                policy_violation="Codex tried to use a tool outside the stage policy." if failure == "tool" else "",
                error="Transport timed out." if failure == "transport" else "",
            )
        return rp.agents.RunResult(role, model, True, 0, None, output={"answers": [answer]}, tokens=None)

    monkeypatch.setattr(rp.agents, "run_provider", run)
    first = rp.responses(tmp_path, [batch, next_batch], generate=True)
    assert calls == [
        (batch.key, "reader"),
        (batch.key, "checker"),
        (batch.key, "checker"),
        (next_batch.key, "reader"),
        (next_batch.key, "checker"),
    ]
    assert len(first[0]) == (4 if recovers else 3)
    assert rp.responses(tmp_path, [batch, next_batch], generate=False) == first
    assert rp.responses(tmp_path, [batch, next_batch], generate=True) == first
    assert len(calls) == 5


def test_included_usage_limit_raises_resumable_error_with_model_and_reset(tmp_path, monkeypatch, fake_clis):
    batch, _ = fixture()
    model = run_settings.FABLE
    stream = [
        {"type": "system", "subtype": "init", "apiKeySource": "none", "model": model, "tools": []},
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "rejected",
                "rateLimitType": "seven_day_overage_included",
                "isUsingOverage": False,
                "overageStatus": "rejected",
            },
        },
        {
            "type": "assistant",
            "error": "rate_limit",
            "api_error_status": 429,
            "api_error_type": "rate_limit_error",
            "api_error": "usage_limit_reached",
            "plan_limit_line": "You've hit your Fable limit · resets Dec 13, 7pm (America/Denver)",
            "message": {"model": model, "content": [{"type": "text", "text": "You've hit your Fable limit"}]},
        },
        {"type": "result", "subtype": "error", "is_error": True, "result": "You've hit your Fable limit"},
    ]
    monkeypatch.setenv("METIS_FAKE_READER_STREAM", json.dumps(stream))
    with rp.report_environment(), pytest.raises(rp.ResumableReaderError) as exc:
        rp._claude(
            rp.provider_auth.command("claude"),
            rp.provider_auth.environment(),
            tmp_path,
            model,
            batch.prompt,
            lambda _: None,
        )
    assert not isinstance(exc.value, (rp.SubscriptionStop, rp.ReaderResponseError))
    assert model in str(exc.value) and "resets Dec 13, 7pm" in str(exc.value)


@pytest.mark.parametrize("message", [rp.provider_auth.SIGNED_OUT, rp.provider_auth.UNCHECKED])
def test_reader_transient_auth_raises_resumable_error(tmp_path, monkeypatch, fake_clis, message):
    monkeypatch.setattr(
        rp.provider_auth,
        "validation_auth",
        lambda *_: (_ for _ in ()).throw(rp.provider_auth.IncludedUsageError(message)),
    )
    with rp.report_environment(), pytest.raises(rp.ResumableReaderError) as exc:
        rp._claude(
            rp.provider_auth.command("claude"),
            rp.provider_auth.environment(),
            tmp_path,
            run_settings.OPUS,
            "fixture",
            lambda _: None,
        )
    assert not isinstance(exc.value, rp.SubscriptionStop) and str(exc.value) == message


def test_reader_captures_claude_cost_and_records_usage(tmp_path, monkeypatch, fake_clis):
    batch, answer = fixture()
    batch = rp._Batch(batch.packet, run_settings.reader_default())
    recorded = []
    stream = [
        {"type": "system", "subtype": "init", "apiKeySource": "none", "model": run_settings.OPUS, "tools": []},
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": json.dumps({"answers": [answer]}),
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "total_cost_usd": 0.25,
        },
    ]
    _, _, cost = rp._claude_result(stream, run_settings.OPUS)
    assert cost == 0.25

    def run(provider, stage, role, *, model, pin, **kwargs):
        pin("a" * 64)
        return rp.agents.RunResult(
            role,
            model,
            True,
            1.5,
            0.25,
            output={"answers": [answer]},
            tokens={"input_tokens": 100, "output_tokens": 20},
            models_used=[model],
            included_usage=True,
            billing_mode="claude-subscription",
            auth_tier="max",
            validation_stage="filing_reader",
        )

    monkeypatch.setattr(rp.agents, "run_provider", run)
    with rp.record_usage(recorded.append):
        rp.responses(tmp_path, [batch], generate=True)
    assert [(r.name, r.cost_usd) for r in recorded] == [("filing-reader", 0.25), ("filing-checker", 0.25)]
    run_settings.write(tmp_path / "usage.json", [r.to_json() for r in recorded])
    assert rp.agents.total_cost([r.to_json() for r in recorded]) == 0.5
    assert len(rp.agents.require_history(tmp_path)) == 2
