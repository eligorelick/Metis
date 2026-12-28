"""Verify supported sign-in modes with the CLI that will execute the stage."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

OAUTH_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
BILLING = {"claude": "claude-subscription"}
CHATGPT_BILLING = "chatgpt"
MAX_REQUIRED = "Claude Max sign-in could not be verified with extra usage disabled."
SIGNED_OUT = "Claude Code is signed out. Sign in again, then run the same command to resume."
UNCHECKED = "Claude Max sign-in could not be checked just now. Run the same command again to resume."


def environment() -> dict[str, str]:
    """Isolate first-party subscription sign-in from alternate credentials and overrides."""
    # CLI discovery, the user's local sign-in and the SEC contact are the only host inputs.
    allow = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "USERPROFILE",
             "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "HOME", "LANG", "LC_ALL", "PROGRAMFILES",
             "SYSTEMDRIVE", "EDGAR_CONTACT"}  # fmt: skip
    env = {k: v for k, v in os.environ.items() if k.upper() in allow}
    return dict(env, CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", PYTHONIOENCODING="utf-8")


def command(provider: str) -> list[str]:
    """Return the installed CLI command for the provider, or an empty list if absent."""
    if provider not in ("claude", "codex"):
        raise ValueError("Unknown subscription provider.")
    executable = shutil.which(f"{provider}.exe" if os.name == "nt" else provider)
    if os.name == "nt" and not executable and (wrapper := shutil.which(f"{provider}.cmd")):
        modules = Path(wrapper).parent / "node_modules"
        if provider == "claude":
            paths = [modules / "@anthropic-ai/claude-code/bin/claude.exe"]
        else:
            paths = sorted(modules.glob("@openai/codex/node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe"))
        executable = next((str(path) for path in paths if path.is_file()), None)
    return [executable] if executable else []


_report_pin: ContextVar[Callable[[str], None] | None] = ContextVar("report_subscription_pin", default=None)


@contextmanager
def scoped(variable: ContextVar[Any], value: Any) -> Iterator[None]:
    """Give a context variable this value inside a with block."""
    token = variable.set(value)
    try:
        yield
    finally:
        variable.reset(token)


def report_account(pin: Callable[[str], None]) -> AbstractContextManager[None]:
    """Apply the ordinary report identity alongside the filing reader's independent series guard."""
    return scoped(_report_pin, pin)


class IncludedUsageError(RuntimeError):
    """The CLI cannot establish the approved subscription route."""


def max_account_matches(status: dict[str, Any], account: dict[str, Any]) -> bool:
    """Return whether the status and local account records establish the same Max account."""
    email = status.get("email")
    local = account.get("emailAddress")
    return bool(
        status.get("loggedIn") is True
        and status.get("apiProvider") == "firstParty"
        and status.get("authMethod") == "claude.ai"
        and status.get("subscriptionType") == "max"
        and isinstance(email, str)
        and email.strip()
        and isinstance(local, str)
        and email.strip().casefold() == local.strip().casefold()
        and account.get("hasExtraUsageEnabled") is False
        and not overage(status)
        and not overage(account)
        and not paid_credit_route(status)
        and not paid_credit_route(account)
    )


OVERAGE_FLAGS = ("overageEnabled", "isUsingOverage", "extraUsageEnabled", "usingExtraUsage", "hasExtraUsageEnabled")
# The first-party Max sign-in, as each field of a Claude event states it.
SIGN_IN = {"subscriptionType": "max", "apiProvider": "firstParty", "authMethod": "claude.ai"}


def overage(record: dict[str, Any]) -> bool:
    """Reject enabled or ambiguous extra-usage flags whenever the CLI supplies them."""
    return any(record.get(key, False) is not False for key in OVERAGE_FLAGS)


def paid_credit_route(record: dict[str, Any]) -> bool:
    """Return whether the provider explicitly advertises spendable credits."""
    credits = record.get("credits")
    if not isinstance(credits, dict):
        return False
    if credits.get("hasCredits") is True or credits.get("unlimited") is True:
        return True
    try:
        return float(credits.get("balance") or 0) > 0
    except (TypeError, ValueError):
        return True


_UNPAID = dict.fromkeys(OVERAGE_FLAGS, "false") | {k: f'"{v}"' for k, v in {**SIGN_IN, "apiKeySource": "none"}.items()}
_PAID_TEXT = re.compile(
    r'"(?:hasCredits|unlimited)"\s*:\s*t|"balance"\s*:\s*"?[\d.]*[1-9]|'
    r'"(?:billing_err|insufficient_cr|usageLimitExc|account/[a-zA-Z/]+")'
)


def paid_text(line: bytes) -> bool:
    """Look for paid use in a record too damaged to parse, so a cut-off line cannot hide it."""
    text = line.decode("utf-8", "replace")
    fields = re.findall(r'"(\w+)"\s*:\s*("[^"]*"?|\w+)', text)  # a harmless value may itself be cut short
    return bool(_PAID_TEXT.search(text)) or any(not _UNPAID.get(key, value).startswith(value) for key, value in fields)


def _managed_settings() -> bool:
    # Managed sources outrank --setting-sources. Decline a machine with an active local policy.
    if sys.platform == "win32":
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Policies\ClaudeCode", 0, winreg.KEY_READ | view) as key:
                        winreg.QueryValueEx(key, "Settings")
                        return True
                except FileNotFoundError:
                    continue
                except OSError:
                    return True
        root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "ClaudeCode"
    elif sys.platform == "darwin":
        root = Path("/Library/Application Support/ClaudeCode")
        managed = Path("/Library/Managed Preferences")
        if (managed / "com.anthropic.claudecode.plist").exists() or any(
            managed.glob("*/com.anthropic.claudecode.plist")
        ):
            return True
    else:
        root = Path("/etc/claude-code")
    return (root / "managed-settings.json").exists() or (root / "managed-settings.d").exists()


def _unsafe_settings(settings: dict[str, Any]) -> bool:
    credential_settings = {"apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "policyHelper"}
    env = settings.get("env", {})
    return (
        bool(credential_settings & settings.keys())
        or not isinstance(env, dict)
        or any(
            key.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_CONFIG_DIR", "AWS_", "GOOGLE_", "AZURE_"))
            for key in env
        )
    )


def validation_auth(cli: list[str], env: dict[str, str], cwd: Path) -> str:
    """Verify Max sign-in and return the normalized account privately for identity matching."""
    if (
        not cli
        or os.environ.get("CLAUDE_CONFIG_DIR")
        or any(
            key.upper().startswith(("ANTHROPIC_", "CLAUDE_CONFIG_DIR"))
            or key.upper() == OAUTH_TOKEN
            or key.upper().startswith(("CLAUDE_CODE_USE_", "CLAUDE_CODE_SKIP_"))
            for key in env
        )
        or _managed_settings()
    ):
        raise IncludedUsageError(MAX_REQUIRED)
    home = Path.home()
    try:
        state = json.loads((home / ".claude.json").read_bytes())
        settings_paths = [home / ".claude" / "settings.json"]
        for directory in (cwd, *cwd.parents):
            settings_paths.extend(directory / ".claude" / name for name in ("settings.json", "settings.local.json"))
        remote = json.loads(p.read_bytes()) if (p := home / ".claude" / "remote-settings.json").exists() else {}
        if not isinstance(state, dict) or _unsafe_settings(state) or remote != {}:
            raise IncludedUsageError(MAX_REQUIRED)
        for path in settings_paths:
            if path.exists():
                settings = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(settings, dict) or _unsafe_settings(settings):
                    raise IncludedUsageError(MAX_REQUIRED)
    except (OSError, ValueError):  # a file being rewritten or briefly locked
        raise IncludedUsageError(UNCHECKED) from None
    account = state.get("oauthAccount")
    if not isinstance(account, dict) or account.get("hasExtraUsageEnabled") is not False:
        raise IncludedUsageError(MAX_REQUIRED)
    try:
        check = subprocess.run(cli + ["auth", "status", "--json"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=10)  # fmt: skip
        status = json.loads(check.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise IncludedUsageError(UNCHECKED) from None
    if isinstance(status, dict) and status.get("loggedIn") is False:
        raise IncludedUsageError(SIGNED_OUT)
    if check.returncode or not isinstance(status, dict) or not max_account_matches(status, account):
        raise IncludedUsageError(MAX_REQUIRED)
    identity = str(status["email"]).strip().casefold()
    if pin := _report_pin.get():
        pin(identity)
    return identity
