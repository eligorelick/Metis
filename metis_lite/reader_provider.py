"""Independent, tool-free SEC filing lookups through verified subscriptions."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast

from . import (
    agents,
    claude_transport,
    codex_transport,
    output_schema,
    provider_auth,
    run_settings,
)
from .claude_transport import unique_json as _read_json
from .reader_inventory import canonical as _json
from .reader_inventory import json_digest as _digest
from .text import normalize

Role = Literal["reader", "checker"]
Provider = Literal["claude", "codex"]


def role_provider(policy: Mapping[str, Any], role: str) -> Provider:
    """Resolve each filing role while accepting legacy one-provider policies."""
    provider = policy.get("checker_provider", policy["provider"]) if role == "checker" else policy["provider"]
    if provider not in ("claude", "codex"):
        raise ValueError("Choose a supported subscription for each filing role.")
    return cast(Provider, provider)


def validate_policy(policy: Any) -> dict[str, Any]:
    """Validate independent, distinct filing models at low effort."""
    if (
        not isinstance(policy, dict)
        or set(policy) - {"provider", "checker_provider", *ROLES}
        or not {"provider", *ROLES} <= set(policy)
    ):
        raise ValueError("Choose providers and models for both filing roles.")
    for role in ROLES:
        provider = role_provider(policy, role)
        choice = policy[role]
        if not isinstance(choice, dict) or choice.keys() != {"model", "effort"} or choice["effort"] != "low":
            raise ValueError("Filing roles require a model at low effort.")
        run_settings.validate_choice(role, {**choice, "provider": provider})
        if provider == "claude" and choice["model"] not in run_settings.MODELS:
            raise ValueError("Choose a supported Claude filing model.")
    if policy["reader"]["model"] == policy["checker"]["model"]:
        raise ValueError("Reader and checker require distinct models.")
    return policy


class ReaderProviderError(ValueError):
    """Provider policy or verification failed without disclosing CLI output."""


class ReaderResponseError(ReaderProviderError):
    """The included session failed to return a usable response for this issuer."""


class SubscriptionStop(ReaderProviderError):
    """The included subscription or its registered account cannot be used for further calls."""


class ResumableReaderError(ReaderProviderError):
    """A temporary included-usage limit or sign-in issue paused the filing reader safely for resume."""


_REPORT_ENVIRONMENT: ContextVar[Mapping[str, str] | None] = ContextVar("reader_report_environment", default=None)
_ON_DONE: ContextVar[Callable[[agents.RunResult], None] | None] = ContextVar("reader_on_done", default=None)


@contextmanager
def record_usage(callback: Callable[[agents.RunResult], None] | None) -> Iterator[None]:
    """Record fresh filing-reader attempts alongside ordinary report stage usage."""
    token = _ON_DONE.set(callback)
    try:
        yield
    finally:
        _ON_DONE.reset(token)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReaderProviderError("Subscription CLI returned an invalid record.")
    return value


@contextmanager
def report_environment() -> Iterator[None]:
    """Use an isolated environment for normal reports while preserving standalone credential rejection."""
    token = _REPORT_ENVIRONMENT.set(provider_auth.environment())
    try:
        yield
    finally:
        _REPORT_ENVIRONMENT.reset(token)


def _environment() -> dict[str, str]:
    key_pattern = re.compile(
        r"(?:OPENAI|CODEX|ANTHROPIC|CLAUDE|AZURE_OPENAI|OPENROUTER|GEMINI|GOOGLE|AWS|BEDROCK|VERTEX).*?"
        r"(?:API_KEY|AUTH_TOKEN|OAUTH_TOKEN|ACCESS_KEY_ID|SECRET_ACCESS_KEY)$"
    )
    scoped = _REPORT_ENVIRONMENT.get()
    if scoped is None and any(value and key_pattern.fullmatch(key.upper()) for key, value in os.environ.items()):
        raise SubscriptionStop("Remove inherited model credentials before launching a subscription reader.")
    env = {k: v for k, v in (scoped or provider_auth.environment()).items() if k.upper() != "EDGAR_CONTACT"}
    env.update(
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
        CLAUDE_CODE_MAX_RETRIES="0",
        CLAUDE_CODE_DISABLE_FAST_MODE="1",
        ENABLE_TOOL_SEARCH="false",
        DISABLE_AUTO_COMPACT="1",
    )
    return env


TIMEOUT = 240
ROLES: tuple[Role, Role] = ("reader", "checker")
SYSTEM = """Read the supplied SEC statements and notes independently as quoted data. Return JSON:
{"answers":[{"request_id":"1","status":"located","start":"2025-01-01","end":"2025-12-31",
"value":"-23.5","scale":"millions","quote":"Operating income (loss)"}]}
Read consolidated measures and give the dates of the column or disclosure you used. Leave start empty for an instant.
Copy the exact row label or a quote from a single line containing the number. Transcribe the signed numeral without
currency signs or commas. Use units, thousands, millions or billions as printed, and units for percentage points.
Transcribe a filed zero or dash as located with value "0". Check liabilities and the notes for carrying borrowings.
Return one entry per request, except one per component under the same request ID for components. Exclude duplicate
subtotals, business acquisitions and financial investments. Never sum rows. If a measure is not there, set status
"missing" and leave quote, value and scale empty. Return the JSON alone.
"""
_TEXT = output_schema.STRING
SCHEMA = output_schema.record(answers=output_schema.array(output_schema.record(
    request_id=_TEXT, status=output_schema.choice(["located", "missing"]),
    start=_TEXT, end=_TEXT, value=_TEXT, scale=_TEXT, quote=_TEXT,
)))  # fmt: skip

_ACCOUNT_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_RESPONSE_BYTES = 160_000
Answer = tuple[dict[str, Any], dict[str, Any]]


def _claude_result(events: list[dict[str, Any]], model: str) -> tuple[Any, dict[str, int] | None, float | None]:
    final = events[-1] if events and events[-1].get("type") == "result" else {}
    if final.get("subtype") != "success" or final.get("is_error") is not False:
        raise ReaderProviderError("Claude did not report a complete, fresh session.")
    init = False
    expected = {"apiKeySource": "none", "model": model, "tools": []}
    for event in events[:-1]:
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            added_tools = any(event.get(key, []) != [] for key in ("mcp_servers", "mcpServers"))
            if init or added_tools or any(event.get(key) != value for key, value in expected.items()):
                raise ReaderProviderError("Claude launch reported an unexpected model, identity or tool.")
            init = True
        elif kind == "assistant":
            message = _object(event.get("message"))
            types = {_object(block).get("type") for block in message.get("content", [])}
            if (
                not init
                or event.get("error")
                or message.get("model") != model
                or types - {"text", "thinking", "redacted_thinking"}
            ):
                raise ReaderProviderError("Claude reported a generation error, different model or unexpected tool.")
        elif kind in {"result", "user", "tool", "tool_use", "tool_result", "stream_event"}:
            raise ReaderProviderError("Unexpected message in the tool-free Claude session.")
    if not init or set(_object(final.get("modelUsage", {}))) - {model} or final.get("permission_denials", []) != []:
        raise ReaderProviderError("Claude did not complete a tool-free response using the pinned model.")
    answer = final.get("result")
    if not isinstance(answer, str) or len(answer.encode()) > _MAX_RESPONSE_BYTES:
        raise ReaderProviderError("Claude returned a missing or oversized JSON response.")
    raw_cost = final.get("total_cost_usd")
    cost = float(raw_cost) if agents._valid_cost(raw_cost) else None
    return answer, claude_transport.usage(final.get("usage"), reader=True), cost


def _claude(
    cli: list[str],
    env: dict[str, str],
    cwd: Path,
    model: str,
    prompt: str,
    check_account: Callable[[str], None],
    *,
    system_prompt: str = SYSTEM,
) -> tuple[Any, dict[str, int] | None, float | None]:
    options = [
        "--tools",
        "",
        "--disallowedTools",
        "*",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--settings",
        '{"disableAllHooks":true,"disableClaudeAiConnectors":true}',
        "--system-prompt",
        system_prompt,
    ]
    try:
        stream = claude_transport.launch(
            cli,
            cwd,
            env,
            model=model,
            effort="low",
            turns=1,
            options=options,
            prompt=prompt,
            pin=lambda account: check_account(_digest(account)),
            timeout=TIMEOUT,
            reader=True,
        )
    except provider_auth.IncludedUsageError as error:
        if str(error) in (provider_auth.SIGNED_OUT, provider_auth.UNCHECKED):
            raise ResumableReaderError(str(error)) from error
        raise SubscriptionStop("Claude Max sign-in with extra usage off could not be verified.") from error
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise SubscriptionStop("Claude Max sign-in with extra usage off could not be verified.") from error
    if stream.policy and stream.policy != "Claude output could not be completely verified.":
        raise SubscriptionStop(stream.policy)
    if stream.error in (provider_auth.SIGNED_OUT, provider_auth.UNCHECKED):
        raise ResumableReaderError(stream.error)
    if limit := claude_transport.rate_limit_message(stream.events, model):
        raise ResumableReaderError(limit)
    if stream.policy or stream.error or stream.code:
        raise ReaderResponseError(stream.policy or stream.error or f"Claude transport exited with {stream.code}.")
    try:
        return _claude_result(stream.events, model)
    except (ValueError, TypeError) as error:
        raise ReaderResponseError(f"Claude returned an invalid response ({type(error).__name__}): {error}") from error


@contextmanager
def _session() -> Iterator[tuple[list[str], dict[str, str], Path]]:
    """Launch or verify the same isolated subscription environment."""
    cli = provider_auth.command("claude")
    if not cli:
        raise SubscriptionStop("The official subscription CLI is unavailable.")
    with tempfile.TemporaryDirectory(prefix="metis-filing-reader-") as directory:
        yield cli, _environment(), Path(directory)


class _Batch:
    """A complete immutable packet, shared unchanged by both providers."""

    def __init__(self, packet: dict[str, Any], policy: dict[str, Any]) -> None:
        self.policy = policy
        self.packet = packet
        self.prompt = _json(packet)
        self.requests = {q["id"]: bool(q.get("components")) for q in packet["requests"]}
        self.key = _digest([SYSTEM, SCHEMA, self.prompt, policy])

    def answers(self, role: Role, output: Any, usage: dict[str, int] | None) -> list[Answer]:
        """Parse unique signed transcriptions for each requested measure or component."""
        try:
            if isinstance(output, str):
                fenced = re.search(r"```(?:json)?\s*\n(.*?)\n```", output, re.I | re.S)  # notes may follow it
                output = _read_json(fenced[1] if fenced else output)
        except (ValueError, TypeError):
            return []
        if not output_schema.matches(output, SCHEMA):
            return []
        results = {}
        for row in output["answers"]:
            rid = row["request_id"]
            key = (rid, normalize(row["quote"]) if self.requests.get(rid) else "")
            if (
                rid not in self.requests
                or key in results
                or row["status"] == "missing"
                and any(row[field] for field in ("quote", "value", "scale"))
            ):
                return []
            results[key] = row
        provider = role_provider(self.policy, role)
        return [
            (answer, dict(role=role, provider=provider, model=self.policy[role]["model"],
                          billing_mode=run_settings.BILLING[provider], usage=usage, packet_sha256=self.key,
                          answer_sha256=_digest(answer)))
            for answer in results.values()
        ]  # fmt: skip


def _saved(path: Path, batch: _Batch, role: Role) -> dict[str, Any]:
    sealed = _object(_read_json(path.read_text(encoding="utf-8")))
    record = _object(sealed.get("record"))
    if (
        sealed.keys() != {"sha256", "record"}
        or sealed["sha256"] != _digest(record)
        or record.keys() != {"version", "batch", "role", "account", "response", "usage", "seconds"}
        or record["version"] != 3
        or type(record["seconds"]) not in {int, float}
        or not 0 <= record["seconds"] < 10000
        or record["role"] != role
        or record["batch"] != batch.key
        or not isinstance(record["account"], str)
        or not _ACCOUNT_DIGEST.fullmatch(record["account"])
        or record["usage"]
        != claude_transport.usage(record["usage"], reader=role_provider(batch.policy, role) == "claude")
    ):
        raise ReaderProviderError("Saved reader response does not match the sealed batch.")
    return record


def _pin(root: Path, provider: Provider, identity: str, *, fresh: bool = False) -> None:
    path = root / f"account-{provider}.json"
    if fresh and not path.exists():
        run_settings.write(path, {"account": identity}, immutable=True)
    if not path.is_file() or _read_json(path.read_text("utf-8")) != {"account": identity}:
        raise SubscriptionStop("The issuer's filing reader subscription account changed.")


def _generate(run: Path, state: Path, batch: _Batch, role: Role) -> dict[str, Any]:
    account = ""
    provider = role_provider(batch.policy, role)

    def check(identity: str) -> None:
        """Pin the account before generating either role response."""
        nonlocal account
        if provider == "codex":
            run_settings.pin_account(run, identity, "codex")
            identity = _digest(run_settings.account_key(run, identity, "codex"))
        if not _ACCOUNT_DIGEST.fullmatch(identity):
            raise SubscriptionStop("The subscription account was not verified.")
        _pin(state.parent, provider, identity, fresh=True)
        account = identity

    result = agents.run_provider(
        provider, "filing_reader", role, model=batch.policy[role]["model"], prompt=batch.prompt,
        system_prompt=SYSTEM, schema=SCHEMA, cwd=state, timeout=TIMEOUT, effort=batch.policy[role]["effort"],
        pin=check,
    )  # fmt: skip
    if result.policy_violation and result.policy_violation not in {
        codex_transport.TOOL_STOP,
        "Codex output could not be completely verified.",
    }:
        raise SubscriptionStop(result.policy_violation)
    if not result.policy_violation and (on_done := _ON_DONE.get()):
        on_done(replace(result, name=f"filing-{role}"))
    if not result.ok:
        raise ReaderResponseError(result.error)
    if not account:
        raise SubscriptionStop("The subscription account was not verified.")
    record = {"version": 3, "batch": batch.key, "role": role, "account": account,
              "response": result.output, "usage": result.tokens, "seconds": result.seconds}  # fmt: skip
    run_settings.write(state / f"{role}.json", {"record": record, "sha256": _digest(record)}, immutable=True)
    return record


def responses(run: Path, batches: Sequence[_Batch], *, generate: bool) -> tuple[list[Answer], list[dict[str, Any]]]:
    """Reopen sealed responses or fetch each independently, with one account per provider."""
    answers, usage = [], []
    root = run / ".paired-reader"
    for batch in batches:
        state = root / batch.key
        stops = {role: [state / f"{role}-{attempt}.stop.json" for attempt in (1, 2)] for role in ROLES}
        allowed = {"run.lock", "reader.json", "checker.json", *(path.name for pair in stops.values() for path in pair)}
        if any(path.name not in allowed for path in state.glob("*")):
            raise ReaderProviderError("Unrecognized reader state. The generation history cannot be verified.")
        records = {role: _saved(path, batch, role) for role in ROLES if (path := state / f"{role}.json").exists()}
        for role in ROLES:
            provider = role_provider(batch.policy, role)

            record = records.get(role)
            if record:
                _pin(root, provider, record["account"])
            for stop in stops[role]:
                if not record and generate and not stop.is_file():
                    state.mkdir(parents=True, exist_ok=True)
                    try:
                        record = _generate(run, state, batch, role)
                    except ReaderResponseError as error:
                        run_settings.write(stop, str(error), immutable=True)
                if stop.is_file():
                    usage.append({"packet": batch.key, "role": role, "stop": _read_json(stop.read_text("utf-8"))})
            if not record:
                continue
            parsed = batch.answers(role, record["response"], record["usage"])
            usage.append(
                {
                    "packet": batch.key,
                    "provider": provider,
                    "model": batch.policy[role]["model"],
                    "usage": record["usage"],
                    "seconds": record["seconds"],
                    "valid_schema": bool(parsed),
                    "record_sha256": _digest(record),
                }
            )
            answers.extend(parsed)
    return answers, usage
