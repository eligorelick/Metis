"""Synthetic report integrity regressions. No provider calls or network fixtures."""

import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from test_pipeline import make_run

from metis_lite import binding, pipeline, publication, verify, writer, writer_review
from metis_lite.reference_data import REPORT_LABELS


@pytest.mark.parametrize("record", [None, [], {"id": "web", "url": 3}, {"url": "https://example.org"}])
def test_malformed_web_source_is_rejected_before_replay(tmp_path: Path, record) -> None:
    web = tmp_path / "sources" / "web"
    web.mkdir(parents=True)
    (web.parent / "sec_index.json").write_text("[]", encoding="utf8")
    (web / "source.json").write_text(json.dumps(record), encoding="utf8")
    with pytest.raises(ValueError, match="web source"):
        verify.load_sources(tmp_path)


def test_structured_source_establishes_metric_and_units() -> None:
    source = "sources/sec/structured-data.txt"
    basis = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
    passage = (
        f"Cash from operations | {basis} | fiscal year ended 2026-08-30 (2025-09-01 to 2026-08-30) | "
        "15,817 | US dollars, in millions | 10-K filed 2026-10-07 0000909832-26-000093"
    )
    sources = {source: {"kind": "sec", "structured": True, "cik": "909832", "content": passage}}
    authority = dict(
        cik="909832",
        metric="operating_cash_flow",
        basis=basis,
        start="2025-09-01",
        end="2026-08-30",
        filed="2026-10-07",
        accession="0000909832-26-000093",
        currency="USD",
        unit="USD",
        scale="millions",
        value=15_817_000_000,
        source=source,
        passage=passage,
    )
    fact = dict(
        id="cashflow",
        type="figure",
        status="kept",
        metric=authority["metric"],
        definition=basis,
        period_type="fiscal_year",
        period_start=authority["start"],
        period_end=authority["end"],
        currency="USD",
        unit="USD",
        number=authority["value"],
        source=source,
        passage=passage,
        authority=authority,
    )
    assert "cashflow" in binding.authorities([fact], sources)
    # A second ID or a free-form formula cannot turn a different amount into a filed observation.
    triple = {**authority, "value": 3 * authority["value"], "formula": "three times the value", "inputs": ["cashflow"]}
    unsupported = {**fact, "id": "triple", "number": triple["value"], "authority": triple}
    assert set(binding.authorities([fact, unsupported], sources)) == {"cashflow"}
    assert not binding.authorities([fact, {**unsupported, "id": "cashflow"}], sources)
    for wrong in ({"metric": "net_income"}, {"currency": "EUR", "unit": "EUR"}):
        changed = {**fact, **wrong, "authority": {**authority, **wrong}}
        assert not binding.authorities([changed], sources)


def saved_run(tmp_path: Path) -> Path:
    run = make_run(tmp_path)
    pipeline._write(
        run / "company.json",
        {
            "name": "Example Co",
            "ticker": "EXM",
            "cik": 1,
            "as_of": "2026-11-17",
            "sic_description": "Widgets",
            "fiscal_year_end": "1231",
            "playbook": None,
        },
    )
    pipeline._write(run / "writer.json", {"input_sha": "same-input", "sections": []})
    return run


def test_interrupted_acceptance_leaves_no_final(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = saved_run(tmp_path)

    def interrupt(*args: object) -> None:
        assert not (run / "EXM-report.html").exists()
        raise InterruptedError

    from metis_lite import publication

    monkeypatch.setattr(publication, "acceptance", interrupt)
    with pytest.raises(InterruptedError):
        pipeline.layout(run)
    assert not (run / "EXM-report.html").exists()


def _filed_income_rows():
    source = "sources/sec/10-K_item-8.txt"
    claims = []
    for metric, label, value, old in (
        ("revenue", "Total revenue", 1200, 1000),
        ("operating_income", "Operating income", 300, 240),
    ):
        passage = f"{label} | {value:,} | {old:,}"
        authority = dict(
            cik="1",
            metric=metric,
            basis=label,
            start="2025-01-01",
            end="2025-12-31",
            filed="2026-02-01",
            accession="0000000001-26-000001",
            currency="USD",
            unit="USD",
            scale="millions",
            value=value * 1_000_000,
            source=source,
            passage=passage,
        )
        claims.append(
            dict(
                id=metric,
                type="figure",
                metric=metric,
                definition=label,
                text=f"{label} was {value} million.",
                number=value * 1_000_000,
                period_type="fiscal_year",
                period_start=authority["start"],
                period_end="2025-12-31",
                currency="USD",
                unit="USD",
                scale="millions",
                value=str(value),
                status="kept",
                checker="code",
                passage=passage,
                source=source,
                authority=authority,
            )
        )
    return claims


def test_narrative_cannot_restore_a_duplicate_figure_from_the_reviewed_subset(tmp_path, monkeypatch):
    run = saved_run(tmp_path)
    revenue, operating = _filed_income_rows()
    verify.write_json(run / "claims.json", [dict(revenue, status="dropped"), revenue, operating])
    verify.write_json(run / "claims_for_writer.json", [revenue, operating])
    captured = {}

    def publish(_run, _report, _items, ev, *_args):
        captured.update(ev)
        return run

    monkeypatch.setattr(pipeline, "_publish_report", publish)
    assert pipeline.layout(run) == run
    assert set(captured) == {"operating_income"}


def test_a_cited_figure_keeps_its_display_and_date_in_natural_wording(tmp_path: Path) -> None:
    run = saved_run(tmp_path)
    sources = verify.load_sources(run)
    company = pipeline._read(run / "company.json")
    ev = writer.evidence(_filed_income_rows(), [], sources, company=company)
    assert set(ev) == {"revenue", "operating_income"}
    revenue = binding.figure_phrase(ev["revenue"]["atom"], company["name"])
    operating = binding.figure_phrase(ev["operating_income"]["atom"], company["name"])
    assert not writer.check_sentence({"text": f"{revenue}; {operating}.", "cites": list(ev)}, ev)
    # AMZN drafts: natural wording with the supplied display and date, in a sentence or a table cell.
    natural = "Revenue for the fiscal year ended 2025-12-31 was $1.20 billion and operating income was $300.0 million."
    assert not writer.check_sentence({"text": natural, "cites": list(ev)}, ev)
    assert not writer.check_sentence({"text": "$1.20 billion", "cites": ["revenue"]}, ev)
    assert writer.check_sentence({"text": "$300.0 million", "cites": ["revenue"]}, ev)  # a figure it does not cite
    one = "Revenue for the fiscal year ended 2025-12-31 was $1.20 billion."
    assert not writer.check_sentence({"text": one, "cites": ["revenue"]}, ev)
    for old, changed in (
        ("2025-12-31", "2024-12-31"),
        ("$1.20 billion", "$1.20 million"),
        ("$1.20 billion", "$1.2 billion"),
        ("$1.20 billion", "EUR 1.20 billion"),
        ("$1.20 billion", "1.20 billion shares"),
        ("$1.20 billion", "$1.20 billion shares"),
        ("$1.20 billion", "$11.20 billion"),
        ("$1.20 billion", "−$1.20 billion"),  # a sign the figure does not carry
        ("was $1.20 billion.", "was $1.20 billion in 2019."),  # a year outside the cited evidence
        ("was $1.20 billion.", "was $1.20 billion and costs were $2,025 million."),  # an amount shaped like its year
        ("was $1.20 billion", "tripled to $1.20 billion"),  # a spelled amount the filing does not state
    ):
        assert writer.check_sentence({"text": one.replace(old, changed), "cites": ["revenue"]}, ev)
    # Code no longer catches two cited figures swapped within one sentence; the independent checker reads it.
    swapped = "Revenue for the fiscal year ended 2025-12-31 was $300.0 million and operating income was $1.20 billion."
    assert not writer.check_sentence({"text": swapped, "cites": list(ev)}, ev)


def test_saved_review_is_invalid_after_draft_edit() -> None:
    draft = {"input_sha": "same-input", "sections": []}
    rv = {"version": writer_review.REVIEW_VERSION, "complete": True, "draft_sha": writer_review.review_digest(draft)}
    changed = json.loads(json.dumps(draft))
    changed["sections"].append({"key": "business", "paragraphs": []})
    assert pipeline.review_matches(rv, draft)
    assert not pipeline.review_matches(rv, changed)


def write_review(run: Path, draft: dict, verdicts: dict) -> None:
    company = pipeline._read(run / "company.json")
    kept = pipeline._read(run / "claims_for_writer.json", [])
    val = pipeline._read(run / "valuation.json", {})
    extras = pipeline._read(run / "calcs.json", [])
    inputs = pipeline.review_context(
        company,
        kept,
        extras + val.get("calcs", []),
        val,
        verify.load_sources(run),
        list(pipeline.report_inputs.named_rivals(company, pipeline._read(run / "rivals.json", []), kept)),
        writer.judgment_context(run, company, val),
    )
    pipeline._write(run / "writer.json", draft)
    pipeline._write(
        run / "writer_review.json",
        dict(
            complete=True,
            version=writer_review.REVIEW_VERSION,
            draft_sha=writer_review.review_digest(draft, *inputs),
            rewrites={},
            verdicts=verdicts,
        ),
    )


def test_reports_progress_from_partial_to_verified(tmp_path: Path) -> None:
    run = saved_run(tmp_path)
    source = "sources/sec/10-K_item-8.txt"
    figs = []
    for metric in publication.KEY_METRICS["general"]:
        point = metric in ("cash_and_equivalents", "long_term_debt")
        shares = metric == "diluted_shares"
        passage = f"{metric} | 200"
        a = dict(
            cik="1",
            metric=metric,
            basis=metric,
            start="" if point else "2025-01-01",
            end="2025-12-31",
            filed="2026-02-01",
            accession="0000000001-26-000001",
            currency="" if shares else "USD",
            unit="shares" if shares else "USD/shares" if metric == "diluted_eps" else "USD",
            scale="units",
            value=200,
            source=source,
            passage=passage,
        )
        figs.append(
            dict(
                id=metric,
                type="figure",
                agent="sec_data",
                metric=metric,
                text=passage,
                number=200,
                period_type="balance_sheet_date" if point else "fiscal_year",
                definition=metric,
                period_end=a["end"],
                currency=a["currency"],
                period_start=a["start"],
                unit=a["unit"],
                status="kept",
                checker="code",
                source_kind="sec",
                passage=passage,
                source=source,
                authority=a,
            )
        )
    passage = "Example Co competes with Alpha, Beta, Gamma and Delta."
    claim = dict(
        id="rivals.example",
        type="claim",
        agent="rivals",
        text=passage,
        passage=passage,
        source=source,
        status="kept",
        checker="fake",
        source_kind="sec",
    )
    (run / source).write_text("\n".join([f["passage"] for f in figs] + [passage]), encoding="utf8")
    index, rivals, peers = pipeline._read(run / "sources/sec_index.json"), [], []
    for cik, name in enumerate(("Alpha", "Beta", "Gamma", "Delta"), start=2):
        filing = f"sources/sec/rival-{name}_10-K_item-8.txt"
        (run / filing).write_text("revenue | 200", encoding="utf8")
        index.append({**index[0], "id": filing, "rival": name, "cik": cik, "filer": name})
        rivals.append(dict(name=name, ticker=name, claim=claim["id"], basis=passage,
                           report=dict(ticker=name, cik=cik, period="2025-12-31")))  # fmt: skip
        authority = {**figs[0]["authority"], "cik": str(cik), "source": filing}
        peers.append({**figs[0], "id": f"{name}.revenue", "company": name, "source": filing, "authority": authority})
    pipeline._write(run / "sources/sec_index.json", index)
    pipeline._write(run / "rivals.json", rivals)
    from metis_lite import financial_history

    pipeline._write(run / "calcs.json", [asdict(k) for k in financial_history.rival_calcs(pipeline.own_figures(peers, rival=True))])  # fmt: skip
    limitation = REPORT_LABELS["method_limits"]["utility"]
    company = {
        **pipeline._read(run / "company.json"),
        "research_only": limitation,
        "market_source": "filing-only",
    }
    pipeline._write(run / "company.json", company)
    valuation = {"research_only": limitation, "calcs": [], "assumptions": {}, "scenarios": {}}
    pipeline._write(run / "valuation.json", valuation)
    sentence = {"text": passage, "cites": [claim["id"]]}
    meaning = {"text": "These firms give customers alternatives.", "cites": [claim["id"]]}
    draft = {
        "sections": [
            {"key": key, "paragraphs": [{"sentences": [sentence]}], "meaning": {"sentences": [meaning]}, "tables": []}
            for key, _ in writer.SECTIONS
        ]
    }
    verdicts = {writer.unit_key(s): {"verdict": "supported", "reason": "synthetic"} for s in (sentence, meaning)}
    for facts, expected in ((figs[:-1], "partial"), (figs, "verified")):
        facts = [*facts, *peers]
        pipeline._write(run / "claims.json", [*facts, claim])
        pipeline._write(run / "claims_for_writer.json", [*facts, claim])
        from metis_lite import scorecard

        scorecard.save(
            run,
            company,
            pipeline.own_figures(facts),
            [],
            [*facts, claim],
            verify.load_sources(run),
            valuation,
            pipeline.market.scorecard_price(run, company, valuation),
        )
        write_review(run, draft, verdicts)
        out = pipeline.layout(run)
        assert pipeline.publication(run) == (expected, out)
        label = "Final" if expected == "verified" else "Partial"
        assert f"Report integrity: {label}." in out.read_text(encoding="utf8")

    # Even an edit outside the quoted passage invalidates the reviewed source snapshot.
    with (run / source).open("a", encoding="utf8") as f:
        f.write("\nAmended filing.")
    with pytest.raises(RuntimeError, match="has not read"):
        pipeline.layout(run)
    assert pipeline.publication(run) == ("verified", out)  # a refused layout keeps the report already published


@pytest.mark.parametrize("mismatch", ["model", "scorecard"])
def test_rebuild_keeps_published_analysis_when_checked_values_no_longer_reproduce(tmp_path, monkeypatch, mismatch):
    run = saved_run(tmp_path)
    out = run / "EXM-report.html"
    out.write_bytes(b"published analysis")
    checks = {
        "saved model matches report evidence": True,
        "saved scorecard matches report evidence": True,
        "every section is present": mismatch == "model",
    }
    missing = [key for key, ok in checks.items() if not ok]
    status = "partial" if missing else "verified"
    marker = dict(version=6, file=out.name, size=out.stat().st_size, state=status, missing_checks=missing)
    pipeline._write(run / "acceptance.json", checks)
    pipeline._write(run / pipeline.PUBLICATION, marker)
    assert pipeline.publication(run) == (status, out)
    monkeypatch.setattr(pipeline.report_inputs.Inputs, "model_matches", lambda self, val: mismatch != "model")
    score = {"status": "unbound" if mismatch == "scorecard" else "calculated"}
    monkeypatch.setattr(pipeline.report_inputs.Inputs, "score", lambda self, val: score)
    with pytest.raises(RuntimeError, match="published report"):
        pipeline.layout(run)
    assert pipeline.publication(run) == (status, out)
    assert out.read_bytes() == b"published analysis"
    assert pipeline._read(run / "acceptance.json") == checks
    assert pipeline._read(run / pipeline.PUBLICATION) == marker
    assert not (run / "writer_checked.json").exists()


def test_layout_refuses_an_unknown_report_without_creating_a_run(tmp_path):
    missing = tmp_path / "EXM-2025-01-01"
    with pytest.raises(ValueError, match="saved report"):
        pipeline.layout(missing)
    assert not missing.exists()


def test_layout_cli_explains_an_incompatible_method_without_a_traceback(tmp_path):
    run = saved_run(tmp_path)
    pipeline._write(run / "valuation.json", {"schema_version": "early"})
    result = subprocess.run(
        [sys.executable, "-m", "metis_lite", "layout", str(run)], capture_output=True, text=True, encoding="utf8"
    )
    assert result.returncode == 1
    assert "earlier valuation method" in result.stderr and "Traceback" not in result.stderr


def test_a_saved_model_that_no_longer_matches_lays_out_as_partial(tmp_path, monkeypatch):
    run = saved_run(tmp_path)
    company = pipeline._read(run / "company.json")
    pipeline._write(run / "valuation.json", {"ticker": "EXM", "scenarios": {"base": {"per_share": 10.0}}})
    draft = {
        "input_sha": "same-input",
        "sections": [
            {
                "key": "summary",
                "paragraphs": [{"sentences": [{"text": "A.", "cites": ["scenario:base"]}]}],
                "tables": [],
            }
        ],
    }
    pipeline._write(run / "writer.json", draft)
    graded = {"market": {"valuation": {"status": "graded"}}}  # the only saved grade in this fixture
    pipeline._write(run / writer.scorecard.FILENAME, graded)
    monkeypatch.setattr(writer.scorecard, "load", lambda run_dir: graded)
    val = pipeline._read(run / "valuation.json")
    judgments = writer.judgment_context(run, company, val)
    inputs = pipeline.review_context(company, [], val.get("calcs", []), val, verify.load_sources(run), [], judgments)
    assert "scenario:base" in inputs[-2]
    rv = {
        "complete": True,
        "version": writer_review.REVIEW_VERSION,
        "draft_sha": writer_review.review_digest(draft, *inputs),
    }
    pipeline._write(run / "writer_review.json", {**rv, "rewrites": {}, "verdicts": {}})
    monkeypatch.setattr(pipeline.report_inputs.Inputs, "model_matches", lambda self, val: False)
    out = pipeline.layout(run)
    assert pipeline.publication(run) == ("partial", out)
    assert pipeline._read(run / "acceptance.json")["saved model matches report evidence"] is False
    # Removing the draft afterwards is refused without touching the published report.
    (run / "writer.json").unlink()
    with pytest.raises(RuntimeError, match="has not read"):
        pipeline.layout(run)
    assert pipeline.publication(run) == ("partial", out)


def test_empty_narrative_still_lays_out_financials_and_research_only_limit(tmp_path: Path) -> None:
    run = saved_run(tmp_path)
    company = pipeline._read(run / "company.json")
    pipeline._write(run / "company.json", {**company, "sic": "6798"})
    pipeline._write(run / "writer.json", {"sections": []})
    out = pipeline.layout(run)
    assert pipeline.publication(run) == ("partial", out)
    page = out.read_text(encoding="utf8")
    assert "Key figures" in page
    assert "No valuation offered." in page
    assert 'data-c="calc:value_per_share_' not in page
    assert "It was researched and written by AI agents" not in page


def test_failed_integrity_is_distinct_from_partial(tmp_path: Path) -> None:
    run = saved_run(tmp_path)
    pipeline._write(
        run / "claims.json",
        [
            {
                "id": "unknown",
                "type": "claim",
                "status": "kept",
                "checker": "fake",
                "source": "missing",
                "passage": "Never checked.",
                "source_kind": "sec",
            }
        ],
    )
    with pytest.raises(RuntimeError, match="integrity checks failed"):
        pipeline.layout(run)
    assert pipeline.publication(run) == ("failed", None)
    assert (run / "acceptance.json").is_file()
    assert not (run / "EXM-report.html").exists()


def dated_calculation_inputs() -> tuple[list[dict], dict]:
    """Separate synthetic filings give the inputs different issuers or currencies."""
    facts, sources = [], {}
    for identity, cik, currency, year, value in (
        ("current", 1, "TWD", 2025, 120),
        ("previous", 1, "TWD", 2024, 100),
        ("rival", 2, "TWD", 2025, 130),
        ("wrong_currency", 1, "USD", 2025, 90),
    ):
        source = f"{identity}.txt"
        start, end, filed = f"{year}-01-01", f"{year}-12-31", f"{year + 1}-02-01"
        passage = f"Total revenue | {value}"
        sources[source] = {"kind": "sec", "form": "10-K", "cik": cik, "content": passage}
        facts.append(
            dict(
                id=identity,
                type="figure",
                metric="revenue",
                agent="sec_data",
                company="RIV" if cik == 2 else "",
                definition="Revenues",
                currency=currency,
                unit=currency,
                issuer=cik,
                period_start=start,
                period_end=end,
                period_type="fiscal_year",
                number=value,
                text=passage,
                passage=passage,
                status="kept",
                source=source,
                authority=dict(
                    cik=str(cik),
                    metric="revenue",
                    basis="us-gaap:Revenues",
                    start=start,
                    end=end,
                    filed=filed,
                    accession=f"{cik:010}-26-000001",
                    currency=currency,
                    unit=currency,
                    scale="units",
                    value=value,
                    source=source,
                    passage=passage,
                ),
            )
        )
    return facts, sources


def calculation(cid: str, label: str, value: float, unit: str, inputs: list[str]) -> dict:
    from metis_lite.figures import fmt

    return dict(
        id=cid, label=label, value=value, unit=unit, display=fmt(value, unit), formula="filed inputs", inputs=inputs
    )


@pytest.mark.parametrize(
    ("unit", "inputs"),
    [
        ("usd", ["current"]),
        ("USD/shares", ["current"]),
        ("percent", ["current", "rival"]),
        ("TWD", ["current", "wrong_currency"]),
        ("percent", ["current", "wrong_currency"]),
    ],
)
def test_calculation_authority_rejects_mixed_issuer_or_currency(unit: str, inputs: list[str]) -> None:
    facts, sources = dated_calculation_inputs()
    invalid = calculation("invalid", "Revenue total", 200, unit, inputs)
    downstream = calculation("downstream", "Revenue growth", 20, "percent", ["calc:invalid"])
    ev = writer.evidence(facts, [invalid, downstream], sources)
    assert "calc:invalid" not in ev
    assert "calc:downstream" not in ev


def test_calculation_statement_keeps_issuer_and_multi_period_scope() -> None:
    facts, sources = dated_calculation_inputs()
    growth = calculation("growth", "Revenue growth", 20, "percent", ["previous", "current"])
    rival = calculation("rival", "Revenue total", 130, "TWD", ["rival"])
    calcs = [growth, rival]
    ev = writer.evidence(facts, calcs, sources)
    period = "fiscal year from 2024-01-01 to 2024-12-31, fiscal year from 2025-01-01 to 2025-12-31"
    text = f"SEC CIK 1 Revenue growth using {period} was 20.0%."
    good = {"text": text, "cites": ["calc:growth"]}
    assert writer.check_sentence({"text": "Revenue total was $130.", "cites": ["calc:rival"]}, ev)
    assert writer.check_sentence(good, ev) == ""
    assert writer.check_sentence({**good, "text": text.replace("CIK 1", "CIK 2")}, ev)
    assert writer.check_sentence({**good, "text": text.replace("2024-01-01", "2023-01-01")}, ev)
    assert writer.check_sentence({"text": "Revenue grew 20.0% in 2025.", "cites": good["cites"]}, ev) == ""
    assert writer.check_sentence({"text": "Revenue grew 20.0% in 2023.", "cites": good["cites"]}, ev)
    draft = {
        "sections": [
            {
                "key": "financials",
                "paragraphs": [],
                "tables": [
                    {
                        "title": "Example growth",
                        "columns": ["Measure", period],
                        "rows": [
                            {
                                "cells": [
                                    {"text": "Revenue growth", "cites": []},
                                    {"text": "20.0%", "cites": good["cites"]},
                                ]
                            }
                        ],
                    }
                ],
            }
        ]
    }
    clean, dropped = writer.check_report(draft, ev)
    assert clean["sections"][0]["tables"] and not dropped
    draft["sections"][0]["tables"][0]["title"] = "SEC CIK 1"  # a number in a heading
    clean, dropped = writer.check_report(draft, ev)
    assert not clean["sections"][0]["tables"] and dropped
    firm = {"name": "Example", "ticker": "EXM", "cik": 1, "reporting_currency": "TWD", "as_of": "2026-11-17"}
    prompt = writer.task(firm, facts, calcs, {}, sources)
    assert text.rstrip(".") in prompt
    report = {"sections": [{"paragraphs": [{"sentences": [good]}]}]}
    jobs = writer.bound_review_jobs(report, ev, sources, "review", writer.sentence_rules())
    assert text.rstrip(".") in jobs[0]["block"]
    assert "filed inputs" in jobs[0]["block"]


def test_ttm_keeps_all_quarters_through_intermediate_calculations() -> None:
    facts, sources = dated_calculation_inputs()
    template = facts[0]
    quarters = []
    for i, (start, end) in enumerate(
        (
            ("2025-01-01", "2025-03-31"),
            ("2025-04-01", "2025-06-30"),
            ("2025-07-01", "2025-09-30"),
            ("2025-10-01", "2025-12-31"),
        )
    ):
        a = dict(template["authority"], start=start, end=end)
        quarters.append(
            dict(template, id=f"q{i + 1}", period_start=start, period_end=end, period_type="quarter", authority=a)
        )
    calcs = [
        calculation("ttm", "Trailing twelve-month revenue", 480, "TWD", ["calc:half", "q3", "q4"]),
        calculation("half", "First half revenue", 240, "TWD", ["q1", "q2"]),
    ]
    ev = writer.evidence(quarters, calcs, sources)
    atom = ev["calc:ttm"]["atom"]
    assert atom["lineage"]["leaves"] == ["q1", "q2", "q3", "q4"]
    assert atom["lineage"]["periods"] == [(q["period_end"], q["period_start"], "quarter") for q in quarters]
    assert not writer.check_sentence({"text": binding.calc_phrase(atom), "cites": ["calc:ttm"]}, ev)


def test_separately_supported_currencies_cannot_be_ranked_in_prose() -> None:
    facts, sources = dated_calculation_inputs()
    twd = calculation("twd", "Revenue", 130, "TWD", ["rival"])
    usd = calculation("usd", "Revenue", 90, "usd", ["wrong_currency"])
    ev = writer.evidence(facts, [twd, usd], sources)
    assert "calc:twd" in ev and "calc:usd" in ev
    assert "not comparable" in writer.check_sentence(
        {"text": "Rival revenue exceeded subject revenue.", "cites": ["calc:twd", "calc:usd"]}, ev
    )


def test_saved_text_cannot_end_the_evidence_script_early():
    from metis_lite import report

    ev = {"c1": {"passage": "<!--<script>x</script>-->", "context": "a b</SCRIPT>"}}
    data = report.script_json(ev)
    assert "<" not in data and " " not in data
    assert json.loads(data) == ev
