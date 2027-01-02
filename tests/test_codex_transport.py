"""Exercise the Codex subscription contract through a fake CLI process."""

import json
import sys
from io import StringIO
from types import SimpleNamespace

import pytest

from metis_lite import agents, app, codex_auth, codex_transport, provider_auth, research, run_settings, verify, web

CODEX_PLAN = {
    stage: {"provider": "codex", "model": model, "effort": effort}
    for stage, model, effort in (
        ("research", codex_transport.ASTRA, "high"),
        ("writing", codex_transport.SOL, "medium"),
        ("checking", codex_transport.ASTRA, "high"),
    )
}

FAKE = r"""
import json, os, sys, time
from pathlib import Path

trace, behavior, *args = sys.argv[1:]
trace = Path(trace)
assert args[0] == "app-server"
attempts = sum(json.loads(row)["args"][0] == "turn/start" for row in trace.read_text().splitlines()) if trace.exists() else 0

def log(args, **extras):
    with trace.open("a", encoding="utf-8") as file:
        print(json.dumps(dict(args=args, keys=sorted(os.environ), **extras)), file=file)

def send(row):
    print(json.dumps(row), flush=True)

def event(method, **params):
    send({"method": method, "params": {"threadId": "thread", "turnId": "turn", **params}})

log(args, home=os.environ["CODEX_HOME"])
for line in sys.stdin:
    request = json.loads(line)
    method, params = request["method"], request["params"]
    log([method], **({"config": params} if method == "thread/start" else {}))
    if "id" not in request:
        continue
    result = {}
    if method == "account/read":
        plan = "enterprise" if behavior == "enterprise" else "pro"
        result = {"account": {"type": "apiKey" if behavior == "key" else "chatgpt", "planType": plan},
                  "requiresOpenaiAuth": True, "userId": "user:123"}
    elif method == "account/rateLimits/read":
        limit = {"credits": {"hasCredits": behavior == "credits", "unlimited": False, "balance": "0"},
                 "planType": plan, "primary": {"usedPercent": 1}}
        account = "changed-id" if behavior == "research-tool-account" and attempts else "test-id"
        result = {"accountId": account, "ordinaryUsageAllowed": True, "rateLimits": limit}
    elif method == "model/list":
        models = ["gpt-6.2-sol", "gpt-6.2-astra"]
        if behavior == "single-model":
            models = models[:1]
        result = {"data": [{"model": model, "supportedReasoningEfforts": [{"reasoningEffort": effort}
                  for effort in ("low", "medium", "high")]} for model in models]}
    elif method == "thread/start":
        assert params["modelProvider"] == "openai" and params["allowProviderModelFallback"] is False
        assert params["approvalPolicy"] == "never" and params["sandbox"] == "read-only" and params["ephemeral"]
        config = params["config"]
        assert config["tools"]["update_plan"]["enabled"] is False
        result = {"thread": {"id": "thread"}, "model": params["model"], "modelProvider": "openai"}
        if behavior == "research-unavailable-rpc" and config["web_search"] == "live":
            send({"id": request["id"], "error": {"message": "web search is unavailable"}})
            continue
    elif method == "thread/inject_items":
        assert params["items"] == [{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "fixture question" + "x" * 1_048_576}]}]
        injected = True
    elif method == "turn/start":
        send({"id": request["id"], "result": {"turn": {"id": "turn"}}})
        prompt = params["input"][0]["text"]
        if behavior == "large":
            assert injected and len(prompt) < 100
        elif not behavior.startswith("research"):
            assert "fixture question" in prompt
        if behavior in ("paid-stream", "research-paid"):
            event("error", error={"message": "Using paid credits"})
        if behavior == "limit-code":
            event("turn/completed", turn={"id": "turn", "status": "failed",
                  "error": {"message": "Request failed.", "codexErrorInfo": "usageLimitExceeded"}})
        if behavior == "rerouted":
            event("model/rerouted", fromModel=params["model"], toModel="another-model")
        if behavior == "bad-stream":
            event("item/completed", item=None)
        if behavior == "tool":
            event("item/started", item={"type": "mcpToolCall"})
        if "filing-mcp" in behavior:
            item = {"type": "mcpToolCall", "id": "item_0", "server": "metis", "tool": "fetch_page",
                    "arguments": {"url": "https://example.com/release"}, "status": "inProgress"}
            if behavior.endswith("foreign"):
                item["server"] = "other"
            if behavior.endswith("unlisted"):
                item["tool"] = "unknown_tool"
            event("item/started", item=item)
            item.update(status="failed" if behavior.endswith("failed") else "completed")
            if behavior.endswith("changed"):
                item["tool"] = "unknown_tool"
            event("item/completed", item=item)
            if behavior.endswith("compaction"):
                event("item/started", item={"type": "contextCompaction", "id": "compact_1"})
                event("item/completed", item={"type": "contextCompaction", "id": "compact_1"})
            if behavior.endswith("retry") and not attempts:
                item.update(id="item_1", server="other", status="inProgress")
                event("item/started", item=item)
        if behavior.startswith("research-tool") and (not attempts or behavior.endswith("twice")):
            item = "commandExecution" if attempts else "mcpToolCall"
            if behavior == "research-tool-credential":
                send({"method": "account/updated", "params": {"authMode": "apiKey"}})
            if behavior == "research-tool-completed":
                event("turn/completed", turn={"id": "turn", "status": "completed"})
            event("item/started", item={"type": item})
            continue
        if behavior == "paid-stderr":
            print("Using an API key", file=sys.stderr, flush=True)
        if behavior == "timeout":
            time.sleep(10)
        if behavior == "exit":
            sys.exit(7)
        answer = "not JSON" if behavior == "malformed" else '{"answer": 3}'
        if behavior.startswith("research") and "Your part:" in prompt:
            assert "The company operates ten stores." in prompt and "Irrelevant controls material" not in prompt
            assert set(params["outputSchema"]["required"]) == {"claims", "notes", "unanswered"}
            claim = {"question": "G07.01", "context": "", "id": "filing", "source": "sources/sec/10-K_item-1.txt",
                     "text": "The company operates ten stores.", "passage": "The company operates ten stores."}
            url = "https://example.com/release"
            claims = [claim, dict(claim, id="saved", source=url, passage="The industry has doubled."),
                      dict(claim, id="invented", source=url, passage="Invented quote."),
                      dict(claim, id="missing", source="https://example.com/missing")]
            if "filing-mcp" in behavior:
                claims[1]["source"] = "sources/web/012345abcdef.txt"
            if behavior == "research-web":
                assert config["web_search"] == "live"
                event("item/completed", item={"type": "webSearch", "query": "industry"})
            if behavior == "research-unavailable" and config["web_search"] == "live":
                event("turn/completed", turn={"id": "turn", "status": "failed",
                      "error": {"message":"web search is not supported"}})
                continue
            if behavior == "research-duplicate-billing":
                print('{"method":"account/updated","method":"item/started","params":{}}', flush=True)
                continue
            if behavior == "research-malformed":
                del claims[0]["passage"]
            answer = json.dumps({"claims": claims, "notes": "", "unanswered": []})
        event("item/completed", item={"type": "agentMessage", "phase": "final_answer", "text": answer})
        if behavior != "missing-meter":
            event("thread/tokenUsage/updated", tokenUsage={"total": {"inputTokens": 42,
                  "cachedInputTokens": 12, "outputTokens": 0 if behavior == "zero-meter" else 6}})
        event("turn/completed", turn={"id": "turn", "status": "completed"})
        continue
    send({"id": request["id"], "result": result})
"""


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE, encoding="utf-8")
    trace = tmp_path / "trace.jsonl"

    def route(behavior):
        monkeypatch.setattr(
            provider_auth, "command",
            lambda provider: [sys.executable, str(script), str(trace), behavior] if provider == "codex" else [],
        )  # fmt: skip

    return route, trace


def run(tmp_path, timeout=5, prompt="fixture question"):
    return agents.run_provider(
        "codex",
        "filing_reader",
        "fixture",
        model="gpt-6.2-sol",
        prompt=prompt,
        system_prompt="only use these excerpts",
        schema={"type": "object", "properties": {"answer": {"type": "integer"}}},
        cwd=tmp_path,
        timeout=timeout,
    )


def test_sign_in_and_paid_balance_refuse_to_start(tmp_path, fake_codex):
    route, trace = fake_codex
    for behavior in ("key", "credits", "enterprise"):
        route(behavior)
        with pytest.raises(provider_auth.IncludedUsageError):
            run(tmp_path)
    assert all(json.loads(line)["args"][0] != "turn/start" for line in trace.read_text().splitlines())


def test_structured_output_and_usage_with_isolated_credentials(tmp_path, fake_codex, monkeypatch):
    route, trace = fake_codex
    route("standard")
    keys = {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY"}
    for key in keys:
        monkeypatch.setenv(key, "fixture-secret")
    monkeypatch.setenv("CODEX_HOME", "unrelated")
    result = run(tmp_path)
    assert result.ok and result.output == {"answer": 3} and result.included_usage
    assert result.tokens == {"input_tokens": 42, "cached_input_tokens": 12, "output_tokens": 6}
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [row["args"][0] for row in rows] == [
        "app-server",
        "initialize",
        "initialized",
        "account/read",
        "account/rateLimits/read",
        "model/list",
        "thread/start",
        "turn/start",
        "account/read",
        "account/rateLimits/read",
    ]
    assert rows[0]["home"] == str(tmp_path / "Metis Lite" / "codex")
    assert 'cli_auth_credentials_store="keyring"' in rows[0]["args"]
    assert not any(keys & set(row["keys"]) for row in rows)


@pytest.mark.parametrize("behavior", ["paid-stream", "paid-stderr", "limit-code", "rerouted"])
def test_billing_or_model_change_during_generation_discards_response(tmp_path, fake_codex, behavior):
    route, _ = fake_codex
    route(behavior)
    result = run(tmp_path)
    assert result.policy_violation and not result.ok and result.output is None


@pytest.mark.parametrize(
    ("behavior", "error"),
    [
        ("malformed", "stage schema"),
        ("exit", "closed"),
        ("timeout", "timed out"),
        ("missing-meter", "metered"),
        ("zero-meter", "metered"),
    ],
)
def test_failed_turn_returns_no_answer(tmp_path, fake_codex, behavior, error):
    route, _ = fake_codex
    route(behavior)
    result = run(tmp_path, timeout=0.4 if behavior == "timeout" else 5)
    assert not result.ok and result.output is None and error in result.error


def test_report_stages_validate_the_model_for_the_selected_provider(tmp_path, fake_codex):
    route, trace = fake_codex
    route("standard")
    for stage in run_settings.STAGES:
        with pytest.raises(ValueError, match="does not offer"):
            agents.run_provider(
                "codex", stage, "fixture", model=run_settings.OPUS, prompt="", system_prompt="", schema={}, cwd=tmp_path
            )
    assert all(json.loads(line)["args"] != ["turn/start"] for line in trace.read_text().splitlines())


@pytest.fixture
def codex_report(tmp_path, fake_codex):
    route, trace = fake_codex
    route("research-web")
    plan = run_settings.defaults()
    for choice in plan.values():
        choice.update(provider="codex", model="gpt-6.2-sol")
    settings = tmp_path / "settings.json"
    run_settings.write(settings, {"report": plan, "edgar_contact": "Example"})
    run = tmp_path / "report"
    company = {"name": "Example", "ticker": "EXM", "cik": "1", "sic_description": "Retail",
               "fiscal_year_end": "1231", "as_of": "2026-11-26"}  # fmt: skip
    index = []
    for item, passage in (("1", "The company operates ten stores."), ("9", "Irrelevant controls material")):
        sid = f"sources/sec/10-K_item-{item}.txt"
        path = run / sid
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(passage, encoding="utf-8")
        index.append({"id": sid, "kind": "sec", "title": f"Item {item}", "chars": len(passage), "form": "10-K"})
    run_settings.write(run / "sources" / "sec_index.json", index)
    return route, trace, run, settings, company


def research_run(fixture):
    _, _, run, settings, company = fixture
    snapshot = run_settings.pin(run, settings, run)
    assert snapshot["billing"] == {"codex": "chatgpt"}
    spec = next(spec for spec in research.SPECS if spec.name == "sector")
    return research.run_all(run, run, company, specs=[spec])["sector"]


def test_research_archives_web_results_for_the_existing_passage_checker(codex_report, monkeypatch):
    _, trace, run, _, _ = codex_report
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("CODEX_API_KEY", "fixture-key")
    monkeypatch.setattr(web, "public_host", lambda host: host == "example.com")

    class Page:
        headers = {"Content-Type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            return (
                b"<html><p>The industry has doubled.</p>" + b"<p>Study results and definitions.</p>" * 12 + b"</html>"
            )

        def geturl(self):
            return "https://example.com/release"

        def open(self, request, timeout):
            if request.full_url.endswith("/missing"):
                raise OSError("page unavailable")
            return self

    monkeypatch.setattr(web.urllib.request, "build_opener", lambda *_: Page())
    result = research_run(codex_report)
    assert result.ok and set(result.output) == {"claims", "notes", "unanswered"}
    assert all(not {"OPENAI_API_KEY", "CODEX_API_KEY"} & set(json.loads(row)["keys"])
               for row in trace.read_text().splitlines())  # fmt: skip
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    assert {item["id"]: item["status"] for item in items} == {
        "sector.filing": "passage ok", "sector.saved": "passage ok", "sector.invented": "dropped",
        "sector.missing": "dropped",
    }  # fmt: skip
    assert (run / items[1]["source"]).is_file()
    run_settings.write(run / "usage.json", [result.to_json()])
    agents.require_history(run, resume=True)
    # After a usage limit the stage can finish on the other model; rows from the first one still count.
    row = result.to_json()
    other = next(m for m in run_settings.REPORT_MODELS["codex"] if m != row["model"])
    run_settings.switch_model(run, row["validation_stage"], other, "usage limit")
    agents.require_history(run, resume=True)


@pytest.mark.parametrize("behavior", ["research-no-search", "research-unavailable", "research-unavailable-rpc"])
def test_research_reports_filing_only_when_search_is_unavailable(codex_report, monkeypatch, behavior):
    route, _, run, _, _ = codex_report
    route(behavior)
    monkeypatch.setattr(web, "fetch_page", lambda *_: pytest.fail("No page should be fetched without search."))
    result = research_run(codex_report)
    assert result.ok and "filing" in result.output["notes"].lower()
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    assert [item["id"] for item in items if item["status"] == "passage ok"] == ["sector.filing"]


@pytest.mark.parametrize("behavior", ["research-paid", "research-malformed", "research-duplicate-billing"])
def test_research_refuses_paid_streams_and_out_of_schema_answers(codex_report, behavior):
    route, _, run, _, _ = codex_report
    route(behavior)
    if behavior != "research-malformed":
        with pytest.raises(RuntimeError, match="paid|unreadable"):
            research_run(codex_report)
    else:
        assert not research_run(codex_report).ok
    assert not (run / "agents" / "sector.json").exists()


def test_oversized_filing_input_keeps_the_complete_packet(tmp_path, fake_codex):
    route, _ = fake_codex
    route("large")
    assert run(tmp_path, prompt="fixture question" + "x" * 1_048_576).ok


def test_malformed_event_fails_closed(tmp_path, fake_codex):
    route, _ = fake_codex
    route("bad-stream")
    result = run(tmp_path)
    assert result.error and not result.ok and result.output is None
    assert not result.policy_violation  # the account was checked again, so the run can still be resumed


def test_tool_event_fails_closed(tmp_path, fake_codex):
    route, _ = fake_codex
    route("tool")
    result = run(tmp_path)
    assert "tool" in result.policy_violation and not result.ok and result.output is None


@pytest.mark.parametrize(
    "behavior",
    [
        "research-filing-mcp",
        "research-filing-mcp-retry",
        "research-filing-mcp-failed",
        "research-filing-mcp-compaction",
    ],
)
def test_research_accepts_and_meters_published_filing_tool(codex_report, monkeypatch, behavior):
    route, trace, run, _, _ = codex_report
    route(behavior)
    monkeypatch.setattr(web, "fetch_page", lambda *_: pytest.fail("No page should be fetched without search."))
    source = "sources/web/012345abcdef.txt"
    run_settings.write((run / source).with_suffix(".json"), {"id": source, "url": "https://example.com/release"})
    (run / source).write_text("The industry has doubled.", encoding="utf-8")
    result = research_run(codex_report)
    assert result.ok
    assert result.output["claims"][1]["source"] == source
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    assert next(item for item in items if item["id"] == "sector.saved")["status"] == "passage ok"
    usage = run / "usage.json"
    run_settings.write(usage, [result.to_json()])
    (row,) = json.loads(usage.read_bytes())
    if behavior.endswith("compaction"):
        assert sum(json.loads(line)["args"] == ["turn/start"] for line in trace.read_text().splitlines()) == 1
        assert row["included_usage"] and row["tokens"]["output_tokens"] == 6
    assert row["tool_calls"] == {"mcp__metis__fetch_page": 2 if behavior.endswith("retry") else 1}
    assert row["blocked_items"] == (["mcpToolCall"] if behavior.endswith("retry") else [])
    assert row["blocked_item_details"] == (
        [
            {
                "type": "mcpToolCall",
                "event": "item/started",
                "server": "other",
                "tool": "fetch_page",
                "status": "inProgress",
            }
        ]
        if behavior.endswith("retry")
        else []
    )
    for line in trace.read_text().splitlines():
        row = json.loads(line)
        if row["args"] == ["thread/start"]:
            params = row["config"]
            servers = params["config"]["mcp_servers"]
            assert servers.keys() == {"metis"}
            server = servers["metis"]
            assert server["args"] == ["-m", "metis_lite.web", str(run), str(run)]
            assert server["enabled_tools"] == ["fetch_page"]
            assert server["env_vars"] == ["EDGAR_CONTACT"]
            assert server["tools"] == {"fetch_page": {"approval_mode": "approve"}}
            assert params["approvalPolicy"] == "never"
            assert params["config"]["project_root_markers"] == []


@pytest.mark.parametrize("behavior", [f"research-filing-mcp-{case}" for case in ("foreign", "unlisted", "changed")])
def test_research_blocks_mcp_outside_the_configured_tools(codex_report, behavior):
    route, _, run, _, _ = codex_report
    route(behavior)
    with pytest.raises(RuntimeError, match="tool outside"):
        research_run(codex_report)
    assert not (run / "agents/sector.json").exists()


def test_failed_filing_calls_are_counted_once_per_id():
    result = codex_transport.Result("model")
    item = {"id": "item_0", "type": "mcpToolCall", "server": "metis", "tool": "fetch_page"}
    for event, status in (("item/started", "inProgress"), ("item/completed", "failed")):
        codex_transport._item(result, event, dict(item, status=status), False, True)
    codex_transport._item(result, "item/completed", dict(item, id="item_1", status="failed"), False, True)
    assert result.tool_calls == {web.MCP_TOOL: 2}
    with pytest.raises(provider_auth.IncludedUsageError, match="tool outside"):
        codex_transport._item(result, "item/completed", dict(item, server="foreign"), False, True)


@pytest.mark.parametrize("tool", ["list_mcp_resources", "list_mcp_resource_templates"])
@pytest.mark.parametrize("kind", ["item/started", "item/completed"])
@pytest.mark.parametrize(
    ("server", "arguments", "allowed"),
    [
        ("codex", {}, True),
        ("metis", {"server": "metis"}, True),
        ("codex", {"server": "foreign"}, False),
        ("metis", {"server": "foreign"}, False),
        ("foreign", {"server": "metis"}, False),
        ("codex", {"environment_id": "other"}, False),
        ("codex", None, False),
    ],
)
def test_resource_listing_is_scoped_to_the_configured_metis_server(tool, kind, server, arguments, allowed):
    item = {"id": "item_0", "type": "mcpToolCall", "server": server, "tool": tool, "arguments": arguments}
    result = codex_transport.Result("model")
    if allowed:
        codex_transport._item(result, kind, item, False, True)
    else:
        with pytest.raises(provider_auth.IncludedUsageError, match="tool outside"):
            codex_transport._item(result, kind, item, False, True)
    assert not result.tool_calls
    with pytest.raises(provider_auth.IncludedUsageError, match="tool outside"):
        codex_transport._item(result, kind, item, False, False)


def test_resource_read_is_blocked_even_for_metis():
    item = {
        "type": "mcpToolCall",
        "id": "item_0",
        "server": "metis",
        "tool": "read_mcp_resource",
        "arguments": {"server": "metis", "uri": "fixture://filing"},
    }
    with pytest.raises(provider_auth.IncludedUsageError, match="tool outside"):
        codex_transport._item(codex_transport.Result("model"), "item/started", item, False, True)


@pytest.mark.parametrize("stage", ["research", "writing", "checking"])
def test_stages_without_the_configured_server_block_the_filing_tool(tmp_path, fake_codex, stage):
    route, trace = fake_codex
    route("filing-mcp")
    result = agents.run_provider(
        "codex",
        stage,
        "fixture",
        model="gpt-6.2-sol",
        prompt="fixture question",
        system_prompt="use the supplied evidence",
        schema={"type": "object", "properties": {"answer": {"type": "integer"}}},
        cwd=tmp_path,
        retry_tool=False,
        **({"mcp_cache": tmp_path} if stage != "research" else {}),
    )
    assert not result.ok and result.policy_violation == codex_transport.TOOL_STOP
    assert result.blocked_items == ["mcpToolCall"] and not result.tool_calls
    assert result.to_json()["blocked_item_details"] == [
        {
            "type": "mcpToolCall",
            "event": "item/started",
            "server": "metis",
            "tool": "fetch_page",
            "status": "inProgress",
        }
    ]
    assert "metis_lite.web" not in trace.read_text()
    assert all(
        not row["config"]["config"]["mcp_servers"]
        for row in map(json.loads, trace.read_text().splitlines())
        if row["args"] == ["thread/start"]
    )


def test_metis_mcp_server_rejects_unpublished_tool(tmp_path, monkeypatch, capsys):
    requests = [
        {"id": 1, "method": "tools/list"},
        {"id": 2, "method": "tools/call", "params": {"name": "unknown_tool", "arguments": {}}},
    ]
    monkeypatch.setattr(sys, "stdin", StringIO("\n".join(map(json.dumps, requests))))
    monkeypatch.setattr(web, "fetch_page", lambda *_: pytest.fail("Unpublished tool reached the fetcher."))
    web.serve(tmp_path, tmp_path)
    listed, rejected = map(json.loads, capsys.readouterr().out.splitlines())
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["fetch_page"]
    assert rejected["error"]["code"] == -32601


@pytest.mark.parametrize(
    ("ticker", "behavior", "success", "blocked", "calls"),
    [
        ("BJ", "research-tool-once", True, ["mcpToolCall"], 2),
        ("COST", "research-tool-twice", False, ["mcpToolCall", "commandExecution"], 2),
        ("WTS", "research-tool-credential", False, [], 1),
        ("TREX", "research-tool-account", False, ["mcpToolCall"], 1),
        ("ATRC", "research-tool-completed", False, ["mcpToolCall"], 1),
    ],
)
def test_research_retry_records_tool_types_and_stops_on_billing(
    codex_report, ticker, behavior, success, blocked, calls
):
    route, trace, run, settings, company = codex_report
    route(behavior)
    company["ticker"] = ticker
    run_settings.pin(run, settings, run)
    usage = run / "usage.json"

    def record(attempt):
        run_settings.write(usage, [attempt.to_json()])

    spec = next(spec for spec in research.SPECS if spec.name == "sector")
    if success:
        assert research.run_all(run, run, company, specs=[spec], on_done=record)["sector"].ok
    else:
        with pytest.raises(RuntimeError, match="tool outside|included Codex usage|Included Codex usage"):
            research.run_all(run, run, company, specs=[spec], on_done=record)
        assert not (run / "agents/sector.json").exists()
    rows = json.loads(usage.read_bytes())
    assert rows[-1]["ok"] is success
    assert rows[-1]["blocked_items"] == blocked
    launches = [json.loads(line)["args"] for line in trace.read_text().splitlines()]
    assert sum(args == ["turn/start"] for args in launches) == calls


def test_saved_research_tool_stop_uses_only_its_remaining_attempt(codex_report):
    route, trace, run, settings, company = codex_report
    route("research-tool-twice")
    run_settings.pin(run, settings, run)
    stopped = {
        "name": "sector",
        "ok": False,
        "turns": 0,
        "validation_stage": "research",
        "billing_mode": "chatgpt",
        "included_usage": False,
        "error": codex_transport.TOOL_STOP,
        "policy_violation": codex_transport.TOOL_STOP,
    }
    run_settings.write(run / "usage.json", [stopped])
    spec = next(spec for spec in research.SPECS if spec.name == "sector")
    with pytest.raises(RuntimeError, match="tool outside"):
        research.run_all(run, run, company, specs=[spec])
    commands = [json.loads(line)["args"][0] for line in trace.read_text().splitlines()]
    assert commands.count("turn/start") == 1


def test_resume_after_compaction_was_mistaken_for_a_tool(codex_report):
    route, trace, run, _, _ = codex_report
    route("research-filing-mcp-compaction")
    stopped = {
        "name": "sector",
        "validation_stage": "research",
        "billing_mode": "chatgpt",
        "ok": False,
        "turns": 0,
        "error": codex_transport.TOOL_STOP,
        "policy_violation": codex_transport.TOOL_STOP,
        "blocked_items": ["contextCompaction", "contextCompaction"],
    }
    usage = run / "usage.json"
    run_settings.write(usage, [stopped])
    result = research_run(codex_report)
    assert result.ok and result.included_usage and not result.blocked_items
    assert json.loads((run / "agents/sector.json").read_bytes()) == result.output
    assert sum(json.loads(line)["args"] == ["turn/start"] for line in trace.read_text().splitlines()) == 1
    run_settings.write(usage, [stopped, result.to_json()])
    assert agents.require_history(run, resume=True) == [stopped, result.to_json()]


@pytest.mark.parametrize(
    ("ticker", "error", "policy", "turns", "included", "identity", "allowed"),
    [
        ("BJ", codex_transport.TOOL_STOP, codex_transport.TOOL_STOP, 0, False, "test-id", True),
        ("COST", "timed out", "", 0, True, "test-id", True),
        ("WTS", codex_transport.REQUIRED, codex_transport.REQUIRED, 0, False, "test-id", False),
        ("TREX", codex_transport.TOOL_STOP, codex_transport.TOOL_STOP, 0, False, "other-id", False),
        ("ATRC", codex_transport.TOOL_STOP, codex_transport.TOOL_STOP, 1, False, "test-id", False),
    ],
)
def test_app_resume_after_incomplete_chatgpt_attempt(
    tmp_path, monkeypatch, fake_codex, ticker, error, policy, turns, included, identity, allowed
):
    fake_codex[0]("standard")
    run = tmp_path / f"{ticker}-2026-11-27"
    run_settings.write(run / "company.json", {"ticker": ticker})
    run_settings.write(
        run / "run_settings.json",
        {"report": CODEX_PLAN, "edgar_contact": "Example", "billing": {"codex": "chatgpt"}},
    )
    run_settings.pin_account(run, json.dumps([identity, "user:123"], separators=(",", ":")), "codex")
    run_settings.write(
        run / "usage.json",
        [
            {
                "name": "business",
                "model": "gpt-6.2-astra",
                "ok": False,
                "seconds": 23.625,
                "cost_usd": None,
                "error": error,
                "turns": turns,
                "models_used": [],
                "tool_calls": {},
                "tokens": None,
                "billing_mode": "chatgpt",
                "auth_tier": None,
                "overage_enabled": None,
                "using_overage": None,
                "validation_stage": "research",
                "policy_violation": policy,
                "included_usage": included,
            }
        ],
    )
    launches = []
    monkeypatch.setattr(app, "subprocess", SimpleNamespace(DEVNULL=-3, Popen=lambda args, **_: launches.append(args)))
    result = app.App(tmp_path, tmp_path / "settings.json").resume(run)
    if allowed:
        assert result == {"id": run.name}
        assert launches[0][-2:] == [ticker, str(run)]
    else:
        assert "ChatGPT" in result["error"]
        assert not launches


def test_missing_cli_never_starts_a_login_executable(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_auth, "command", lambda _: [])
    monkeypatch.setattr(codex_auth.subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("Unexpected launch"))
    with pytest.raises(provider_auth.IncludedUsageError, match="official Codex CLI"):
        run(tmp_path)


def test_all_codex_settings_offer_a_pair_only_with_two_eligible_models(tmp_path, fake_codex):
    route, _ = fake_codex
    settings = app.App(tmp_path, tmp_path / "settings.json")
    run_settings.write(settings.settings_file, {"report": CODEX_PLAN, "edgar_contact": "Example"})
    for behavior, paired in (("single-model", False), ("standard", True)):
        route(behavior)
        view = settings.settings_view()
        assert "codex" not in view and view["filing_reader"]["policy"] is None and not view["warning"]
        if paired:
            policy = run_settings.configured(settings.settings())["filing_reader"]
            assert policy["provider"] == "codex"
            assert {policy[role]["model"] for role in ("reader", "checker")} == {
                codex_transport.SOL,
                codex_transport.ASTRA,
            }
            run = tmp_path / "report"
            assert run_settings.pin(run, settings.settings_file, tmp_path)["filing_reader"] == policy
            assert (run / ".report-codex-account.json").is_file()
        else:
            with pytest.raises(ValueError, match="two models"):
                run_settings.configured(settings.settings())
