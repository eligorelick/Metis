"""On resume the paired reader preserves completed account-pinned answers."""

import pytest
from test_reader_provider import fixture

from metis_lite import reader_provider as provider


def test_interrupted_pair_reopens_completed_role_without_a_new_vote(tmp_path, monkeypatch):
    batch, answer = fixture()
    calls = []

    def launch(name, stage, role, *, model, pin, **kwargs):
        calls.append(role)
        if role == "checker" and calls.count("checker") == 1:
            raise provider.SubscriptionStop("ChatGPT included usage is unavailable.")
        pin("a" * 64 if name == "claude" else "fixture-chatgpt")
        return provider.agents.RunResult(role, model, True, 0, None, output={"answers": [answer]}, tokens=None)

    monkeypatch.setattr(provider.agents, "run_provider", launch)
    with pytest.raises(provider.SubscriptionStop, match="included usage"):
        provider.responses(tmp_path, [batch], generate=True)
    first, _ = provider.responses(tmp_path, [batch], generate=False)
    assert [proof["provider"] for _, proof in first] == ["claude"]
    full, _ = provider.responses(tmp_path, [batch], generate=True)
    assert [proof["provider"] for _, proof in full] == ["claude", "codex"]
    assert calls == ["reader", "checker", "checker"]


def test_pre_submission_codex_sign_out_is_resumable_but_a_billing_refusal_is_final(tmp_path, monkeypatch):
    from metis_lite import codex_auth, reader

    batch, _ = fixture()
    (tmp_path / reader.QUESTIONS).write_text("[]")
    monkeypatch.setattr(reader, "_load", lambda *_: (batch.policy, {}, {}, [batch.packet]))

    def launch(name, stage, role, *, model, pin, **kwargs):
        if name == "codex":
            raise provider.provider_auth.IncludedUsageError(reason)
        pin("b" * 64)
        return provider.agents.RunResult(role, model, True, 0, None, output={"answers": []}, tokens=None)

    monkeypatch.setattr(provider.agents, "run_provider", launch)
    for reason, permanent in ((codex_auth.REQUIRED, False), (provider.codex_transport.REQUIRED, True)):
        with pytest.raises(reader.ReaderOverlayError, match="Filing reader stopped") as stopped:
            reader.read_inputs(tmp_path, {}, [], {})
        assert reason in str(stopped.value)
        assert (tmp_path / ".reader-stop.json").exists() is permanent
        assert (tmp_path / reader.DECISIONS).exists() is permanent
        assert (tmp_path / ".paired-reader" / batch.key / "reader.json").is_file()
