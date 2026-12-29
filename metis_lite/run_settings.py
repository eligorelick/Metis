"""Validated report defaults and an immutable settings snapshot for each report."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import claude_transport, codex_auth, codex_transport, market_yahoo, provider_auth, sec
from .storage import read as read
from .storage import write as write

OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-2"
STAGES = ("research", "writing", "checking")
ROLES = ("reader", "checker")  # of the filing reader
SONNET = "claude-sonnet-5-5"
MODELS = (SONNET, OPUS, "claude-haiku-5-5", FABLE)
REPORT_MODELS = {"claude": MODELS, "codex": (codex_transport.ASTRA, codex_transport.SOL)}
BILLING = {**provider_auth.BILLING, "codex": provider_auth.CHATGPT_BILLING}
EFFORTS = ("low", "medium", "high")
CHOICES = {  # the model and effort names each provider accepts
    "claude": (r"claude-[a-z0-9]+(?:-[a-z0-9]+)*(?:\[1m\])?", "|".join(EFFORTS)),
    "codex": (r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"),
}
SNAPSHOT = "run_settings.json"
SWITCHES = "run_settings_switches.json"  # model switches made after the report started, applied over the snapshot
ACCOUNT_FILES = {"claude": ".report-account.json", "codex": ".report-codex-account.json"}
VALIDATION_POLICY = "claude-max"
READER_MODES = ("automatic", "disabled")
FILING_MODELS = (OPUS, FABLE)  # the calibrated filing reader and its checker


def _filing_pair(models: Iterable[str]) -> dict[str, Any]:
    return {role: {"model": model, "effort": "low"} for role, model in zip(ROLES, models, strict=True)}


def reader_default() -> dict[str, Any]:
    """Return the calibrated independent pair."""
    return {"provider": "claude", **_filing_pair(FILING_MODELS)}


def reader_access(policy: dict[str, Any]) -> dict[str, str]:
    """Describe the pinned SEC source and included billing routes."""
    providers = dict.fromkeys((policy["provider"], policy.get("checker_provider", policy["provider"])))
    return {"source": "sec-filings", "billing": " + ".join(BILLING[p] for p in providers)}


def _billing(settings: dict[str, Any]) -> dict[str, str]:
    providers = {choice["provider"] for choice in choices(settings)}
    return {provider: BILLING[provider] for provider in BILLING if provider in providers}


def reader_mode(value: Any) -> str:
    """Validate the filing reader toggle used by Settings."""
    if not isinstance(value, str) or value not in READER_MODES:
        raise ValueError("Choose Automatic or Disabled for the filing reader.")
    return value


def defaults() -> dict[str, dict[str, str]]:
    """Return a fresh report plan with the default model and effort per stage."""
    # Fable never checks sentences at volume.
    plan = zip(STAGES, (OPUS, FABLE, OPUS), ("high", "medium", "high"), strict=True)
    return {stage: {"provider": "claude", "model": model, "effort": effort} for stage, model, effort in plan}


def sign_in(cwd: Path) -> str:
    """Describe the Claude sign-in without making an inference request."""
    try:
        provider_auth.validation_auth(provider_auth.command("claude"), provider_auth.environment(), cwd)
        return "Signed in"
    except provider_auth.IncludedUsageError:
        return "Sign-in required"


def validate(data: Any, *, partial: bool = False) -> dict[str, dict[str, str]]:
    """Validate the supplied report plan and return its normalized stage settings."""
    if not isinstance(data, dict) or not data.keys() <= set(STAGES) or (not partial and data.keys() != set(STAGES)):
        raise ValueError("Choose settings for each report stage.")
    return {stage: validate_choice(stage, choice) for stage, choice in data.items()}


def validate_choice(role: str, choice: Any) -> dict[str, str]:
    """Validate a role's selection structurally, including offline snapshots."""
    if not isinstance(choice, dict):
        raise ValueError(f"Choose valid {role} settings.")
    provider, model, effort = str(choice.get("provider", "claude")), choice.get("model"), choice.get("effort")
    if provider in CHOICES and isinstance(model, str) and isinstance(effort, str):
        model = model.strip() if provider == "claude" else model
        model_pattern, effort_pattern = CHOICES[provider]
        if re.fullmatch(model_pattern, model) and re.fullmatch(effort_pattern, effort):
            return {"provider": provider, "model": model, "effort": effort}
    raise ValueError(f"Choose valid {role} settings.")


def choices(settings: dict[str, Any]) -> list[dict[str, str]]:
    """Return every selected inference route, including both filing roles."""
    result = list(settings["report"].values())
    if policy := settings.get("filing_reader"):
        result.extend({**policy[role], "provider": role_provider(policy, role)} for role in ROLES)
    return result


def role_provider(policy: Mapping[str, Any], role: str) -> str:
    """Resolve each filing role while accepting legacy one-provider policies."""
    provider: str = policy.get("checker_provider", policy["provider"]) if role == "checker" else policy["provider"]
    if provider not in ("claude", "codex"):
        raise ValueError("Choose a supported subscription for each filing role.")
    return provider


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
        validate_choice(role, {**choice, "provider": provider})
    if policy["reader"]["model"] == policy["checker"]["model"]:
        raise ValueError("Reader and checker require distinct models.")
    return policy


def snapshot(directory: Path, switches: list[Any] | None = None) -> dict[str, Any] | None:
    """Read and validate the run directory's pinned settings, returning None if they are absent. Recorded model
    switches apply on top; a caller may pass a switch list to validate in place of the saved one."""
    try:
        data = json.loads((directory / SNAPSHOT).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        if any(read(directory / name).get("snapshot") == SNAPSHOT for name in ACCOUNT_FILES.values()):
            raise ValueError("The pinned report settings are missing. Restore run_settings.json to resume.") from error
        return None
    try:
        if switches is None:
            path = directory / SWITCHES
            switches = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        data["report"] = validate(data["report"])
        _apply_switches(data, switches)
        data["report"] = validate(data["report"])
        if not isinstance(data["edgar_contact"], str):
            raise ValueError
        if data.get("market_source", market_yahoo.SOURCE_ID) not in (market_yahoo.SOURCE_ID, market_yahoo.FILING_ONLY):
            raise ValueError
        if "validation_policy" in data and (
            data["validation_policy"] != VALIDATION_POLICY
            or any(
                choice["provider"] != "claude" or choice["model"] not in (OPUS, FABLE)
                for choice in data["report"].values()
            )
        ):
            raise ValueError
        if "filing_reader" in data:
            validate_policy(data["filing_reader"])
        if "filing_reader_access" in data and (
            "filing_reader" not in data or data["filing_reader_access"] != reader_access(data["filing_reader"])
        ):
            raise ValueError
        if data["billing"] != _billing(data) or ("validation_policy" in data and "codex" in data["billing"]):
            raise ValueError
        if "accounts" in data and (
            data["accounts"].keys() != data["billing"].keys()
            or not all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in data["accounts"].values())
        ):
            raise ValueError
        kept = {key: data[key] for key in ("report", "billing", "edgar_contact", "market_source", "validation_policy", "filing_reader", "filing_reader_access", "accounts") if key in data}  # fmt: skip
        return {**kept, "switches": switches} if switches else kept
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("The report settings snapshot is invalid.") from exc


def _apply_switches(data: dict[str, Any], switches: Any) -> None:
    """Apply recorded stage model switches, in order, to the pinned settings. The filing reader's pair never
    switches: its sealed answers are keyed to it."""
    if not isinstance(switches, list):
        raise ValueError
    for switch in switches:
        if not (
            isinstance(switch, dict)
            and switch.get("role") in STAGES
            and isinstance(switch.get("from"), str)
            and isinstance(switch.get("to"), str)
            and switch["from"] != switch["to"]
            and data["report"][switch["role"]]["model"] == switch["from"]
        ):
            raise ValueError
        data["report"][switch["role"]]["model"] = switch["to"]


def stage_models(settings: dict[str, Any], stage: str) -> set[str]:
    """Every model a stage has run on: the pinned one and each one it switched from."""
    current = settings.get("report", {}).get(stage, {}).get("model")
    return {current, *(s["from"] for s in settings.get("switches", []) if s["role"] == stage)} - {None}


def switch_model(directory: Path, role: str, model: str, reason: str = "") -> dict[str, Any]:
    """Move one stage of a started report to another supported model of the same subscription, such as when the
    first model reaches its own usage limit. The switch is recorded with the settings, and finished work stays. The
    filing reader's two models stay: each sealed answer is keyed to the pair, and a saved answer doesn't say which
    model wrote it, so a switch would either redo every answer or misattribute the earlier ones."""
    settings = snapshot(directory)
    if not settings:
        raise ValueError("This report hasn't started, so its settings can still be changed in Settings.")
    if role in ROLES:
        raise ValueError("The filing reader's models are sealed into its saved answers. Resume after the limit resets.")
    if role not in STAGES:
        raise ValueError(f"This report has no {role} stage. Choose research, writing or checking.")
    choice = settings["report"][role]
    provider = choice.get("provider", "claude")
    if model == choice["model"]:
        raise ValueError(f"The {role} role already uses {model}.")
    if model not in REPORT_MODELS[provider]:  # a model released after this version
        known: Any = codex_auth.status()["models"] if provider == "codex" else claude_transport.models()
        if model not in known:
            raise ValueError(f"Choose one of: {', '.join(known or REPORT_MODELS[provider])}.")
        if provider == "codex":
            codex_transport.validate_model(model, choice["effort"], known)
    switch = {"role": role, "from": choice["model"], "to": model, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "reason": reason[:300]}  # fmt: skip
    switches = [*settings.get("switches", []), switch]
    try:  # check the whole result before anything is written, then write it in one atomic step
        result = snapshot(directory, switches) or {}
    except ValueError as error:
        raise ValueError(f"Switching the {role} stage to {model} isn't supported for this report.") from error
    write(directory / SWITCHES, switches)
    if role == "research":  # the next run gives the new model its own tries at the areas left out after two failures
        state = {"wall_seconds": 0.0, **read(directory / "state.json"), "failures": {}}
        write(directory / "state.json", state)
    return result


def read_defaults(path: Path) -> dict[str, Any]:
    """Use factory defaults only when no settings file has been saved yet."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError("Saved settings could not be read. Restore settings.json before starting a report.") from error
    if not isinstance(data, dict):
        raise ValueError("Saved settings must be a JSON object. Restore settings.json before starting a report.")
    return data


def contact(data: dict[str, Any]) -> str:
    """Return the SEC contact in the supplied settings or from the local SEC configuration."""
    if data.get("edgar_contact"):
        return str(data["edgar_contact"])
    with contextlib.suppress(RuntimeError):
        return sec.edgar_contact()
    return ""


def _claude_reader_pair(report: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Pair two distinct non-Fable report models unless Fable is chosen, which keeps the calibrated pair."""
    chosen = [row["model"] for row in report.values() if row["provider"] == "claude"]
    if FABLE in chosen:
        return reader_default()
    pair = [model for model in dict.fromkeys((*chosen, OPUS, SONNET)) if model in MODELS and model != FABLE][:2]
    return {"provider": "claude", **_filing_pair(pair)}


def initial(data: dict[str, Any], catalog: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Merge saved stage overrides and resolve the optional independent filing pair."""
    report = {**defaults(), **validate(data.get("report", {}), partial=True)}
    result: dict[str, Any] = {"report": report, "edgar_contact": contact(data), "market_source": market_source()}
    if reader_mode(data.get("filing_reader_mode", "automatic")) == "disabled":
        return result
    policy = data.get("filing_reader")
    if policy is None and all(row["provider"] == "codex" for row in report.values()):
        eligible = [model for model, efforts in (catalog or {}).items() if "low" in efforts]
        if len(eligible) < 2:
            raise ValueError("Automatic Codex filing checks need two models supporting low effort.")
        policy = {"provider": "codex", **_filing_pair(eligible[:2])}
    elif policy is None:
        policy = _claude_reader_pair(report)
    return {**result, "filing_reader": validate_policy(policy), "filing_reader_access": reader_access(policy)}


def market_source() -> str:
    """Return the configured market source, defaulting to Yahoo Finance."""
    source = os.environ.get("METIS_MARKET_SOURCE", market_yahoo.SOURCE_ID)
    if source not in (market_yahoo.SOURCE_ID, market_yahoo.FILING_ONLY):
        raise ValueError("METIS_MARKET_SOURCE must be yahoo or filing-only.")
    return source


def readiness(initial: dict[str, Any], cwd: Path) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Verify the selected routes and return only the required local identities."""
    problems = []
    accounts = {}
    selected = choices(initial)
    if any(choice["provider"] == "claude" for choice in selected):
        cli = provider_auth.command("claude")
        try:
            accounts["claude"] = provider_auth.validation_auth(cli, provider_auth.environment(), cwd)
        except provider_auth.IncludedUsageError:
            problems.append({"id": "claude", "title": "Claude Code is not installed" if not cli else provider_auth.MAX_REQUIRED,
                             "fix": "Sign in to Claude Code with your Max account and turn off extra usage."})  # fmt: skip
    if any(choice["provider"] == "codex" for choice in selected):
        try:
            accounts["codex"], catalog = codex_transport.account_catalog()
            validate_catalog(initial, catalog)
        except (ValueError, provider_auth.IncludedUsageError) as exc:
            problems.append({"id": "codex", "title": str(exc), "fix": "Check the OpenAI Codex connection in Settings."})
    if not initial["edgar_contact"]:
        problems.append({"id": "contact", "title": "The SEC needs a contact name and email",
                         "fix": "The SEC asks every program that downloads filings to say who is asking. "
                                "Type your name and email below. They are sent only to sec.gov."})  # fmt: skip
    return problems, accounts


def validate_catalog(settings: dict[str, Any], catalog: dict[str, list[str]]) -> None:
    """Check selected Codex efforts against the connected account's live model list."""
    for choice in choices(settings):
        if choice["provider"] == "codex":
            codex_transport.validate_model(choice["model"], choice["effort"], catalog)


def configured(data: dict[str, Any]) -> dict[str, Any]:
    """Resolve automatic filing checks using the configured stage providers."""
    plan = {**defaults(), **validate(data.get("report", {}), partial=True)}
    if (
        not data.get("filing_reader")
        and data.get("filing_reader_mode", "automatic") == "automatic"
        and all(choice["provider"] == "codex" for choice in plan.values())
    ):
        return initial(data, codex_auth.status()["models"])
    return initial(data)


def account_key(directory: Path, account: str, provider: str) -> str:
    """Use the original v0.2.1 account identifier only when its existing fingerprint matches."""
    if provider == "codex" and (old := codex_transport.legacy_account(account)):
        pin = read(directory / ACCOUNT_FILES[provider])
        if pin == {"fingerprint": hashlib.sha256(old.encode()).hexdigest()}:
            return old
    return account


def pin_account(directory: Path, account: str, provider: str = "claude", *, create: bool = True) -> None:
    """Bind each process and resumption of a report to the same verified account."""
    bound = account_key(directory, account, provider)
    digest = hashlib.sha256(bound.encode()).hexdigest()
    path = directory / ACCOUNT_FILES[provider]
    accounts = (snapshot(directory) or {}).get("accounts")
    matches_snapshot = accounts is not None and accounts.get(provider) == digest
    if not path.exists() and (matches_snapshot or (accounts is None and create)):
        with contextlib.suppress(FileExistsError):
            write(path, {"fingerprint": digest, **({"snapshot": SNAPSHOT} if matches_snapshot else {})}, immutable=True)
    if (accounts is not None and not matches_snapshot) or read(path).get("fingerprint") != digest:
        label = "Claude Max" if provider == "claude" else "ChatGPT"
        raise provider_auth.IncludedUsageError(f"{label} sign-in changed since the report was started.")
    if bound != account:
        # Older reports pinned the workspace alone. Bind its first verified user on upgrade.
        subject = directory / ".report-codex-user.json"
        fingerprint = {"fingerprint": hashlib.sha256(account.encode()).hexdigest()}
        with contextlib.suppress(FileExistsError):
            write(subject, fingerprint, immutable=True)
        if read(subject) != fingerprint:
            raise provider_auth.IncludedUsageError("ChatGPT sign-in changed since the report was started.")


def pin(directory: Path, settings_file: Path, cwd: Path) -> dict[str, Any]:
    """Check sign-in, then freeze this report's account and settings before ordinary execution."""
    saved = snapshot(directory)
    settings = saved or configured(read_defaults(settings_file))
    problems, accounts = readiness(settings, cwd)
    if problems:
        raise RuntimeError(problems[0]["title"].rstrip(".") + ". " + problems[0]["fix"])
    if not saved:
        for provider, account in accounts.items():
            if (directory / ACCOUNT_FILES[provider]).exists():
                pin_account(directory, account, provider, create=False)
        settings["billing"] = _billing(settings)
        settings["accounts"] = {
            provider: hashlib.sha256(account_key(directory, account, provider).encode()).hexdigest()
            for provider, account in accounts.items()
        }
        write(directory / SNAPSHOT, settings, immutable=True)
    for provider, account in accounts.items():
        pin_account(directory, account, provider, create=provider == "claude")
    return settings
