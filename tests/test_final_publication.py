import sqlite3
from contextlib import closing
from hashlib import sha256

import pytest

from metis_lite import app as app_mod
from metis_lite import pipeline, publication, reader, report, scorecard, sec, structured, writer
from metis_lite.reference_data import REPORT_LABELS

CHECK = "every written sentence was read by the checker against what it cites"


@pytest.mark.parametrize(
    "quoted,changed",
    [
        ("Sales reached $12", "Sales reached $12.5 million."),
        ("The company reported a loss", "The company reported a lossless quarter."),
    ],
)
def test_publication_rechecks_quoted_numbers_and_words_after_a_source_changes(quoted, changed):
    source = {"kind": "sec", "content": quoted + "."}
    run = {
        "sources": {"filing": source},
        "report": {"sections": []},
        "valuation": {},
        "calcs": [],
        "review": None,
        "rival_table": [],
    }
    claim = dict(type="claim", status="kept", checker="reviewer", source="filing", passage=quoted)
    check = "every kept claim passed the passage check and the checker"
    assert publication.acceptance(run, [claim], {}, "")[check]
    source["content"] = changed
    assert not publication.acceptance(run, [claim], {}, "")[check]


def test_a_finished_report_still_opens_after_the_reading_rules_change(tmp_path, monkeypatch):
    """New reading rules once locked every finished report, because its reader answers were judged again by them."""
    run = tmp_path / "EXM-2026-11-27"
    run.mkdir()
    page = b"<h1>Example</h1>"
    claim = {"id": "reader:1", "number": 1_635_000_000, "reader_verification": {"request_id": "debt"}}
    asked = [{"figure_ids": ["reader:1"], "amount": "1635000000"}, {"figure_ids": [], "amount": None}]
    receipt = dict(state="verified", file="EXM-report.html", size=len(page), sha256=sha256(page).hexdigest())
    receipt |= dict(version=publication.VERSION, missing_checks=[], reader_ids=["reader:1"])
    (run / "EXM-report.html").write_bytes(page)
    for name, saved in (("acceptance.json", {"checked": True}), (publication.PUBLICATION, receipt),
                        (reader.DECISIONS, {"questions": asked}), ("claims.json", [claim])):  # fmt: skip
        pipeline._write(run / name, saved)
    pipeline._write(run / "company.json", {"ticker": "EXM", "statement_method": "earlier"})
    assert pipeline.publication(run) == ("verified", run / "EXM-report.html")
    pipeline._write(run / "claims.json", [{**claim, "number": 1_653_000_000}])  # not the amount that was sealed
    assert pipeline.publication(run) == ("pending", None)
    pipeline._write(run / "claims.json", [claim])
    pipeline._write(run / "company.json", {"ticker": "EXM", "statement_method": structured.METHOD})
    assert pipeline.publication(run) == ("pending", None)  # by the same rules the whole reading is replayed
    app = app_mod.App(run.parent, run / "settings.json")  # the library asks every few seconds, about every report
    assert app.summary(run)["label"] == "Completed"
    shown = app.detail(run)  # the report's own page runs the full check, so it offers to resume what can't be opened
    assert (shown["label"], shown["state"]) == ("Integrity failed", "stopped")
    monkeypatch.setattr(app, "resume", lambda *_: {"id": "resumed"})
    assert app.run_action(run, "resume", {}) == {"id": "resumed"}
    pipeline._write(run / "claims.json", [{**claim, "number": 1_653_000_000}])
    assert app.summary(run)["label"] == "Integrity failed"


def test_scorecard_history_rejects_a_foreign_report_under_the_local_cik(tmp_path):
    cost = {"ticker": "COST", "cik": "909832", "as_of": "2026-11-27"}
    bj = {**cost, "ticker": "BJ", "cik": "1531152"}
    cost_run = tmp_path / "COST-2026-11-27"
    bj_run = tmp_path / "BJ-2026-11-27"
    scorecard.save(cost_run, cost, [], [], [], {}, {}, {}, history_root=tmp_path)
    second = scorecard.save(bj_run, bj, [], [], [], {}, {}, {}, history_root=tmp_path)
    assert second["qualitative_history"]["reports"] == {}
    journal = tmp_path / scorecard.HISTORY_FILENAME
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute(
            "INSERT INTO reports SELECT ?, cutoff, run_name, evidence FROM reports WHERE cik=?",
            (bj["cik"], cost["cik"]),
        )
    with pytest.raises(RuntimeError, match="another issuer"):
        scorecard.prior_evidence(bj_run, bj, tmp_path)
    with pytest.raises(RuntimeError, match="another issuer"):
        scorecard.save(bj_run, bj, [], [], [], {}, {}, {}, history_root=tmp_path)
    journal.rename(tmp_path / "closed.sqlite3")


def test_sec_submissions_cache_rejects_a_foreign_issuer(tmp_path, monkeypatch):
    client = sec.SecClient(tmp_path, contact="Test fixture")
    monkeypatch.setattr(client, "get", lambda *args, **kwargs: b'{"cik":"0000909832","fiscalYearEnd":"0830"}')
    with pytest.raises(ValueError, match="another issuer"):
        client.get_json(f"{sec.SUBMISSIONS}CIK0001531152.json")


def test_rival_table_keeps_bound_figures_and_withholds_numbers_in_untyped_cells():
    page = report.rival_block(
        [
            {
                "name": "Costco (COST)",
                "year": "2026-08-30",
                "basis": {"text": "Opened 50 stores", "cites": ["cost.strategy"]},
                "revenue": {"text": "$303.15 billion", "cites": ["calc:rival_COST_revenue_2026-08-30"]},
            }
        ]
    )
    assert "$303.15 billion" in page and "see cited evidence" not in page
    assert "Opened 50 stores" not in page


@pytest.mark.parametrize(
    "case",
    [
        "complete",
        "missing-review",
        "rejected-cell",
        "uncited-cell",
        "section",
        "omission",
        "grade",
        "market-grade",
        "rival-period",
        "foreign-citation",
        "foreign-header",
        "foreign-name",
    ],
)
def test_final_uses_the_rendered_report(tmp_path, monkeypatch, case):
    company = {
        "cik": "123",
        "as_of": "2026-11-27",
        "name": "Costco fixture",
        "ticker": "COST",
        "sic_description": "Retail",
        "fiscal_year_end": "0830",
    }
    passage = "The company sells goods to its members."
    claim = {
        "id": "filing.claim",
        "text": passage,
        "passage": passage,
        "source": "annual",
        "source_kind": "sec",
        "status": "kept",
        "checker": "fixture",
    }
    sources = {"annual": {"content": passage, "kind": "sec", "title": "Annual filing"}}
    if case in ("rival-period", "foreign-citation", "foreign-header"):
        sources["annual"].update(
            form="10-K",
            period="2026-01-31",
            filed="2026-03-12",
            accession="own",
            url="https://www.sec.gov/Archives/edgar/data/123/1/bj.htm",
        )
        sources["rival"] = {
            **sources["annual"],
            "period": "2026-08-30",
            "accession": "foreign",
            "url": "https://www.sec.gov/Archives/edgar/data/909832/2/cost.htm",
            "rival": "COST",
        }
        if case == "foreign-citation":
            claim["source"] = "rival"
    unit = {"text": passage, "cites": [claim["id"]]}
    sections = [
        {"key": key, "paragraphs": [{"sentences": [unit]}], "meaning": {"sentences": [unit]}, "tables": []}
        for key, _ in writer.SECTIONS
    ]
    card = scorecard.build(company, [], [])
    card["business"].update(status="graded", letter="B", band_range=["B", "B"])
    card["market"]["technicals"].update(status="graded", letter="A")
    card["market"]["technicals"]["grade"].update(status="graded", letter="A", band_range=["A", "A"])
    review = {"complete": True, "verdicts": {writer.unit_key(unit): {"verdict": "supported"}}}
    data = {
        "company": company,
        "report": {"sections": sections},
        "calcs": [],
        "figures": [],
        "sources": sources,
        "valuation": {"research_only": REPORT_LABELS["method_limits"]["insurer"]},
        "scorecard": card,
        "review": review,
        "claims": [claim],
        "rival_table": [
            {
                "name": f"Company {i}",
                "year": "",
                "basis": {"text": "named", "cites": [claim["id"]]},
                "revenue": {"text": "$1.0 billion", "cites": [claim["id"]]},
            }
            for i in range(5)
        ],
        "missing": [],
        "wall_minutes": 0,
        "usage": [],
    }
    if case == "missing-review":
        sections[0]["meaning"] = {"sentences": [{**unit, "text": "The company opened a new office."}]}
    if case in ("rejected-cell", "uncited-cell"):
        cell = {"cites": unit["cites"] if case == "rejected-cell" else [], "text": "A new office"}
        table = {"title": "Properties", "columns": ["Office"], "rows": [{"cells": [cell]}]}
        sections[0]["tables"] = [table]
        where = writer.cell_where(table, table["rows"][0], 0)
        review["verdicts"][writer.unit_key(cell, where)] = {"verdict": "unsupported"}
    if case == "section":
        sections.pop()
    if case == "omission":
        data["missing"] = ["the required coverage"]
    if case in ("grade", "market-grade", "foreign-header", "foreign-name"):
        build = report.build

        def missing_letter(run):
            page = build(run)
            if case == "foreign-header":
                return page.replace("latest fiscal year ended 2026-01-31", "latest fiscal year ended 2026-08-30", 1)
            if case == "foreign-name":
                return page.replace("<h1>Costco fixture</h1>", "<h1>Another issuer</h1>", 1)
            if case == "grade":
                return page.replace(">B</strong>", "></strong>", 1)
            return page.replace('data-grade="technicals">A</b>', 'data-grade="technicals"></b>', 1)

        monkeypatch.setattr(report, "build", missing_letter)

    args = (tmp_path, data, [claim], writer.evidence([claim], [], sources), True, True, True)
    if case in ("foreign-citation", "foreign-header", "foreign-name"):
        with pytest.raises(RuntimeError, match="another issuer"):
            pipeline._publish_report(*args)
        assert pipeline.publication(tmp_path) == ("failed", None)
        assert not list(tmp_path.glob("*-report.html"))
        return
    if case in ("missing-review", "rejected-cell", "uncited-cell"):
        with pytest.raises(RuntimeError, match="written sentence was read"):
            pipeline._publish_report(*args)
        assert pipeline.publication(tmp_path) == ("failed", None)
        assert not list(tmp_path.glob("*-report.html"))
        return
    out = pipeline._publish_report(*args)
    published = out.read_bytes()
    changed = published.replace(b"Costco fixture", b"C0stco fixture", 1)
    assert changed != published and len(changed) == len(published)
    out.write_bytes(changed)
    assert pipeline.publication(tmp_path) == ("pending", None)
    out.write_bytes(published)
    checks = pipeline._read(tmp_path / "acceptance.json")
    assert len(checks) == 13
    assert checks[CHECK]
    if case in ("complete", "rival-period"):
        assert all(checks.values())
        assert pipeline.publication(tmp_path) == ("verified", out)
        # A report published by an earlier version opens as saved: this version cannot replay its filing reader.
        saved = pipeline._read(tmp_path / "publication.json")
        pipeline._write(tmp_path / "publication.json", {**saved, "reader_ids": ["gone"]})
        assert pipeline.publication(tmp_path) == ("pending", None)
        legacy = {k: v for k, v in saved.items() if k != "sha256"}
        pipeline._write(tmp_path / "publication.json", legacy)
        assert pipeline.publication(tmp_path) == ("pending", None)
        pipeline._write(tmp_path / "publication.json", {**legacy, "version": 6})
        assert pipeline.publication(tmp_path) == ("verified", out)
        pipeline._write(tmp_path / "publication.json", {**legacy, "reader_ids": ["gone"], "version": 6})
        assert pipeline.publication(tmp_path) == ("pending", None)
        pipeline._write(tmp_path / "publication.json", {**legacy, "reader_ids": ["gone"], "version": 2})
        assert pipeline.publication(tmp_path) == ("verified", out)
        pipeline._write(tmp_path / "publication.json", saved)
        page = out.read_text(encoding="utf8")
        if case == "rival-period":
            assert "latest fiscal year ended 2026-01-31" in page
            assert "latest fiscal year ended 2026-08-30" not in page
        assert "Report integrity: Final." in page
        assert "Grade withheld" in page and REPORT_LABELS["method_limits"]["insurer"] in page
        appendix = page.split('<h2 id="appendix">', 1)[1]
        assert "research claims checked" in appendix and "agent runs took" in appendix
        assert "Private rejected draft" not in page
    else:
        assert pipeline.publication(tmp_path) == ("partial", out)
        assert all(checks.values()) == (case == "omission")


def test_any_agent_may_cite_a_rivals_own_filing_about_that_rival():
    from metis_lite import publication

    # AAPL 2026-12-01: in repair the peers agent quoted HP's annual report naming Apple as a competitor.
    company = {"name": "Example", "cik": "1", "fiscal_year_end": "1231"}
    url = "https://www.sec.gov/Archives/edgar/data/47217/000004721725000071/hpq-20251031.htm"
    sources = {"sources/sec/rival-HPQ.txt": {"url": url, "rival": "HPQ"}, "sources/sec/own.txt": {"url": url}}
    run = {
        "company": company,
        "figures": [],
        "sources": sources,
        "rivals": [{"ticker": "HPQ", "report": {"cik": "47217"}}],
    }
    page = f'<h1>Example</h1><p class="meta">EXM · {report.fiscal_year_label(company, sources, [])}</p>'

    def cited(agent, source="sources/sec/rival-HPQ.txt"):
        return {"peers.c17": {"claim": {"source": source, "agent": agent}}}

    assert publication._issuer_matches(run, cited("peers"), page)
    assert publication._issuer_matches(run, cited("rivals"), page)
    assert not publication._issuer_matches(
        run, cited("peers", "sources/sec/own.txt"), page
    )  # filed as the company's own


def test_a_reason_inside_a_sentence_keeps_the_name_metis(tmp_path):
    problems = ["The company has a large finance arm.", "Métis could not establish the operating margin."]
    company = {"as_of": "2026-12-29", "sic": "3523"}
    missing, _ = publication._layout_coverage(tmp_path, company, {}, [], {"problems": problems}, 5)
    assert missing[-1] == (
        "the valuation range (the company has a large finance arm; Métis could not establish the operating margin)"
    )
