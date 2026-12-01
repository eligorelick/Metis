"""Verify report evidence and commit the HTML and acceptance state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import binding, market_metrics, reader, report, research, scenario_model, scorecard_evidence, verify, writer
from . import figures as filing_figures
from .filing_types import archive_cik
from .report_inputs import read as _read
from .source_records import SourceIndex
from .text import company_name, normalize, word_count
from .verify import write_json as _write

KEY_METRICS = {"general": ["revenue", "operating_income", "net_income", "diluted_eps", "operating_cash_flow",
                           "cash_and_equivalents", "long_term_debt", "diluted_shares"],
               "banks": ["net_interest_income", "noninterest_income", "noninterest_expense", "net_income",
                         "total_loans", "total_deposits", "total_equity", "diluted_shares"]}  # fmt: skip


def rival_table(company: dict[str, Any], rivals: list[dict[str, Any]], kept: list[dict[str, Any]],
                calcs: list[dict[str, Any]], figs: list[dict[str, Any]]) -> list[dict[str, Any]]:  # fmt: skip
    """The company and its named rivals on the same measures. Cells hold (text, cites); empty when not found."""
    by_calc = {k["id"]: k for k in calcs}
    ids = {it["id"] for it in kept}

    def calc_cell(cid: str | None, missing: str = "") -> dict[str, Any]:
        """Render a rival table cell from a bound calculation ID."""
        k = by_calc.get(cid or "")
        return {"text": k["display"], "cites": ["calc:" + k["id"]]} if k else {"text": missing, "cites": []}

    def claim_cell(*tags: str) -> dict[str, Any]:
        """Render a rival table cell from the first matching claim tag."""
        questions = {tag.casefold() for tag in tags}
        c = next((c for c in kept if c["agent"] == "rivals" and c.get("question", "").casefold() in questions), None)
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
             else {"text": filing_figures.fmt(own_rev["value"], own_rev.get("currency") or "usd"), "cites": [own_rev["id"]]} if own_rev
             else {"text": "", "cites": []},
             "growth": calc_cell(f"revenue_growth_{last}"), "margin": calc_cell(f"{margin}_{last}"),
             "strategy": {"text": "see Business", "cites": []}, "year": last, "pe": calc_cell("price_to_earnings", "—"),
             "margin_kind": "Net margin" if bank else "Operating margin"}]  # fmt: skip
    for r in rivals:
        t = r["ticker"]
        year = (r.get("report") or {}).get("period", "")
        label = f" (SEC CIK {t[3:]})" if t.startswith("CIK") else f" ({t})" if t else ""
        row = {"name": r["name"] + label,
               "basis": {"text": r["basis"], "cites": [r["claim"]] if r["claim"] in ids else []},
               "sells": claim_cell(f"sells:{t or r['name']}", f"sells:{r['name']}"), "strategy": claim_cell(f"strategy:{t or r['name']}"),
               "revenue": calc_cell(f"rival_{t}_revenue_{year}" if year else None),
               "growth": calc_cell(f"rival_{t}_revenue_growth_{year}" if year else None),
               "margin": calc_cell(f"rival_{t}_{margin}_{year}" if year else None),
               "pe": calc_cell(f"rival_{t}_price_to_earnings", "—"), "year": year}  # fmt: skip
        if row["revenue"]["cites"]:
            unit = by_calc[f"rival_{t}_revenue_{year}"].get("unit", "usd")
            own_unit = company.get("reporting_currency") or (own_rev or {}).get("currency")
            if own_unit and len(unit) == 3 and unit.upper() != own_unit:
                row["revenue"]["text"] += f" (not comparable with {own_unit} revenue: reported in {unit.upper()})"
        if row["basis"]["cites"]:  # only a company whose naming as a rival was itself verified
            rows.append(row)
    return rows


PUBLICATION = "publication.json"


def publication(run_dir: Path) -> tuple[str, Path | None]:
    """Return the publication state after checking the current output and its evidence."""
    try:
        state = _read(run_dir / PUBLICATION, {})
        status = state["state"]
        if status == "failed":
            return "failed", None
        if status not in ("verified", "partial") or state.get("version") != 2:
            return "pending", None
        out = next((p for p in run_dir.glob("*-report.html") if p.name == state["file"]), None)
        if out and _published_files_match(run_dir, out, state):
            if state.get("reader_ids"):
                saved = _read(run_dir / "claims.json")
                if sorted(c["id"] for c in saved if c.get("reader_verification")) != state["reader_ids"]:
                    return "pending", None
                reader.publication_sources(
                    run_dir, _read(run_dir / "company.json"), saved, verify.load_sources(run_dir)
                )
            return status, out
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "pending", None


def _published_files_match(run_dir: Path, html: Path, state: dict[str, Any]) -> bool:
    results = _read(run_dir / "acceptance.json")
    return bool(
        html.stat().st_size == state["size"]
        and isinstance(results, dict)
        and results
        and all(type(ok) is bool for ok in results.values())
        and sorted(k for k, ok in results.items() if not ok) == state["missing_checks"]
    )


def invalidate_publication(run_dir: Path) -> None:
    """Hide the published output before changing inputs, even when unlinking is interrupted."""
    _write(run_dir / PUBLICATION, {"state": "pending"})
    for old in run_dir.glob("*-report.html"):
        old.unlink(missing_ok=True)
    (run_dir / "acceptance.json").unlink(missing_ok=True)


def _bind_layout_evidence(
    company: dict[str, Any],
    calcs: list[dict[str, Any]],
    val: dict[str, Any],
    facts: dict[str, Any],
    historical: dict[str, Any],
    limitation: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    all_calcs = calcs + val.get("calcs", [])
    market_facts = market_metrics.market_authorities(val, company)
    # The caller discarded the saved model if its independent rebuild disagreed.
    bridge_facts = scenario_model.bridge_authorities(val)
    usable = binding.calc_authorities(all_calcs, {**facts, **market_facts, **bridge_facts})
    calcs = [k for k in calcs if "calc:" + k["id"] in usable and "calc:" + k["id"] in historical]
    if limitation:
        val = {"method": "Research only", "research_only": limitation, "calcs": [], "assumptions": {}, "scenarios": {}}
        calcs = [row for row in calcs if not row["id"].startswith(("implied_", "value_per_share_"))]
    if any(
        usable.get(f"calc:value_per_share_{case}", {}).get("value") != outcome["per_share"]
        for case, outcome in val.get("scenarios", {}).items()
    ):
        val = {
            "schema_version": val.get("schema_version"),
            "calcs": [],
            "assumptions": {},
            "problems": ["the valuation has inputs without typed evidence"],
        }
    else:
        val = {**val, "calcs": [k for k in val.get("calcs", []) if "calc:" + k["id"] in usable]}
    return calcs, val


def _layout_coverage(
    run_dir: Path,
    company: dict[str, Any],
    sources: SourceIndex,
    figs: list[dict[str, Any]],
    val: dict[str, Any],
    named_rivals: int,
    comparable_rows: int,
) -> tuple[list[str], bool]:
    playbook = company.get("playbook")
    annual = scorecard_evidence.latest_fiscal_year(company, dict(sources), figs)
    have = {
        f["metric"]
        for f in figs
        if f["period_end"] == annual and f["period_type"] in ("fiscal_year", "balance_sheet_date")
    }
    key = KEY_METRICS["banks" if playbook == "banks" else "general"]
    missing = [f"a verified figure for {filing_figures.METRICS[m].lower()}" for m in key if m not in have]
    for spec in (*research.SPECS, research.RIVALS):
        if _read(run_dir / "agents" / f"{spec.name}.json", {}).get("failed"):
            missing.append(f"the {spec.title.lower()} research (the agent failed)")
    if val.get("problems"):
        missing.append(("the valuation letter (" if val.get("scenarios") else "the valuation range (") + "; ".join((p[:1].lower() + p[1:] if p[1:2].islower() else p).rstrip(".") for p in val["problems"]) + ")")  # fmt: skip
    if comparable_rows < 5:
        missing.append(
            f"a comparison table of at least five rows: the research named {named_rivals} rival(s) and "
            f"{comparable_rows - 1} had evidence that passed the checks"
            + (
                " (no named rival was found in the annual report, the proxy statement or other filings)"
                if not named_rivals
                else ""
            )
        )
    return missing, set(key) <= have


def _issuer_matches(run: dict[str, Any], ev: dict[str, Any], html: str) -> bool:
    company = run["company"]
    own = filing_figures.cik(company.get("cik"))
    sources = run["sources"]
    peers = {r["ticker"]: filing_figures.cik((r.get("report") or {}).get("cik")) for r in run.get("rivals", [])}
    for key, record in ev.items():
        claim = record.get("claim", {})
        source_id = claim.get("source", "")
        source = sources.get(source_id, {})
        authority = record.get("atom") or claim.get("authority") or record
        issuer = archive_cik(source.get("url", ""))
        rival = source.get("rival") if claim.get("agent") == "rivals" else claim.get("company")
        expected = peers.get(rival, "") if rival else own
        if key.startswith(("calc:rival_", "market:peer_")):
            expected = peers.get(key.split("_")[1], "")
        if source_id.startswith("sources/web/") and not claim.get("authority"):
            # Contextual web citations retain their own public source label.
            expected = issuer or own
        identities = (source.get("cik"), issuer, authority.get("lineage", authority).get("cik"), claim.get("issuer"))
        if own and any(filing_figures.cik(value) != expected for value in identities if value):
            return False
    fiscal_label = report.esc(report.fiscal_year_label(company, sources, run["figures"]))
    header = html.partition('<p class="meta">')
    names = (company_name(company), company["name"])  # a report laid out before display names shows the SEC name
    return any(f"<h1>{report.esc(n)}</h1>" in header[0] for n in names) and header[2].partition("</p>")[0].endswith(
        fiscal_label
    )


def _publish_report(
    run_dir: Path,
    report_data: dict[str, Any],
    items: list[dict[str, Any]],
    ev: dict[str, Any],
    score_matches: bool,
    model_matches: bool,
    has_key_metrics: bool,
) -> Path:
    report_data["errata"] = _read(run_dir / "report_errata.json", [])
    html = report.build({**report_data, "integrity": "verified"})
    results = acceptance(report_data, items, ev, html)
    coverage = {
        "every section is present",
        "the company and at least four named rivals side by side",
        "every section ends with a What this means paragraph",
        "valuation range computed in three scenarios",
    }
    failed = [name for name, ok in results.items() if not ok and name not in coverage]
    results["saved scorecard matches report evidence"] = score_matches and report.presentation.grades_present(
        report_data["scorecard"], html
    )
    results["saved model matches report evidence"] = model_matches
    results["every key metric has typed filing evidence"] = has_key_metrics
    _write(run_dir / "acceptance.json", results)
    status = "verified" if all(results.values()) and not report_data["missing"] else "partial"
    if status == "partial":
        html = report.build({**report_data, "integrity": status})
    if not _issuer_matches(report_data, ev, html):
        failed.append("The report contains a name, fiscal year-end or evidence from another issuer.")
    if failed:
        _write(run_dir / PUBLICATION, {"state": "failed", "failed": failed})
        raise RuntimeError("Report integrity checks failed: " + "; ".join(failed))
    company = report_data["company"]
    out = run_dir / f"{company['ticker']}-report.html"
    payload = html.encode("utf8")
    staged = out.with_suffix(".html.tmp")
    reader_ids = sorted(item["id"] for item in items if item.get("reader_verification"))
    staged.write_bytes(payload)
    staged.replace(out)
    _write(
        run_dir / PUBLICATION,
        {
            "version": 2,
            "state": status,
            "file": out.name,
            "size": len(payload),
            "missing_checks": sorted(k for k, ok in results.items() if not ok),
            "reader_ids": reader_ids,
        },
    )
    return out


def traces_to_evidence(ev: dict[str, Any], calcs: list[dict[str, Any]]) -> bool:
    """Every calculation's inputs lead, through other calculations, to kept evidence."""
    inputs = {"calc:" + k["id"]: k["inputs"] for k in calcs}

    def ok(i: str, seen: frozenset[str]) -> bool:
        """Check whether an evidence ID traces to a source without a dependency cycle."""
        if i in seen:
            return False
        if i in inputs:
            return bool(inputs[i]) and all(ok(j, seen | {i}) for j in inputs[i])
        return i in ev and not i.startswith(("calc:", "assumption:"))

    return all(ok(i, frozenset()) for i in inputs)


def acceptance(run: dict[str, Any], items: list[dict[str, Any]], ev: dict[str, Any], html: str) -> dict[str, bool]:
    """The checks a finished report must pass. Recomputed from the saved files on every layout."""
    sections, sources, val = run["report"]["sections"], run["sources"], run["valuation"]
    calcs = run["calcs"] + val.get("calcs", [])
    required = {key for key, _ in writer.SECTIONS}
    shown = {key for key in required if f"<h2 id='{key}'>" in html}
    keys = {s["key"] for s in sections if any(p["sentences"] for p in s["paragraphs"])}
    endings = {s["key"] for s in sections if s.get("meaning", {}).get("sentences")}
    units = [(x, where) for sec in sections for _, x, where in writer._units(sec)]
    verdicts = (run["review"] or {}).get("verdicts", {})
    kept = [it for it in items if it["status"] == "kept"]
    pages = verify.page_groups(sources)
    web_words: dict[str, int] = {}
    for it in {(pages.get(it["source"], it["source"]), normalize(it["passage"])): it for it in kept
               if it.get("source_kind") != "sec"}.values():  # fmt: skip
        page = pages.get(it["source"], it["source"])
        web_words[page] = web_words.get(page, 0) + word_count(it["passage"])
    return {
        "every section is present": keys & shown == required,
        "every sentence cites kept evidence": all(x["cites"] and all(c in ev for c in x["cites"]) for x, _ in units),
        "every calculation traces back to kept evidence": traces_to_evidence(ev, calcs),
        "every kept claim passed the passage check and the checker": all(
            it.get("checker") not in (None, "none")
            and bool(normalize(it["passage"]))
            and normalize(it["passage"]) in normalize(sources.get(it["source"], {}).get("content", ""))
            for it in kept
        ),  # fmt: skip
        "at most 40 words quoted from any non-SEC source": all(v <= verify.WEB_WORD_CAP for v in web_words.values()),
        "the company and at least four named rivals side by side": len(run["rival_table"]) >= 5,
        "every section ends with a What this means paragraph": endings >= required,
        "every written sentence was read by the checker against what it cites": all(
            verdicts.get(writer.unit_key(x, where), {}).get("verdict") == "supported" for x, where in units
        ),
        **(
            {
                "research-only valuation explains the limitation": bool(val["research_only"])
                and not val.get("scenarios")
                and report.esc(val["research_only"]) in html
            }
            if val.get("research_only")
            else {"valuation range computed in three scenarios": len(val.get("scenarios", {})) == 3}
        ),
        "counts, checker and notice shown": "claims kept of" in html
        and "Checker:" in html
        and "Not investment advice" in html,  # fmt: skip
    }


def print_acceptance(run_dir: Path) -> int:
    """Print the run's saved acceptance checks and return a command exit code."""
    status, _ = publication(run_dir)
    label = {"verified": "Final", "partial": "Partial", "failed": "Failed"}.get(status, "Pending")
    print(f"Report integrity: {label}")
    for name, ok in _read(run_dir / "acceptance.json", {}).items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if status == "verified" else 2
