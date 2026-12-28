"""Managed ChatGPT OAuth for the local Metis workspace."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import partial
from io import TextIOWrapper
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import claude_transport, provider_auth

REQUIRED = "Connect OpenAI Codex in Settings. If the session expired, reconnect with ChatGPT."
ROUTE = ["-c", 'forced_login_method="chatgpt"', "-c", 'chatgpt_base_url="https://chatgpt.com/backend-api/"',
         "-c", 'cli_auth_credentials_store="keyring"', "-c", 'model_provider="openai"']  # fmt: skip
_lock = threading.Lock()
_pending = False
_login_error = ""
_checking_grant = ContextVar("codex_checking_grant", default=False)
SEARCH_UNAVAILABLE = "Codex web search is unavailable."
UNREADABLE = "Codex output could not be read. Check the ChatGPT connection."
PAID = "Codex reported API-key use, paid usage or an included-usage limit."


def _home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "Metis Lite" / "codex"


def require_grant() -> None:
    """Keep a new OAuth credential unavailable until its inference check succeeds."""
    if not _checking_grant.get() and (_home() / ".grant-pending").exists():
        raise provider_auth.IncludedUsageError(_login_error or "Reconnect ChatGPT to verify the inference grant.")


def environment() -> dict[str, str]:
    """Use a Metis-specific keyring namespace with first-party credentials only."""
    home = _home()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return dict(provider_auth.environment(), CODEX_HOME=str(home), RUST_LOG="off")


class TurnFailure(RuntimeError):
    """A failed turn or transport that needs a separate included-account recheck."""


def error_reason(message: str) -> str:
    """Classify official error diagnostics without exposing message contents."""
    if re.search(
        r"(?i)\b(api[ _-]?key|paid (?:credits|usage)|credit[ _-]?balance|overage|"
        r"usage[ _-]?limit|insufficient[ _-]credits|spend[ _-]control|usageLimitExceeded|rateLimitExceeded|"
        r"(?:apiKey|project|organization)SpendLimitExceeded)\b",
        message,
    ):
        return PAID
    if re.search(r"web[_ -]search.{0,35}(?:unsupported|not supported|unavailable|disabled)", message, re.I):
        return SEARCH_UNAVAILABLE
    return ""


class Server:
    """Private stdio session for the documented app-server account protocol."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self.index = 0
        self.events: list[dict[str, Any]] = []

    def send(self, method: str, params: dict[str, Any], index: int | None = None) -> None:
        """Write a request or notification to this app-server process."""
        assert self.proc.stdin is not None
        msg: dict[str, Any] = {"method": method, "params": params}
        if index is not None:
            msg["id"] = index
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def wait(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """Return the next matching message and retain intervening notifications."""
        for index, pending in enumerate(self.events):
            if predicate(pending):
                return self.events.pop(index)
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                event: dict[str, Any] = claude_transport.unique_json(line)
            except ValueError as exc:
                if provider_auth.paid_text(line.encode()):
                    raise provider_auth.IncludedUsageError("Codex emitted an unreadable subscription event.") from exc
                raise TurnFailure(UNREADABLE) from exc
            if not isinstance(event, dict):
                raise TurnFailure(UNREADABLE)
            if "id" in event and "method" in event:
                raise provider_auth.IncludedUsageError(
                    "Codex requested an interactive action during a managed session."
                )
            if predicate(event):
                return event
            if "method" in event:
                self.events.append(event)
        raise TurnFailure("Codex app-server closed before the request completed.")

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        """Issue an RPC request and return its matching result object."""
        self.index += 1
        self.send(method, params, self.index)
        event = self.wait(lambda row: row.get("id") == self.index and "method" not in row)
        if "error" in event:
            reason = error_reason(json.dumps(event["error"]))
            if reason == PAID:
                raise provider_auth.IncludedUsageError(reason)
            if method in ("thread/start", "turn/start") and reason == SEARCH_UNAVAILABLE:
                raise TurnFailure(reason)
        if not isinstance(event.get("result"), dict):
            raise provider_auth.IncludedUsageError(REQUIRED)
        result: dict[str, Any] = event["result"]
        return result


@contextmanager
def server(timeout: float = 15) -> Iterator[Server]:
    """Start an isolated server with a bounded lifetime and private protocol output."""
    cli = provider_auth.command("codex")
    if not cli:
        raise provider_auth.IncludedUsageError("Install the official Codex CLI to connect ChatGPT.")
    try:
        with tempfile.TemporaryDirectory() as directory, subprocess.Popen(
            [*cli, "app-server", *ROUTE], cwd=directory, env=environment(), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proc:  # fmt: skip
            stop = partial(claude_transport.stop_process, proc)
            expired = threading.Event()
            paid = threading.Event()

            def expire() -> None:
                """Stop the process tree at the caller's deadline."""
                expired.set()
                stop()

            def diagnostics() -> None:
                """Stop on billing diagnostics without writing private messages to disk."""
                assert isinstance(proc.stderr, TextIOWrapper)
                proc.stderr.reconfigure(errors="replace")
                for line in proc.stderr:
                    if error_reason(line) == PAID:
                        paid.set()
                        stop()
                        return

            monitor = threading.Thread(target=diagnostics, daemon=True)
            monitor.start()
            timer = threading.Timer(timeout, expire)
            timer.start()
            try:
                client = Server(proc)
                client.call(
                    "initialize",
                    clientInfo={"name": "metis-lite", "version": "0.2"},
                    capabilities={"experimentalApi": True},
                )
                client.send("initialized", {})
                yield client
            except BaseException:
                stop()
                raise
            finally:
                timer.cancel()
                if proc.stdin:
                    with suppress(OSError):
                        proc.stdin.close()
                try:
                    proc.wait(timeout=0.15)
                except subprocess.TimeoutExpired:
                    stop()
                monitor.join()
                if paid.is_set():
                    raise provider_auth.IncludedUsageError(PAID)
                if expired.is_set():
                    raise TurnFailure("Codex timed out.")
    except (OSError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
        raise TurnFailure(UNREADABLE) from exc


def session(client: Server, *, refresh: bool = False) -> dict[str, Any]:
    """Require a managed ChatGPT account before discovering inference options."""
    response = client.call("account/read", refreshToken=refresh)
    account: dict[str, Any] = response.get("account") or {}
    if account.get("type") != "chatgpt" or response.get("requiresOpenaiAuth") is not True:
        raise provider_auth.IncludedUsageError(REQUIRED)
    return {**account, "userId": response.get("userId")}


def models(client: Server) -> dict[str, list[str]]:
    """Return visible model IDs and the efforts advertised by this session."""
    available = {}
    cursor = None
    while True:
        page = client.call("model/list", cursor=cursor, includeHidden=False)
        for row in page["data"]:
            available[row["model"]] = [item["reasoningEffort"] for item in row["supportedReasoningEfforts"]]
        cursor = page.get("nextCursor")
        if not cursor:
            return available


def status() -> dict[str, Any]:
    """Expose readiness and model choices without disclosing the account or its tokens."""
    if _pending:
        return {"state": "pending", "models": {}}
    try:
        require_grant()
        with server() as client:
            session(client)
            return {"state": "connected", "models": models(client), "error": _login_error}
    except (provider_auth.IncludedUsageError, TurnFailure) as exc:
        return {"state": "disconnected", "models": {}, "error": _login_error or str(exc)}


def _login(ready: threading.Event, result: dict[str, str]) -> None:
    global _pending, _login_error
    try:
        with server(timeout=300) as client:
            marker = _home() / ".grant-pending"
            marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            marker.touch(mode=0o600)
            login = client.call("account/login/start", type="chatgpt")
            url = urlsplit(login["authUrl"])
            if url.scheme != "https" or url.hostname not in ("auth.openai.com", "chatgpt.com"):
                raise provider_auth.IncludedUsageError(REQUIRED)
            result["url"] = login["authUrl"]
            ready.set()
            complete = client.wait(lambda row: row.get("method") == "account/login/completed"
                                   and row["params"].get("loginId") == login["loginId"])  # fmt: skip
            if complete["params"].get("success") is not True:
                raise provider_auth.IncludedUsageError(REQUIRED)
            from .codex_transport import verify_grant

            token = _checking_grant.set(True)
            try:
                verify_grant(client)
                marker.unlink()
            except (provider_auth.IncludedUsageError, TurnFailure, ValueError, OSError):
                with suppress(provider_auth.IncludedUsageError, TurnFailure):
                    client.call("account/logout")
                raise
            finally:
                _checking_grant.reset(token)
    except (provider_auth.IncludedUsageError, TurnFailure, ValueError, OSError) as error:
        _login_error = str(error) if isinstance(error, provider_auth.IncludedUsageError) else REQUIRED
        if not ready.is_set():
            result["error"] = _login_error
    finally:
        _pending = False
        ready.set()


def connection(action: str) -> dict[str, Any]:
    """Start OAuth or manage the saved local session."""
    global _pending, _login_error
    with _lock:
        try:
            if _pending:
                raise provider_auth.IncludedUsageError("Finish or close the current ChatGPT sign-in and try again.")
            if action == "connect":
                _login_error = ""
                ready = threading.Event()
                result: dict[str, str] = {}
                _pending = True
                threading.Thread(target=_login, args=(ready, result), daemon=True).start()
                ready.wait(15)
                return result or {"error": REQUIRED}
            with server() as client:
                if action == "disconnect":
                    client.call("account/logout")
                    (_home() / ".grant-pending").unlink(missing_ok=True)
                    _login_error = ""
                elif action == "refresh":
                    require_grant()
                    session(client, refresh=True)
                else:
                    return {"error": "Unknown connection action."}
        except (provider_auth.IncludedUsageError, TurnFailure, OSError) as exc:
            return {"error": str(exc)}
    return {"error": ""}
