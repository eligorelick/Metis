"""Exercise the Codex subscription contract through a fake CLI process."""

import json
import sys
import tomllib
from copy import deepcopy
from io import StringIO
from types import SimpleNamespace

import pytest

from metis_lite import agents, app, codex_transport, provider_auth, research, run_settings, verify, web

FAKE = """
import json, os, sys

args = sys.argv[3:]
behavior = sys.argv[2]
from pathlib import Path
trace = Path(sys.argv[1])
attempts = sum(json.loads(row)["args"][0] == "exec" for row in trace.read_text().splitlines()) if trace.exists() else 0
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "keys": sorted(os.environ)}) + "\\n")
if args[:2] == ["login", "status"]:
    print("Logged in using " + ("an API key" if behavior == "key" else "ChatGPT"), file=sys.stderr)
elif "app-server" in args:
    for line in sys.stdin:
        message = json.loads(line)
        if message["method"] == "initialize":
            print(json.dumps({"id": message["id"], "result": {}}), flush=True)
        if message["method"] == "account/rateLimits/read":
            limit = {"credits": {"hasCredits": behavior == "credits", "unlimited": False, "balance": "0"},
                     "planType": "enterprise" if behavior == "enterprise" else "pro",
                     "primary": {"usedPercent": 1}}
            account = "changed-id" if behavior == "research-tool-account" and attempts else "test-id"
            print(json.dumps({"id": message["id"], "result": {"accountId": account,
                 "ordinaryUsageAllowed": True, "rateLimits": limit}}), flush=True)
elif args[0] == "exec":
    prompt = sys.stdin.read()
    if behavior == "large":
        from pathlib import Path
        setting = next(arg for arg in args if arg.startswith("model_instructions_file="))
        instructions = Path(json.loads(setting.partition("=")[2])).read_text(encoding="utf-8")
        assert "fixture question" + "x" * 1_048_576 in instructions
        assert len(prompt) < 1000
    elif not behavior.startswith("research"):
        assert "fixture question" in prompt
    print(json.dumps({"type": "thread.started", "thread_id": "test"}), flush=True)
    print(json.dumps({"type": "turn.started"}), flush=True)
    if behavior in ("paid-stream", "research-paid"):
        print(json.dumps({"type": "error", "message": "Using paid credits"}), flush=True)
    if behavior == "bad-stream":
        print(json.dumps({"type": "item.completed", "item": None}), flush=True)
    if behavior == "tool":
        print(json.dumps({"type": "item.started", "item": {"type": "mcp_tool_call"}}), flush=True)
    if "filing-mcp" in behavior:
        # Matches the installed CLI's item.started / item.completed events from the BJ scratch probe.
        item = {"type": "mcp_tool_call", "id": "item_0", "server": "metis", "tool": "fetch_page",
                "arguments": {"url": "https://example.com/release"}, "result": None, "error": None,
                "status": "in_progress"}
        if behavior.endswith("failed"):
            item["arguments"] = {"url": "https://finviz.com/quote.ashx?t=BJ"}
        if behavior.endswith("foreign"):
            item["server"] = "other"
        if behavior.endswith("unlisted"):
            item["tool"] = "unknown_tool"
        print(json.dumps({"type": "item.started", "item": item}), flush=True)
        item.update(status="completed", result={"content": [{"type": "text", "text": "fixture"}]})
        if behavior.endswith("failed"):
            item.update(status="failed", result=None,
                        error={"message": "MCP tool call requires approval, but approval policy is never"})
        if behavior.endswith("changed"):
            item["tool"] = "unknown_tool"
        print(json.dumps({"type": "item.completed", "item": item}), flush=True)
        if behavior.endswith("retry") and not attempts:
            item.update(id="item_1", server="other", status="in_progress")
            print(json.dumps({"type": "item.started", "item": item}), flush=True)
    if behavior.startswith("research-tool") and (not attempts or behavior.endswith("twice")):
        item = "command_execution" if attempts else "mcp_tool_call"
        event = {"type": "item.started", "item": {"type": item}}
        if behavior == "research-tool-credential":
            event["apiKeySource"] = "external"
        if behavior == "research-tool-completed":
            print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 42, "output_tokens": 6}}), flush=True)
        print(json.dumps(event), flush=True)
        sys.exit(1)
    if behavior == "paid-stderr":
        print("Using an API key", file=sys.stderr, flush=True)
    if behavior == "timeout":
        import time
        time.sleep(10)
    answer = "not JSON" if behavior == "malformed" else '{"answer": 3}'
    if behavior.startswith("research") and "Your part:" in prompt:
        from pathlib import Path
        assert "The company operates ten stores." in prompt
        assert "Irrelevant controls material" not in prompt
        shape = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
        assert set(shape["required"]) == {"claims", "notes"}
        claim = {"question": "G07.01", "context": "", "id": "filing", "source": "sources/sec/10-K_item-1.txt",
                 "text": "The company operates ten stores.", "passage": "The company operates ten stores."}
        url = "https://example.com/release"
        claims = [claim, dict(claim, id="saved", source=url, passage="The industry has doubled."),
                  dict(claim, id="invented", source=url, passage="Invented quote."),
                  dict(claim, id="missing", source="https://example.com/missing")]
        if "filing-mcp" in behavior:
            claims[1]["source"] = "sources/web/012345abcdef.txt"
        if behavior == "research-web":
            assert 'web_search="live"' in args
            print(json.dumps({"type": "item.completed", "item": {"type": "web_search", "query": "industry"}}))
        if behavior == "research-unavailable" and 'web_search="live"' in args:
            print(json.dumps({"type": "turn.failed", "error": {"message": "web search is not supported"}}))
            sys.exit(1)
        if behavior.startswith("research-duplicate") and 'web_search="live"' in args:
            item = ('{"type":"item.started","item":{"id":"item_0","type":"web_search",'
                    '"id":"exec-11186c93-23af-48b9-a959-114327889b6b","query":"","action":{"type":"other"}}}')
            if behavior == "research-duplicate-billing":
                item = item.replace('"item":', '"authMode":"apikey","item":')
            print(item, flush=True)
            sys.exit(1)
        if behavior == "research-malformed":
            del claims[0]["passage"]
        answer = json.dumps({"claims": claims, "notes": ""})
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 42,
                     "cached_input_tokens": 12, "output_tokens": 6}}))
    sys.exit(7 if behavior == "exit" else 0)
"""


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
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
        schema={"type": "object"},
        cwd=tmp_path,
        timeout=timeout,
    )


def test_sign_in_and_paid_balance_refuse_to_start(tmp_path, fake_codex):
    route, trace = fake_codex
    for behavior in ("key", "credits", "enterprise"):
        route(behavior)
        with pytest.raises(provider_auth.IncludedUsageError):
            run(tmp_path)
    assert all(json.loads(line)["args"][0] != "exec" for line in trace.read_text().splitlines())


def test_structured_output_and_usage_with_isolated_credentials(tmp_path, fake_codex, monkeypatch):
    route, trace = fake_codex
    route("standard")
    keys = {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY", "CODEX_HOME"}
    for key in keys:
        monkeypatch.setenv(key, "fixture-secret")
    result = run(tmp_path)
    assert result.ok and result.output == {"answer": 3} and result.included_usage
    assert result.tokens == {"input_tokens": 42, "cached_input_tokens": 12, "output_tokens": 6}
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [row["args"][0] for row in rows] == ["login", "app-server", "exec", "login", "app-server"]
    assert not any(keys & set(row["keys"]) for row in rows)


@pytest.mark.parametrize("behavior", ["paid-stream", "paid-stderr"])
def test_paid_route_during_generation_discards_response(tmp_path, fake_codex, behavior):
    route, _ = fake_codex
    route(behavior)
    result = run(tmp_path)
    assert result.policy_violation and not result.ok and result.output is None


@pytest.mark.parametrize(("behavior", "error"), [("malformed", "structured"), ("exit", "7"), ("timeout", "timed out")])
def test_failed_exec_returns_no_answer(tmp_path, fake_codex, behavior, error):
    route, _ = fake_codex
    route(behavior)
    result = run(tmp_path, timeout=0.4 if behavior == "timeout" else 5)
    assert not result.ok and result.output is None and error in result.error


def test_report_stages_validate_the_model_for_the_selected_provider():
    for stage in run_settings.STAGES:
        plan = run_settings.defaults()
        plan[stage]["provider"] = "codex"
        with pytest.raises(ValueError, match=stage):
            run_settings.validate(plan)
        plan[stage]["model"] = "gpt-6.2-sol"
        assert run_settings.validate(plan) == plan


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
    assert result.ok and set(result.output) == {"claims", "notes"}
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


@pytest.mark.parametrize("behavior", ["research-no-search", "research-unavailable", "research-duplicate"])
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
    assert result.policy_violation and not result.ok and result.output is None


def test_tool_event_fails_closed(tmp_path, fake_codex):
    route, _ = fake_codex
    route("tool")
    result = run(tmp_path)
    assert "tool" in result.policy_violation and not result.ok and result.output is None


@pytest.mark.parametrize("behavior", ["research-filing-mcp", "research-filing-mcp-retry", "research-filing-mcp-failed"])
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
    assert row["tool_calls"] == {"mcp__metis__fetch_page": 2 if behavior.endswith("retry") else 1}
    assert row["blocked_items"] == (["mcp_tool_call"] if behavior.endswith("retry") else [])
    assert row["blocked_item_details"] == (
        [
            {
                "type": "mcp_tool_call",
                "event": "item.started",
                "server": "other",
                "tool": "fetch_page",
                "status": "in_progress",
            }
        ]
        if behavior.endswith("retry")
        else []
    )
    for line in trace.read_text().splitlines():
        args = json.loads(line)["args"]
        if args[0] == "exec":
            config = next(arg for arg in args if arg.startswith("mcp_servers="))
            servers = tomllib.loads(config)["mcp_servers"]
            assert servers.keys() == {"metis"}
            server = servers["metis"]
            assert server["args"] == ["-m", "metis_lite.web", str(run), str(run)]
            assert server["enabled_tools"] == ["fetch_page"]
            assert server["env_vars"] == ["EDGAR_CONTACT"]
            assert server["tools"] == {"fetch_page": {"approval_mode": "approve"}}
            assert 'approval_policy="never"' in args
            assert "project_root_markers=[]" in args


@pytest.mark.parametrize("behavior", [f"research-filing-mcp-{case}" for case in ("foreign", "unlisted", "changed")])
def test_research_blocks_mcp_outside_the_configured_tools(codex_report, behavior):
    route, _, run, _, _ = codex_report
    route(behavior)
    with pytest.raises(RuntimeError, match="tool outside"):
        research_run(codex_report)
    assert not (run / "agents/sector.json").exists()


def test_codex_0172_failed_fetch_events_replay_through_the_policy():
    # Codex 0.172.0 retains the MCP identity for both the live approval failure and offline server refusal.
    start = json.loads(
        '{"type":"item.started","item":{"id":"item_0","type":"mcp_tool_call",'
        '"server":"metis","tool":"fetch_page","arguments":{"url":"https://finviz.com/quote.ashx?t=BJ"},'
        '"result":null,"error":null,"status":"in_progress"}}'
    )
    completed = json.loads(
        '{"type":"item.completed","item":{"id":"item_0","type":"mcp_tool_call",'
        '"server":"metis","tool":"fetch_page","arguments":{"url":"https://finviz.com/quote.ashx?t=BJ"},'
        '"result":null,"error":{"message":"MCP tool call requires approval, but approval policy is never"},'
        '"status":"failed"}}'
    )
    refusal = json.loads(
        '{"type":"item.completed","item":{"id":"item_1","type":"mcp_tool_call",'
        '"server":"metis","tool":"fetch_page","arguments":{"url":"https://finviz.com/quote.ashx?t=BJ"},'
        '"result":{"content":[{"type":"text","text":"This site repackages share-price data, stock opinion or press '
        "releases and is not used as a source. Find the original: the company's filing, the official body, or "
        'the publisher that reported the fact."}],"structured_content":null},"error":null,"status":"failed"}}'
    )
    calls = set()
    for event in (start, completed, refusal):
        assert codex_transport.violation(event, filing_ids=calls) == ""
    assert calls == {"item_0", "item_1"}
    foreign = deepcopy(refusal)
    foreign["item"]["server"] = "foreign"
    assert codex_transport.violation(foreign, filing_ids=calls) == codex_transport.TOOL_STOP


@pytest.mark.parametrize("tool", ["list_mcp_resources", "list_mcp_resource_templates"])
@pytest.mark.parametrize("kind", ["item.started", "item.completed"])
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
    # Codex 0.172.0 emits `codex` for {} and `metis` for {"server":"metis"} in the offline listing trace.
    event = {
        "type": kind,
        "item": {"id": "item_0", "type": "mcp_tool_call", "server": server, "tool": tool, "arguments": arguments},
    }
    calls = set()
    expected = "" if allowed else codex_transport.TOOL_STOP
    assert codex_transport.violation(event, filing_ids=calls) == expected
    assert not calls
    assert codex_transport.violation(event) == codex_transport.TOOL_STOP


def test_resource_read_is_blocked_even_for_metis():
    event = {
        "type": "item.started",
        "item": {
            "type": "mcp_tool_call",
            "id": "item_0",
            "server": "metis",
            "tool": "read_mcp_resource",
            "arguments": {"server": "metis", "uri": "fixture://filing"},
        },
    }
    assert codex_transport.violation(event, filing_ids=set()) == codex_transport.TOOL_STOP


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
        schema={"type": "object"},
        cwd=tmp_path,
        retry_tool=False,
        **({"mcp_cache": tmp_path} if stage != "research" else {}),
    )
    assert not result.ok and result.policy_violation == codex_transport.TOOL_STOP
    assert result.blocked_items == ["mcp_tool_call"] and not result.tool_calls
    assert result.to_json()["blocked_item_details"] == [
        {
            "type": "mcp_tool_call",
            "event": "item.started",
            "server": "metis",
            "tool": "fetch_page",
            "status": "in_progress",
        }
    ]
    assert "metis_lite.web" not in trace.read_text()
    assert "project_root_markers=[]" not in trace.read_text()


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
        ("BJ", "research-tool-once", True, ["mcp_tool_call"], 2),
        ("COST", "research-tool-twice", False, ["mcp_tool_call", "command_execution"], 2),
        ("WTS", "research-tool-credential", False, [], 1),
        ("TREX", "research-tool-account", False, ["mcp_tool_call"], 1),
        ("ATRC", "research-tool-completed", False, ["mcp_tool_call"], 1),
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
        with pytest.raises(RuntimeError, match="tool outside|included Codex usage"):
            research.run_all(run, run, company, specs=[spec], on_done=record)
        assert not (run / "agents/sector.json").exists()
    rows = json.loads(usage.read_bytes())
    assert rows[-1]["ok"] is success
    assert rows[-1]["blocked_items"] == blocked
    launches = [json.loads(line)["args"] for line in trace.read_text().splitlines()]
    assert sum(args[0] == "exec" for args in launches) == calls
    assert all("tools.update_plan.enabled=false" in args for args in launches if args[0] == "exec")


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
    assert commands.count("exec") == 1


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
        {"report": run_settings.defaults("codex"), "edgar_contact": "Example", "billing": {"codex": "chatgpt"}},
    )
    run_settings.pin_account(run, identity, "codex")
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
    from metis_lite import codex_transport

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected subprocess launch without Codex.")

    monkeypatch.setattr(codex_transport.subprocess, "run", unexpected)
    with pytest.raises(provider_auth.IncludedUsageError, match="sign-in"):
        codex_transport.sign_in([], {}, tmp_path)


def test_settings_expose_only_a_proven_filing_pair(tmp_path, monkeypatch, fake_codex):
    from metis_lite import app, codex_transport

    route, _ = fake_codex
    route("standard")
    monkeypatch.setattr(provider_auth, "validation_auth", lambda *_: "fixture-max")
    settings = app.App(tmp_path, tmp_path / "settings.json")
    monkeypatch.setitem(run_settings.FILING_MODELS, "both", None)
    view = settings.settings_view()
    assert view["sign_in"] == {"claude": "Signed in", "codex": "Signed in"}
    assert view["filing_reader"]["policy"] is None
    assert view["report"]["checking"]["model"] == run_settings.OPUS
    monkeypatch.setitem(run_settings.FILING_MODELS, "both", (run_settings.OPUS, codex_transport.ASTRA))
    assert settings.save_settings({"name": "Example", "email": "example@example.com"}) == ""
    view = settings.settings_view()
    assert view["filing_reader"]["policy"]["provider"] == "claude"
    assert view["filing_reader"]["policy"]["checker_provider"] == "codex"
    assert view["report"]["checking"]["model"] == codex_transport.ASTRA
    run = tmp_path / "run"
    run_settings.pin(run, settings.settings_file, tmp_path)
    snapshot = run_settings.snapshot(run)
    assert snapshot["filing_reader"] == view["filing_reader"]["policy"]
    assert snapshot["billing"] == {"claude": "claude-subscription", "codex": "chatgpt"}
    assert (run / ".report-codex-account.json").is_file()
