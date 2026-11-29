"""Validated report defaults and an immutable settings snapshot for each report."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
from tempfile import mkstemp
from typing import Any

from . import codex_transport, market_yahoo, provider_auth

OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-2"
STAGES = ("research", "writing", "checking")
REPORT_MODELS = {"claude": (OPUS, FABLE), "codex": (codex_transport.ASTRA, codex_transport.SOL)}
BILLING = {**provider_auth.BILLING, "codex": provider_auth.CHATGPT_BILLING}
EFFORTS = ("low", "medium", "high")
SNAPSHOT = "run_settings.json"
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


def sign_in(cwd: Path) -> dict[str, str]:
    """Check local sign-ins without generating model output."""
    auth = {}
    env = provider_auth.environment()
    for provider, check in (("claude", provider_auth.validation_auth), ("codex", codex_transport.sign_in)):
        cli = provider_auth.command(provider)
        try:
            check(cli, env, cwd)
            auth[provider] = "Signed in"
        except provider_auth.IncludedUsageError:
            auth[provider] = "Sign-in required" if cli else "CLI unavailable"
    return auth


def sign_in_case(auth: dict[str, str]) -> str:
    """Select the calibration case for the verified sign-ins."""
    signed = [provider for provider, status in auth.items() if status == "Signed in"]
    return "both" if len(signed) == 2 else next(iter(signed), "none")


def validate(data: Any, *, partial: bool = False) -> dict[str, dict[str, str]]:
    """Validate the supplied report plan and return its normalized stage settings."""
    if not isinstance(data, dict) or not data.keys() <= set(STAGES) or (not partial and data.keys() != set(STAGES)):
        raise ValueError("Choose settings for each report stage.")
    plan = {}
    for stage, choice in data.items():
        provider = choice.get("provider", "claude") if isinstance(choice, dict) else None
        if (
            not isinstance(choice, dict)
            or not isinstance(provider, str)
            or choice.get("model") not in REPORT_MODELS.get(provider, ())
            or choice.get("effort") not in EFFORTS
        ):
            raise ValueError(f"Choose valid {stage} settings.")
        plan[stage] = {"provider": provider, "model": choice["model"], "effort": choice["effort"]}
    return plan


def snapshot(directory: Path) -> dict[str, Any] | None:
    """Read and validate the run directory's pinned settings, returning None if they are absent."""
    try:
        data = json.loads((directory / SNAPSHOT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    try:
        data["report"] = validate(data["report"])
        if not isinstance(data["edgar_contact"], str):
            raise ValueError
        if data.get("market_source", market_yahoo.SOURCE_ID) not in (market_yahoo.SOURCE_ID, market_yahoo.FILING_ONLY):
            raise ValueError
        if data.get("validation_policy", VALIDATION_POLICY) != VALIDATION_POLICY:
            raise ValueError
        if "filing_reader" in data and data["filing_reader"] not in (reader_default("both"), reader_default("claude")):
            raise ValueError
        if data["billing"] != _billing(data) or (data.get("validation_policy") and "codex" in data["billing"]):
            raise ValueError
        if "filing_reader_access" in data and (
            "filing_reader" not in data or data["filing_reader_access"] != reader_access(data["filing_reader"])
        ):
            raise ValueError
        return {key: data[key] for key in ("report", "billing", "edgar_contact", "market_source", "validation_policy", "filing_reader", "filing_reader_access") if key in data}  # fmt: skip
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("The report settings snapshot is invalid.") from exc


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


def contact(data: dict[str, Any]) -> str:
    """Return the SEC contact in the supplied settings or from the local SEC configuration."""
    from .sec import edgar_contact

    if data.get("edgar_contact"):
        return str(data["edgar_contact"])
    with contextlib.suppress(RuntimeError):
        return edgar_contact()
    return ""


def initial(data: dict[str, Any], case: str = "claude") -> dict[str, Any]:
    """Resolve the global defaults for a new report."""
    report = defaults(case)
    overrides = data.get("report")
    if isinstance(overrides, dict):
        for stage, choice in overrides.items():
            with contextlib.suppress(ValueError):
                report.update(validate({stage: choice}, partial=True))
    result = {"report": report, "edgar_contact": contact(data), "market_source": market_source()}
    if reader_mode(data.get("filing_reader_mode", "automatic")) == "automatic" and (policy := reader_default(case)):
        result.update(filing_reader=policy, filing_reader_access=reader_access(policy))
    return result


def market_source() -> str:
    """Return the configured market source, defaulting to Yahoo Finance."""
    source = os.environ.get("METIS_MARKET_SOURCE", market_yahoo.SOURCE_ID)
    if source not in (market_yahoo.SOURCE_ID, market_yahoo.FILING_ONLY):
        raise ValueError("METIS_MARKET_SOURCE must be yahoo or filing-only.")
    return source


def readiness(initial: dict[str, Any], cwd: Path) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Check local prerequisites and return the verified subscription accounts privately."""
    problems = []
    accounts = {}
    providers = _billing(initial)
    if "claude" in providers:
        cli = provider_auth.command("claude")
        try:
            accounts["claude"] = provider_auth.validation_auth(cli, provider_auth.environment(), cwd)
        except provider_auth.IncludedUsageError:
            problems.append({"id": "claude", "title": "Claude Code is not installed" if not cli else provider_auth.MAX_REQUIRED,
                             "fix": "Sign in to Claude Code with your Max account and turn off extra usage."})  # fmt: skip
    if "codex" in providers:
        try:
            accounts["codex"] = codex_transport.included_account(
                provider_auth.command("codex"), provider_auth.environment(), cwd
            )
        except provider_auth.IncludedUsageError as exc:
            problems.append({"id": "codex", "title": str(exc),
                             "fix": "Sign in with ChatGPT using codex login and verify your included Codex allowance."})  # fmt: skip
    if not initial["edgar_contact"]:
        problems.append({"id": "contact", "title": "The SEC needs a contact name and email",
                         "fix": "The SEC asks every program that downloads filings to say who is asking. "
                                "Type your name and email below. They are sent only to sec.gov."})  # fmt: skip
    return problems, accounts


def pin_account(directory: Path, account: str, provider: str = "claude") -> None:
    """Bind each process and resumption of a report to the same verified account."""
    identity = {"fingerprint": hashlib.sha256(account.encode()).hexdigest()}
    path = directory / (".report-account.json" if provider == "claude" else ".report-codex-account.json")
    if not path.exists():
        with contextlib.suppress(FileExistsError):
            write(path, identity, immutable=True)
    if read(path) != identity:
        label = "Claude Max" if provider == "claude" else "ChatGPT"
        raise provider_auth.IncludedUsageError(f"{label} sign-in changed since the report was started.")


def pin(directory: Path, settings_file: Path, cwd: Path) -> dict[str, Any]:
    """Check sign-in, then freeze this report's account and settings before ordinary execution."""
    saved = snapshot(directory)
    settings = saved or initial(read(settings_file), sign_in_case(sign_in(cwd)))
    problems, accounts = readiness(settings, cwd)
    if problems:
        raise RuntimeError(problems[0]["title"] + ". " + problems[0]["fix"])
    for provider, account in accounts.items():
        pin_account(directory, account, provider)
    if not saved:
        settings["billing"] = _billing(settings)
        write(directory / SNAPSHOT, settings, immutable=True)
    return settings
