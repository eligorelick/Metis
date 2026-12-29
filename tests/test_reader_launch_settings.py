"""Exercise filing-reader activation through saved Settings and report launchers."""

import json
import os
from types import SimpleNamespace

import pytest

from metis_lite import app, cli, pipeline, publication, reader_provider, run_settings, runner, verify
from tools import release_validation


def test_settings_and_cli_pin_reader_for_new_runs(tmp_path, monkeypatch):
    provider = "claude"
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    settings = app.App(tmp_path, tmp_path / "settings.json")
    report = run_settings.defaults()
    report["research"] = {
        "provider": provider,
        "model": run_settings.OPUS,
        "effort": "high",
    }
    assert settings.save_settings({"report": report, "name": "Example", "email": "test@example.test"}) == ""
    modes = {"claude": "claude-subscription"}
    monkeypatch.setattr(run_settings, "sign_in", lambda _: "Signed in")
    monkeypatch.setattr(run_settings, "readiness", lambda *_: ([], {"claude": "fixture-account"}))
    monkeypatch.setattr(publication, "print_acceptance", lambda _: 0)
    monkeypatch.setattr(pipeline, "publication", lambda _: ("partial", None))
    snapshots = []

    def held(_ticker, directory, _log):
        snapshots.append(run_settings.snapshot(directory))
        return directory

    monkeypatch.setattr(pipeline, "run_held", held)
    assert cli.main(["report", "EXM", str(tmp_path / "new")]) == 0
    first = snapshots[-1]
    view = app.App(tmp_path, settings.settings_file).settings_view()
    assert first["filing_reader"] == view["filing_reader"]["policy"]
    assert first["filing_reader"]["provider"] == "claude"
    assert first["filing_reader_access"] == {"source": "sec-filings", "billing": modes["claude"]}
    assert first["market_source"] == "filing-only"
    assert settings.save_settings({"filing_reader_mode": "disabled"}) == ""
    assert cli.main(["report", "EXM", str(tmp_path / "new")]) == 0
    assert snapshots[-1] == first
    assert cli.main(["report", "EXM", str(tmp_path / "disabled")]) == 0
    assert "filing_reader" not in snapshots[-1]


def test_approved_release_only_pins_fresh_jpm(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MARKET_SOURCE", "fmp")
    pin = release_validation._pin
    approved = release_validation.APPROVED
    general = pin(tmp_path, approved, "general", "Fixture")
    old = (general / run_settings.SNAPSHOT).read_bytes()
    bank = pin(tmp_path, approved, "bank", "Fixture")
    saved = run_settings.snapshot(bank)
    assert saved["market_source"] == "yahoo"
    assert saved["filing_reader"] == run_settings.reader_default()
    assert pin(tmp_path, approved, "general", "Other") == general
    assert (general / run_settings.SNAPSHOT).read_bytes() == old
    assert "filing_reader" not in run_settings.snapshot(general)


def test_report_reader_env_excludes_credentials_without_mutating_parent(monkeypatch):
    keys = {
        "OPENAI_API_KEY": "fixture-openai",
        "ANTHROPIC_API_KEY": "fixture-anthropic",
        "CLAUDE_CODE_OAUTH_TOKEN": "fixture-oauth",
        "ANTHROPIC_BASE_URL": "https://alternate.invalid",
        "CODEX_HOME": "/alternate",
        "HTTPS_PROXY": "https://proxy.invalid",
        "FMP_API_KEY": "fixture-fmp",
    }
    for key, value in keys.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(reader_provider.ReaderProviderError, match="inherited model credentials"):
        reader_provider._environment()
    with reader_provider.report_environment():
        child = reader_provider._environment()
        assert "PATH" in {key.upper() for key in child}
        assert not keys.keys() & child.keys()
        assert {key: os.environ[key] for key in keys} == keys
    with pytest.raises(reader_provider.ReaderProviderError, match="inherited model credentials"):
        reader_provider._environment()


@pytest.mark.parametrize("launcher", ["app", "cli", "release", "legacy"])
def test_launchers_reach_real_overlay_with_mocked_transport(tmp_path, monkeypatch, launcher):
    inventory = pytest.importorskip("metis_lite.reader_inventory")
    from test_reader_overlay import _filing, _first_claims

    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setattr(release_validation, "ROOT", tmp_path)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setenv("EDGAR_CONTACT", "Fixture contact fixture@example.test")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://alternate.invalid")
    monkeypatch.setenv("METIS_MARKET_SOURCE", "filing-only")
    monkeypatch.setattr(reader_provider.provider_auth, "command", lambda _: ["fake-executable"])
    monkeypatch.setattr(reader_provider.provider_auth, "validation_auth", lambda *_: "fixture-max")
    monkeypatch.setattr(run_settings, "sign_in", lambda _: "Signed in")
    seen = []
    directories = []
    launch_args = []
    report = run_settings.defaults()
    if launcher == "cli":
        report["research"] = report["checking"]
    settings = app.App(tmp_path, tmp_path / "settings.json")
    policy = run_settings.reader_default()
    if launcher != "release":
        policy.update(checker_provider="codex", checker={"model": "gpt-6.2-astra", "effort": "low"})
    monkeypatch.setattr(app.codex_auth, "status", lambda: {"state": "connected", "models": {"gpt-6.2-astra": ["low"]}})
    assert settings.save_settings({"report": report, "filing_reader": policy}) == ""
    modes = {"claude": "claude-subscription"}

    def ready(settings, _):
        accounts = {"claude": "fixture-account", "codex": "fixture-codex"}
        return [], {provider: accounts[provider] for provider in run_settings._billing(settings)}

    monkeypatch.setattr(run_settings, "readiness", ready)
    expected = [] if launcher == "legacy" else ["reader", "checker"]
    company = {"cik": 123, "as_of": "2026-04-01", "playbook": None, "annual_form": "10-K"}
    date = "2025-12-31"
    lines = [
        "Consolidated Balance Sheets",
        "USD in millions",
        "[table]",
        f" | {date}",
        "Total assets | 1,000",
        "[/table]",
    ]

    def transport(provider, stage, role, *, model, prompt, pin, **kwargs):
        assert "OPENAI_API_KEY" not in reader_provider._environment()
        assert os.environ["OPENAI_API_KEY"] == "fixture-key"
        packet = json.loads(prompt)
        assert packet["source_id"] == sid and model == policy[role]["model"]
        pin("fixture-codex" if provider == "codex" else "a" * 64)
        seen.append(role)
        answers = []
        for request in packet["requests"]:
            located = request["metric"] == "total_assets" and request["end"] == date
            answers.append(
                dict(
                    request_id=request["id"],
                    status="located" if located else "missing",
                    start=request["start"],
                    end=request["end"],
                    value="1000" if located else "",
                    scale="millions" if located else "",
                    quote="Total assets" if located else "",
                )
            )
        return reader_provider.agents.RunResult(role, model, True, 0, None, output={"answers": answers})

    def held(ticker, run, _log=None):
        nonlocal sid, meta
        directories.append(run)
        assert ticker == ("JPM" if launcher == "release" else "EXM")
        if not (run / inventory.DIRECTORY).exists():
            (run / inventory.DIRECTORY).mkdir()
            sid, meta = _filing(run, 123, "2026-02-01", date, "\n".join(lines) + "\n", 1)
            verify.write_json(run / inventory.MANIFEST, {sid: meta})
            (run / "sources/sec").mkdir(parents=True)
        claims = _first_claims(run, company, meta, date)
        saved = run_settings.snapshot(run)
        if expected:
            assert saved["filing_reader"] == policy
        pipeline._reader_figures(
            run, company, claims, pipeline.own_figures(claims), [], {}, verify.load_sources(run), lambda _: None
        )
        assert any(item["metric"] == "total_assets" for item in claims) == bool(expected)
        return run

    sid, meta = "", {}
    monkeypatch.setattr(reader_provider.agents, "run_provider", transport)
    monkeypatch.setattr(pipeline, "run_held", held)
    if launcher == "app":

        def popen(command, **_):
            launch_args.extend(command[3:])
            return SimpleNamespace(poll=lambda: 0)

        monkeypatch.setattr(app.subprocess, "Popen", popen)
        assert "id" in settings.start("EXM", "EXM-2026-04-01")
        assert runner.main(launch_args) == 1  # fixture stops after checking filing evidence
        assert not runner.read_status(directories[-1])["error"]
    elif launcher == "release":
        assert release_validation.main(["--execute", "bank", "--general", "COST", "--bank", "JPM"]) == 1
    else:
        run = tmp_path / "cli"
        if launcher == "legacy":
            run_settings.write(
                run / run_settings.SNAPSHOT, {"report": report, "billing": modes, "edgar_contact": "Fixture"}
            )
            snapshot = (run / run_settings.SNAPSHOT).read_bytes()
        assert cli.main(["report", "EXM", str(run)]) == 1
        if launcher == "legacy":
            assert (run / run_settings.SNAPSHOT).read_bytes() == snapshot
    assert seen == expected


def test_a_readiness_problem_is_reported_as_one_clean_sentence_pair(tmp_path, monkeypatch):
    problem = {"id": "codex", "title": "The ChatGPT plan could not be verified.", "fix": "Check Settings."}
    monkeypatch.setattr(run_settings, "readiness", lambda *_: ([problem], {}))
    with pytest.raises(RuntimeError) as stop:
        run_settings.pin(tmp_path / "new", tmp_path / "settings.json", tmp_path)
    assert str(stop.value) == "The ChatGPT plan could not be verified. Check Settings."
