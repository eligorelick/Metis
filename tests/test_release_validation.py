from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from metis_lite import agents, market, pipeline, provider_auth, research, run_settings
from tools import release_validation

EMAIL = "fixture@example.test"
SECRET = "sk-ant-test-fixture-secret"


def test_release_preflight_requires_matching_max_account_with_extra_usage_off():
    status = {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "subscriptionType": "max",
        "email": EMAIL,
    }
    account = {"emailAddress": EMAIL, "hasExtraUsageEnabled": False}
    assert provider_auth.max_account_matches(status, account)
    assert not provider_auth.max_account_matches({**status, "subscriptionType": "pro"}, account)
    assert not provider_auth.max_account_matches({**status, "email": "other@example.test"}, account)
    assert not provider_auth.max_account_matches(status, {**account, "hasExtraUsageEnabled": True})
    assert not provider_auth.max_account_matches(status, {**account, "isUsingOverage": True})
    assert not provider_auth.max_account_matches(status, {**account, "credits": {"balance": "0.05"}})
    assert not provider_auth.max_account_matches(status, {"emailAddress": account["emailAddress"]})


@pytest.fixture
def validation(tmp_path, fake_clis, monkeypatch):
    home = tmp_path / "private"
    home.mkdir()
    state = home / ".claude.json"
    state.write_text(
        json.dumps({"oauthAccount": {"emailAddress": EMAIL, "hasExtraUsageEnabled": False}}), encoding="utf-8"
    )
    monkeypatch.setattr(provider_auth.Path, "home", lambda: home)
    monkeypatch.setattr(provider_auth, "_managed_settings", lambda: False)
    monkeypatch.setattr(release_validation, "ROOT", tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", EMAIL)
    return home, fake_clis


def _trace(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _pin(base):
    return release_validation._pin(
        base / "runs" / "m7-validation",
        {"general": "EXM", "bank": "BNK"},
        "general",
        "Synthetic SEC Contact sec@example.test",
    )


def _stage(directory, stage="research", name="test"):
    cwd = directory / "check" / "empty" if stage != "research" else directory
    cwd.mkdir(parents=True, exist_ok=True)
    return agents.run_stage(
        directory,
        stage,
        name,
        cwd=cwd,
        log_dir=directory / "logs",
        prompt="synthetic prompt",
        system_prompt="synthetic system",
        schema={},
        tools=[],
        max_turns=1,
        max_budget=1,
    )


def test_actual_preflight_is_read_only(validation, tmp_path, monkeypatch, capsys):
    _, trace = validation
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv(provider_auth.OAUTH_TOKEN, "synthetic-ambient-oauth")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    assert release_validation.main(["--preflight"]) == 0
    assert not (tmp_path / "runs").exists()
    output = capsys.readouterr()
    assert "extra usage is disabled" in output.out.lower()
    assert EMAIL not in output.out + output.err and SECRET not in output.out + output.err
    assert [event["args"] for event in _trace(trace)] == [["auth", "status", "--json"]]
    assert not _trace(trace)[0]["token"]


@pytest.mark.parametrize("which", ["helper", "tier", "provider", "extra-usage", "wrong-account"])
def test_preflight_refuses_unsafe_auth(validation, tmp_path, monkeypatch, capsys, which):
    home, _ = validation
    if which == "helper":
        settings = home / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"apiKeyHelper": "synthetic " + SECRET}), encoding="utf-8")
    elif which == "extra-usage":
        (home / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"emailAddress": EMAIL, "hasExtraUsageEnabled": True}}), encoding="utf-8"
        )
    else:
        key, value = {
            "tier": ("METIS_FAKE_TIER", "pro"),
            "provider": ("METIS_FAKE_API_PROVIDER", "bedrock"),
            "wrong-account": ("METIS_FAKE_ACCOUNT_EMAIL", "other@example.test"),
        }[which]
        monkeypatch.setenv(key, value)
    assert release_validation.main(["--preflight"]) == 1
    output = capsys.readouterr()
    assert EMAIL not in output.out + output.err and SECRET not in output.out + output.err
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("flag", [None, False])
def test_release_stages_are_pinned_and_log_only_nonsecret_observations(validation, tmp_path, monkeypatch, flag):
    _, trace = validation
    directory = _pin(tmp_path)
    if flag is not None:
        monkeypatch.setenv("METIS_FAKE_RATE", json.dumps({"status": "allowed_warning", "overageEnabled": flag}))
    monkeypatch.setenv("METIS_FAKE_AUTH_LEAK", f"{EMAIL} {SECRET}")
    monkeypatch.setenv(provider_auth.OAUTH_TOKEN, "synthetic-ambient-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    with pytest.raises(RuntimeError, match="release launcher"):
        _stage(directory)
    with release_validation.session(directory):
        rows = [_stage(directory, stage, stage).to_json() for stage in run_settings.STAGES]
        with pytest.raises(RuntimeError, match="release launcher"):
            _stage(tmp_path / "unrelated")
    assert all(row["ok"] and row["auth_tier"] == "max" for row in rows)
    assert {row["billing_mode"] for row in rows} == {"claude-subscription"}
    assert {row["validation_stage"] for row in rows} == set(run_settings.STAGES)
    assert all(row["overage_enabled"] is flag and row["using_overage"] is None for row in rows)
    assert all(row["model"] in (run_settings.OPUS, run_settings.FABLE) for row in rows)
    parsed = _trace(trace)
    assert len(parsed) == 9
    for status, launch, after in zip(parsed[::3], parsed[1::3], parsed[2::3], strict=True):
        assert status["args"] == ["auth", "status", "--json"]
        assert launch["args"][0] == "--print"
        assert status["safe_flags"] == launch["safe_flags"] == ["1", "1"]
        assert not status["token"] and not launch["token"]
        assert after == status
    for log in (directory / "logs").iterdir():
        text = log.read_text(encoding="utf-8")
        assert EMAIL not in text and SECRET not in text


@pytest.mark.parametrize("release", [True, False])
@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("METIS_FAKE_CLAUDE_INIT", '{"apiKeySource":"apiKeyHelper"}', "unexpected credential"),
        ("METIS_FAKE_CLAUDE_INIT", '{"apiKeySource":"ANTHROPIC_API_KEY"}', "unexpected credential"),
        ("METIS_FAKE_CLAUDE_INIT", '{"subscriptionType":"pro"}', "change from first-party Max"),
        ("METIS_FAKE_RATE", '{"status":"allowed_warning","overageEnabled":true}', "overage"),
        ("METIS_FAKE_RATE", '{"status":"allowed","isUsingOverage":true}', "overage"),
        ("METIS_FAKE_RATE", '{"credits":{"hasCredits":true}}', "paid credit route"),
    ],
)
def test_failure_blocks_all_queued_batches(validation, tmp_path, monkeypatch, key, value, expected, release):
    from contextlib import nullcontext

    _, trace = validation
    directory = _pin(tmp_path) if release else tmp_path
    monkeypatch.setenv(key, value)
    session = release_validation.session(directory) if release else nullcontext()
    with session, ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_stage, directory, "research", f"batch-{n}") for n in range(4)]
        failures = []
        observed = []
        for future in futures:
            try:
                observed.append(future.result())
            except RuntimeError as error:
                failures.append(str(error))
    assert len(observed) == 1 and not observed[0].ok and observed[0].cost_usd is None
    assert expected in observed[0].error
    assert len(failures) == 3 and all(expected in error for error in failures)
    assert len(_trace(trace)) == 2
    run_settings.write(directory / "usage.json", [observed[0].to_json()])
    with pytest.raises(RuntimeError, match="usage|execution"):
        agents.require_history(directory)
    assert len(_trace(trace)) == 2


def test_validation_slots_and_resume_are_pinned(validation, tmp_path):
    directory = _pin(tmp_path)
    root = directory.parent
    before = run_settings.snapshot(directory)
    assert release_validation._pin(root, {"general": "EXM", "bank": "BNK"}, "general", "New Contact") == directory
    assert run_settings.snapshot(directory) == before
    with pytest.raises(RuntimeError, match="already been pinned"):
        release_validation._pin(root, {"general": "NEW", "bank": "BNK"}, "general", "New Contact")
    usage = [{"billing_mode": "chatgpt", "auth_tier": "max", "cost_usd": 0, "validation_stage": "research"}]
    run_settings.write(directory / "usage.json", usage)
    with pytest.raises(RuntimeError, match="Max-only execution"):
        _pin(tmp_path)


def test_ordinary_stages_require_max(fake_clis, tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_FAKE_TIER", "pro")
    with pytest.raises(provider_auth.IncludedUsageError, match="Max"):
        _stage(tmp_path)
    assert not any("--print" in event["args"] for event in _trace(fake_clis))


def test_a_sign_in_that_ends_during_a_stage_leaves_the_report_resumable(fake_clis, tmp_path, monkeypatch):
    marker = tmp_path / "signed-out"
    monkeypatch.setenv("METIS_FAKE_SIGN_OUT", str(marker))
    stopped = _stage(tmp_path)
    assert not stopped.ok and not stopped.policy_violation and stopped.error == provider_auth.SIGNED_OUT
    run_settings.write(tmp_path / "usage.json", [stopped.to_json()])
    with pytest.raises(provider_auth.IncludedUsageError, match="signed out"):
        _stage(tmp_path)
    monkeypatch.setattr(agents, "_stopped", {})  # the same command, run again after signing in
    marker.unlink()
    monkeypatch.delenv("METIS_FAKE_SIGN_OUT")
    assert agents.require_history(tmp_path, resume=True)
    assert _stage(tmp_path).ok


@pytest.mark.parametrize("fault", ["status timed out", "account file mid-write"])
def test_an_account_check_that_could_not_run_after_a_stage_leaves_the_report_resumable(
    fake_clis, tmp_path, monkeypatch, fault
):
    real_run, calls = provider_auth.subprocess.run, []
    account_file = provider_auth.Path.home() / ".claude.json"
    good = account_file.read_bytes()

    def flaky(cmd, *args, **kwargs):
        if cmd[-3:] == ["auth", "status", "--json"]:
            calls.append(cmd)
            if len(calls) == 2 and fault == "status timed out":  # the check made right after the stage
                raise provider_auth.subprocess.TimeoutExpired(cmd, 10)
            if len(calls) == 1 and fault == "account file mid-write":  # read again after the stage, half rewritten
                account_file.write_bytes(good[: len(good) // 2])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(provider_auth.subprocess, "run", flaky)
    stopped = _stage(tmp_path)
    assert not stopped.ok and not stopped.policy_violation and stopped.error == provider_auth.UNCHECKED
    run_settings.write(tmp_path / "usage.json", [stopped.to_json()])
    account_file.write_bytes(good)
    assert agents.require_history(tmp_path, resume=True)
    assert _stage(tmp_path).ok


def test_validation_resume_allows_an_interrupted_unmetered_launch(validation, tmp_path):
    directory = _pin(tmp_path)
    logs = directory / "agents" / "logs"
    logs.mkdir(parents=True)
    (logs / "business.jsonl").write_text('{"type":"system","subtype":"init"}', encoding="utf-8")
    assert _pin(tmp_path) == directory
    (logs / "business.jsonl").write_text(
        '{"type":"rate_limit_event","rate_limit_info":{"isUsingOverage":true}}', encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="overage"):
        _pin(tmp_path)


def test_unknown_meter_does_not_block_verified_subscription_stages(validation, tmp_path, monkeypatch):
    directory = _pin(tmp_path)
    monkeypatch.setenv("METIS_FAKE_RATE", '{"status":"rejected"}')
    monkeypatch.setenv("METIS_FAKE_NO_METER", "claude")
    monkeypatch.setenv("METIS_FAKE_NO_COST", "claude")
    with release_validation.session(directory):
        monkeypatch.setenv("METIS_FAKE_EXIT", "claude")
        first = _stage(directory)
        assert not first.ok and "code 7" in first.error
        assert first.cost_usd is None and first.tokens is None
        agents.require_meter(first)
        run_settings.write(directory / "usage.json", [first.to_json()])
        assert agents.total_cost([first.to_json()]) is None
        agents.require_history(directory)
        monkeypatch.delenv("METIS_FAKE_EXIT")
        assert _stage(directory, "writing").ok


def test_matching_new_local_account_still_changes_session_identity(validation, tmp_path, monkeypatch):
    home, trace = validation
    directory = _pin(tmp_path)
    with release_validation.session(directory):
        assert _stage(directory).ok
        other = "replacement@example.test"
        monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", other)
        run_settings.write(
            home / ".claude.json",
            {
                "oauthAccount": {
                    "emailAddress": other,
                    "hasExtraUsageEnabled": False,
                }
            },
        )
        with pytest.raises(RuntimeError, match="sign-in changed"):
            _stage(directory, "writing")
    assert sum(row["args"][0] == "--print" for row in _trace(trace)) == 1


def test_ordinary_verified_max_can_record_unknown_usage(validation, tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_FAKE_NO_METER", "claude")
    result = _stage(tmp_path)
    assert result.ok and result.cost_usd == 0.12 and result.tokens is None
    agents.require_meter(result)
    run_settings.write(tmp_path / "usage.json", [result.to_json()])
    agents.require_history(tmp_path)


def test_execute_dispatches_only_the_chosen_pinned_slot(validation, tmp_path, monkeypatch):
    _, trace = validation
    monkeypatch.setenv("EDGAR_CONTACT", "Synthetic Contact sec@example.test")
    seen = []

    def fake_pipeline(ticker, directory):
        seen.append((ticker, directory.name))
        result = _stage(directory, "checking")
        assert result.ok and result.auth_tier == "max"

    monkeypatch.setattr(release_validation.pipeline, "run_held", fake_pipeline)
    assert release_validation.main(["--execute", "bank", "--general", "COST", "--bank", "JPM"]) == 1
    assert seen == [("JPM", "bank")]
    assert not (tmp_path / "runs" / "m7-validation" / "general").exists()
    assert sum(row["args"][0] == "--print" for row in _trace(trace)) == 1


def test_release_pins_account_across_launcher_invocations(validation, monkeypatch, capsys):
    home, _ = validation
    monkeypatch.setenv("EDGAR_CONTACT", "Fixture sec@example.test")
    calls = []
    monkeypatch.setattr(release_validation.pipeline, "run_held", lambda ticker, directory: calls.append(ticker))
    approved = ["--general", "COST", "--bank", "JPM"]
    assert release_validation.main(["--execute", "general", *approved]) == 1
    other = "new@example.test"
    monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", other)
    run_settings.write(
        home / ".claude.json",
        {
            "oauthAccount": {
                "emailAddress": other,
                "hasExtraUsageEnabled": False,
            }
        },
    )
    assert release_validation.main(["--execute", "bank", *approved]) == 1
    error = capsys.readouterr().err
    assert "sign-in changed" in error and EMAIL not in error and other not in error
    assert calls == ["COST"]


def test_cost_resume_copies_original_and_reuses_one_release_slot(validation, tmp_path, monkeypatch):
    monkeypatch.setenv("EDGAR_CONTACT", "Fixture sec@example.test")
    root = tmp_path / "runs" / "m7-validation"
    original = root / "general"
    run_settings.write(root / release_validation.MANIFEST, release_validation.APPROVED)
    run_settings.write(
        original / run_settings.SNAPSHOT,
        {
            "report": {
                **run_settings.defaults(),
                "checking": {
                    "provider": "claude",
                    "model": run_settings.FABLE,
                    "effort": "high",
                },
            },
            "billing": {"claude": "claude-subscription"},
            "edgar_contact": "Original sec@example.test",
            "validation_policy": run_settings.VALIDATION_POLICY,
            "market_source": "yahoo",
        },
    )
    run_settings.write(original / "company.json", {"ticker": "COST"})
    saved = {
        "writer.json": {"draft": "saved"},
        "check/sentence_verdicts.json": {"checks": "saved"},
        "agents/business.json": {"research": "saved"},
    }
    for name, payload in saved.items():
        run_settings.write(original / name, payload)
    calls = []

    def resume(ticker, directory):
        assert ticker == "COST" and directory != original
        assert all(run_settings.read(directory / name) == payload for name, payload in saved.items())
        calls.append(directory)
        run_settings.write(directory / "publication.json", {"state": "pending"})

    monkeypatch.setattr(release_validation.pipeline, "run_held", resume)
    argv = ["--execute", "general", "--general", "COST", "--bank", "JPM"]
    assert release_validation.main([*argv, "--resume-cost"]) == 1
    assert release_validation.main(argv) == 1
    assert calls[0] == calls[1]
    assert not (original / "publication.json").exists()
    assert all(run_settings.read(original / name) == payload for name, payload in saved.items())


def test_optional_sample_requires_both_final_blind_passes_and_pins_one_ticker(validation, tmp_path, monkeypatch):
    cases = (("EXM", 101), ("XYZ", 102))
    monkeypatch.setattr(release_validation, "_registered_cases", lambda: cases)
    monkeypatch.setenv("EDGAR_CONTACT", "Fixture sec@example.test")
    calls = []
    monkeypatch.setattr(release_validation.pipeline, "run_held", lambda ticker, directory: calls.append(ticker))
    first_path, paired_path = tmp_path / "first.json", tmp_path / "paired.json"
    first = [{"ticker": ticker, "cik": cik, "state": "completed"} for ticker, cik in cases]
    paired = [
        {"ticker": row["ticker"], "cik": row["cik"], "first": row, "reader": {"state": "completed"}} for row in first
    ]
    argv = [
        "--execute",
        "sample",
        "--sample",
        "EXM",
        "--first-pass-summary",
        str(first_path),
        "--paired-summary",
        str(paired_path),
    ]
    assert release_validation.main(argv) == 1
    run_settings.write(first_path, {"issuers": first})
    paired[-1]["reader"]["state"] = "not_attempted"
    run_settings.write(paired_path, {"issuers": paired})
    assert release_validation.main(argv) == 1
    assert calls == []
    paired[-1]["reader"]["state"] = "completed"
    run_settings.write(paired_path, {"issuers": paired})
    assert release_validation.main(argv) == 1
    assert release_validation.main(["--execute", "sample", "--sample", "XYZ"]) == 1
    assert release_validation.main(["--execute", "sample", "--sample", "EXM"]) == 1
    assert calls == ["EXM", "EXM"]


def test_release_run_resumes_uncommitted_acceptance_without_fmp(validation, tmp_path, monkeypatch):
    _, trace = validation
    directory = _pin(tmp_path)
    day = "2025-12-31"
    source = "sources/sec/10-K_item-1.txt"
    passage = "Example sells widgets to retailers in North America and Europe."

    def no_transport(*args, **kwargs):
        pytest.fail("Release attempted a market or external data request")

    monkeypatch.setattr(market.market_yahoo, "_open", no_transport)
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setenv("METIS_FAKE_RESEARCH_SOURCE", source)
    (directory / source).parent.mkdir(parents=True)
    (directory / source).write_text(passage + "\n", encoding="utf-8")
    run_settings.write(
        directory / "company.json",
        dict(
            name="Example",
            ticker="EXM",
            cik="1",
            sic="3571",
            sic_description="Widgets",
            fiscal_year_end="1231",
            as_of="2026-11-25",
            history=True,
            structured=True,
            playbook=None,
        ),
    )
    pipeline._write(
        directory / "sources/sec_index.json",
        [
            dict(
                id=source,
                kind="sec",
                title="Annual report",
                filed="2026-01-01",
                period=day,
                form="10-K",
                filer="Example",
                accession="0001",
                chars=len(passage),
                url="https://www.sec.gov/Archives/edgar/data/1/0001/report.htm",
            ),
        ],
    )
    rivals = [{"ticker": "RIV", "name": "Rival", "basis": "named competitor", "claim": "peers.c1", "report": None}]

    def pick_rivals(run, *_):
        pipeline._write(run / "rivals.json", rivals)
        return rivals

    monkeypatch.setattr(pipeline, "pick_rivals", pick_rivals)
    # Simulate the interruption between the two publication writes.
    run_settings.write(directory / "acceptance.json", {"stale": True})
    tickers = {"general": "EXM", "bank": "BNK"}
    assert release_validation._execute(tickers, "general", "Synthetic Contact") == 2
    status, output = pipeline.publication(directory)
    assert status == "partial" and output is not None
    assert passage in output.read_text(encoding="utf-8")
    usage = pipeline._read(directory / "usage.json")
    by_stage = {row["validation_stage"] for row in usage}
    assert by_stage == {"research", "writing", "checking"}
    assert all(row["auth_tier"] == "max" for row in usage)
    expected = {f"{spec.name}.c1" for spec in [*research.SPECS, research.RIVALS]}
    assert {row["id"] for row in pipeline._read(directory / "claims_for_writer.json")} == expected
    reviews = pipeline._read(directory / "check/sentence_verdicts.json")
    assert len(reviews) == 1
    checked = pipeline._read(directory / "writer_checked.json")["report"]
    assert set(checked["sections"][0]["paragraphs"][0]["sentences"][0]["cites"]) == expected
    scorecard = pipeline._read(directory / "scorecard.json")
    assert {"business", "fundamentals", "market", "factors"} <= scorecard.keys()
    assert {slot["id"] for factor in scorecard["factors"] for slot in factor.get("slots", [])} == set(
        research.scorecard_evidence.SLOTS
    )
    assert "assumptions" in pipeline._read(directory / "valuation.json")
    assert not any(
        any(directory.glob(pattern))
        for pattern in release_validation.MARKET_INPUTS
        if pattern not in release_validation.YAHOO_OUTPUTS
    )

    frozen = {
        path: path.read_bytes() for path in (output, directory / "acceptance.json", directory / "run_settings.json")
    }
    before = _trace(trace)
    assert release_validation._execute(tickers, "general", "Updated Contact") == 2
    assert _trace(trace) == before
    assert all(path.read_bytes() == value for path, value in frozen.items())
    pipeline.invalidate_publication(directory)
    assert release_validation._execute(tickers, "general", "Updated Contact") == 2
    assert _trace(trace) == before
    run_settings.write(directory / "price.json", {"price": 100, "source": market.market_yahoo.SOURCE})
    with pytest.raises(RuntimeError, match="contains market data"):
        release_validation._execute(tickers, "general", "Synthetic Contact")


def test_report_reader_cannot_switch_to_another_valid_account(validation, tmp_path, monkeypatch):
    from metis_lite import reader_provider

    home, trace = validation
    run_settings.pin_account(tmp_path, EMAIL)
    other = "next@example.test"
    monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", other)
    run_settings.write(home / ".claude.json", {"oauthAccount": {"emailAddress": other, "hasExtraUsageEnabled": False}})
    with (
        provider_auth.report_account(lambda account: run_settings.pin_account(tmp_path, account)),
        pytest.raises(reader_provider.SubscriptionStop),
    ):
        reader_provider._claude(
            provider_auth.command("claude"),
            provider_auth.environment(),
            tmp_path,
            run_settings.OPUS,
            "fixture",
            lambda _identity: pytest.fail("A changed account reached the reader"),
        )
    assert len(_trace(trace)) == 1


@pytest.mark.parametrize("filing_role", [False, True])
@pytest.mark.parametrize(
    "line",
    [
        '{"type":"rate_limit_event","rate_limit_info":{"credits":{"balance":1}}}',
        '{"type":"system","apiKeySource":"ANTHROPIC_API_KEY","apiKeySource":"none"}',
    ],
)
def test_unsafe_live_stream_stops_before_cli_can_continue(validation, tmp_path, monkeypatch, filing_role, line):
    from metis_lite import reader_provider

    _, trace = validation
    finished = tmp_path / "continued"
    monkeypatch.setenv("METIS_FAKE_INTERRUPTED", str(finished))
    monkeypatch.setenv("METIS_FAKE_FIRST_LINE", line)
    if filing_role:
        with pytest.raises(reader_provider.SubscriptionStop):
            reader_provider._claude(
                provider_auth.command("claude"),
                provider_auth.environment(),
                tmp_path,
                run_settings.FABLE,
                "synthetic",
                lambda _: None,
            )
        assert [row["args"][0] for row in _trace(trace)] == ["auth", "--print", "auth"]
    else:
        outcome = _stage(tmp_path)
        assert outcome.policy_violation and not outcome.ok
        assert [row["args"][0] for row in _trace(trace)] == ["auth", "--print"]
    assert not finished.exists()


def test_ordinary_stage_usage_limit_surfaces_plan_line_and_stays_resumable(tmp_path):
    from metis_lite import claude_transport

    events = [
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "isUsingOverage": False}},
        {
            "type": "assistant",
            "error": "rate_limit_error",
            "api_error": "usage_limit_reached",
            "plan_limit_line": "You've hit your limit · resets Dec 13, 7pm",
            "message": {"model": run_settings.OPUS, "content": [{"type": "text", "text": "limit"}]},
        },
        {"type": "result", "is_error": True, "result": "You've hit your limit"},
    ]
    assert not any(claude_transport.violation(ev) for ev in events)
    assert not claude_transport.violation({"type": "assistant", "error": "authentication_error"})
    res = agents.RunResult("business", run_settings.OPUS, False, 1.0, None, included_usage=True,
                           billing_mode="claude-subscription", auth_tier="max", validation_stage="research")  # fmt: skip
    stream = claude_transport.Stream(events=events, code=1)
    reported = agents._report_result(res, stream)
    assert not reported.ok and not reported.policy_violation
    assert run_settings.OPUS in reported.error and "resets Dec 13, 7pm" in reported.error
    # Null result on is_error falls back cleanly instead of turning into "None"; extreme resetsAt never crashes.
    null_err = agents._report_result(
        agents.RunResult("business", run_settings.OPUS, False, 1.0, None),
        claude_transport.Stream(
            events=[{"type": "result", "is_error": True, "result": None, "modelUsage": {run_settings.OPUS: {}}}], code=0
        ),
    )
    assert null_err.error == "Claude returned an error."
    assert run_settings.OPUS in claude_transport.rate_limit_message(
        [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1e30}}], run_settings.OPUS
    )
    logs = tmp_path / "agents" / "logs"
    logs.mkdir(parents=True)
    (logs / "business.jsonl").write_text("\n".join(json.dumps(ev) for ev in events) + "\n", encoding="utf-8")
    run_settings.write(tmp_path / "usage.json", [reported.to_json()])
    assert len(agents.require_history(tmp_path, resume=True)) == 1
