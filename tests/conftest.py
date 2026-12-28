"""Local CLI stand-ins. Every child command and environment is synthetic."""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

import pytest

from metis_lite import claude_transport, provider_auth, run_settings


@pytest.fixture(autouse=True)
def offline_tests(monkeypatch):
    resolve = socket.getaddrinfo

    def local_address(host, *args, **kwargs):
        if host not in (None, "localhost", "127.0.0.1", "::1", "0.0.0.0"):
            pytest.fail("External network access in a test. Supply a saved response fixture.")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_address)
    monkeypatch.setattr(claude_transport, "models", lambda: [])  # never ask the installed Claude Code


CLI = """\
import json, os, sys
from pathlib import Path

provider, *args = sys.argv[1:]
token = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
assert "ANTHROPIC_API_KEY" not in os.environ
assert "OPENAI_API_KEY" not in os.environ
assert "FMP_API_KEY" not in os.environ
assert "OPENAI_IDENTITY_TOKEN_FILE" not in os.environ
assert provider == "claude" and not token
with open(os.environ["METIS_FAKE_TRACE"], "a", encoding="utf-8") as out:
    safe_flags = [os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"), os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")]
    out.write(json.dumps({"provider": provider, "args": args, "token": token, "cwd": os.getcwd(),
                          "safe_flags": safe_flags}) + "\\n")

if args[:2] == ["auth", "status"]:
    method = "oauth_token" if token else "claude.ai"
    if os.environ.get("METIS_FAKE_KEY_MODE") == provider:
        method = "api_key"
    signed_out = os.path.exists(os.environ.get("METIS_FAKE_SIGN_OUT", ""))
    print(json.dumps(dict(
        loggedIn=not signed_out, authMethod=method, apiProvider=os.environ.get("METIS_FAKE_API_PROVIDER", "firstParty"),
        subscriptionType=os.environ.get("METIS_FAKE_TIER", "max"), email=os.environ.get("METIS_FAKE_ACCOUNT_EMAIL"),
    )))
    sys.exit(signed_out)
elif args == ["--version"]:
    print("synthetic version")
elif "--input-format" in args:
    assert json.loads(sys.stdin.read())["request"] == {"subtype": "initialize"}
    print(os.environ["METIS_FAKE_MODELS"])
else:
    prompt = sys.stdin.read()
    if token:
        print(os.environ["CLAUDE_CODE_OAUTH_TOKEN"], file=sys.stderr)
    if interrupted := os.environ.get("METIS_FAKE_INTERRUPTED"):
        import time
        print(os.environ["METIS_FAKE_FIRST_LINE"], flush=True)
        time.sleep(3)
        Path(interrupted).touch()
        sys.exit(0)
    if "--disallowedTools" in args:
        assert args[args.index("--disallowedTools") + 1] == "*" and args[args.index("--tools") + 1] == ""
        assert "ANTHROPIC_BASE_URL" not in os.environ
        model = args[args.index("--model") + 1]
        with Path(os.environ["METIS_FAKE_TRACE"]).with_suffix(".prompts").open("a", encoding="utf-8") as out:
            print(json.dumps(prompt), file=out)
        stream = json.loads(os.environ.get("METIS_FAKE_READER_STREAM", "null")) or [
            {"type":"system","subtype":"init","apiKeySource":"none","model":model,"tools":[]},
            {"type":"result","subtype":"success","is_error":False,"result":os.environ["METIS_FAKE_READER_ANSWER"]},
        ]
        for event in stream:
            print(json.dumps(event), flush=True)
        sys.exit(0)
    usage = {"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": 2}
    if os.environ.get("METIS_FAKE_NO_METER") == provider:
        usage.pop("output_tokens")
    import re
    ids = re.findall(r"^\\[([\\w.~:-]+)\\]$", prompt, re.M) or ["c1"]
    answer = {"claims": [], "notes": "", "sections": [],
              "verdicts": [{"id": cid, "verdict": "supported", "reason": "fixture"} for cid in ids]}
    research_source = os.environ.get("METIS_FAKE_RESEARCH_SOURCE")
    if research_source and "--mcp-config" in args:
        passage = Path(research_source).read_text().strip()
        answer = {"claims": [{"id": "c1", "question": "G01.03", "text": passage,
                              "source": research_source, "passage": passage, "context": ""}], "notes": ""}
        if "Second pass." in prompt:
            answer["claims"] = []
    if "Repair slots:" in prompt:
        answer = {"repairs": []}
    elif "--mcp-config" not in args and "Verified claims (id | agent | source | statement):" in prompt:
        facts = [line[2:].split(" | ", 3) for line in prompt.splitlines() if ".c1 | " in line and line.startswith("- ")]
        if facts:
            sentences = [{"text": facts[0][-1], "cites": [fact[0] for fact in facts]}]
            answer["sections"] = [{"key": "summary", "paragraphs": [{"sentences": sentences}], "tables": []}]
    source = "CLAUDE_CODE_OAUTH_TOKEN" if token else "none"
    init = json.loads(os.environ.get("METIS_FAKE_CLAUDE_INIT", "{}"))
    print(json.dumps(dict(type="system", subtype="init", **{"apiKeySource": source, **init})))
    if os.environ.get("METIS_FAKE_RATE"):
        print(json.dumps(dict(type="rate_limit_event", rate_limit_info=json.loads(os.environ["METIS_FAKE_RATE"]))))
    if os.environ.get("METIS_FAKE_AUTH_LEAK"):
        print(os.environ["METIS_FAKE_AUTH_LEAK"], file=sys.stderr)
    cost = {} if os.environ.get("METIS_FAKE_NO_COST") == provider else {"total_cost_usd": 0.12}
    model_usage = {args[args.index("--model") + 1]: usage}
    print(json.dumps(dict(type="result", structured_output=answer, modelUsage=model_usage, usage=usage, **cost)))
    if os.environ.get("METIS_FAKE_SIGN_OUT"):
        Path(os.environ["METIS_FAKE_SIGN_OUT"]).touch()
    if os.environ.get("METIS_FAKE_EXIT") == provider:
        sys.exit(7)
"""


@pytest.fixture
def claude_reader_pair(monkeypatch):
    """Give pipeline fixtures a calibrated pair independent of the live scores."""
    monkeypatch.setitem(run_settings.FILING_MODELS, "claude", (run_settings.OPUS, run_settings.FABLE))
    return run_settings.reader_default()


@pytest.fixture
def fake_clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cli = tmp_path / "fake_cli.py"
    cli.write_text(CLI, encoding="utf-8")
    trace = tmp_path / "cli_trace.jsonl"
    monkeypatch.setenv("METIS_FAKE_TRACE", str(trace))
    monkeypatch.delenv(provider_auth.OAUTH_TOKEN, raising=False)
    monkeypatch.setattr(provider_auth, "command", lambda provider: [sys.executable, str(cli), provider])
    home = tmp_path / "fixture-account"
    home.mkdir()
    email = "fixture@example.test"
    (home / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": email, "hasExtraUsageEnabled": False}})
    )
    monkeypatch.setattr(provider_auth.Path, "home", lambda: home)
    monkeypatch.setattr(provider_auth, "_managed_settings", lambda: False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("METIS_FAKE_ACCOUNT_EMAIL", email)
    child_env = provider_auth.environment
    monkeypatch.setattr(
        provider_auth,
        "environment",
        lambda: {**child_env(), **{k: v for k, v in os.environ.items() if k.startswith("METIS_FAKE_")}},
    )
    return trace
