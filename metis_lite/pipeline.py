"""One command, one report. Every step saves its output, so a run that stops can be resumed."""

from __future__ import annotations

import datetime as dt
import os
import re
import time
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import (
    agents,
    binding,
    captive_finance,
    contexts,
    filed_events,
    filing_recovery,
    financial_history,
    forecast,
    input_confidence,
    market,
    market_metrics,
    provider_auth,
    reader,
    reader_provider,
    report_inputs,
    research,
    run_settings,
    runlock,
    runner,
    same_date_claims,
    scenario_drivers,
    scenario_model,
    scorecard,
    scorecard_inputs,
    sec,
    structured,
    treasury,
    verify,
    writer,
    xbrl_facts,
)
from . import assumptions as scenario_parameters
from . import figures as filing_figures
from . import valuation as valuations
from .agents import RunResult
from .figures import Calc, Row
from .publication import (
    LEFT_OUT,
    PUBLICATION,
    _bind_layout_evidence,
    _layout_coverage,
    _publish_report,
    invalidate_publication,
    left_out,
    publication,
    rival_table,
)
from .publication import VERSION as PUBLICATION_VERSION
from .reference_data import FILING_REFERENCE, REPORT_LABELS, company_playbook
from .report import shown_rivals
from .report_inputs import read as _read
from .scenario_model import ModelBasis
from .writer_review import _names, _resume_writer_review, review, review_context, review_matches

ROOT = Path(__file__).resolve().parent.parent


_write = verify.write_json  # through a temporary file, so a stop part way never leaves a truncated file


MAX_RIVALS = 8


def own_figures(items: list[Row], rival: bool = False) -> list[Row]:
    """Kept figures as calculation inputs: the company's own, or (rival=True) the rivals'."""
    return [
        {**it, "value": it["number"], "company": it.get("company", "")}
        for it in items
        if it["type"] == "figure"
        and it["status"] == "kept"
        and not it.get("incompatible")
        and bool(it.get("company")) == rival
    ]


def _price_calcs(run_dir: Path, price: Row, val: Row, items: list[Row], company: Row, rivals: list[Row]) -> list[Row]:
    """The price block and P/E multiples from the saved closes, the company's and its rivals' kept figures."""
    figs = own_figures(items) + own_figures(items, rival=True)
    return market_metrics.price_calcs(market.accepted_snapshot(run_dir, company), price, val, figs, company, rivals)


def pick_rivals(run_dir: Path, company: Row, cache: Path, log: Any) -> list[Row]:
    """The rivals the peers agent named, strongest basis first; code saves each SEC filer's latest annual filing."""
    path = run_dir / "rivals.json"
    if path.exists():
        return list(report_inputs.distinct_rivals(company, _read(path)))
    named = _read(run_dir / "agents" / "peers.json", {}).get("rivals", [])

    def attempt(r: Row, step: Any, *args: Any, **options: Any) -> Row:
        """Run one SEC step for a rival, keeping the named competitor when a download fails."""
        try:
            return {**r, **(step(*args, cache / "sec", log, **options) or {})}
        except ConnectionError as exc:  # the SEC still failed after every retry: research it without its filing
            log(f"  {r['name']}: its SEC filing could not be downloaded ({exc}); the run goes on without it.")
            return {**r, "report": None, "no_report": "download"}

    found = []
    for r in sorted(named, key=lambda r: [*research.BASES, r["basis"]].index(r["basis"])):
        naming = {"basis": r["basis"], "claim": "peers." + r["claim"]}
        r = {**r, **naming, "named": [naming]}
        found.append(attempt(r, sec.find_rival, r["name"], r["ticker"], as_of=company["as_of"]))
    rivals = list(report_inputs.distinct_rivals(company, found))
    out = [attempt(r, sec.add_rival, r["report"], run_dir) if r["report"] else r for r in rivals[:MAX_RIVALS]]
    _write(run_dir / LEFT_OUT, [r["name"] for r in rivals[MAX_RIVALS:]])
    _write(path, out)
    return out


def run(ticker: str, run_dir: Path | None = None, log: Any = print) -> Path:
    """Make the report, holding the run folder's lock so no second process works in it at the same time."""
    today = dt.date.today().isoformat()
    run_dir = (run_dir or ROOT / "runs" / f"{ticker.upper()}-{today}").resolve()  # agents start inside it
    with runlock.writing(run_dir, wait=2) as acquired:
        if not acquired:
            raise RuntimeError(f"This report is already being made by another window or program: {run_dir}")
        _check_ticker(run_dir, ticker)
        original_contact = os.environ.get("EDGAR_CONTACT")
        try:
            initial = run_settings.pin(run_dir, ROOT / "settings.json", ROOT)
            os.environ["EDGAR_CONTACT"] = initial["edgar_contact"]
            return run_held(ticker, run_dir, log)
        finally:
            if original_contact is None:
                os.environ.pop("EDGAR_CONTACT", None)
            else:
                os.environ["EDGAR_CONTACT"] = original_contact


def _check_ticker(run_dir: Path, ticker: str) -> None:
    company = _read(run_dir / "company.json")
    if company is not None and company.get("ticker") != ticker.upper():
        raise RuntimeError(f"The run folder {run_dir} is for {company.get('ticker')}, not {ticker.upper()}.")


def _prepare_filings(ticker: str, run_dir: Path, cache: Path, today: str, log: Any) -> Row:
    company = _read(run_dir / "company.json")
    earlier = None
    if company is None:
        log("Step 1: downloading filings from the SEC")
        company, earlier = sec.current_filings(ticker, run_dir, cache / "sec", log, as_of=today)
        company["as_of"] = today
        company["playbook"] = research.playbook_for(company["sic"])
        _write(run_dir / "company.json", company)
    if company["ticker"] != ticker.upper():
        raise RuntimeError(f"The run folder {run_dir} is for {company['ticker']}, not {ticker.upper()}.")
    if not company.get("history"):
        log("Step 1b: the two earlier annual reports and last year's results releases")
        sec.add_history(company["cik"], run_dir, cache / "sec", log, as_of=company["as_of"], earlier=earlier)
        company["history"] = True
        _write(run_dir / "company.json", company)
    if company.get("statement_method") != structured.METHOD:  # new, or an unfinished run started by an earlier version
        log("Step 1c: the financial data the company filed with the SEC in structured form")
        reader.start_over(run_dir)
        try:
            issuer = company["cik"], company["name"], company["as_of"]
            excluded = set(company.get("excluded_accessions", ()))
            sic = str(company.get("sic", ""))
            rows = structured.download(*issuer, run_dir, cache / "sec", log, exclude=excluded, sic=sic)
            company.update(structured=rows > 0, statement_method=structured.METHOD)
            _write(run_dir / "company.json", company)
        except Exception as exc:  # the report can be made without it, and a resumed run tries again
            if company.get("structured") and isinstance(exc, (OSError, sec.SecRefused)):  # its paid answers rest on it
                raise RuntimeError(REPORT_LABELS["filed_figures_unread"]) from exc
            log(f"  The structured data could not be read ({type(exc).__name__}); the run goes on without it.")
    return company


def _check_research(run_dir: Path, company: Row, score_history: Row, log: Any, record: Any) -> list[Row] | None:
    log("Step 3: passage check and independent checker")

    def checked_claims() -> list[Row] | None:
        """Return the current research claims once every passage has received a checker decision."""
        items, _ = verify.verify(
            run_dir, company["name"], log, on_done=record, scorecard_company=company, scorecard_history=score_history
        )
        if any(it["status"] == "passage ok" for it in items):
            log("Some claims were not checked. Run the same command again to resume.")
            return None
        return items

    def gave_up(agent: str) -> bool:
        """Whether this agent's repair failed twice. Its claims then keep their rejections instead of another try."""
        strikes = _read(run_dir / "state.json", {}).get("failures", {})
        return any(n >= 2 and re.fullmatch(rf"repair-{agent}(-\d+)?", name) for name, n in strikes.items())

    items = checked_claims()
    if items is None:
        return None
    failed: dict[str, list[Row]] = {}
    for it in items:  # once: a rejected claim or scorecard label goes back to its agent before it is dropped
        rejected = it["status"] == "dropped" and it.get("reason", "").startswith(REPAIRABLE)
        if (rejected or it["status"] == "kept" and it.get("label_refused")) and not it.get("repaired"):
            failed.setdefault(it["agent"], []).append(it)
    todo = {a: left for a, f in failed.items() if (left := research.repair_pending(run_dir, a, f)) and not gave_up(a)}
    if todo:
        log(f"Step 3b: {sum(map(len, todo.values()))} rejected claims or grade labels go back to their agents once")
        repair_failed = [
            agent
            for agent, claims in todo.items()
            if research.repair(run_dir, company, agent, claims, log, record) is False and not gave_up(agent)
        ]
        if repair_failed:
            log(f"Claim repair failed: {', '.join(repair_failed)}. Run the same command again to resume.")
            return None
        return checked_claims()
    return items


def _uses_earlier_method(run_dir: Path, *, resume: bool = False) -> bool:
    """Refuse values or grades worked out by earlier rules. Resuming an unfinished report works them out again."""
    current = dict(valuation=("schema_version", scenario_parameters.POLICY_VERSION),
                   scorecard=("rubric_version", scorecard.VERSION),
                   company=("statement_method", structured.METHOD))  # fmt: skip
    earlier = [REPORT_LABELS["earlier_method"][name] for name, (field, version) in current.items()
               if _read(run_dir / f"{name}.json", {}).get(field) not in (None, version)]  # fmt: skip
    finished = bool(earlier) and publication(run_dir)[1] is not None
    if earlier and (finished or not resume):
        raise RuntimeError(earlier[0] + REPORT_LABELS["earlier_method"]["finished" if finished else "unfinished"])
    return bool(earlier)


def run_held(ticker: str, run_dir: Path, log: Any = print) -> Path:
    """The run itself. The caller holds the run folder's lock."""
    regrade = _uses_earlier_method(run_dir, resume=True)
    start = time.monotonic()
    run_dir.mkdir(parents=True, exist_ok=True)
    read_now = _read(run_dir / "company.json", {}).get("statement_method") == structured.METHOD
    reader.check_stop(run_dir, verify_existing=read_now)
    agents.require_history(run_dir, resume=True)
    _check_ticker(run_dir, ticker)
    cache = ROOT / "cache"
    usage: list[Row] = _read(run_dir / "usage.json", [])
    state: Row = _read(run_dir / "state.json", {"wall_seconds": 0.0, "failures": {}})

    def record(r: RunResult) -> None:  # called as each run ends, so a stop part way loses no record
        """Persist an agent result and its failure count before checking usage."""
        usage.append(r.to_json())
        worked = "timed out" in r.error or r.tool_calls or r.blocked_items or (r.tokens or {}).get("output_tokens")
        paused = r.error in (provider_auth.SIGNED_OUT, provider_auth.UNCHECKED) or " reached its Claude " in r.error
        if worked and not r.ok and not paused:
            state["failures"][r.name] = state["failures"].get(r.name, 0) + 1
            _write(run_dir / "state.json", state)
        _write(run_dir / "usage.json", usage)

    def try_again(spec: research.Spec) -> bool:
        """Whether an area was left out after two failures and a model switch has since cleared them."""
        saved = _read(run_dir / "agents" / f"{spec.name}.json", {})
        return bool(saved.get("failed")) and state["failures"].get(spec.name, 0) < 2

    def research_step(specs: list[research.Spec], extra: str = "") -> bool:
        """Run eligible research specs and return whether all requested agents completed."""
        for spec in filter(try_again, specs):
            (run_dir / "agents" / f"{spec.name}.json").unlink()
            if spec.name == "peers":  # the rivals were picked without its answer
                (run_dir / "rivals.json").unlink(missing_ok=True)
        for spec in specs:  # an agent that failed twice is left out, not run a third time
            if state["failures"].get(spec.name, 0) >= 2 and not (run_dir / "agents" / f"{spec.name}.json").exists():
                _write(
                    run_dir / "agents" / f"{spec.name}.json", {"claims": [], "notes": "failed twice", "failed": True}
                )
        results = research.run_all(
            run_dir, cache, company, log, on_done=record, specs=specs, extra=extra, scorecard_history=score_history
        )
        failed = [n for n, r in results.items() if not r.ok]
        if failed:
            log(f"Research agents failed: {', '.join(failed)}. Run the same command again to resume.")
        return not failed

    try:
        log(f"Run folder: {run_dir}")
        researched = all((run_dir / "agents" / f"{spec.name}.json").exists() for spec in research.SPECS)
        researched = researched and not any(map(try_again, (*research.SPECS, research.RIVALS)))
        resumed = _resume_writer_review(ticker, run_dir, log, record) if researched and not regrade else None
        if resumed is False:
            log("The writer review is incomplete. Run the same command again to resume.")
            return run_dir
        if resumed is None:
            invalidate_publication(run_dir)  # only now: a rerun that can't start keeps the finished report
            company = _prepare_filings(ticker, run_dir, cache, dt.date.today().isoformat(), log)
            log(f"Company: {company['name']}; sector questions: {company['playbook'] or 'none'}")
            score_history = scorecard.prior_evidence(run_dir, company, run_dir.parent)

            log("Step 2: researching the company")
            if not research_step(research.SPECS):
                return run_dir
            log("Step 2b: rivals' own annual reports")
            rivals = pick_rivals(run_dir, company, cache, log)
            listing = "Rivals (ticker | name | how it was named | saved annual report):\n" + "\n".join(
                f"- {r['ticker'] or '-'} | {r['name']} | {r['basis']} | "
                + (f"filed {r['report']['filed']}, files sources/sec/rival-{r['ticker']}_*" if r["report"] else "none")
                for r in rivals)  # fmt: skip
            if rivals and not research_step([research.RIVALS], listing):
                return run_dir

            items = _check_research(run_dir, company, score_history, log, record)
            if items is None:
                return run_dir

            if not finish(run_dir, company, items, rivals, log, record, scorecard_history_root=run_dir.parent):
                return run_dir
    finally:
        state["wall_seconds"] += time.monotonic() - start
        status = runner.read_status(run_dir)
        if status.get("pid") == os.getpid() and status.get("started"):
            state["accounted_app_start"] = status["started"]
        _write(run_dir / "state.json", state)
    log("Step 6: laying out the finished report")
    out = _layout_held(run_dir)
    total = agents.cost_label(agents.total_cost(usage))
    log("\nRuns (time, list-price cost):")
    for u in usage:
        log(
            f"  {u['name']}: {u['seconds'] / 60:.1f} min, {agents.cost_label(u['cost_usd'])}, {u['model']}"
            + ("" if u["ok"] else " FAILED")
        )
    log(f"Total: {state['wall_seconds'] / 60:.1f} min elapsed, {total} at list prices.")
    log(f"Report: {out}")
    return run_dir


def _assess(run_dir: Path, company: Row, figures: list[Row], sources: Row | None) -> list[Row]:
    structured = _read(run_dir / "structured.json", {})
    snapshot = market.accepted_snapshot(run_dir, company)
    return input_confidence.assess(figures, company, structured=structured, market=snapshot, sources=sources)


def _assess_figures(run_dir: Path, company: Row, items: list[Row], sources: Row | None = None) -> list[Row]:
    rows = _assess(run_dir, company, own_figures(items), sources)
    by_id = {row["id"]: row for row in rows}
    for item in items:
        if row := by_id.get(item["id"]):
            item.update({key: row[key] for key in reader.CONFIDENCE_FIELDS if key in row})
            for key in set(reader.CONFIDENCE_FIELDS) - row.keys():
                item.pop(key, None)
    return rows


def _checked_history(figs: list[Row], bank: bool, items: list[Row], checks: Row, log: Any) -> list[Calc]:
    notes = financial_history.figure_checks(figs, bank)
    notes.extend(f"{filing_figures.METRICS.get(i['metric'], i['metric'])}, {i['period_end']}, not comparable: {i['incompatible']}" for i in items if i.get("incompatible"))  # fmt: skip
    checks["figure_checks"] = notes
    for note in notes:
        log("  check: " + note)
    return contexts.checked(financial_history.history(figs, bank), figs, notes)


def financial_figures(
    run_dir: Path, company: Row, items: list[Row], log: Any, *, validate_authority: bool = False
) -> tuple[list[Row], list[Calc], Row]:
    """Reconcile filing figures and return the figures, historical calculations and checks."""
    bank = research.bank_method(company)
    items[:] = [it for it in items if not (it["type"] == "figure" and it.get("company"))]
    checks = structured.apply(run_dir, items, bank)
    data = _read(run_dir / xbrl_facts.ROWS_FILE, {})
    if data or company.get("annual_form") == "20-F":
        company["reporting_currency"] = data.get("currency", "")
    filing_recovery.apply_report(run_dir, ROOT / "cache/sec", company, items)
    same_date_claims.apply_report(run_dir, ROOT / "cache/sec", company, items)
    if rivals := _read(run_dir / "rivals.json", []):
        kept = (it for it in items if it["type"] == "claim" and it["status"] == "kept")
        named = report_inputs.named_rivals(company, (r for r in rivals if r.get("report")), kept)
        peer_rows = structured.peer_figures(run_dir, ROOT / "cache/sec", company, named)
        items.extend(peer_rows)
        if peer_rows:
            checks["filled"] = checks.get("filled", 0) + len(peer_rows)
    sources = verify.load_sources(run_dir)
    contexts.validate(items, company, sources)
    by_item = {it["id"]: it for it in items}
    signs = filing_figures.tax_signs(own_figures(items))
    for fid, value in signs.items():  # a tax charge printed in brackets is an expense, not a benefit
        by_item[fid].update(number=value, sign_fixed=True, sign_convention="expense positive, reconciled to net income")
    if validate_authority:
        valid = binding.authorities(items, sources, company)
        for it in items:
            if it["type"] == "figure" and it["status"] == "kept" and it["id"] not in valid:
                it.setdefault("incompatible", "typed filing authority is missing or inconsistent")
    figs = _assess_figures(run_dir, company, items, sources)
    checks["tax_signs_fixed"] = len(signs)
    if "filled" in checks:
        log(f"  SEC structured data: {checks['filled']} filed figures added")
    return figs, _checked_history(figs, bank, items, checks, log), checks


def offered_method_limit(company: Row) -> str:
    """Return the reason this company is limited to research, or an empty string."""
    limits = REPORT_LABELS["method_limits"]
    sic = str(company.get("sic", ""))
    if company.get("annual_form") in ("20-F", "40-F") or company.get("reporting_currency") not in (None, "", "USD"):
        return str(limits["foreign"])
    if sic in FILING_REFERENCE["utility_sics"]:
        return str(limits["utility"])
    if sic == "6798":
        return str(limits["reit"])
    if sic.startswith("63") and len(sic) == 4:
        return str(limits["insurer"])
    fallback = limits["financial" if sic else "unclassified"] if scorecard.route(company) == "research_only" else ""
    return str(company.get("research_only") or fallback)


def estimate(
    run_dir: Path,
    company: Row,
    figs: list[Row],
    hist: list[Calc],
    calcs: list[Row],
    sources: Row,
    *,
    materialize: bool = True,
) -> Row:
    """Build and return the run's valuation, including the source of any missing inputs."""
    bank = research.bank_method(company)
    if limitation := offered_method_limit(company):
        empty: Row = dict(assumptions={}, scenarios={}, calcs=[], problems=[])
        return dict(empty, method="Research only", research_only=limitation)
    filings = (s for s in sources.values() if not s.get("rival") and not s.get("reader_inventory"))
    quarter = max((s.get("period", "") for s in filings if s.get("form") == "10-Q"), default="")
    inputs = scorecard_inputs.saved_inputs(run_dir, sources)
    extra = [row for row in inputs if row["metric"] == captive_finance.SCOPE]
    extra = input_confidence.assess(extra, company, sources=sources)
    eligible = scenario_drivers.eligible([*figs, *extra], company, sources, comparatives=True)
    fiscal = valuations.fiscal_anchor(eligible, bank)
    years = sorted(
        {f["period_end"] for f in eligible if f["period_type"] == "fiscal_year" and f["period_end"] <= fiscal}
    )
    ends = forecast.year_ends(run_dir, years, scenario_parameters.YEARS)
    get_price = market.scorecard_price if materialize else report_inputs.cached_price
    auto = market.automatic_source(run_dir, company) == "yahoo"
    basis = scenario_model.model_basis(eligible, company, ends, quarter, sources)
    price: Row = {}
    record: Row = {"status": "unavailable", "reason": "The model-date share basis is unavailable."}
    if auto and basis.header.get("shares"):
        first_date = basis.header["valuation_date"]
        if materialize:
            price = get_price(run_dir, company, basis.header)
        figs[:] = _assess(run_dir, company, figs, sources)
        eligible = scenario_drivers.eligible([*figs, *extra], company, sources, comparatives=True)
        basis = scenario_model.model_basis(eligible, company, ends, quarter, sources)
        if basis.header.get("shares"):
            if not materialize or first_date != basis.header["valuation_date"]:
                price = get_price(run_dir, company, basis.header)
            record = estimate_market_rate(run_dir, company, eligible, hist, basis, price, materialize)
    if note := market.split_note(run_dir, basis.header, company):  # values per share would predate the split
        basis.header["problems"].append(note)
    events = filed_events.notices(company, sources)
    basis.header["problems"][:0] = [events[k] for k in ("withdrawn", "bankruptcy") if k in events]
    rate = record.get("rate") and {**record["rate"], "risk_free": record["treasury"]}  # sets long-run growth
    val: Row = dict(scenario_model.build(basis, company, rate))
    if auto:  # without market data there is no discount rate, so no case values to cross-check
        if record.get("rate"):
            scenario_model.add_market_cross_checks(val, price, record["calculations"])
        val["market_rate"] = record
    contexts.trace([*calcs, *val["calcs"]], eligible)
    return val


def estimate_market_rate(
    run_dir: Path, company: Row, figs: list[Row], hist: list[Calc], basis: ModelBasis, price: Row, materialize: bool
) -> Row:
    """Price the model's share and debt basis from a comparable quote and dated financing inputs."""
    date, bridge = basis.header["valuation_date"], basis.header.get("equity_bridge", {})
    if not price.get("error") and not (
        company.get("reporting_currency", "USD") == "USD" and scenario_model.comparable_model_quote(basis.header, price)
    ):
        price = {"error": "A comparable USD as-traded close on the model's economic-share basis is required."}
    if price.get("error") == market.VENUE_MISMATCH:
        return {"status": "unavailable", "reason": market.VENUE_MISMATCH}
    get_beta = market.model_beta if materialize else report_inputs.cached_beta
    get_yield = treasury.model_yield if materialize else report_inputs.cached_yield
    beta = get_beta(run_dir, company, date)
    rates = get_yield(run_dir, date) if not (price.get("error") or beta.get("error")) else {}
    bank = research.bank_method(company)
    return market_metrics.model_capital(figs, hist, basis.header, price, rates, beta, bank, bridge)


def _reader_figures(
    run_dir: Path,
    company: Row,
    items: list[Row],
    figs: list[Row],
    hist: list[Calc],
    checks: Row,
    sources: Row,
    log: Any,
) -> tuple[list[Row], list[Calc], Row]:
    policy = (run_settings.snapshot(run_dir) or {}).get("filing_reader")
    if policy is None:
        return figs, hist, sources
    reader.prepare(run_dir, company, figs, ROOT / "cache/sec", policy)
    with (
        reader_provider.report_environment(),
        provider_auth.report_account(lambda identity: run_settings.pin_account(run_dir, identity)),
    ):
        additions, sources = reader.read_inputs(run_dir, company, figs, sources)
    if {f["id"] for f in additions} & {f["id"] for f in items}:
        raise ValueError("A filing reader figure ID collides with existing report evidence.")
    items[:] = [*reader.primary_rows(items, sources), *additions]
    if not research.bank_method(company):
        same_date_claims.apply_report(run_dir, ROOT / "cache/sec", company, items)
        sources.update({k: v for k, v in verify.load_sources(run_dir).items() if k.startswith("sources/sec/primary-")})
    figs = _assess_figures(run_dir, company, items, sources)
    log(f"  Filing reader: {len(additions)} statement figures accepted.")
    return figs, _checked_history(figs, research.bank_method(company), items, checks, log), sources


def finish(
    run_dir: Path,
    company: Row,
    items: list[Row],
    rivals: list[Row],
    log: Any,
    record: Any,
    *,
    scorecard_history_root: Path | None = None,
) -> bool:
    """Calculate from checked evidence and report whether the requested finish completed."""
    invalidate_publication(run_dir)
    log("Step 4: calculations by code")
    figs, hist, checks = financial_figures(run_dir, company, items, log, validate_authority=True)
    sources = verify.load_sources(run_dir)
    _write(run_dir / "company.json", company)
    with reader_provider.record_usage(record):
        figs, hist, sources = _reader_figures(run_dir, company, items, figs, hist, checks, sources, log)
    rival_figs = own_figures(items, rival=True)
    peer_calcs = contexts.checked(
        financial_history.rival_calcs(rival_figs, research.bank_method(company)), rival_figs, checks["figure_checks"]
    )
    calcs = [asdict(k) for k in [*hist, *peer_calcs]]
    facts = binding.authorities(items, sources, company)
    calculated = binding.calc_authorities(calcs, facts)
    hist = [row for row in hist if "calc:" + row.id in calculated]
    calcs = [row for row in calcs if "calc:" + row["id"] in calculated]
    kept = [it for it in items if it["status"] == "kept" and not it.get("incompatible")]
    for it in kept:
        if it["type"] == "figure":
            unit = "shares" if it["unit"] == "shares" else it["currency"] or "percent"
            if it["metric"] == "diluted_eps" and unit != "shares":
                unit = "usd_per_share" if unit == "USD" else unit + "/shares"
            amount = it["number"]
            if unit != "shares" and it["metric"] in filing_figures.MAGNITUDES:
                amount = abs(amount)
            it["display"] = filing_figures.fmt(amount, "usd" if unit == "USD" else unit)
    _write(run_dir / "data_checks.json", checks)
    val = estimate(run_dir, company, figs, hist, calcs, sources)
    figs = _assess_figures(run_dir, company, items, sources)
    kept = [row for row in kept if not row.get("confidence_blocker") or input_confidence.revenue_comparative(row)]
    _write(run_dir / "claims.json", items)
    contexts.trace(calcs + val["calcs"], figs + rival_figs)
    price = market.scorecard_price(run_dir, company, val)
    calcs += _price_calcs(run_dir, price, val, items, company, rivals)
    _write(run_dir / "calcs.json", calcs)
    _write(run_dir / "valuation.json", val)
    scorecard.save(run_dir, company, figs, calcs, kept, sources, val, price, history_root=scorecard_history_root)

    log("Step 5: the writer")
    calcs, rivals = calcs + val["calcs"], list(report_inputs.named_rivals(company, rivals, kept))
    res = writer.write(run_dir, company, kept, calcs, val, sources, log, rivals)
    if res:
        agents.require_meter(res, record)
    if res and not res.ok or not (run_dir / "writer.json").exists():  # never lay out a draft from older evidence
        log("The writer failed. Run the same command again to resume.")
        return False
    _write(run_dir / "claims_for_writer.json", kept)
    log("Step 5b: the checker reads every written sentence")
    if not review(run_dir, company, kept, calcs, val, sources, rivals, log, record):
        log("Some sentences were not checked. Run the same command again to resume.")
        return False
    return True


REPAIRABLE = ("checker:", "the passage is not in the source word for word", "the source is neither", "over the ",
              "the cited source was not saved")  # fmt: skip


def layout(run_dir: Path) -> Path:
    """Lay out saved inputs under the same lock as a normal run. No AI call."""
    if not (run_dir / "company.json").is_file():
        raise ValueError("Choose a saved report folder containing company.json.")
    with runlock.writing(run_dir, wait=2) as acquired:
        if not acquired:
            raise RuntimeError("Report is already in use")
        return _layout_held(run_dir)


def _layout_held(run_dir: Path) -> Path:
    _uses_earlier_method(run_dir)
    company = _read(run_dir / "company.json")
    items = _read(run_dir / "claims.json", [])
    kept = _read(run_dir / "claims_for_writer.json", [])
    calcs, val = _read(run_dir / "calcs.json", []), _read(run_dir / "valuation.json", {})
    sources = reader.publication_sources(run_dir, company, items, verify.load_sources(run_dir))
    rivals = _read(run_dir / "rivals.json", [])
    rebuilt = _price_calcs(run_dir, report_inputs.cached_price(run_dir, company, val), val, items, company, rivals)
    calcs = [k for k in calcs if not (k["id"].startswith("price_") or "market" in k) or k in rebuilt]  # rebuilt exactly
    item_by_id = {it["id"]: it for it in items}
    kept_ids = {k["id"] for k in kept}
    if len(kept_ids) != len(kept) or any(item_by_id.get(k["id"]) != k for k in kept):
        reason = "The saved evidence differs from the reviewed evidence."
        _write(run_dir / PUBLICATION, {"state": "failed", "failed": [reason]})
        raise RuntimeError(reason + " Resume to check it again.")
    # The review read the saved model and scorecard, before any check.
    named = list(report_inputs.named_rivals(company, rivals, kept))
    judgments = writer.judgment_context(run_dir, company, val)
    review_inputs = review_context(company, kept, calcs + val.get("calcs", []), val, sources, named, judgments)
    facts = binding.authorities(items, sources, company)
    rows = [f for f in own_figures(items) if f["id"] in facts and (f["id"] in kept_ids or f.get("confidence_blocker"))]
    annotated = _assess(run_dir, company, rows, sources)
    figs = [f for f in annotated if f["id"] in kept_ids and not f.get("confidence_blocker")]
    for row in annotated:
        if row.get("confidence_blocker") and not input_confidence.revenue_comparative(row):
            facts.pop(row["id"], None)
    writer_facts = {cid: fact for cid, fact in facts.items() if cid in kept_ids}
    historical = binding.calc_authorities(calcs, writer_facts)
    own_calcs = [k for k in calcs if "calc:" + k["id"] in historical]
    inputs = report_inputs.Inputs(run_dir, company, annotated, own_calcs, kept, sources)
    limitation = offered_method_limit(company)
    model_matches = bool(limitation) or inputs.model_matches(val)
    if not model_matches:
        val = dict(calcs=[], assumptions={}, problems=["the saved model could not be bound to this run's evidence"])
    calcs, val = _bind_layout_evidence(company, calcs, val, facts, historical, limitation)
    saved_score: Mapping[str, Any] = inputs.score(val)
    score_matches = saved_score["status"] != "unbound" and not any(
        row.get("unbound") for row in saved_score.get("market", {}).values()
    )
    if not (model_matches and score_matches):
        _, existing = publication(run_dir)
        if existing and _read(run_dir / PUBLICATION)["version"] < PUBLICATION_VERSION:
            raise RuntimeError("Cannot reproduce the earlier valuation or grades. The published report is unchanged.")
    judgments = writer.judgment_context(run_dir, company, val, score=dict(saved_score))
    ev = writer.evidence(
        kept,
        calcs + val.get("calcs", []),
        sources,
        val.get("assumptions"),
        company=company,
        rivals=named,
        judgments=judgments,
        facts=writer_facts,
    )
    clean, _, review_ = _check_saved_draft(run_dir, company, ev, review_inputs)
    invalidate_publication(run_dir)  # only now: a refused layout keeps the report the reader already has
    ev.update(market_metrics.market_authorities(val, company) | {i: leaf for k in calcs for i, leaf in k.get("market", {}).items()})  # fmt: skip
    supplemental = inputs.grade_sources(saved_score)
    ev.update(supplemental)
    table = rival_table(company, rivals, kept, calcs, figs)
    missing, has_key_metrics = _layout_coverage(run_dir, company, sources, figs, val, len(shown_rivals(table)))
    state = _read(run_dir / "state.json", {"wall_seconds": 0.0})
    report_data = {
        "company": company, "report": clean,
        "claims": [i if i["status"] != "kept" or i["id"] in ev
                   else {**i, "status": "dropped", "reason": "missing report evidence authority"} for i in items],
        "calcs": calcs, "valuation": val,
        "figures": figs, "sources": sources, "rival_table": table, "left_out": left_out(run_dir, company, rivals, table),
        "scorecard": saved_score, "supplemental_filings": supplemental, "judgments": judgments,
        "review": review_, "rivals": rivals,
        "usage": _read(run_dir / "usage.json", []), "wall_minutes": state["wall_seconds"] / 60,
        "data_checks": _read(run_dir / "data_checks.json", {}),
        "missing": missing, "open_questions": [*research.open_questions(run_dir, company_playbook(company), kept),
                                               *filter(None, [research.unopened_pages(run_dir)])],
    }  # fmt: skip
    return _publish_report(run_dir, report_data, items, ev, score_matches, model_matches, has_key_metrics)


def _check_saved_draft(
    run_dir: Path, company: Row, ev: dict[str, Row], review_inputs: tuple[Any, ...]
) -> tuple[Row, list[dict[str, str]], Row | None]:
    draft = _read(run_dir / "writer.json", {})
    rv = _read(run_dir / "writer_review.json", {})
    review_ = rv if review_matches(rv, draft, *review_inputs) else None
    if review_ is None and (draft.get("sections") or not draft):
        raise RuntimeError("The checker has not read every written sentence of this draft yet. "
                           "Run the same command again (python -m metis_lite report TICKER RUN_DIR) to finish.")  # fmt: skip
    checked_draft = review_.get("repaired_draft", draft) if review_ else draft
    clean, dropped = writer.check_report(checked_draft, ev, _names(company), review_)
    _write(run_dir / "writer_checked.json", {"report": clean, "dropped": dropped})
    return clean, dropped, review_
