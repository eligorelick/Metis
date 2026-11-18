"""One command, one report. Every step saves its output, so a run that stops can be resumed."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import (
    calc,
    consensus,
    contexts,
    forecast,
    forecast_basis,
    market,
    meaning,
    report,
    research,
    runlock,
    sec,
    structured,
    verify,
    writer,
)
from .agents import RunResult
from .text import normalize, word_count
from .valuation import measurement_date

ROOT = Path(__file__).resolve().parent.parent
KEY_METRICS = {"general": ["revenue", "operating_income", "net_income", "diluted_eps", "operating_cash_flow",
                           "cash_and_equivalents", "long_term_debt", "diluted_shares"],
               "banks": ["net_interest_income", "noninterest_income", "noninterest_expense", "net_income",
                         "total_loans", "total_deposits", "total_equity", "diluted_shares"]}  # fmt: skip


def _read(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


_write = verify.write_json  # through a temporary file, so a stop part way never leaves a truncated file


def _version(cmd: str) -> str:
    try:
        return subprocess.run([cmd, "--version"], capture_output=True, text=True, shell=cmd == "codex",
                              timeout=60).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "unknown"


GUIDANCE = re.compile(r"\b(target|outlook|guidance|expect|plan|forecast|anticipat|intend|goal|aim)", re.I)
BASIS_ORDER = {b: i for i, b in enumerate(research.BASES)}
MAX_RIVALS = 6


def _names(company: dict[str, Any]) -> tuple[str, ...]:
    short = re.sub(r"[,.]?\s+(inc|corp|corporation|co|ltd|plc|company)\.?$", "", company["name"], flags=re.I)
    return (company["name"], company["ticker"], short)


def own_figures(items: list[dict[str, Any]], rival: bool = False) -> list[dict[str, Any]]:
    """Kept figures as calculation inputs: the company's own, or (rival=True) the rivals'."""
    return [
        {**it, "value": it["number"], "company": it.get("company", "")}
        for it in items
        if it["type"] == "figure"
        and it["status"] == "kept"
        and not it.get("incompatible")
        and bool(it.get("company")) == rival
    ]


def valuation_claims(kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        c
        for c in kept
        if c["type"] == "claim"
        and (
            c["agent"] in ("business", "sector")
            or (c["agent"] in ("risks", "financials") and GUIDANCE.search(c["text"]))
        )
    ]


def pick_rivals(run_dir: Path, company: dict[str, Any], cache: Path, log: Any) -> list[dict[str, Any]]:
    """The rivals the peers agent named, strongest basis first; code saves each SEC filer's latest 10-K."""
    path = run_dir / "rivals.json"
    if path.exists():
        return list(_read(path))
    named = _read(run_dir / "agents" / "peers.json", {}).get("rivals", [])
    seen, out = set(), []
    for r in sorted(named, key=lambda r: BASIS_ORDER.get(r["basis"], 9)):
        key = (r["ticker"] or r["name"]).upper()
        if key in seen or r["ticker"].upper() == company["ticker"].upper():
            continue
        seen.add(key)
        meta = sec.add_rival(r["ticker"], run_dir, cache / "sec", log, name=r["name"])
        ticker = r["ticker"] or (meta or {}).get("ticker", "")  # a filer with no ticker: CIK<number>
        out.append({**r, "ticker": ticker.upper(), "claim": "peers." + r["claim"], "report": meta})
        if len(out) >= MAX_RIVALS:
            break
    _write(path, out)
    return out


def run(ticker: str, run_dir: Path | None = None, log: Any = print) -> Path:
    """Make the report, holding the run folder's lock so no second process works in it at the same time."""
    today = dt.date.today().isoformat()
    run_dir = (run_dir or ROOT / "runs" / f"{ticker.upper()}-{today}").resolve()  # agents start inside it
    lock = runlock.RunLock(run_dir)
    if not lock.acquire(wait=2):
        raise RuntimeError(f"This report is already being made by another window or program: {run_dir}")
    try:
        return run_held(ticker, run_dir, log)
    finally:
        lock.release()


def run_held(ticker: str, run_dir: Path, log: Any = print) -> Path:
    """The run itself. The caller holds the run folder's lock."""
    start = time.monotonic()
    today = dt.date.today().isoformat()
    run_dir.mkdir(parents=True, exist_ok=True)
    cache = ROOT / "cache"
    usage: list[dict[str, Any]] = _read(run_dir / "usage.json", [])
    state: dict[str, Any] = _read(run_dir / "state.json", {"wall_seconds": 0.0, "failures": {}})
    lock = threading.Lock()

    def record(r: RunResult) -> None:  # called as each run ends, so a stop part way loses no record
        with lock:
            usage.append(r.to_json())
            if not r.ok:
                state["failures"][r.name] = state["failures"].get(r.name, 0) + 1
                _write(run_dir / "state.json", state)
            _write(run_dir / "usage.json", usage)

    def research_step(specs: list[research.Spec], extra: str = "") -> bool:
        for spec in specs:  # an agent that failed twice is left out, not run a third time
            if state["failures"].get(spec.name, 0) >= 2 and not (run_dir / "agents" / f"{spec.name}.json").exists():
                _write(
                    run_dir / "agents" / f"{spec.name}.json", {"claims": [], "notes": "failed twice", "failed": True}
                )
        results = research.run_all(run_dir, cache, company, log, on_done=record, specs=specs, extra=extra)
        failed = [n for n, r in results.items() if not r.ok]
        if failed:
            log(f"Research agents failed: {', '.join(failed)}. Run the same command again to resume.")
        return not failed

    (run_dir / "acceptance.json").unlink(missing_ok=True)  # only a finished layout writes it again
    try:
        log(f"Run folder: {run_dir}")
        company = _read(run_dir / "company.json")
        if company is None:
            log("Step 1: downloading filings from the SEC")
            company = sec.download(ticker, run_dir, cache / "sec", log)
            company["as_of"] = today
            company["playbook"] = research.playbook_for(company["sic"])
            company["claude_version"], company["codex_version"] = _version("claude"), _version("codex")
            _write(run_dir / "company.json", company)
        if company["ticker"] != ticker.upper():
            raise RuntimeError(f"The run folder {run_dir} is for {company['ticker']}, not {ticker.upper()}.")
        if not company.get("history"):
            log("Step 1b: the two earlier annual reports and last year's results releases")
            sec.add_history(company["cik"], run_dir, cache / "sec", log)
            company["history"] = True
            _write(run_dir / "company.json", company)
        if "structured" not in company:
            log("Step 1c: the financial data the company filed with the SEC in structured form")
            try:
                rows = structured.download(
                    company["cik"], company["name"], company["as_of"], run_dir, cache / "sec", log
                )
                company["structured"] = rows > 0
                _write(run_dir / "company.json", company)
            except Exception as exc:  # the report can be made without it, and a resumed run tries again
                log(f"  The structured data could not be read ({type(exc).__name__}); the run goes on without it.")
        log(f"Company: {company['name']}; sector questions: {company['playbook'] or 'none'}")

        log("Step 2: research agents at once")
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

        log("Step 3: passage check and independent checker")
        items, _ = verify.verify(run_dir, company["name"], log, on_done=record)
        if any(it["status"] == "passage ok" for it in items):
            log("Some claims were not checked. Run the same command again to resume.")
            return run_dir
        failed: dict[str, list[dict[str, Any]]] = {}
        for it in items:  # once: a rejected claim goes back to its agent before it is dropped
            if it["status"] == "dropped" and it.get("reason", "").startswith(REPAIRABLE) and not it.get("repaired"):
                failed.setdefault(it["agent"], []).append(it)
        todo = {a: left for a, f in failed.items() if (left := research.repair_pending(run_dir, a, f))}
        if todo:
            log(f"Step 3b: {sum(map(len, todo.values()))} rejected claims go back to their agents once")
            with ThreadPoolExecutor(max_workers=len(todo)) as pool:
                list(pool.map(lambda a: research.repair(run_dir, cache, company, a, todo[a], log, record), todo))
            items, _ = verify.verify(run_dir, company["name"], log, on_done=record)
            if any(it["status"] == "passage ok" for it in items):
                log("Some claims were not checked. Run the same command again to resume.")
                return run_dir

        if not finish(run_dir, company, items, rivals, log, record):
            return run_dir
    finally:
        state["wall_seconds"] += time.monotonic() - start
        _write(run_dir / "state.json", state)
    out = layout(run_dir)
    total = sum(u["cost_usd"] for u in usage)
    log("\nRuns (time, list-price cost):")
    for u in usage:
        log(
            f"  {u['name']}: {u['seconds'] / 60:.1f} min, ${u['cost_usd']:.2f}, {u['model']}"
            + ("" if u["ok"] else " FAILED")
        )
    log(f"Total: {state['wall_seconds'] / 60:.1f} min elapsed, ${total:.2f} list price.")
    log(f"Report: {out}")
    return run_dir


def financial_figures(
    run_dir: Path, company: dict[str, Any], items: list[dict[str, Any]], log: Any
) -> tuple[list[dict[str, Any]], list[calc.Calc], dict[str, Any]]:
    bank = company.get("playbook") == "banks"
    meaning.attach(run_dir, items, ROOT / "cache/sec")
    checks = structured.apply(run_dir, items, bank)  # confirms the quoted figures and adds the missing ones
    if bank:
        meaning.reported_returns(run_dir, items)
    sources = verify.load_sources(run_dir)
    if company.get("annual_form") == "20-F":
        company["reporting_currency"] = _read(run_dir / structured.ROWS_FILE, {}).get("currency", "")
    contexts.validate(items, company, sources)
    by_item = {it["id"]: it for it in items}
    signs = calc.tax_signs(own_figures(items))
    for fid, value in signs.items():  # a tax charge printed in brackets is an expense, not a benefit
        by_item[fid].update(number=value, sign_fixed=True, sign_convention="expense positive, reconciled to net income")
    figs = own_figures(items)
    checks = {
        **checks,
        "tax_signs_fixed": len(signs),
        "figure_checks": calc.figure_checks(figs, bank)
        + [f"{i['id']} not comparable: {i['incompatible']}" for i in items if i.get("incompatible")],
    }
    if "checked" in checks:
        log(f"  SEC structured data: {checks['confirmed']} of {checks['checked']} quoted figures confirmed, "
            f"{checks['filled']} figures added")  # fmt: skip
    for note in checks["figure_checks"]:
        log("  check: " + note)
    hist = contexts.checked(calc.history(figs, bank), figs, checks["figure_checks"])
    currency = company.get("reporting_currency", "USD")
    if currency and currency != "USD":
        for k in hist:
            if k.unit in ("usd", "usd_per_share"):
                k.unit = currency if k.unit == "usd" else currency + "/shares"
                k.display = calc.fmt(k.value, k.unit)
    return figs, hist, checks


def offered_method_limit(company: dict[str, Any]) -> str:
    sic = str(company.get("sic", ""))
    if company.get("annual_form") == "20-F":
        return "The foreign filing and listed share can use different currencies and share units. Metis has no verified valuation bridge between them."
    if sic == "6798":
        return "For a real estate investment trust, property values and recurring funds from operations require a property valuation method that Metis does not implement."
    if sic.startswith("63") and len(sic) == 4:
        return "Insurance reserves, investment assets and regulatory capital require an insurance equity valuation method that Metis does not implement."
    return ""


def estimate(
    run_dir: Path,
    company: dict[str, Any],
    figs: list[dict[str, Any]],
    hist: list[calc.Calc],
    calcs: list[dict[str, Any]],
    kept: list[dict[str, Any]],
    sources: dict[str, Any],
    rate: dict[str, Any] | None,
    log: Any,
    record: Any,
    refresh: bool,
    formula_only: bool,
) -> dict[str, Any] | None:
    bank = company.get("playbook") == "banks"
    limitation = offered_method_limit(company)
    if limitation:
        return {
            "method": "Research only",
            "research_only": limitation,
            "assumptions": {},
            "scenarios": {},
            "calcs": [],
            "problems": [],
        }
    history = calc.assumption_history(calcs)
    ev_all = writer.evidence(kept, calcs, sources)

    def reason_problem(a: dict[str, Any]) -> str:
        if a["name"] == "reinvestment_rate" and any(
            cid.startswith(
                ("calc:free_cash_flow", "calc:ttm_free_cash_flow", "calc:fcf_margin", "calc:fcf_after_stock_pay")
            )
            for cid in a.get("evidence", [])
        ):
            return "use historical cash flow to all investors with verified after-tax interest"
        issue = writer.check_assumption_reason(a, ev_all)

        if issue:
            return issue
        if a["name"] in ("revenue_growth", "operating_margin", "long_term_growth", "terminal_growth") and not any(
            cid in {c["id"] for c in guidance} for cid in a["evidence"]
        ):
            return "cite a specific verified business fact and explain direction, size and timing"
        facts = [
            writer.evidence_text(cid, {c["id"]: c for c in kept}, {k["id"]: k for k in calcs}, {}, sources)
            for cid in a["evidence"]
        ]
        rules = (
            "Judge the assumption reason against the cited facts. A reasonable judgment can be supported; "
            "reject generic assertions or unsupported mechanisms, magnitudes, or timing. For growth and margin "
            "require a specific explanation of how each business fact bears on direction, size and timing. "
            "Return supported or unsupported and a short reason for the specified id."
        )
        block = json.dumps([a["name"], [a[s] for s in calc.SCENARIOS], a["reason"], facts], ensure_ascii=False)
        if a["name"] in ("revenue_growth", "operating_margin"):
            rules += (
                " Check the separate comparison against the supplied dated analyst consensus, company history and cited guidance. "
                "Require explicit comparisons with all three and a reason for the base choice. Accept an honest absence of guidance or a comparable consensus margin. "
                "EBIT margin is only a proxy. An analyst estimate is not a verified company fact."
            )
            block += json.dumps([a.get("comparison", ""), outside, history.get(a["name"], [])], ensure_ascii=False)
        key = hashlib.sha256((rules + block).encode()).hexdigest()
        path = run_dir / "check" / "assumption_verdicts.json"
        cache = _read(path, {})
        verify.judge(
            run_dir / "check",
            [{"key": key, "id": a["name"], "block": f"[{a['name']}] {block}"}],
            rules,
            company["name"],
            cache,
            path,
            log,
            record,
            tag="assumption",
        )
        if key not in cache:
            raise RuntimeError("Assumption checker returned no verdict")
        return "" if cache[key]["verdict"] == "supported" else str(cache[key]["reason"])

    guidance = valuation_claims(kept)
    cash_record = calc.series(calcs, calc.CASH_RECORD)
    latest = [k for k in calcs if k["id"].startswith(("ttm_", "revenue_growth_ytd_"))]
    quarter = max(
        (s.get("period", "") for s in sources.values() if not s.get("rival") and s.get("form") == "10-Q"), default=""
    )
    anchor = measurement_date(figs, bank, quarter)
    fiscal_price = market.fiscal_close(company["ticker"], run_dir, anchor)
    if formula_only or (refresh and not (run_dir / "valuation-fixed.json").exists()):
        orig = run_dir / "followup-3-before"
        orig.mkdir(exist_ok=True)
        for name in ("valuation", "assumptions"):
            if not (orig / f"{name}.json").exists():
                _write(orig / f"{name}.json", _read(run_dir / f"{name}.json"))
        old = list(_read(orig / "valuation.json")["assumptions"].values())
        _write(
            run_dir / "valuation-fixed.json",
            calc.valuation(figs, hist, old, bank, fiscal_price, preserve_scenarios=True),
        )
        if formula_only:
            return {}
    annual_end = calc.fiscal_anchor(figs, bank)
    years = sorted(
        {f["period_end"] for f in figs if f["period_type"] == "fiscal_year" and f["period_end"] <= annual_end}
    )
    ends = forecast.year_ends(run_dir, years, 2)
    fy_revenue = next(
        (
            f["value"]
            for f in figs
            if f["metric"] == "revenue" and f["period_type"] == "fiscal_year" and f["period_end"] == annual_end
        ),
        None,
    )
    outside = consensus.read(run_dir, company["ticker"], ends, fy_revenue)
    assumptions = research.choose_assumptions(run_dir, company, history, guidance, reason_problem, log, record,
                                              cash_record, [rate] if rate else [], latest, outside)  # fmt: skip
    if assumptions is None:
        log("The valuation agent failed. Run the same command again to resume.")
        return None
    val = calc.valuation(figs, hist, assumptions, bank, fiscal_price, reported_quarter=quarter)
    val["consensus"] = outside
    for entry in val["assumptions"].values():
        entry["facts"] = [
            next((f"{k['label']} = {k['display']}" for k in calcs if cid == "calc:" + k["id"]), ev_all[cid]["text"])
            for cid in entry.get("evidence", [])
            if cid in ev_all
        ]
    val["missing_basis"] = sum(bool(a.get("plain")) for a in assumptions)
    val["history"] = history
    forecast_basis.explain(run_dir, val, guidance, log, record)
    if val.get("scenarios"):
        archive = forecast.save(run_dir, company, figs, val)
        val["base_comparison"] = consensus.base_comparison(figs, val, _read(archive)["periods"])
    return val


def finish(
    run_dir: Path,
    company: dict[str, Any],
    items: list[dict[str, Any]],
    rivals: list[dict[str, Any]],
    log: Any,
    record: Any,
    refresh: bool = False,
    formula_only: bool = False,
) -> bool:
    log("Step 4: calculations by code")
    bank = company["playbook"] == "banks"
    figs, hist, checks = financial_figures(run_dir, company, items, log)
    sources = verify.load_sources(run_dir)
    if refresh:
        price = _read(run_dir / "price.json", {})
        rival_prices = _read(run_dir / "rival_prices.json", {})
    else:
        price = market.latest_close(company["ticker"], run_dir)
        rival_prices = market.rival_closes(
            [r["ticker"] for r in rivals if r.get("report") and not r["ticker"].startswith("CIK")], run_dir
        )
    rival_figs = own_figures(items, rival=True)
    at_close = (
        []
        if company.get("annual_form") == "20-F"
        else contexts.checked(calc.market_calcs(figs, hist, price, bank), figs, checks["figure_checks"], hist)
    )
    priced = company.get("annual_form") != "20-F" and bool(
        price.get("price")
    )  # the same data source gives the Treasury yield and the price history
    capital = calc.cost_of_capital(figs, [*hist, *at_close],
                                   _read(run_dir/"rates.json") if refresh else market.risk_free(run_dir, company["as_of"]) if priced else None,
                                   market.beta(company["ticker"], run_dir, company["as_of"]) if priced else None,
                                   bank)  # fmt: skip
    rate = calc.derived_rate(capital, bank)
    peer_calcs = contexts.checked(
        calc.rival_calcs(rival_figs) + calc.rival_market_calcs(rival_figs, rival_prices),
        rival_figs,
        checks["figure_checks"],
    )
    calcs = [asdict(k) for k in [*hist, *at_close, *capital, *peer_calcs]]
    kept = [it for it in items if it["status"] == "kept" and not it.get("incompatible")]
    for it in kept:
        if it["type"] == "figure":
            metric = it["metric"]
            if metric == "diluted_shares":
                it["display"] = f"{it['number'] / 1e6:,.1f} million shares"
            else:
                unit = it["currency"] if it["currency"] else "percent"
                if metric == "diluted_eps":
                    unit = "usd_per_share" if unit == "USD" else unit + "/shares"
                amount = abs(it["number"]) if metric in calc.MAGNITUDES else it["number"]
                it["display"] = calc.fmt(amount, unit.lower() if unit == "USD" else unit)
    if not formula_only:
        _write(run_dir / "data_checks.json", checks)
        _write(run_dir / "claims.json", items)
        if company.get("annual_form") == "20-F":
            _write(run_dir / "company.json", company)
    val = estimate(run_dir, company, figs, hist, calcs, kept, sources, rate, log, record, refresh, formula_only)
    if val is None:
        return False
    if formula_only:
        return True
    contexts.trace(calcs + val["calcs"], figs + rival_figs)
    _write(run_dir / "calcs.json", calcs)
    _write(run_dir / "valuation.json", val)

    log("Step 5: the writer")
    all_calcs = calcs + val["calcs"]
    if refresh and not writer.revise_saved(run_dir, company, kept, all_calcs, val, sources, rivals, log, record):
        log("Saved-draft revision failed")
        return False
    res = None if refresh else writer.write(run_dir, company, kept, all_calcs, val, sources, log, rivals)
    if res:
        record(res)
    if res and not res.ok or not (run_dir / "writer.json").exists():  # never lay out a draft from older evidence
        log("The writer failed. Run the same command again to resume.")
        return False
    _write(run_dir / "claims_for_writer.json", kept)
    log("Step 5b: the checker reads every written sentence")
    if not review(run_dir, company, kept, all_calcs, val, sources, rivals, log, record):
        log("Some sentences were not checked. Run the same command again to resume.")
        return False
    return True


REPAIRABLE = ("checker:", "the passage is not in the source word for word", "the value is not printed in the passage",
              "the table header line is not in the source word for word")  # fmt: skip


REVIEW_VERSION = 2  # verdicts keyed by sentence and, for a table cell, its place in the table


def review_matches(rv: dict[str, Any], draft: dict[str, Any]) -> bool:
    """A finished sentence review of exactly this draft."""
    return bool(
        rv.get("complete") and rv.get("version") == REVIEW_VERSION and rv.get("draft_sha") == draft.get("input_sha")
    )


def review(run_dir: Path, company: dict[str, Any], kept: list[dict[str, Any]], calcs: list[dict[str, Any]],
           val: dict[str, Any], sources: dict[str, dict[str, Any]], rivals: list[dict[str, Any]], log: Any,
           record: Any) -> bool:  # fmt: skip
    """The checker reads each sentence against what it cites; the writer rewrites each marked one once; the
    rewrite is checked by code and by the checker again. Saved as writer_review.json for the layout."""
    draft = _read(run_dir / "writer.json")
    out = run_dir / "writer_review.json"
    old = _read(out, {})
    if review_matches(old, draft):
        return True
    ev = writer.evidence(kept, calcs, sources, val.get("assumptions"))
    clean, _ = writer.check_report(draft, ev, _names(company))  # code checks first
    cache_file = run_dir / "check" / "sentence_verdicts.json"
    cache: dict[str, dict[str, Any]] = _read(cache_file, {})
    assumptions = val.get("assumptions") or {}
    header = f"The report is about {company['name']}. Judge each sentence."
    jobs = writer.review_jobs(clean, kept, calcs, assumptions, sources=sources)
    verify.judge(
        run_dir / "check", jobs, writer.SENTENCE_RULES, header, cache, cache_file, log, record, tag="sentences"
    )
    if any(j["key"] not in cache for j in jobs):
        return False
    verdicts = {j["unit"]: cache[j["key"]] for j in jobs}
    marked = []
    for sec_ in clean["sections"]:
        for _, x, where in writer._units(sec_):
            v = verdicts.get(writer.unit_key(x, where))
            if x.get("cites") and v and v["verdict"] != "supported":
                marked.append({**x, "key": writer.unit_key(x, where), "where": where, "reason": v["reason"]})
    context = writer.task(company, kept, calcs, val, sources, rivals)
    rewrites = writer.rewrite(run_dir, marked, context, log, record)
    place = {m["key"]: m["where"] for m in marked}
    passing = [{**r, "where": place.get(k, "")} for k, r in rewrites.items() if not writer.check_sentence(r, ev)]
    jobs2 = writer.review_jobs({"sections": []}, kept, calcs, assumptions, extra=passing, sources=sources)
    verify.judge(
        run_dir / "check", jobs2, writer.SENTENCE_RULES, header, cache, cache_file, log, record, tag="rewrites"
    )
    if any(j["key"] not in cache for j in jobs2):
        return False
    verdicts.update({j["unit"]: cache[j["key"]] for j in jobs2})
    _write(out, {"draft_sha": draft.get("input_sha"), "version": REVIEW_VERSION, "complete": True,
                 "marked": len(marked), "verdicts": verdicts, "rewrites": rewrites})  # fmt: skip
    log(f"  sentences: {len(jobs)} checked, {len(marked)} marked, {len(rewrites)} rewritten")
    return True


def rival_table(company: dict[str, Any], rivals: list[dict[str, Any]], kept: list[dict[str, Any]],
                calcs: list[dict[str, Any]], figs: list[dict[str, Any]]) -> list[dict[str, Any]]:  # fmt: skip
    """The company and its named rivals on the same measures. Cells hold (text, cites); empty when not found."""
    by_calc = {k["id"]: k for k in calcs}
    ids = {it["id"] for it in kept}

    def calc_cell(cid: str | None) -> dict[str, Any]:
        k = by_calc.get(cid or "")
        return {"text": k["display"], "cites": ["calc:" + k["id"]]} if k else {"text": "", "cites": []}

    def claim_cell(tag: str) -> dict[str, Any]:
        c = next(
            (c for c in kept if c["agent"] == "rivals" and c.get("question", "").casefold() == tag.casefold()), None
        )
        return {"text": c["text"], "cites": [c["id"]]} if c else {"text": "", "cites": []}

    bank = company.get("playbook") == "banks"  # a bank: revenue is net interest plus noninterest income
    margin = "net_margin" if bank else "operating_margin"
    if bank:
        rev = sorted(k["id"].rsplit("_", 1)[1] for k in calcs if k["id"].startswith("total_revenue_2"))
    else:
        rev = sorted(f["period_end"] for f in figs if f["metric"] == "revenue" and f["period_type"] == "fiscal_year")
    last = rev[-1] if rev else ""
    own_rev = next((f for f in figs if f["metric"] == "revenue" and f["period_type"] == "fiscal_year"
                    and f["period_end"] == last), None)  # fmt: skip
    rows = [{"name": company["name"], "basis": {"text": "the company", "cites": []},
             "sells": {"text": "see Business", "cites": []},
             "revenue": calc_cell(f"total_revenue_{last}") if bank
             else {"text": calc.fmt(own_rev["value"], own_rev.get("currency") or "usd"), "cites": [own_rev["id"]]} if own_rev
             else {"text": "", "cites": []},
             "growth": calc_cell(f"revenue_growth_{last}"), "margin": calc_cell(f"{margin}_{last}"),
             "strategy": {"text": "see Business", "cites": []}, "year": last, "pe": calc_cell("price_to_earnings"),
             "margin_kind": "Net margin" if bank else "Operating margin"}]  # fmt: skip
    for r in rivals:
        t = r["ticker"]
        year = max((k["id"].rsplit("_", 1)[1] for k in calcs if k["id"].startswith(f"rival_{t}_revenue_2")), default="")
        label = f" (SEC CIK {t[3:]})" if t.startswith("CIK") else f" ({t})" if t else ""
        row = {"name": r["name"] + label,
               "basis": {"text": r["basis"], "cites": [r["claim"]] if r["claim"] in ids else []},
               "sells": claim_cell(f"sells:{t or r['name']}"), "strategy": claim_cell(f"strategy:{t or r['name']}"),
               "revenue": calc_cell(f"rival_{t}_revenue_{year}" if year else None),
               "growth": calc_cell(f"rival_{t}_revenue_growth_{year}" if year else None),
               "margin": calc_cell(f"rival_{t}_{margin}_{year}" if year else None),
               "pe": calc_cell(f"rival_{t}_price_to_earnings"), "year": year}  # fmt: skip
        if year:
            unit = by_calc[f"rival_{t}_revenue_{year}"].get("unit", "usd")
            own_unit = company.get("reporting_currency") or "USD"
            if len(unit) == 3 and unit.upper() != own_unit:
                row["revenue"]["text"] += f" (not comparable with {own_unit} revenue: reported in {unit.upper()})"
        if row["basis"]["cites"]:  # only a company whose naming as a rival was itself verified
            rows.append(row)
    return rows


def layout(run_dir: Path) -> Path:
    """Lay out the report again from the saved files. No AI call."""
    company = _read(run_dir / "company.json")
    items = _read(run_dir / "claims.json", [])
    kept = _read(run_dir / "claims_for_writer.json", [])
    calcs, val = _read(run_dir / "calcs.json", []), _read(run_dir / "valuation.json", {})
    sources = verify.load_sources(run_dir)
    ev = writer.evidence(kept, calcs + val.get("calcs", []), sources, val.get("assumptions"))
    names = _names(company)
    draft = _read(run_dir / "writer.json")
    rv = _read(run_dir / "writer_review.json", {})
    review_ = rv if review_matches(rv, draft) else None
    if review_ is None and draft.get("sections"):  # never publish prose the checker has not read
        raise RuntimeError("The checker has not read every written sentence of this draft yet. "
                           "Run the same command again (python -m metis_lite TICKER RUN_DIR) to finish.")  # fmt: skip
    clean, dropped = writer.check_report(draft, ev, names, review_)
    _write(run_dir / "writer_checked.json", {"report": clean, "dropped": dropped})
    by_id = {k["id"]: k for k in kept}
    for it in items:  # keep the code-made display form used by the writer
        if it["id"] in by_id:
            it.update({"display": by_id[it["id"]].get("display", "")})
    figs = own_figures(items)
    playbook = company.get("playbook")
    specs = [*research.SPECS, research.RIVALS]
    questions = [q for s in research.SPECS for q in research.questions_for(s, playbook)]
    have = {f["metric"] for f in figs}
    key = KEY_METRICS["banks" if playbook == "banks" else "general"]
    missing = [f"a verified figure for {calc.METRICS[m].lower()}" for m in key if m not in have]
    agent_out = {s.name: _read(run_dir / "agents" / f"{s.name}.json", {}) for s in specs}
    missing += [f"the {s.title.lower()} research (the agent failed)" for s in specs if agent_out[s.name].get("failed")]
    if val.get("problems"):
        missing.append("the valuation range (" + "; ".join(val["problems"]) + ")")
    rivals = _read(run_dir / "rivals.json", [])
    table = rival_table(company, rivals, kept, calcs, figs)
    if len(table) < 5:
        missing.append(f"a comparison table of at least five rows: the research named {len(rivals)} rival(s) and "
                       f"{len(table) - 1} had evidence that passed the checks"
                       + (" (no named rival was found in the annual report, the proxy statement or other filings)"
                          if not rivals else ""))  # fmt: skip
    state = _read(run_dir / "state.json", {"wall_seconds": 0.0})
    html = report.build({
        "company": company, "report": clean, "claims": items, "calcs": calcs, "valuation": val,
        "figures": figs, "sources": sources, "writer_dropped": dropped, "rival_table": table,
        "price": _read(run_dir / "price.json", {"error": "no price was fetched"}), "review": review_,
        "usage": _read(run_dir / "usage.json", []), "wall_minutes": state["wall_seconds"] / 60,
        "data_checks": _read(run_dir / "data_checks.json", {}),
        "questions": questions, "question_count": len(questions), "missing": missing,
        "claude_version": company.get("claude_version", ""), "codex_version": company.get("codex_version", ""),
    })  # fmt: skip
    out = run_dir / f"{company['ticker']}-report.html"
    out.write_text(html, encoding="utf-8")
    results = acceptance(clean, items, ev, val, sources, html, calcs + val.get("calcs", []), table, review_ is not None)
    _write(run_dir / "acceptance.json", results)
    return out


def traces_to_evidence(ev: dict[str, Any], calcs: list[dict[str, Any]]) -> bool:
    """Every calculation's inputs lead, through other calculations, to kept evidence."""
    inputs = {"calc:" + k["id"]: k["inputs"] for k in calcs}

    def ok(i: str, seen: frozenset[str]) -> bool:
        if i in seen:
            return False
        if i in inputs:
            return all(ok(j, seen | {i}) for j in inputs[i])
        return i in ev and not i.startswith(("calc:", "assumption:"))

    return all(ok(i, frozenset()) for i in inputs)


def acceptance(report_: dict[str, Any], items: list[dict[str, Any]], ev: dict[str, Any], val: dict[str, Any],
               sources: dict[str, dict[str, Any]], html: str,
               calcs: list[dict[str, Any]] | None = None, table: list[dict[str, Any]] | None = None,
               reviewed: bool = False) -> dict[str, bool]:  # fmt: skip
    """The checks a finished report must pass. Recomputed from the saved files on every layout."""
    keys = {s["key"] for s in report_["sections"] if s["paragraphs"]}
    sentences = [x for s in report_["sections"] for p in [*s["paragraphs"], s.get("meaning", {"sentences": []})]
                 for x in p["sentences"]]  # fmt: skip
    kept = [it for it in items if it["status"] == "kept"]
    pages = verify.page_groups(sources)
    web_words: dict[str, int] = {}
    for it in {(pages.get(it["source"], it["source"]), normalize(it["passage"])): it for it in kept
               if it.get("source_kind") != "sec"}.values():  # fmt: skip
        page = pages.get(it["source"], it["source"])
        web_words[page] = web_words.get(page, 0) + word_count(it["passage"])
    return {
        "every section is present": keys >= {k for k, _ in writer.SECTIONS},
        "every sentence cites kept evidence": all(x["cites"] and all(c in ev for c in x["cites"]) for x in sentences),
        "every calculation traces back to kept evidence": traces_to_evidence(ev, calcs or []),
        "every kept claim passed the passage check and the checker": all(
            it.get("checker") not in (None, "none") for it in kept
        ),  # fmt: skip
        "at most 40 words quoted from any non-SEC source": all(v <= verify.WEB_WORD_CAP for v in web_words.values()),
        "the company and at least four named rivals side by side": len(table or []) >= 5,
        "every section ends with a What this means paragraph": all(
            s.get("meaning", {}).get("sentences") for s in report_["sections"]
        ),
        "every written sentence was read by the checker against what it cites": reviewed,
        **(
            {
                "research-only valuation explains the limitation": bool(val["research_only"])
                and not val.get("scenarios")
                and val["research_only"] in html
            }
            if val.get("research_only")
            else {"valuation range computed in three scenarios": len(val.get("scenarios", {})) == 3}
        ),
        "counts, checker and notice shown": "claims kept of" in html
        and "Checker:" in html
        and "Not investment advice" in html,  # fmt: skip
    }


def print_acceptance(run_dir: Path) -> int:
    results: dict[str, bool] = _read(run_dir / "acceptance.json", {})
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if results and all(results.values()) else 2
