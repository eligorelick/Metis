"""Verify report evidence and commit the HTML and acceptance state."""

from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path

from . import binding, market_metrics, reader, report, research, scorecard_evidence, valuation, verify, writer
from . import figures as filing_figures
from .figures import Row
from .filing_types import archive_cik
from .reference_data import FILING_REFERENCE, REPORT_LABELS, company_playbook
from .report_inputs import distinct_rivals, named_rivals
from .report_inputs import read as _read
from .source_records import SourceIndex
from .storage import write_bytes
from .structured import METHOD
from .text import company_name, normalize, passage_found, word_count
from .verify import write_json as _write

# Bank loan bases vary. Regulation S-X Article 7 insurers report equity and cash instead of operating
# income and classified debt. The coverage test uses the primary statements for each filing type.
KEY_METRICS: dict[str, list[str]] = FILING_REFERENCE["key_metrics"]


def rival_table(company: Row, rivals: list[Row], kept: list[Row], calcs: list[Row], figs: list[Row]) -> list[Row]:
    """The company and its named rivals on the same measures. Cells hold (text, cites); empty when not found."""
    by_calc = {k["id"]: k for k in calcs}

    def calc_cell(cid: str, missing: str = "") -> Row:
        """Render a rival table cell from a bound calculation ID, with any note its label calls for."""
        if not (k := by_calc.get(cid)):
            return {"text": missing, "cites": []}
        notes = [note for sign, note in REPORT_LABELS["rival_notes"].items() if sign in k.get("label", "")]
        return {"text": k["display"], "cites": ["calc:" + k["id"]], "notes": notes}

    bank = research.bank_method(company)  # a bank: revenue is net interest plus noninterest income
    margin = "net_margin" if bank else "operating_margin"
    annual = filing_figures._series(figs, "revenue", "fiscal_year")
    periods = (k.rsplit("_", 1)[1] for k in by_calc if k.startswith("total_revenue_2"))
    last = max(periods, default="") if bank else valuation.fiscal_anchor(figs, False)
    own_rev = annual.get(last)
    rows = [{"name": company_name(company), "basis": {"text": "the company", "cites": []},
             "revenue": calc_cell(f"total_revenue_{last}") if bank or not own_rev
             else {"text": filing_figures.fmt(own_rev["value"], own_rev.get("currency") or "usd"), "cites": [own_rev["id"]]},
             "growth": calc_cell(f"revenue_growth_{last}"), "margin": calc_cell(f"{margin}_{last}"), "year": last,
             "pe": calc_cell("price_to_earnings", "—"),
             "margin_kind": "Net margin" if bank else "Operating margin"}]  # fmt: skip
    for r in named_rivals(company, rivals, kept):
        t, year = r["ticker"], (r.get("report") or {}).get("period", "")
        measures = {"revenue": "revenue", "growth": "revenue_growth", "margin": margin}
        label = f" (SEC CIK {t[3:]})" if t.startswith("CIK") else f" ({t})" if t else ""
        row = {"name": r["name"] + label,
               "basis": {"text": r["basis"], "cites": [r["claim"]]},
               **{key: calc_cell(f"rival_{t}_{part}_{year}") for key, part in measures.items()},
               "pe": calc_cell(f"rival_{t}_price_to_earnings", "—"), "year": year}  # fmt: skip
        told = {"whole group": r.get("group"), "bank rival": not bank and research.bank_method(r.get("report") or {})}
        said = [REPORT_LABELS["rival_notes"][sign] for sign, applies in told.items() if applies]
        row["revenue"]["notes"] = row["revenue"].get("notes", []) + said
        if row["revenue"]["cites"]:
            unit = by_calc[f"rival_{t}_revenue_{year}"].get("unit", "usd")
            own_unit = company.get("reporting_currency") or (own_rev or {}).get("currency")
            if own_unit and len(unit) == 3 and unit.upper() != own_unit:
                row["revenue"]["text"] += f" (not comparable with {own_unit} revenue: reported in {unit.upper()})"
        rows.append(row)
    return rows


def left_out(run_dir: Path, company: Row, rivals: list[Row], table: list[Row]) -> list[tuple[str, str]]:
    """The named rivals the table does not show, each with the key of its reason in the report labels."""
    kept, shown = ({c for r in rows[1:] for c in r["basis"]["cites"]} for rows in (table, report.shown_rivals(table)))
    named = [*named_rivals(company, rivals, [{"id": c} for c in kept]), *rivals]  # a kept claim speaks for its company
    crowded = {c["id"] for c in _read(run_dir / "claims.json", []) if c.get("reason") == verify.OVER_LIMIT}
    out = []
    for r in distinct_rivals(company, named):
        if r["claim"] not in shown:
            refused = "words" if r["claim"] in crowded else "claim"
            why = refused if r["claim"] not in kept else r.get("no_report", "figures")
            out.append((f"{r['name']} ({r['owner']})" if why == "ticker" else r["name"], why))
    return out + [(name, "limit") for name in _read(run_dir / LEFT_OUT, [])]


LEFT_OUT = "rivals_left_out.json"  # named companies over the limit, found before their claims were checked
PUBLICATION = "publication.json"
# 6 added filing reader replay, 7 the published HTML digest, 8 one date for a valuation's inputs, 9 new grade evidence.
VERSION = 9
COVERAGE = REPORT_LABELS["coverage_reasons"]
_REASONS = REPORT_LABELS["replay_reasons"] | COVERAGE


def partial_reason(missing: object, valuation: Row | None = None) -> str:
    """Summarize one failed check. Use only known input names from the saved model."""
    key = next((k for k in _REASONS if isinstance(missing, list) and k in missing), "")
    reason = _REASONS.get(key, "Some required evidence is missing.")
    val = valuation or {}
    problems = val.get("problems")
    if key == "valuation range computed in three scenarios" and isinstance(problems, list):
        if "base" in val.get("scenarios", {}):  # the value is shown, and only an outer case is missing
            return " ".join(val.get("case_problems", {}).values()) or reason
        for driver in REPORT_LABELS["driver_requirements"]:
            name = driver.replace("_", " ")
            if any(isinstance(p, str) and re.match(rf"[^,.]* the {name}[,.]", p) for p in problems):
                label = name.replace("per added sales", "per dollar of added sales")
                return f"{reason} Métis could not establish the {label}."
    return reason


def publication(run_dir: Path, *, body: bytes | None = None, listing: bool = False) -> tuple[str, Path | None]:
    """Verify the saved output and its evidence. A listing skips the replay of the reading, which takes seconds."""
    try:
        state = _read(run_dir / PUBLICATION, {})
        status = state["state"]
        if status == "failed":
            return "failed", None
        if status not in ("verified", "partial") or state.get("version") not in range(2, VERSION + 1):
            return "pending", None
        out = next((p for p in run_dir.glob("*-report.html") if p.name == state["file"]), None)
        if out and _published_files_match(run_dir, out, state, body):
            if state["version"] >= 6 and state.get("reader_ids"):
                saved = _read(run_dir / "claims.json")
                if sorted(c["id"] for c in saved if c.get("reader_verification")) != state["reader_ids"]:
                    return "pending", None
                company = _read(run_dir / "company.json")
                if company.get("statement_method") == METHOD and not listing:
                    reader.publication_sources(run_dir, company, saved, verify.load_sources(run_dir))
                elif not reader.matches_sealed(run_dir, saved):
                    return "pending", None
            return status, out
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "pending", None


def _published_files_match(run_dir: Path, html: Path, state: Row, body: bytes | None) -> bool:
    results = _read(run_dir / "acceptance.json")
    return bool(
        (html.stat().st_size if body is None else len(body)) == state["size"]
        and (state["version"] < 7 or sha256(html.read_bytes() if body is None else body).hexdigest() == state["sha256"])
        and isinstance(results, dict)
        and results
        and (state["state"] == "partial" or all(results.values()))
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
    company: Row, calcs: list[Row], val: Row, facts: Row, historical: Row, limitation: str
) -> tuple[list[Row], Row]:
    market_facts = market_metrics.market_authorities(val, company)
    # The caller discarded the saved model if its independent rebuild disagreed.
    usable = binding.calc_authorities(calcs + val.get("calcs", []), {**facts, **market_facts})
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
    run_dir: Path, company: Row, sources: SourceIndex, figs: list[Row], val: Row, comparable_rows: int
) -> tuple[list[str], bool]:
    annual = scorecard_evidence.latest_fiscal_year(company, dict(sources), figs)
    have = {
        f["metric"]
        for f in figs
        if f["period_end"] == annual and f["period_type"] in ("fiscal_year", "balance_sheet_date")
    }
    key = KEY_METRICS.get(company_playbook(company) or "", KEY_METRICS["general"])
    missing = [f"a verified figure for {filing_figures.METRICS[m].lower()}" for m in key if m not in have]
    for spec in (*research.SPECS, research.RIVALS):
        if _read(run_dir / "agents" / f"{spec.name}.json", {}).get("failed"):
            missing.append(f"the {spec.title.lower()} research (the agent failed)")
    if val.get("problems"):
        missing.append(("the valuation letter (" if val.get("scenarios") else "the valuation range (") + "; ".join((p if p.startswith("Métis") or not p[1:2].islower() else p[:1].lower() + p[1:]).rstrip(".") for p in val["problems"]) + ")")  # fmt: skip
    if comparable_rows < 5:
        missing.append("a comparison table of at least five rows")
    return missing, set(key) <= have


def _issuer_matches(run: Row, ev: Row, html: str) -> bool:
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
        rival = source.get("rival") or claim.get("company")  # any agent may cite a rival's own filing about it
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
    title, _, meta = html.partition('<p class="meta">')
    named = f"<h1>{report.esc(company_name(company))}</h1>" in title
    return named and meta.partition("</p>")[0].endswith(fiscal_label)


def _publish_report(
    run_dir: Path, data: Row, items: list[Row], ev: Row, score_matches: bool, model_matches: bool, has_key_metrics: bool
) -> Path:
    data["errata"] = _read(run_dir / "report_errata.json", [])
    html = report.build({**data, "integrity": "verified"})
    results = acceptance(data, items, ev, html)
    failed = [name for name, ok in results.items() if not ok and name not in COVERAGE]
    results["saved scorecard matches report evidence"] = score_matches and report.presentation.grades_present(
        data["scorecard"], html
    )
    results["saved model matches report evidence"] = model_matches
    results["every key metric has typed filing evidence"] = has_key_metrics
    _write(run_dir / "acceptance.json", results)
    missing = sorted(k for k, ok in results.items() if not ok)
    status = "partial" if missing or data["missing"] else "verified"
    if status == "partial":
        reason = partial_reason(missing, data.get("valuation"))
        html = report.build({**data, "integrity": status, "partial_reason": reason})
    if not _issuer_matches(data, ev, html):
        failed.append("The report contains a name, fiscal year-end or evidence from another issuer.")
    if failed:
        _write(run_dir / PUBLICATION, {"state": "failed", "failed": failed})
        raise RuntimeError("Report integrity checks failed: " + "; ".join(failed))
    out = run_dir / f"{data['company']['ticker']}-report.html"
    payload = html.encode("utf8")
    reader_ids = sorted(item["id"] for item in items if item.get("reader_verification"))
    write_bytes(out, payload)
    receipt = dict(version=VERSION, state=status, file=out.name, size=len(payload), sha256=sha256(payload).hexdigest())
    _write(run_dir / PUBLICATION, {**receipt, "missing_checks": missing, "reader_ids": reader_ids})
    return out


def traces_to_evidence(ev: Row, calcs: list[Row]) -> bool:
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


def acceptance(run: Row, items: list[Row], ev: Row, html: str) -> dict[str, bool]:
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
    passages = {
        (pages.get(it["source"]) or it["source"], normalize(it["passage"])): it["passage"]
        for it in kept
        if verify.capped(sources.get(it["source"], {}))
    }
    for (page, _), passage in passages.items():
        web_words[page] = web_words.get(page, 0) + word_count(passage)
    valued = {"valuation range computed in three scenarios": len(val.get("scenarios", {})) == 3}
    if limitation := val.get("research_only"):
        explained = not val.get("scenarios") and report.esc(limitation) in html.partition("<script")[0]
        valued = {"research-only valuation explains the limitation": explained}
    return {
        "every section is present": keys & shown == required,
        "every sentence cites kept evidence": all(x["cites"] and all(c in ev for c in x["cites"]) for x, _ in units),
        "every calculation traces back to kept evidence": traces_to_evidence(ev, calcs),
        "every kept claim passed the passage check and the checker": all(
            it.get("checker") not in (None, "none")
            and passage_found(
                it["passage"], sources.get(it["source"], {}).get("content", ""), figure=it.get("type") == "figure"
            )
            for it in kept
        ),  # fmt: skip
        "at most 40 words quoted from any web page outside SEC and U.S. government sites": all(
            v <= verify.WEB_WORD_CAP for v in web_words.values()
        ),
        "the company and at least four verified named rivals": len(report.shown_rivals(run["rival_table"])) >= 5,
        "every section ends with a What this means paragraph": endings >= required,
        "every written sentence was read by the checker against what it cites": all(
            verdicts.get(writer.unit_key(x, where), {}).get("verdict") == "supported" for x, where in units
        ),
        **valued,
        "counts, checker and notice shown": all(
            text in html for text in ("claims checked", "Checker:", "Not investment advice")
        ),
    }


def print_acceptance(run_dir: Path) -> int:
    """Print the run's saved acceptance checks and return a command exit code."""
    status, _ = publication(run_dir)
    label = {"verified": "Final", "partial": "Partial", "failed": "Failed"}.get(status, "Pending")
    print(f"Report integrity: {label}")
    for name, ok in _read(run_dir / "acceptance.json", {}).items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if status == "verified" else 2
