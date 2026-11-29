"""Provider launch regression tests. Credentials are synthetic."""

from metis_lite import provider_auth


def test_claude_launch_strips_ambient_tokens(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "synthetic-oauth")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "parent")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-api")
    env = provider_auth.environment()
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert "CLAUDE_CODE_ENTRYPOINT" not in env
    assert "ANTHROPIC_API_KEY" not in env
