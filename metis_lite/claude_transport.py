"""Launch isolated Claude Max sessions and verify the subscription event stream."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import provider_auth


def unique_json(text: str | bytes) -> Any:
    """Reject ambiguous duplicate keys in provider and evidence records."""

    def distinct(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """Decode an object whose keys each have a single meaning."""
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key in provider evidence.")
        return result

    return json.loads(text, object_pairs_hook=distinct)


def usage(value: Any, *, reader: bool = False) -> dict[str, int] | None:
    """Keep observed token counts; both input and output counters must be valid."""
    if not isinstance(value, dict):
        return None
    keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    counts = {k: v for k, v in value.items() if (not reader or k in keys) and type(v) is int and v >= 0}
    if not {"input_tokens", "output_tokens"} <= counts.keys():
        return None
    if reader and (
        set(value).intersection(keys) != counts.keys()
        or not counts["output_tokens"]
        or not sum(counts.get(k, 0) for k in keys if k != "output_tokens")
    ):
        return None
    return counts


def violation(event: dict[str, Any], *, reader: bool = False) -> str:
    """Report an explicit route change, paid usage, or an unavailable included reader allowance."""
    limits = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
    for obs in (event, limits) if isinstance(limits, dict) else (event,):
        code = obs.get("error")
        code = code.get("type") if isinstance(code, dict) else code
        if code in ("billing_error", "insufficient_credits"):
            return "Claude reported a billing or credit error."
        if obs.get("apiKeySource", "none") != "none":
            return "Claude reported an unexpected credential source."
        if any(obs.get(k, v) != v for k, v in provider_auth.SIGN_IN.items()):
            return "Claude reported a change from first-party Max sign-in."
        if provider_auth.overage(obs):
            return "Claude reported overage."
        if provider_auth.paid_credit_route(obs):
            return "Claude reported a paid credit route."
        if reader and obs.get("effort", "low") != "low":
            return "Claude reported an unexpected filing-reader effort."
    if (
        reader
        and event.get("type") == "rate_limit_event"
        and (not isinstance(limits, dict) or limits.get("status") not in ("allowed", "allowed_warning", "rejected"))
    ):
        return "Claude reported an unverified rate-limit status."
    return ""


def _one_line(text: Any) -> str:
    return " ".join(text.split())[:200].rstrip(".") if isinstance(text, str) else ""


def _limit_detail(events: list[dict[str, Any]], rejected: dict[str, Any] | None) -> str:
    for event in reversed(events):
        info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
        for obs in (event, info) if isinstance(info, dict) else (event,):
            if line := _one_line(obs.get("plan_limit_line")):
                return line
    final = next((ev for ev in reversed(events) if ev.get("type") == "result"), {})
    text = _one_line(final.get("result")) if final.get("is_error") else ""
    if any(word in text.casefold() for word in ("limit", "reset", "rate")):
        return text
    if not rejected:
        return ""
    kind = rejected.get("rateLimitType")
    parts = [kind.replace("_", " ")] if isinstance(kind, str) and kind.strip() else []
    resets = rejected.get("resetsAt")
    if isinstance(resets, (int, float)) and not isinstance(resets, bool) and math.isfinite(resets) and resets > 0:
        with contextlib.suppress(OSError, OverflowError, ValueError):
            when = dt.datetime.fromtimestamp(resets, tz=dt.UTC).astimezone().strftime("%b %d, %I:%M %p %Z")
            parts.append(f"resets {when}")
    return ", ".join(parts)


def rate_limit_message(events: list[dict[str, Any]], model: str, *, require_error: bool = False) -> str:
    """Describe a rejected included usage limit with its model name and reset detail, or return ''."""
    rejected: dict[str, Any] | None = None
    explicit = False
    for event in events:
        info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
        if isinstance(info, dict) and info.get("status") == "rejected":
            rejected = info
        code = event.get("error")
        code = code.get("type") if isinstance(code, dict) else code
        explicit = explicit or bool(
            code in ("rate_limit", "rate_limit_error")
            or event.get("api_error_type") == "rate_limit_error"
            or event.get("api_error") == "usage_limit_reached"
            or event.get("api_error_status") == 429
            or _one_line(event.get("plan_limit_line"))
        )
    if not (rejected or explicit) or (require_error and not explicit):
        return ""
    if detail := _limit_detail(events, rejected):
        return f"{model} reached its Claude usage limit ({detail})."
    return f"{model} reached its Claude included usage limit."


@dataclass
class Stream:
    """Parsed CLI events, process exit status and any reason for stopping the session."""

    events: list[dict[str, Any]] = field(default_factory=list)
    code: int = -1
    error: str = ""
    policy: str = ""


def _redactor(env: dict[str, str]) -> Callable[[bytes], bytes]:
    secrets = {
        v.encode()
        for k, v in {**os.environ, **env}.items()
        # A short value such as TOKENIZERS_PARALLELISM=false is a setting, not a credential.
        if len(v) >= 16 and any(part in k.upper() for part in ("TOKEN", "API_KEY", "SECRET", "PASSWORD"))
    }
    sensitive = re.compile(  # a name before the @ has at most 64 characters: unbounded, a long signature took minutes
        rb"(?i)(?<!\\)[a-z0-9.!#$%&'*+/=?^`{|}~-]{1,64}@[a-z0-9.-]+\.[a-z]{2,}|sk-ant-[a-z0-9_-]+|sk-[a-z0-9_-]{12,}"
    )

    def redact(line: bytes) -> bytes:
        """Remove known secrets, account addresses and API keys from recorded output."""
        for secret in secrets:
            line = line.replace(secret, b"[redacted]")
        return sensitive.sub(b"[redacted]", line)

    return redact


def _scrub(value: Any, redact: Callable[[bytes], bytes]) -> Any:
    """Redact the strings inside a parsed event, so redaction can never break its JSON."""
    if isinstance(value, str):
        return redact(value.encode()).decode()
    if isinstance(value, list):
        return [_scrub(item, redact) for item in value]
    return {key: _scrub(item, redact) for key, item in value.items()} if isinstance(value, dict) else value


def stop_process(proc: subprocess.Popen[Any]) -> None:
    """Terminate a CLI and its Windows children while preserving the report's Unix process group."""
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        if proc.poll() is None:
            proc.kill()


def models() -> list[str]:
    """List the full model IDs Claude Code offers this account, without a model request. Empty if it can't say."""
    request = {"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}
    args = [*provider_auth.command("claude"), "--print", "--restricted", "--strict-mcp-config", "--setting-sources=",
            "--no-session-persistence", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]  # fmt: skip
    unreadable = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError)
    with contextlib.suppress(*unreadable), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        reply = subprocess.run(args, input=json.dumps(request).encode() + b"\n", cwd=cwd, env=provider_auth.environment(),
                               capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
        events = map(unique_json, reply.stdout.splitlines())
        answer: dict[str, Any] = next((ev for ev in events if ev["type"] == "control_response"), {})
        rows = answer["response"]["response"]["models"]
        ids = [r.get("resolvedModel") or r["value"] for r in rows if "high" in r.get("supportedEffortLevels", ())]
        return [model for model in dict.fromkeys(ids) if re.fullmatch(r"claude-[a-z0-9-]+", model)]
    return []


def execute(
    args: list[str],
    prompt: str,
    env: dict[str, str],
    cwd: Path,
    timeout: float,
    log: Path | None,
    inspect: Callable[[dict[str, Any]], str],
    label: str,
) -> Stream:
    """Run a bounded CLI process and stop as soon as its stream violates the provider policy."""
    result = Stream()
    redact = _redactor(env)
    with contextlib.ExitStack() as files:
        text = files.enter_context(tempfile.TemporaryFile())
        text.write(prompt.encode())
        text.seek(0)
        out = files.enter_context(log.open("wb")) if log else None
        err = files.enter_context(log.with_suffix(".err").open("wb")) if log else None
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=text, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE if err else subprocess.DEVNULL)  # fmt: skip

        def collect(events: bool) -> None:
            """Drain one pipe, scrub persisted bytes and stop on unsafe or unreadable events."""
            pipe, target = (proc.stdout, out) if events else (proc.stderr, err)
            assert pipe is not None
            line = b""
            try:
                with pipe:
                    for line in pipe:
                        event = unique_json(line) if events and line.strip() else None
                        if events and line.strip() and not isinstance(event, dict):
                            raise ValueError("Invalid CLI record.")
                        clean = _scrub(event, redact)
                        recorded = redact(line) if event is None else line
                        if clean != event:
                            recorded = json.dumps(clean, ensure_ascii=False).encode() + b"\n"
                        if target:
                            target.write(recorded)
                            target.flush()
                        if isinstance(event, dict):
                            result.events.append(clean)
                            if issue := inspect(event):
                                result.policy = issue
                                stop_process(proc)
                                break
            except (ValueError, TypeError, KeyError, AttributeError, OSError):
                result.error = result.error or f"{label} output could not be read."
                if provider_auth.paid_text(line):
                    result.policy = f"{label} emitted an unreadable subscription event."
                stop_process(proc)

        streams = [threading.Thread(target=collect, args=(True,), daemon=True)]
        if err:
            streams.append(threading.Thread(target=collect, args=(False,), daemon=True))
        for thread in streams:
            thread.start()
        try:
            result.code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            result.error = "timed out"
        finally:
            if proc.poll() is None:
                stop_process(proc)
                proc.wait(timeout=30)
            for thread in streams:
                thread.join(timeout=2)
                if thread.is_alive():
                    result.error = result.error or f"{label} output could not be read to its end."
    return result


def launch(
    cli: list[str],
    cwd: Path,
    env: dict[str, str],
    *,
    model: str,
    effort: str,
    turns: int,
    options: list[str],
    prompt: str,
    pin: Callable[[str], None],
    timeout: float,
    log: Path | None = None,
    reader: bool = False,
) -> Stream:
    """Check the same included account around one restricted, time-limited CLI session."""
    auth_env = env
    if not reader:
        routing = {"ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_SMALL_FAST_MODEL"}
        auth_env = {key: value for key, value in env.items() if key not in routing or value != model}
    account = provider_auth.validation_auth(cli, auth_env, cwd)
    pin(account)
    args = [*cli, "--print", "--restricted", "--strict-mcp-config", "--setting-sources=", "--disable-slash-commands",
            "--permission-mode", "dontAsk", "--model", model, "--effort", effort, "--max-turns", str(turns),
            "--no-session-persistence", "--output-format", "stream-json", "--verbose", *options]  # fmt: skip
    result = Stream()
    try:
        result = execute(args, prompt, env, cwd, timeout, log, lambda event: violation(event, reader=reader), "Claude")
    except OSError as error:
        result.error = f"Claude transport failed ({type(error).__name__})."
    finally:
        if reader or not result.policy:
            changed = "Claude Max sign-in or included usage changed during the stage."
            try:
                if provider_auth.validation_auth(cli, auth_env, cwd) != account:
                    result.policy = changed
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                if str(error) not in (provider_auth.SIGNED_OUT, provider_auth.UNCHECKED):
                    result.policy = changed
                else:  # The stage fails and its output is unused; a resumed run verifies the pinned account again.
                    result.error = str(error)
    return result
