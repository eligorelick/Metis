"""Verify Claude Max sign-in or execute a pinned release validation report."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from metis_lite import agents, market_yahoo, pipeline, provider_auth, run_settings, runlock

ROOT = Path(__file__).resolve().parent.parent
SLOTS = ("general", "bank", "sample")
MANIFEST = "validation_reports.json"
APPROVED = {"general": "COST", "bank": "JPM"}
ORIGINAL_COST = "general"
RELEASE_COST = "general-release"
ACCOUNT = ".claude-max-account.json"
YAHOO_OUTPUTS = ("market_snapshot.json", "market_history.json", "yahoo-beta.json")
TREASURY_OUTPUT = "treasury-ten-year-*.json"
TREASURY_FEED = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
MARKET_INPUTS = (
    "price.json",
    "rates.json",
    "rival_prices.json",
    "beta-adjacent.json",
    "consensus.json",
    "fiscal-close-*.json",
    "market-input.json",
    TREASURY_OUTPUT,
    *YAHOO_OUTPUTS,
)


def _treasury_output(path: Path, model_date: str | None) -> bool:
    row = run_settings.read(path)
    try:
        day, model = dt.date.fromisoformat(row["date"]), dt.date.fromisoformat(row["as_of"])
        rate = row["rate"]
    except (KeyError, TypeError, ValueError):
        return False
    source = f"{TREASURY_FEED}?data=daily_treasury_yield_curve&field_tdr_date_value={day.year}"
    return (
        path.name == f"treasury-ten-year-{model}.json"
        and (model_date is None or model.isoformat() == model_date)
        and 0 <= (model - day).days <= 14
        and isinstance(rate, (float, int))
        and not isinstance(rate, bool)
        and math.isfinite(rate)
        and row.get("source") == source
    )


def _approved(tickers: dict[str, str]) -> bool:
    return {key: tickers.get(key) for key in APPROVED} == APPROVED


def _slot_path(root: Path, tickers: dict[str, str], slot: str) -> Path:
    return root / (RELEASE_COST if _approved(tickers) and slot == "general" else slot)


def _registered_cases() -> tuple[tuple[str, int], ...]:
    """Load the private registration only when validating a blind sample."""
    try:
        return import_module("docs.dev.unseen_ten").CASES
    except ModuleNotFoundError as exc:
        if exc.name not in {"docs", "docs.dev", "docs.dev.unseen_ten"}:
            raise
        return ()


def _blind_passes(first_path: Path | None, paired_path: Path | None, cases: tuple[tuple[str, int], ...]) -> None:
    """Validate the existing summaries without reading issuer source material."""
    issue = "The sample requires final summaries for both registered blind passes."
    if first_path is None or paired_path is None:
        raise RuntimeError(issue)
    first = run_settings.read(first_path).get("issuers")
    paired = run_settings.read(paired_path).get("issuers")
    if not isinstance(first, list) or not isinstance(paired, list):
        raise RuntimeError(issue)
    try:
        if [(row["ticker"], row["cik"]) for row in first] != list(cases) or [
            (row["ticker"], row["cik"]) for row in paired
        ] != list(cases):
            raise RuntimeError(issue)
        for base, pair in zip(first, paired, strict=True):
            state = base["state"]
            if (
                state not in {"completed", "validator_error", "interrupted"}
                or pair["first"] != base
                or pair["reader"]["state"]
                not in ({"completed", "validator_error"} if state == "completed" else {"first_pass_failed"})
            ):
                raise RuntimeError(issue)
    except (KeyError, TypeError):
        raise RuntimeError(issue) from None


def _copy_cost(root: Path, directory: Path) -> None:
    original = root / ORIGINAL_COST
    if original.is_symlink() or original.resolve().parent != root.resolve():
        raise RuntimeError("The original Costco report must be in its local archive directory.")
    settings = run_settings.snapshot(original) or {}
    if (
        settings.get("validation_policy") != run_settings.VALIDATION_POLICY
        or run_settings.read(original / "company.json").get("ticker") != "COST"
    ):
        raise RuntimeError("The original Costco report is unavailable for resume.")
    lock = runlock.RunLock(original) if (original / "run.lock").exists() else None
    if lock is not None and not lock.acquire():
        raise RuntimeError("The original Costco report is already in use.")
    try:
        if any(
            path.is_symlink() or not path.resolve().is_relative_to(original.resolve()) for path in original.rglob("*")
        ):
            raise RuntimeError("The original Costco archive contains linked artifacts.")
        agents.require_history(original, resume=True)
        with TemporaryDirectory(prefix=".cost-resume-", dir=root) as staging:
            copy = Path(staging) / "report"
            shutil.copytree(original, copy, ignore=lambda path, names: ["run.lock"] if Path(path) == original else [])
            acceptance = run_settings.read(copy / "acceptance.json")
            if pipeline.publication(copy)[0] == "partial" and any(
                acceptance.get(check) is False
                for check in (
                    "every section is present",
                    "every section ends with a What this means paragraph",
                )
            ):
                pipeline.invalidate_publication(copy)
            copy.rename(directory)
    finally:
        if lock is not None:
            lock.release()


def _pin(
    root: Path,
    tickers: dict[str, str],
    slot: str,
    contact: str,
    *,
    resume_cost: bool = False,
    first_summary: Path | None = None,
    paired_summary: Path | None = None,
) -> Path:
    manifest = root / MANIFEST
    pair = {key: tickers[key] for key in APPROVED}
    if manifest.exists():
        current = json.loads(manifest.read_text(encoding="utf-8"))
        if current != pair and (
            not isinstance(current, dict)
            or set(current) != {*APPROVED, "sample"}
            or any(current[key] != value for key, value in pair.items())
            or current["sample"] not in dict(_registered_cases())
        ):
            raise RuntimeError("The validation tickers have already been pinned.")
    else:
        if any((root / key).exists() for key in (*SLOTS, RELEASE_COST)):
            raise RuntimeError("The validation directory contains reports without a manifest.")
        current = pair
    if slot == "sample":
        cases = _registered_cases()
        if not _approved(tickers) or tickers.get("sample") not in dict(cases):
            raise RuntimeError("Choose a sample ticker from the registered unseen companies.")
        if "sample" in current and current["sample"] != tickers["sample"]:
            raise RuntimeError("The release sample ticker has already been pinned.")
        if "sample" not in current:
            if (root / slot).exists():
                raise RuntimeError("The sample directory already contains unpinned work.")
            _blind_passes(first_summary, paired_summary, cases)
            current = {**current, "sample": tickers["sample"]}
    directory = _slot_path(root, tickers, slot)
    if directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise RuntimeError("The validation report must use its reserved local directory.")
    if resume_cost:
        if slot != "general" or not _approved(tickers):
            raise RuntimeError("Only the approved Costco slot can resume the original report.")
        if directory.exists():
            raise RuntimeError("The Costco release slot is already in use. Resume it with --execute general.")
        _copy_cost(root, directory)
    if not manifest.exists() or (slot == "sample" and current != run_settings.read(manifest)):
        run_settings.write(manifest, current)
    saved = run_settings.snapshot(directory)
    if saved:
        if saved.get("validation_policy") != run_settings.VALIDATION_POLICY:
            raise RuntimeError("The saved report was not started with the release validation policy.")
        policy = saved.get("filing_reader")
        if policy and (policy["provider"] != "claude" or "checker_provider" in policy):
            raise RuntimeError("The release filing reader requires Claude Max.")
        company = run_settings.read(directory / "company.json")
        if company and company.get("ticker") != tickers[slot]:
            raise RuntimeError("The saved company does not match the pinned release ticker.")
        automatic = _approved(tickers) and saved.get("market_source") == market_yahoo.SOURCE_ID
        if _approved(tickers) and not automatic:
            raise RuntimeError("This release slot was pinned without the required Yahoo Finance source.")
        blocked = [
            pattern for pattern in MARKET_INPUTS if not automatic or pattern not in (*YAHOO_OUTPUTS, TREASURY_OUTPUT)
        ]
        if any(any(directory.glob(pattern)) for pattern in blocked):
            raise RuntimeError("The release validation directory contains market data inputs.")
        if automatic:
            for name in ("market_snapshot.json", "yahoo-beta.json"):
                path = directory / name
                if path.exists():
                    data = run_settings.read(path)
                    if data.get("market_source") != market_yahoo.SOURCE_ID or data.get("ticker") != tickers[slot]:
                        raise RuntimeError("The release validation directory contains foreign market data inputs.")
            history = directory / "market_history.json"
            snapshot = run_settings.read(directory / "market_snapshot.json")
            if history.exists() and json.loads(history.read_bytes()) != snapshot.get("history", []):
                raise RuntimeError("The release validation directory contains foreign market data inputs.")
            for path in directory.glob(TREASURY_OUTPUT):
                if not _treasury_output(path, snapshot.get("model_date")):
                    raise RuntimeError("The release validation directory contains an invalid Treasury yield snapshot.")
        agents.require_history(directory, resume=True)
        return directory
    if directory.exists() and any(directory.iterdir()):
        raise RuntimeError("The validation report directory already contains unpinned work.")
    plan = run_settings.defaults()
    data = {"report": plan, "billing": {"claude": "claude-subscription"},
            "edgar_contact": contact, "validation_policy": run_settings.VALIDATION_POLICY, "market_source": market_yahoo.FILING_ONLY}  # fmt: skip
    if _approved(tickers):
        data["market_source"] = market_yahoo.SOURCE_ID
        if slot == "bank" and (policy := run_settings.reader_default()):
            data.update(filing_reader=policy, filing_reader_access=run_settings.reader_access(policy))
    run_settings.write(directory / run_settings.SNAPSHOT, data, immutable=True)
    return directory


def _execute(
    tickers: dict[str, str],
    slot: str,
    contact: str,
    *,
    account: str | None = None,
    resume_cost: bool = False,
    first_summary: Path | None = None,
    paired_summary: Path | None = None,
) -> int:
    root = ROOT / "runs" / "m7-validation"
    suite = runlock.RunLock(root)
    if not suite.acquire():
        raise RuntimeError("Another validation report has the release launcher lock.")
    previous = os.environ.get("EDGAR_CONTACT")
    try:
        account_file = root / ACCOUNT
        fingerprint = hashlib.sha256(account.encode()).hexdigest() if account is not None else None
        if account_file.exists() and run_settings.read(account_file).get("fingerprint") != fingerprint:
            raise RuntimeError("Claude Max sign-in changed since release validation was pinned.")
        directory = _pin(
            root,
            tickers,
            slot,
            contact,
            resume_cost=resume_cost,
            first_summary=first_summary,
            paired_summary=paired_summary,
        )
        if fingerprint is not None and not account_file.exists():
            run_settings.write(account_file, {"fingerprint": fingerprint}, immutable=True)
        saved = run_settings.snapshot(directory)
        assert saved is not None
        os.environ["EDGAR_CONTACT"] = saved["edgar_contact"]
        lock = runlock.RunLock(directory)
        if not lock.acquire():
            raise RuntimeError("This validation report is already in use.")
        try:
            if pipeline.publication(directory)[0] in ("verified", "partial"):
                return pipeline.print_acceptance(directory)
            with agents.release_session(directory, account=account):
                pipeline.run_held(tickers[slot], directory)
            if pipeline.publication(directory)[0] not in ("verified", "partial", "failed"):
                return 1
            return pipeline.print_acceptance(directory)
        finally:
            lock.release()
    finally:
        if previous is None:
            os.environ.pop("EDGAR_CONTACT", None)
        else:
            os.environ["EDGAR_CONTACT"] = previous
        suite.release()


def main(argv: list[str] | None = None) -> int:
    """Parse validation options from argv and return the Max preflight or selected report exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preflight", action="store_true", help="Verify sign-in and exit without creating a run.")
    action.add_argument("--execute", choices=SLOTS, help="Make or resume one explicitly selected validation report.")
    parser.add_argument("--general", help="Ticker approved for the general-company validation report.")
    parser.add_argument("--bank", help="Ticker approved for the bank validation report.")
    parser.add_argument("--sample", help="One ticker from the registered unseen companies.")
    parser.add_argument(
        "--resume-cost", action="store_true", help="Copy the original Costco report into its release slot."
    )
    parser.add_argument("--first-pass-summary", type=Path)
    parser.add_argument("--paired-summary", type=Path)
    args = parser.parse_args(argv)
    tickers = APPROVED.copy()
    if args.execute:
        if args.execute != "sample" and not (args.general and args.bank):
            parser.error("Supply both approved validation tickers with --general and --bank.")
        if any(
            value is not None and value.strip().upper() != APPROVED[slot]
            for slot, value in (("general", args.general), ("bank", args.bank))
        ):
            parser.error("Release validation is approved for --general COST --bank JPM.")
        if args.resume_cost and args.execute != "general":
            parser.error("--resume-cost requires --execute general.")
        if args.execute == "sample":
            cases = _registered_cases()
            if not cases:
                parser.error("The blind sample requires the private registration.")
            if not args.sample or args.sample.strip().upper() not in dict(cases):
                parser.error("--execute sample requires --sample with a registered unseen ticker.")
            tickers["sample"] = args.sample.strip().upper()
        elif args.sample or args.first_pass_summary or args.paired_summary:
            parser.error("Sample options require --execute sample.")
    elif args.general or args.bank or args.sample or args.resume_cost or args.first_pass_summary or args.paired_summary:
        parser.error("Use --preflight on its own.")
    try:
        contact = run_settings.contact(run_settings.read(ROOT / "settings.json"))
        env = provider_auth.environment()
        if contact:
            env["EDGAR_CONTACT"] = contact
        account = provider_auth.validation_auth(provider_auth.command("claude"), env, ROOT)
        if args.preflight:
            print("Claude Max preflight passed. Extra usage is disabled in the matching local account record.")
            return 0
        root = ROOT / "runs" / "m7-validation"
        target = root / ORIGINAL_COST if args.resume_cost else _slot_path(root, tickers, args.execute)
        if not contact and not (target / run_settings.SNAPSHOT).exists():
            raise RuntimeError("Set the SEC contact before launching validation.")
        return _execute(
            tickers,
            args.execute,
            contact,
            account=account,
            resume_cost=args.resume_cost,
            first_summary=args.first_pass_summary,
            paired_summary=args.paired_summary,
        )
    except (OSError, ValueError):
        print("Validation could not read or save its local inputs.", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
