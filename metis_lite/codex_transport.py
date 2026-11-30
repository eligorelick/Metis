"""Execute structured report turns on the official Codex app-server."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import claude_transport, codex_auth, output_schema, provider_auth, web

REQUIRED = "Included Codex usage with paid credits disabled could not be verified. Check the ChatGPT connection."
TOOL_STOP = "Codex tried to use a tool outside the stage policy."
SOL, ASTRA = "gpt-6.2-sol", "gpt-6.2-astra"
_BLOCKED_FEATURES = (
    "apps", "plugins", "hooks", "memories", "multi_agent", "multi_agent_v2", "image_generation",
    "goals", "skill_search", "browser_use", "computer_use", "tool_suggest", "view_image",
    "sleep_tool", "in_app_browser", "workspace_dependencies", "shell_tool", "unified_exec",
    "shell_snapshot", "code_mode",
)  # fmt: skip


def _paid(record: dict[str, Any]) -> bool:
    return (
        provider_auth.overage(record)
        or provider_auth.paid_credit_route(record)
        or any(record.get(key) for key in ("spendControlReached", "rateLimitReachedType", "usingCredits", "autoRechargeEnabled"))
        or any((record.get(key) or {}).get("usedPercent", 0) >= 100 for key in ("primary", "secondary"))
    )  # fmt: skip


def _identity(client: codex_auth.Server) -> str:
    session = codex_auth.session(client)
    user = session.get("userId") or session.get("email")
    limits = client.call("account/rateLimits/read")
    primary = limits.get("rateLimits") or {}
    credits = primary.get("credits") or {}
    identity = limits.get("accountId")
    try:
        zero_balance = Decimal(str(credits.get("balance"))).is_zero()
    except InvalidOperation:
        zero_balance = False
    if (
        limits.get("ordinaryUsageAllowed") is True
        and primary.get("planType") in ("plus", "pro", "prolite", "pro_lite")
        and session.get("planType", primary.get("planType")) == primary.get("planType")
        and all(isinstance(part, str) and part for part in (identity, user))
        and credits.get("hasCredits") is False
        and credits.get("unlimited") is False
        and zero_balance
        and not any(
            _paid(row) for row in [limits, primary, credits, *(limits.get("rateLimitsByLimitId") or {}).values()]
        )
    ):
        return json.dumps([identity, user], separators=(",", ":"))
    raise provider_auth.IncludedUsageError(REQUIRED)


def legacy_account(identity: str) -> str | None:
    """Recover the verified account ID used by reports created before managed sign-in."""
    try:
        pair = json.loads(identity)
        if isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) and v for v in pair):
            return str(pair[0])
    except ValueError:
        pass
    return None


def account_catalog() -> tuple[str, dict[str, list[str]]]:
    """Load the included-use account and supported model efforts."""
    codex_auth.require_grant()
    try:
        with codex_auth.server() as client:
            return _identity(client), codex_auth.models(client)
    except codex_auth.TurnFailure as exc:
        raise provider_auth.IncludedUsageError(REQUIRED) from exc


def validate_model(model: str, effort: str, catalog: dict[str, list[str]]) -> None:
    """Reject an unavailable model or effort before executing a report stage."""
    if effort not in catalog.get(model, ()):
        raise ValueError(f"Codex model {model} does not offer {effort} effort for this account.")


def verify_grant(client: codex_auth.Server) -> None:
    """Confirm the newly signed-in account can complete one included, tool-free inference."""
    identity = _identity(client)
    catalog = codex_auth.models(client)
    available = next(((model, efforts) for model, efforts in catalog.items() if efforts), None)
    if not available:
        raise provider_auth.IncludedUsageError("The ChatGPT account has no available inference model.")
    model, efforts = available

    def check_account(account: str) -> None:
        """Keep the connection check on the account that completed OAuth."""
        if account != identity:
            raise provider_auth.IncludedUsageError("The ChatGPT account changed during sign-in.")

    result = launch(model=model, effort="low" if "low" in efforts else efforts[0],
                    prompt="Return the status ready.", system_prompt="Verify this local application connection.",
                    schema=output_schema.record(status=output_schema.choice(["ready"])),
                    cwd=Path.cwd(), timeout=60, pin=check_account)  # fmt: skip
    if result.error or result.output != {"status": "ready"}:
        raise provider_auth.IncludedUsageError(
            "ChatGPT sign-in succeeded, but the inference check failed. Reconnect to retry."
        )


@dataclass
class Result:
    """Structured output and safe usage metadata for one Codex turn."""

    model: str
    output: Any = None
    tokens: dict[str, int] | None = None
    tool_calls: dict[str, int] = field(default_factory=dict)
    error: str = ""
    policy: str = ""
    turns: int = 0
    blocked_items: list[dict[str, str | None]] = field(default_factory=list)
    filing_ids: set[str] = field(default_factory=set)


def _options(search: bool, run: Path, cache: Path | None) -> dict[str, Any]:
    servers: dict[str, Any] = {}
    if cache is not None:
        servers[web.MCP_SERVER] = {
            **web.mcp_settings(run, cache),
            "env_vars": ["EDGAR_CONTACT"],
            "enabled_tools": [web.MCP_TOOL_NAME],
            "tools": {web.MCP_TOOL_NAME: {"approval_mode": "approve"}},
        }
    return {
        "features": dict.fromkeys(_BLOCKED_FEATURES, False),
        "project_root_markers": [], "project_doc_max_bytes": 0,
        "skills": {"include_instructions": False, "bundled": {"enabled": False}},
        "tools": {"update_plan": {"enabled": False}}, "mcp_servers": servers,
        "web_search": "live" if search else "disabled",
        "service_tier": "default",
    }  # fmt: skip


def _item(result: Result, event: str, item: dict[str, Any], search: bool, fetch: bool) -> str | None:
    kind = item.get("type")
    if kind == "agentMessage":
        if event == "item/completed" and item.get("phase") in (None, "final_answer"):
            return item["text"] if isinstance(item.get("text"), str) else ""
        return None
    if kind in ("userMessage", "reasoning"):
        return None
    if kind == "webSearch" and search:
        if event == "item/completed":
            result.tool_calls["WebSearch"] = result.tool_calls.get("WebSearch", 0) + 1
        return None
    if kind == "mcpToolCall" and fetch:
        if (
            (item.get("server"), item.get("tool")) == (web.MCP_SERVER, web.MCP_TOOL_NAME)
            and isinstance(call_id := item.get("id"), str)
            and call_id
        ):
            result.filing_ids.add(call_id)
            result.tool_calls[web.MCP_TOOL] = len(result.filing_ids)
            return None
        if item.get("tool") in ("list_mcp_resources", "list_mcp_resource_templates") and (
            item.get("server"),
            item.get("arguments"),
        ) in (("codex", {}), ("metis", {"server": "metis"})):
            return None
    redact = claude_transport._redactor({})
    details: dict[str, str | None] = {"event": event}
    for label in ("type", "server", "tool", "status"):
        value = item.get(label)
        details[label] = (
            redact(value.encode()).decode()
            if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", value)
            else None
        )
    result.blocked_items.append(details)
    raise provider_auth.IncludedUsageError(TOOL_STOP)


def _usage(params: dict[str, Any]) -> dict[str, int] | None:
    counts = params["tokenUsage"]["total"]
    usage = claude_transport.usage({"input_tokens": counts.get("inputTokens"), "output_tokens": counts.get("outputTokens"),
                                    "cached_input_tokens": counts.get("cachedInputTokens")})  # fmt: skip
    return usage if usage and usage["input_tokens"] and usage["output_tokens"] else None


def _check_account_event(client: codex_auth.Server, account: str, event: dict[str, Any]) -> None:
    method = event.get("method")
    if (
        (method == "account/updated" and (event.get("params") or {}).get("authMode") != "chatgpt")
        or (method == "account/rateLimits/updated" and _paid(event["params"]["rateLimits"]))
        or event.get("apiKeySource", "none") != "none"
        or event.get("authMode", "chatgpt") != "chatgpt"
    ):
        raise provider_auth.IncludedUsageError(REQUIRED)
    if method == "account/updated" and _identity(client) != account:
        raise provider_auth.IncludedUsageError("The ChatGPT account changed during the report.")


def _event(result: Result, event: dict[str, Any], thread: str, turn: str, search: bool, fetch: bool) -> str | None:
    method, data = event["method"], event.get("params") or {}
    if data.get("threadId") != thread or data.get("turnId", data.get("turn", {}).get("id")) != turn:
        return None
    if method in ("model/rerouted", "model/autoSwitched"):
        raise provider_auth.IncludedUsageError("Codex changed the selected model during the report.")
    if method in ("item/started", "item/completed"):
        return _item(result, method, data["item"], search, fetch)
    if method == "thread/tokenUsage/updated":
        result.tokens = _usage(data)
    if method in ("error", "turn/completed"):
        failure = data.get("error") if method == "error" else data["turn"].get("error")
        reason = codex_auth.error_reason(json.dumps(failure)) if failure else ""
        if reason == codex_auth.PAID:
            raise provider_auth.IncludedUsageError(reason)
        if reason == codex_auth.SEARCH_UNAVAILABLE or (method == "error" and not data.get("willRetry")):
            raise codex_auth.TurnFailure(reason or "Codex reported a failed turn.")
        if method == "turn/completed":
            result.turns += 1
            if data["turn"]["status"] != "completed":
                raise codex_auth.TurnFailure("Codex reported a failed turn.")
    return None


def _collect(
    client: codex_auth.Server, account: str, result: Result, thread: str, turn: str, search: bool, fetch: bool
) -> str:
    message = ""
    while not result.turns:
        event = client.wait(lambda row: "method" in row)
        _check_account_event(client, account, event)
        answer = _event(result, event, thread, turn, search, fetch)
        if answer is not None:
            message = answer
    return message


def launch(
    *, model: str, effort: str, prompt: str, system_prompt: str, schema: dict[str, Any],
    cwd: Path, timeout: float, pin: Callable[[str], None], web_search: bool = False, mcp_cache: Path | None = None,
) -> Result:  # fmt: skip
    """Authenticate, run a single ephemeral structured turn and verify the same billing route."""
    started = time.monotonic()
    result = Result(model)
    codex_auth.require_grant()
    account = ""
    submitted = False
    try:
        with codex_auth.server(timeout=timeout) as client:
            account = _identity(client)
            pin(account)
            validate_model(model, effort, codex_auth.models(client))
            thread = client.call("thread/start", model=model, modelProvider="openai", ephemeral=True,
                                 approvalPolicy="never", sandbox="read-only", allowProviderModelFallback=False,
                                 developerInstructions=system_prompt, config=_options(web_search, cwd, mcp_cache))  # fmt: skip
            if thread.get("model") != model or thread.get("modelProvider") != "openai":
                raise provider_auth.IncludedUsageError("Codex did not select the pinned model and provider.")
            thread_id = thread["thread"]["id"]
            if len(prompt) > 1_048_576:
                # Keep oversized filing evidence in the user role across the app-server turn-input limit.
                client.call("thread/inject_items", threadId=thread_id,
                            items=[{"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]}])  # fmt: skip
                prompt = "Respond to the preceding request using its supplied evidence."
            while client.events:
                _check_account_event(client, account, client.events.pop(0))
            submitted = True
            turn = client.call("turn/start", threadId=thread_id, model=model, effort=effort,
                               input=[{"type": "text", "text": prompt}], outputSchema=schema)  # fmt: skip
            turn_id = turn["turn"]["id"]
            text = _collect(client, account, result, thread_id, turn_id, web_search, mcp_cache is not None)
            if _identity(client) != account:
                raise provider_auth.IncludedUsageError("The ChatGPT account changed during the report.")
            while client.events:
                event = client.events.pop(0)
                _check_account_event(client, account, event)
                _event(result, event, thread_id, turn_id, web_search, mcp_cache is not None)
    except (codex_auth.TurnFailure, provider_auth.IncludedUsageError) as error:
        if not submitted and str(error) != codex_auth.SEARCH_UNAVAILABLE:
            if isinstance(error, codex_auth.TurnFailure):
                raise provider_auth.IncludedUsageError(REQUIRED) from error
            raise
        result.error = str(error)
        if isinstance(error, provider_auth.IncludedUsageError):
            result.policy = str(error)
            result.tokens = None
        if not result.policy or result.policy == TOOL_STOP:
            # The stopped process may have interrupted a live turn. Recheck in a fresh server.
            try:
                with codex_auth.server() as client:
                    if _identity(client) != account:
                        raise provider_auth.IncludedUsageError(REQUIRED)
            except (codex_auth.TurnFailure, provider_auth.IncludedUsageError):
                result.error = result.policy = "ChatGPT sign-in or included Codex usage changed during the stage."
                result.tokens = None
        return result
    result.error = "Codex did not return metered output matching the stage schema."
    if text and result.turns == 1 and result.tokens and time.monotonic() - started <= timeout:
        try:
            output = claude_transport.unique_json(text)
            if output_schema.matches(output, schema):
                result.output, result.error = output, ""
        except ValueError:
            pass
    return result
