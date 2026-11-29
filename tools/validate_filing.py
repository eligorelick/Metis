"""Create a private point-in-time filing validation run for one ticker."""

import argparse
import datetime as dt
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from metis_lite import (  # noqa: E402
    binding,
    contexts,
    financial_history,
    market,
    pipeline,
    reader_inventory,
    report_inputs,
    scenario_model,
    scorecard,
    sec,
    structured,
    treasury,
    verify,
)
from metis_lite import figures as filing_figures  # noqa: E402
from metis_lite.figures import common_shares  # noqa: E402
from tools import figures_run  # noqa: E402


def cutoff_at(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("The cutoff must include a clock time and UTC offset.")
    return parsed.astimezone(dt.UTC)


def new_output(path: Path, root: Path) -> Path:
    base = root.resolve() / "runs" / "filing-validation"
    out = path.resolve()
    if out.parent != base:
        raise ValueError(f"Output must be a fresh direct child of {base}.")
    try:
        out.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise ValueError(f"Output already exists: {out}") from None
    return out


def summarize(
    run: Path,
    company: dict[str, Any],
    figures: list[dict[str, Any]],
    history: list[dict[str, Any]],
    valuation: dict[str, Any],
    score: dict[str, Any],
    sources: dict[str, Any],
) -> dict[str, Any]:
    state, html = pipeline.publication(run)
    if state != "partial" or html is None:
        raise RuntimeError(f"Expected a Partial report, got {state}.")
    rendered = html.read_text(encoding="utf-8")
    cases = valuation["scenarios"]
    expected = {f"calc:value_per_share_{case}" for case in cases}
    shown = set(re.findall(r'data-c="(calc:value_per_share_[^"]+)"', rendered))
    if shown != expected:
        raise RuntimeError(f"Layout scenario evidence differs from estimates: expected {expected}, rendered {shown}.")
    facts = binding.authorities(pipeline._read(run / "claims.json"), sources, company)
    market_facts = pipeline.market_metrics.market_authorities(valuation, company)
    bridge_facts = scenario_model.bridge_authorities(valuation)
    bound = binding.calc_authorities(history + valuation["calcs"], {**facts, **bridge_facts, **market_facts})
    fiscal = score["fiscal_year_end"]
    balance = max((f["period_end"] for f in figures if f["period_type"] == "balance_sheet_date"), default="")
    financial = [
        {key: f[key] for key in ("id", "metric", "value", "unit", "period_start", "period_end") if key in f}
        for f in figures
        if f["period_end"] == fiscal and f["period_type"] in ("fiscal_year", "balance_sheet_date")
    ]
    shares = common_shares(figures, balance) if balance else None
    net_debt = next((row for row in history if row["id"] == "net_debt"), None)
    return {
        "schema_version": 1,
        "ticker": company["ticker"],
        "market_source": company["market_source"],
        "cik": company["cik"],
        "cutoff": company["cutoff"],
        "currency": company.get("reporting_currency"),
        "publication": state,
        "html": html.name,
        "fiscal_year_end": fiscal,
        "fiscal_year_days": score["fiscal_year_days"],
        "latest_balance_sheet_date": balance or None,
        "financial": financial,
        "fiscal_calculations": [row for row in history if fiscal and row["id"].endswith(fiscal)],
        "verified_common_shares": shares,
        "shares_unavailable_reason": None
        if shares
        else "No verified economic common share count at the latest balance sheet date.",
        "verified_net_debt": net_debt,
        "net_debt_unavailable_reason": None
        if net_debt
        else "The shared calculation has no eligible same-date debt and cash bridge for this route.",
        "scorecard": {
            "route": score["route"],
            "business": score["business"],
            "fundamentals": score["fundamentals"],
            "factors": [
                {key: factor[key] for key in ("id", "value", "score", "reason", "unavailable") if key in factor}
                for factor in score["factors"]
            ],
            "market": {
                key: {field: grade[field] for field in ("status", "reason", "letter", "score", "price_date")}
                for key, grade in score["market"].items()
            },
        },
        "valuation": {
            **{
                key: valuation.get(key)
                for key in (
                    "method",
                    "measurement_date",
                    "fiscal_anchor",
                    "base_period",
                    "start_note",
                    "research_only",
                    "problems",
                    "shares",
                    "assumption_coverage",
                )
            },
            "cases": {
                case: {
                    "per_share": row["per_share"],
                    "figure_inputs": bound["calc:value_per_share_" + case]["figure_inputs"],
                    "first_forecast_start": row["rows"][0]["start"],
                    "last_explicit_forecast_end": row["rows"][-2]["end"],
                }
                for case, row in cases.items()
            },
        },
        "lineage": {
            "filing_accessions": sorted({s["accession"] for s in sources.values() if s.get("accession")}),
            "figure_count": len(figures),
            "bound_calculation_count": len(bound),
            "figures_by_period_type": dict(Counter(f["period_type"] for f in figures)),
            "acceptance": pipeline._read(run / "acceptance.json"),
        },
    }


def validate(
    ticker: str,
    cutoff: dt.datetime,
    run: Path,
    shared_root: Path,
    *,
    market_data: bool = False,
    freeze_inventory: bool = False,
) -> dict[str, Any]:
    cache = shared_root / "cache/sec"
    with patch.object(sec, "ENV_FILE", shared_root / ".env"), patch.object(pipeline, "ROOT", shared_root):
        cik = sec.lookup_cik(sec.SecClient(cache), ticker)
        company = figures_run.sources_at({"cik": cik, "ticker": ticker, "cutoffAt": cutoff.isoformat()}, run, cache)
        if company.get("refusal"):
            raise RuntimeError(company["refusal"])
        company["market_source"] = "yahoo" if market_data else "filing-only"
        structured.download(
            cik, company["name"], company["as_of"], run, cache, exclude=set(company["excluded_accessions"])
        )
        items: list[dict[str, Any]] = []
        # Empty input admits only the structured filing claims produced by shared code.
        figs, history, checks = pipeline.financial_figures(run, company, items, print, validate_authority=True)
    with frozen_treasury() if freeze_inventory else nullcontext():
        result = publish(run, company, items, figs, history, checks, capture_rates=freeze_inventory and market_data)
    if freeze_inventory:
        from importlib import import_module

        with patch.object(sec, "ENV_FILE", shared_root / ".env"):
            reader_inventory.freeze(run, company, cache)
        questions = import_module("metis_lite.reader").catalog(run, company, figs)
        verify.write_json(run / "reader-questions.json", questions)
    return result


@contextmanager
def frozen_treasury():
    """Persist effective Treasury results even when a fetch fails."""
    fetch = treasury.model_yield

    def capture(run: Path, date: str) -> dict[str, Any]:
        path = run / f"treasury-ten-year-{date}.json"
        if path.is_file():
            return pipeline._read(path)
        result = fetch(run, date)
        if not path.exists():
            verify.write_json(path, result)
        return result

    with patch.object(treasury, "model_yield", capture):
        yield


def publish(
    run: Path,
    company: dict[str, Any],
    items: list[dict[str, Any]],
    figs: list[dict[str, Any]],
    history: list[filing_figures.Calc],
    checks: dict[str, Any],
    *,
    capture_rates: bool = False,
    sources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Use the same valuation, layout and publication path for both passes."""
    if sources is None:
        sources = verify.load_sources(run)
    authorities = binding.authorities(items, sources, company)
    if not figs:
        raise RuntimeError("No typed filing figures passed verification.")
    bound = binding.calc_authorities([asdict(row) for row in history], authorities)
    history = [row for row in history if "calc:" + row.id in bound]
    calcs = [asdict(row) for row in history]
    kept = [item for item in items if item["id"] in authorities]
    valuation = pipeline.estimate(run, company, figs, history, calcs, sources)
    if valuation is None:
        raise RuntimeError("The calculation stage returned no valuation record.")
    anchor = valuation.get("valuation_date")
    if capture_rates and anchor:
        # Record any rate the valuation skipped or retried, then value again from exactly the recorded rates.
        market.model_beta(run, company, anchor)
        treasury.model_yield(run, anchor)
        valuation = pipeline.estimate(run, company, figs, history, calcs, sources)
    figs = pipeline._assess_figures(run, company, items, sources)
    contexts.trace(calcs + valuation["calcs"], figs, scenario_model.bridge_authorities(valuation))
    price = market.scorecard_price(run, company, valuation)
    score = scorecard.save(run, company, figs, calcs, kept, sources, valuation, price)
    for name, data in {
        "company": company,
        "claims": items,
        "claims_for_writer": kept,
        "figures": figs,
        "data_checks": checks,
        "calcs": calcs,
        "valuation": valuation,
        "writer": {"sections": []},
    }.items():
        verify.write_json(run / f"{name}.json", data)
    pipeline.layout(run)
    result = summarize(run, company, figs, calcs, valuation, score, sources)
    verify.write_json(run / "validation.json", result)
    return result


def evidence_files(run: Path) -> list[Path]:
    """Select the immutable filing and market artifacts needed by the overlay."""
    filenames = [
        "structured.json",
        "market_snapshot.json",
        "market_history.json",
        "yahoo-beta.json",
        "reader-questions.json",
    ]
    paths = [run / name for name in filenames if (run / name).is_file()]
    return sorted(
        [
            *paths,
            *run.glob("treasury-ten-year-*.json"),
            *(
                p
                for folder in ("sources", reader_inventory.DIRECTORY)
                for p in (run / folder).rglob("*")
                if p.is_file()
            ),
        ]
    )


def replay(
    first: Path,
    run: Path,
    read_inputs: Callable[..., tuple[list[dict[str, Any]], dict[str, Any]]],
) -> dict[str, Any]:
    """Publish from the locked inputs and additive, already verified reader claims."""
    paths = [path.relative_to(first) for path in evidence_files(first)]
    for path in paths:
        dest = run / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(first / path, dest)
    company = pipeline._read(first / "company.json")
    original = pipeline._read(first / "claims.json")
    first_figures = pipeline._read(first / "figures.json")
    reader_inventory.load(run)
    original_sources = verify.load_sources(run)
    original_authorities = binding.authorities(original, original_sources, company)
    additions, sources = read_inputs(run, company, first_figures, original_sources.copy())
    if {path.relative_to(run) for path in evidence_files(run)} != set(paths) or any(
        (run / path).read_bytes() != (first / path).read_bytes() for path in paths
    ):
        raise ValueError("The overlay changed a frozen filing or market input.")
    if any(sources.get(key) != value for key, value in original_sources.items()):
        raise ValueError("The reader changed a first-pass evidence source.")
    if company != pipeline._read(first / "company.json") or first_figures != pipeline._read(first / "figures.json"):
        raise ValueError("The reader changed a locked input object.")
    items = [*original, *additions]
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("The reader reused a claim ID.")
    figs = pipeline.own_figures(items)
    original_ids = {f["id"] for f in first_figures}
    if [f for f in figs if f["id"] in original_ids] != first_figures:
        raise ValueError("The reader changed a first-pass figure.")
    figs = pipeline._assess_figures(run, company, items)
    authorities = binding.authorities(items, sources, company)
    if any(authorities.get(key) != value for key, value in original_authorities.items()):
        raise ValueError("The reader changed a first-pass authority.")
    if any(item["id"] not in authorities for item in additions):
        raise ValueError("A reader claim does not have filing authority.")
    bank = company.get("playbook") == "banks"
    checks = pipeline._read(first / "data_checks.json")
    if additions:
        checks["figure_checks"] = financial_history.figure_checks(figs, bank) + [
            f"{i['id']} not comparable: {i['incompatible']}" for i in items if i.get("incompatible")
        ]
        history = contexts.checked(financial_history.history(figs, bank), figs, checks["figure_checks"])
    else:
        names = {field.name for field in fields(filing_figures.Calc)}
        history = [filing_figures.Calc(**{k: row[k] for k in names}) for row in pipeline._read(first / "calcs.json")]
    with replay_market(run, company):
        return publish(run, company, items, figs, history, checks, sources=sources)


@contextmanager
def replay_market(run: Path, company: dict[str, Any]):
    """Read the same effective market inputs as publication without refreshing their files."""

    with (
        patch.object(market, "scorecard_price", report_inputs.cached_price),
        patch.object(market, "model_beta", report_inputs.cached_beta),
        patch.object(treasury, "model_yield", report_inputs.cached_yield),
    ):
        yield


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticker")
    parser.add_argument("--cutoff", required=True, help="ISO 8601 timestamp with explicit UTC offset.")
    parser.add_argument("--output", type=Path, required=True, help="New directory under runs/filing-validation/.")
    parser.add_argument("--market-data", action="store_true", help="Include historical market data for this replay.")
    parser.add_argument("--freeze-inventory", action="store_true", help="Archive full filings and effective rates.")
    args = parser.parse_args()
    ticker = args.ticker.upper()
    if not re.fullmatch(r"[A-Z0-9]+(?:[.-][A-Z0-9]+)?", ticker):
        parser.error("Supply one SEC ticker.")
    try:
        cutoff = cutoff_at(args.cutoff)
        run = new_output(args.output, ROOT)
    except ValueError as exc:
        parser.error(str(exc))
    common_git = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT, text=True
    ).strip()
    validate(
        ticker,
        cutoff,
        run,
        Path(common_git).parent,
        market_data=args.market_data,
        freeze_inventory=args.freeze_inventory,
    )
    print(run / "validation.json")


if __name__ == "__main__":
    main()
