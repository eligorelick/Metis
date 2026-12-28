"""Run structured report stages on the configured subscription provider."""

from __future__ import annotations

import contextlib
import json
import math
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, TypeGuard

from . import claude_transport, codex_auth, codex_transport, provider_auth, run_settings, web
from .run_settings import FABLE as FABLE
from .run_settings import OPUS as OPUS


@dataclass
class RunResult:
    """Provider response and observed billing and usage for one stage attempt."""

    name: str
    model: str
    ok: bool
    seconds: float
    cost_usd: float | None
    output: Any = None
    error: str = ""
    turns: int = 0
    models_used: list[str] = field(default_factory=list)
    tool_calls: dict[str, int] = field(default_factory=dict)
    tokens: dict[str, int] | None = field(default_factory=dict)

    billing_mode: str | None = None
    auth_tier: str | None = None
    overage_enabled: bool | None = None
    using_overage: bool | None = None
    validation_stage: str | None = None
    policy_violation: str = ""
    included_usage: bool = False
    blocked_items: list[str] = field(default_factory=list)
    blocked_item_details: list[dict[str, str | None]] = field(default_factory=list)

    def line(self) -> str:
        """Format this stage's elapsed time, model, metered cost and result for the log."""
        state = "ok" if self.ok else f"FAILED ({self.error[:120]})"
        price = cost_label(self.cost_usd)
        return f"{self.name}: {self.seconds / 60:.1f} min, {price} list price, {self.model}, {state}"

    def to_json(self) -> dict[str, Any]:
        """Return this stage's usage record without its structured output."""
        return {key: value for key, value in asdict(self).items() if key != "output"}


MISSING_USAGE = "Provider usage is unknown."


def cost_label(cost: float | None) -> str:
    """Format the USD cost for display, including an unknown cost."""
    return "Unknown" if cost is None else f"${cost:.2f}"


def total_cost(entries: list[dict[str, Any]]) -> float | None:
    """Sum the USD costs in usage entries, or return None if any cost is unknown."""
    total = 0.0
    for entry in entries:
        cost = entry.get("cost_usd")
        if not _valid_cost(cost):
            return None
        total += cost
    return total


def _valid_cost(cost: Any) -> TypeGuard[int | float]:
    return isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0


def require_meter(result: RunResult, record: Callable[[RunResult], None] | None = None) -> None:
    """Record the attempt, then require valid usage and compliance with the stage policy."""
    if record:
        record(result)
    if result.policy_violation:
        raise RuntimeError(result.policy_violation)
    if result.cost_usd is None and not result.included_usage:
        raise RuntimeError(MISSING_USAGE)


_stage_lock = threading.Lock()
_stopped: dict[Path, str] = {}
_release: Path | None = None


@contextlib.contextmanager
def release_session(run_dir: Path, *, account: str | None = None) -> Iterator[None]:
    """Bind the release launcher's approved account and directory before any report stage."""
    global _release
    if _release is not None:
        raise RuntimeError("A release validation session is already active.")
    directory = run_dir.resolve()
    if account is not None:
        run_settings.pin_account(directory, account)
    _release = directory
    try:
        yield
    finally:
        _release = None
        _stopped.pop(directory, None)


def require_history(run_dir: Path, *, resume: bool = False) -> list[dict[str, Any]]:
    """Return saved usage after checking the release policy and applicable resume requirements."""
    usage: Any = []
    with contextlib.suppress(FileNotFoundError):
        usage = json.loads((run_dir / "usage.json").read_text(encoding="utf-8"))
    if not isinstance(usage, list) or not all(isinstance(row, dict) for row in usage):
        raise RuntimeError("Saved provider usage has an invalid format.")
    saved = run_settings.snapshot(run_dir) or {}
    report = saved.get("report", {}) if not saved.get("validation_policy") else {}
    for row in usage:
        choice = report.get(row.get("validation_stage"), {})
        reader_policy = saved.get("filing_reader") if row.get("validation_stage") == "filing_reader" else None
        role = "checker" if str(row.get("name", "")).endswith("checker") else "reader"
        if reader_policy and role in reader_policy:
            from . import reader_provider

            choice = {**reader_policy[role], "provider": reader_provider.role_provider(reader_policy, role)}
        if choice.get("provider") == "codex":
            # a stage moved to another model after a usage limit keeps rows from each model it ran on
            allowed = (
                run_settings.stage_models(saved, row["validation_stage"])
                if row.get("validation_stage") in run_settings.STAGES and not reader_policy
                else {choice["model"]}
            )
            policy = row.get("policy_violation")
            included = row.get("included_usage") is True and not policy
            incomplete_stop = (
                policy == row.get("error") == codex_transport.TOOL_STOP
                and row.get("ok") is False
                and row.get("turns") == 0
                and not any(row.get(key) for key in ("models_used", "tokens", "cost_usd"))
            )
            if (
                row.get("billing_mode") == provider_auth.CHATGPT_BILLING
                and all(row.get(key) is None or row[key] is False for key in ("overage_enabled", "using_overage"))
                and (model := row.get("model", choice["model"])) in allowed
                and (not row.get("ok") or row.get("models_used") == [model])
                and (included or incomplete_stop)
            ):
                continue
            raise RuntimeError("Saved usage does not establish included ChatGPT execution.")
        if (
            row.get("billing_mode") != "claude-subscription"
            or row.get("auth_tier") != "max"
            or row.get("overage_enabled") is True
            or row.get("using_overage") is True
            or row.get("policy_violation")
            or (row.get("validation_stage") not in run_settings.STAGES and row.get("included_usage") is not True)
        ):
            raise RuntimeError("Saved usage does not establish Claude Max-only execution.")
    if resume:
        for log in run_dir.rglob("logs/*.jsonl"):
            for line in filter(bytes.strip, log.read_bytes().splitlines()):
                event = claude_transport.unique_json(line.replace(b"\\[redacted]", b"[redacted]"))
                if not isinstance(event, dict):
                    raise RuntimeError("Saved CLI event has an invalid format.")
                if issue := claude_transport.violation(event):
                    raise RuntimeError(issue)
    return usage


def _run_stage(
    name: str, *, model: str, prompt: str, system_prompt: str, schema: dict[str, Any], cwd: Path,
    log_dir: Path, tools: list[str], max_turns: int, max_budget: float, timeout: float = 2400,
    mcp_cache: Path | None = None, effort: str = "medium",
    stage: str, run_dir: Path,
) -> RunResult:  # fmt: skip
    """Run Claude for the supplied prompt, schema and limits and return its output, usage and auth status."""
    log_dir.mkdir(parents=True, exist_ok=True)
    sys_file = log_dir / f"{name}.system.md"
    sys_file.write_text(system_prompt, encoding="utf-8")
    (log_dir / f"{name}.prompt.md").write_text(prompt, encoding="utf-8", newline="\n")
    cmd = ["--tools", ",".join(t for t in tools if not t.startswith("mcp__"))]
    if tools:
        cmd += ["--allowedTools", ",".join(tools)]
    if stage == "research" and mcp_cache is not None:
        cfg = log_dir.parent / "mcp.json"
        run_settings.write(cfg, {"mcpServers": {web.MCP_SERVER: web.mcp_settings(cwd, mcp_cache)}}, indent=1)
        cmd += ["--mcp-config", str(cfg), "--settings", '{"disableAllHooks":true}']
    else:
        cmd.append("--safe-mode")
    cmd += [
        "--system-prompt-file",
        str(sys_file),
        "--json-schema",
        json.dumps(schema, separators=(",", ":")),
        "--max-budget-usd",
        f"{max_budget:.2f}",
    ]
    start = time.monotonic()
    stream = claude_transport.launch(
        provider_auth.command("claude"),
        cwd,
        dict(provider_auth.environment(), ANTHROPIC_DEFAULT_HAIKU_MODEL=model, ANTHROPIC_SMALL_FAST_MODEL=model),
        model=model,
        effort=effort,
        turns=max_turns,
        options=cmd,
        prompt=prompt,
        pin=lambda account: run_settings.pin_account(run_dir, account),
        timeout=timeout,
        log=log_dir / f"{name}.jsonl",
    )
    res = RunResult(name, model, False, time.monotonic() - start, None, tokens=None, included_usage=True,
                    billing_mode="claude-subscription", auth_tier="max", validation_stage=stage)  # fmt: skip
    return _report_result(res, stream)


def _report_result(res: RunResult, stream: claude_transport.Stream) -> RunResult:
    res.error = stream.policy or stream.error
    res.policy_violation = stream.policy
    for ev in stream.events:
        info = ev.get("rate_limit_info", {}) if ev.get("type") == "rate_limit_event" else {}
        for record in (ev, info) if isinstance(info, dict) else (ev,):
            if type(flag := record.get("overageEnabled")) is bool:
                res.overage_enabled = res.overage_enabled or flag
            if type(flag := record.get("isUsingOverage")) is bool:
                res.using_overage = res.using_overage or flag
        if ev.get("type") == "assistant":
            for part in ev.get("message", {}).get("content", []):
                if part.get("type") == "tool_use":
                    res.tool_calls[part["name"]] = res.tool_calls.get(part["name"], 0) + 1
    final: dict[str, Any] = next((ev for ev in reversed(stream.events) if ev.get("type") == "result"), {})
    cost = final.get("total_cost_usd")
    if not stream.policy:
        res.tokens = claude_transport.usage(final.get("usage"))
        res.cost_usd = float(cost) if _valid_cost(cost) else None
    res.turns = int(final.get("num_turns") or 0)
    reported = [
        ev["message"]["model"]
        for ev in stream.events
        if ev.get("type") == "assistant" and ev.get("message", {}).get("model")
    ]
    res.models_used = list(dict.fromkeys([*(final.get("modelUsage") or {}), *reported]))
    res.output = final.get("structured_output")
    # A rejected limit explains a run that ended without any result. Beside a result it needs an error of its own.
    limit = claude_transport.rate_limit_message(stream.events, res.model, require_error=bool(final))
    if limit and res.error in ("", "timed out") and (not final or stream.code or final.get("is_error")):
        res.error = limit
    if not res.error:
        if not final or stream.code:
            res.error = f"Claude exited with code {stream.code}."
        elif res.models_used != [res.model]:
            res.error = "Claude returned an unsupported model."
        elif final.get("is_error"):
            raw = final.get("result")
            detail = " ".join(raw.split())[:200] if isinstance(raw, str) else ""
            res.error = detail or "Claude returned an error."
        elif res.output is None:
            res.error = "the run ended without the structured result"
    res.ok = not res.error
    return res


def run_provider(
    provider: str, stage: str, name: str, *, model: str, prompt: str, system_prompt: str, schema: dict[str, Any],
    cwd: Path, effort: str = "low", timeout: float = 240, pin: Callable[[str], None] = lambda _: None,
    web_search: bool = False, **options: Any,
) -> RunResult:  # fmt: skip
    """Return the stage output and subscription usage, including blocked research attempts."""
    start = time.monotonic()
    if provider == "claude":
        run_settings.validate_choice(stage, {"provider": provider, "model": model, "effort": effort})
        if stage != "filing_reader":
            return _run_stage(name, model=model, prompt=prompt, system_prompt=system_prompt, schema=schema,
                              cwd=cwd, timeout=timeout, effort=effort, stage=stage, **options)  # fmt: skip
        from . import reader_provider

        with reader_provider._session() as (cli, env, isolated):
            reader_options = {} if system_prompt == reader_provider.SYSTEM else {"system_prompt": system_prompt}
            output, usage, cost = reader_provider._claude(cli, env, isolated, model, prompt, pin, **reader_options)
        return RunResult(
            name, model, True, time.monotonic() - start, cost, output=output, tokens=usage,
            models_used=[model], included_usage=True, billing_mode="claude-subscription",
            auth_tier="max", overage_enabled=False, using_overage=False, validation_stage="filing_reader",
        )  # fmt: skip
    if provider != "codex" or options.get("tools"):
        raise ValueError("This stage requires Claude Code tools.")
    if web_search and stage != "research":
        raise ValueError("Only research can use Codex web search.")
    mcp_cache = options.get("mcp_cache") if stage == "research" else None
    launch = partial(codex_transport.launch, model=model, effort=effort, prompt=prompt, system_prompt=system_prompt,
                     schema=schema, cwd=cwd, pin=pin, mcp_cache=mcp_cache)  # fmt: skip
    blocked_details = []
    calls: Counter[str] = Counter()
    can_retry_tool = stage == "research" and options.get("retry_tool", True)
    while True:
        result = launch(timeout=max(0.001, timeout - (time.monotonic() - start)), web_search=web_search)
        calls.update(result.tool_calls)
        blocked_details.extend(result.blocked_items)
        if time.monotonic() - start >= timeout:
            break
        if web_search and not result.policy and result.error == codex_auth.SEARCH_UNAVAILABLE:
            web_search = False
        elif can_retry_tool and result.policy == codex_transport.TOOL_STOP and not result.turns:
            can_retry_tool = False
        else:
            break
    return RunResult(
        name,
        model,
        not result.error,
        time.monotonic() - start,
        None,
        output=result.output,
        error=result.error,
        turns=result.turns,
        models_used=[result.model] if result.output is not None else [],
        tokens=result.tokens,
        validation_stage=stage,
        tool_calls=dict(calls),
        included_usage=not result.policy,
        billing_mode=provider_auth.CHATGPT_BILLING,
        policy_violation=result.policy,
        auth_tier="chatgpt" if not result.policy else None,
        overage_enabled=False if not result.policy else None,
        using_overage=False if not result.policy else None,
        blocked_item_details=blocked_details,
        blocked_items=[item["type"] or "unknown" for item in blocked_details],
    )


def run_stage(run_dir: Path, stage: str, name: str, **kwargs: Any) -> RunResult:
    """Run the named stage with the saved provider settings and return its output and usage."""
    directory = run_dir.resolve()
    saved = run_settings.snapshot(directory) or {}
    marked = saved.get("validation_policy") == run_settings.VALIDATION_POLICY
    if (_release is not None or marked) and (_release != directory or not marked):
        raise RuntimeError("Start this validation report with the release launcher.")
    with _stage_lock:
        if directory in _stopped:
            raise RuntimeError(_stopped[directory])
        history = require_history(directory)
        choice = (saved.get("report") or run_settings.defaults())[stage]
        if choice["provider"] == "codex" and stage == "research":
            kwargs["retry_tool"] = not any(
                row.get("name") == name and row.get("policy_violation") == codex_transport.TOOL_STOP for row in history
            )
        try:
            result = run_provider(
                choice["provider"],
                stage,
                name,
                run_dir=directory,
                model=choice["model"],
                effort=choice["effort"],
                pin=lambda identity: run_settings.pin_account(directory, identity, "codex"),
                **kwargs,
            )
        except provider_auth.IncludedUsageError as exc:
            _stopped[directory] = str(exc)
            raise
        if result.policy_violation:
            _stopped[directory] = result.policy_violation
        return result
