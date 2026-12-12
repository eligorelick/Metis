"""Validated report defaults and an immutable settings snapshot for each report."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from pathlib import Path
from tempfile import mkstemp
from typing import Any

from . import codex_auth, codex_transport, market_yahoo, provider_auth

OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-2"
STAGES = ("research", "writing", "checking")
SONNET = "claude-sonnet-5-5"
MODELS = (SONNET, OPUS, "claude-haiku-5-5", FABLE)
REPORT_MODELS = {"claude": MODELS, "codex": (codex_transport.ASTRA, codex_transport.SOL)}
BILLING = {**provider_auth.BILLING, "codex": provider_auth.CHATGPT_BILLING}
EFFORTS = ("low", "medium", "high")
SNAPSHOT = "run_settings.json"
SWITCHES = "run_settings_switches.json"  # model switches made after the report started, applied over the snapshot
ACCOUNT_FILES = {"claude": ".report-account.json", "codex": ".report-codex-account.json"}
VALIDATION_POLICY = "claude-max"
READER_MODES = ("automatic", "disabled")
FILING_MODELS = {"both": (OPUS, codex_transport.ASTRA), "claude": (OPUS, FABLE)}


def _provider(model: str) -> str:
    return "claude" if model in REPORT_MODELS["claude"] else "codex"


def reader_default(case: str = "claude") -> dict[str, Any] | None:
    """Return the calibrated independent pair for the current sign-ins."""
    if models := FILING_MODELS.get(case):
        first, second = map(_provider, models)
        return {"provider": first, **({"checker_provider": second} if first != second else {}),
                **{role: {"model": model, "effort": "low"}
                   for role, model in zip(("reader", "checker"), models, strict=True)}}  # fmt: skip
    return None


def reader_access(policy: dict[str, Any]) -> dict[str, str]:
    """Describe the pinned SEC source and included billing routes."""
    providers = dict.fromkeys((policy["provider"], policy.get("checker_provider", policy["provider"])))
    return {"source": "sec-filings", "billing": " + ".join(BILLING[p] for p in providers)}


def _billing(settings: dict[str, Any]) -> dict[str, str]:
    providers = {choice["provider"] for choice in settings["report"].values()}
    if reader := settings.get("filing_reader"):
        providers.update((reader["provider"], reader.get("checker_provider", reader["provider"])))
    return {provider: BILLING[provider] for provider in BILLING if provider in providers}


def reader_mode(value: Any) -> str:
    """Validate the filing reader toggle used by Settings."""
    if not isinstance(value, str) or value not in READER_MODES:
        raise ValueError("Choose Automatic or Disabled for the filing reader.")
    return value


def defaults(case: str = "claude") -> dict[str, dict[str, str]]:
    """Return a fresh report plan with the default provider, model and effort per stage."""
    research, writing = (codex_transport.ASTRA, codex_transport.SOL) if case == "codex" else (OPUS, FABLE)
    pair = FILING_MODELS.get(case)
    return {stage: {"provider": _provider(model), "model": model, "effort": effort} for stage, model, effort in
            zip(STAGES, (research, writing, pair[1] if pair and pair[1] != FABLE else research), ("high", "medium", "high"), strict=True)}  # fmt: skip  # Fable never checks sentences at volume


def sign_in(cwd: Path, codex_state: str | None = None) -> dict[str, str]:
    """Read subscription availability without making an inference request."""
    try:
        provider_auth.validation_auth(provider_auth.command("claude"), provider_auth.environment(), cwd)
        claude = "Signed in"
    except provider_auth.IncludedUsageError:
        claude = "Sign-in required"
    return {
        "claude": claude,
        "codex": "Signed in" if (codex_state or codex_auth.status()["state"]) == "connected" else "Sign-in required",
    }


def sign_in_case(auth: dict[str, str]) -> str:
    """Select the calibration case for the verified sign-ins."""
    signed = [provider for provider, status in auth.items() if status == "Signed in"]
    return "both" if len(signed) == 2 else next(iter(signed), "none")


def validate(data: Any, *, partial: bool = False) -> dict[str, dict[str, str]]:
    """Validate the supplied report plan and return its normalized stage settings."""
    if not isinstance(data, dict) or not data.keys() <= set(STAGES) or (not partial and data.keys() != set(STAGES)):
        raise ValueError("Choose settings for each report stage.")
    return {stage: validate_choice(stage, choice) for stage, choice in data.items()}


def validate_choice(role: str, choice: Any) -> dict[str, str]:
    """Validate a role's selection structurally, including offline snapshots."""
    if not isinstance(choice, dict):
        raise ValueError(f"Choose valid {role} settings.")
    provider, model, effort = choice.get("provider", "claude"), choice.get("model"), choice.get("effort")
    if (
        provider == "codex"
        and isinstance(model, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", model)
        and isinstance(effort, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", effort)
    ):
        return {"provider": "codex", "model": model, "effort": effort}
    if (
        provider == "claude"
        and isinstance(model, str)
        and re.fullmatch(r"claude-[a-z0-9]+(?:-[a-z0-9]+)*(?:\[1m\])?", model.strip())
        and effort in EFFORTS
    ):
        return {"provider": "claude", "model": model.strip(), "effort": effort}
    raise ValueError(f"Choose valid {role} settings.")


def choices(settings: dict[str, Any]) -> list[dict[str, str]]:
    """Return every selected inference route, including both filing roles."""
    result = list(settings["report"].values())
    if policy := settings.get("filing_reader"):
        from .reader_provider import role_provider

        result.extend({**policy[role], "provider": role_provider(policy, role)} for role in ("reader", "checker"))
    return result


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
            from .reader_provider import validate_policy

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
    first model reaches its own usage limit. The switch is recorded with the settings; nothing else changes. The
    filing reader's two models stay: each sealed answer is keyed to the pair, and a saved answer doesn't say which
    model wrote it, so a switch would either redo every answer or misattribute the earlier ones."""
    settings = snapshot(directory)
    if not settings:
        raise ValueError("This report hasn't started, so its settings can still be changed in Settings.")
    if role in ("reader", "checker"):
        raise ValueError("The filing reader's models are sealed into its saved answers. Resume after the limit resets.")
    if role not in STAGES:
        raise ValueError(f"This report has no {role} stage. Choose research, writing or checking.")
    choice = settings["report"][role]
    provider = choice.get("provider", "claude")
    if model == choice["model"]:
        raise ValueError(f"The {role} role already uses {model}.")
    if model not in REPORT_MODELS.get(provider, ()):
        raise ValueError(f"Choose one of: {', '.join(REPORT_MODELS.get(provider, ()))}.")
    switch = {"role": role, "from": choice["model"], "to": model, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "reason": reason[:300]}  # fmt: skip
    switches = [*settings.get("switches", []), switch]
    try:  # check the whole result before anything is written, then write it in one atomic step
        result = snapshot(directory, switches) or {}
    except ValueError as error:
        raise ValueError(f"Switching the {role} stage to {model} isn't supported for this report.") from error
    write(directory / SWITCHES, switches)
    return result


def write(path: Path, data: Any, *, immutable: bool = False, indent: int = 2, ensure_ascii: bool = True) -> None:
    """Atomically write data as JSON to path, requiring a new file when immutable is set."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=indent, ensure_ascii=ensure_ascii)
        if immutable:
            os.link(tmp, path)
        else:
            for wait in (0.05, 0.1, 0.2, 0.4):  # Windows refuses the replace while another program reads the file
                with contextlib.suppress(PermissionError):
                    tmp.replace(path)
                    break
                time.sleep(wait)
            else:
                tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path: Path) -> dict[str, Any]:
    """Load a JSON object from path, or return an empty dictionary if it is unavailable or invalid."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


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
    from .sec import edgar_contact

    if data.get("edgar_contact"):
        return str(data["edgar_contact"])
    with contextlib.suppress(RuntimeError):
        return edgar_contact()
    return ""


def _claude_reader_pair(report: dict[str, dict[str, str]]) -> dict[str, Any] | None:
    """Pair two distinct non-Fable report models unless Fable is chosen, which keeps the calibrated pair."""
    default = reader_default("claude")
    chosen = [row["model"] for row in report.values() if row["provider"] == "claude"]
    if default is None or not chosen or FABLE in chosen:
        return default
    pair = [model for model in dict.fromkeys((*chosen, OPUS, SONNET)) if model in MODELS and model != FABLE][:2]
    return {
        "provider": "claude",
        **{role: {"model": model, "effort": "low"} for role, model in zip(("reader", "checker"), pair, strict=True)},
    }


def initial(data: dict[str, Any], catalog: dict[str, list[str]] | str | None = None) -> dict[str, Any]:
    """Merge saved stage overrides and resolve the optional independent filing pair."""
    from .reader_provider import validate_policy

    case = catalog if isinstance(catalog, str) else "claude"
    report = {**defaults(case), **validate(data.get("report", {}), partial=True)}
    result: dict[str, Any] = {"report": report, "edgar_contact": contact(data), "market_source": market_source()}
    if reader_mode(data.get("filing_reader_mode", "automatic")) == "disabled":
        return result
    policy = data.get("filing_reader")
    if policy is None and all(row["provider"] == "codex" for row in report.values()) and not isinstance(catalog, str):
        eligible = [model for model, efforts in (catalog or {}).items() if "low" in efforts]
        if len(eligible) < 2:
            raise ValueError("Automatic Codex filing checks need two models supporting low effort.")
        policy = {"provider": "codex", **{role: {"model": model, "effort": "low"} for role, model in
                  zip(("reader", "checker"), eligible[:2], strict=True)}}  # fmt: skip
    if policy is None:
        policy = _claude_reader_pair(report) if case == "claude" else reader_default(case)
    if policy is not None:
        result.update(filing_reader=validate_policy(policy), filing_reader_access=reader_access(policy))
    return result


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
