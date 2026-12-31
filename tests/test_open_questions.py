"""The report names the assigned research questions that ended without a supported answer."""

import io
import json
import re

import pytest
import test_report_integrity

from metis_lite import pipeline, report, research, web


def answers(run, playbook, *, skip=(), unanswered=()):
    """Save agent files, and return kept claims that answer every assigned question except those skipped."""
    (run / "agents").mkdir(exist_ok=True)
    kept = []
    for spec in research.SPECS:
        mine = [q for q, _ in research.questions_for(spec, playbook)]
        kept += [dict(id=f"{spec.name}.{q}", question=q, status="kept") for q in mine if q not in skip]
        rows = [row for row in unanswered if row["question"] in mine]
        (run / f"agents/{spec.name}.json").write_text(json.dumps(dict(claims=[], unanswered=rows)), encoding="utf-8")
    return kept


def said(question, reason, detail="Searched the filings and two news sites."):
    """One question that an agent says it could not answer."""
    return dict(question=question, reason=reason, detail=detail)


@pytest.mark.parametrize("playbook", [None, "banks", "software"])
def test_a_fully_answered_run_lists_no_open_question(tmp_path, playbook):
    assert research.open_questions(tmp_path, playbook, answers(tmp_path, playbook)) == []


@pytest.mark.parametrize("playbook", ["banks", "software"])
def test_open_questions_are_counted_and_the_important_ones_are_named(tmp_path, playbook):
    sector = f"G01.{playbook}.1"
    kept = answers(tmp_path, playbook, skip=("G04.07", "G01.15", sector), unanswered=[said("G04.07", "not_found")])
    lines = research.open_questions(tmp_path, playbook, kept)
    total = len({q for spec in research.SPECS for q, _ in research.questions_for(spec, playbook)})
    assert f"3 of {total}" in lines[0]
    (named,) = lines[1:]  # G01.15, the company's website, is counted and not named
    assert "pending" in named and "no source was found" in named


def test_a_question_that_does_not_apply_is_open_only_without_a_reason(tmp_path):
    skipped = ("G04.07",)
    kept = answers(tmp_path, None, skip=skipped, unanswered=[said("G04.07", "not_applicable", "No matter is pending.")])
    assert not any("unanswered" in line or "pending" in line for line in research.open_questions(tmp_path, None, kept))
    kept = answers(tmp_path, None, skip=skipped, unanswered=[said("G04.07", "not_applicable", " ")])
    assert len(research.open_questions(tmp_path, None, kept)) == 2


def test_a_question_answered_only_in_part_is_counted_and_an_important_one_is_named(tmp_path):
    """Any kept claim once closed its question, so a report could hide the 52 gaps its own research had listed."""
    listed = [said("G04.06", "not_disclosed"), said("G01.15", "not_found"), said("G09.06", "not_applicable")]
    kept = answers(tmp_path, None, unanswered=listed)
    outcomes = research.question_outcomes(tmp_path, None, kept)
    assert [qid for qid, state in outcomes.items() if state != "answered"] == ["G01.15", "G04.06"]
    count, named = research.open_questions(tmp_path, None, kept)
    assert "2 " in count and "in part" in count and "unanswered" not in count
    assert "the date of the next results" in named


def test_question_ids_are_read_as_agents_write_them(tmp_path):
    kept = answers(tmp_path, "banks", skip=("G04.06", "G04.07", "G01.banks.1"))
    kept += [dict(id="risks.x", question="G04.06, G04.07 (next results)", status="kept"),
             dict(id="risks.y", question="g01.banks.1:", status="kept")]  # fmt: skip
    assert research.open_questions(tmp_path, "banks", kept) == []


def test_runs_saved_before_agents_listed_open_questions_still_count(tmp_path):
    kept = answers(tmp_path, None, skip=("G05.04",))
    for path in (tmp_path / "agents").glob("*.json"):
        path.write_text('{"claims": [], "notes": ""}', encoding="utf-8")
    lines = research.open_questions(tmp_path, None, kept)
    assert ": 1 of " in lines[0] and "guidance" in lines[1] and "no answer was given" in lines[1]


def test_an_answer_that_failed_its_check_is_not_called_a_missing_answer(tmp_path):
    kept = answers(tmp_path, None, skip=("G05.04",))
    lost = {"claims": [dict(id="C1", question="G05.04")], "notes": ""}
    (tmp_path / "agents/financials.json").write_text(json.dumps(lost), encoding="utf-8")
    assert "an answer did not pass its check" in research.open_questions(tmp_path, None, kept)[1]


def test_a_dropped_answer_counts_as_one_even_when_the_agent_also_listed_the_question(tmp_path):
    kept = answers(tmp_path, None, skip=("G05.04",))
    lost = dict(claims=[dict(id="C1", question="G05.04")], unanswered=[said("G05.04", "not_found")])
    (tmp_path / "agents/financials.json").write_text(json.dumps(lost), encoding="utf-8")
    assert research.question_outcomes(tmp_path, None, kept)["G05.04"] == "failed"


def test_claims_from_rivals_own_reports_answer_the_questions_about_each_competitor(tmp_path):
    kept = answers(tmp_path, None, skip=("G08.03", "G08.04", "G08.10"))
    kept += [dict(id="rivals.a", question="sells:RVL", status="kept"),
             dict(id="rivals.b", question="strategy:RVL", status="kept")]  # fmt: skip
    outcomes = research.question_outcomes(tmp_path, None, kept)
    assert [q for q, state in outcomes.items() if state != "answered"] == ["G08.10"]


def test_agents_must_say_which_questions_stayed_open():
    for spec in (*research.SPECS, research.RIVALS):
        fields = research.schema_for(spec)["properties"]
        assert ("unanswered" in fields) == (spec.name != "rivals")  # rivals answers by company, not by question
        if "unanswered" in fields:  # the program works out "failed" and "silent" itself
            offered = set(fields["unanswered"]["items"]["properties"]["reason"]["enum"])
            assert offered == {"not_found", "not_disclosed", "not_applicable", "not_opened"}


def test_every_industry_has_a_question_that_is_named_when_open():
    """Eli Lilly's report said little about its medicines in development and did not say that it said little."""
    asked = {book: {qid for qid, _ in rows} for book, rows in research.QUESTIONS.items()}
    named = set(research.OPEN["important"])
    assert named <= set().union(*asked.values()) and all(named & own for own in asked.values())


def finished_run(run):
    """A Final report whose four rivals each show filed revenue."""
    test_report_integrity.test_reports_progress_from_partial_to_verified(run)
    source = run / "sources/sec/10-K_item-8.txt"  # take back the change that test makes at its end
    body = source.read_bytes()
    source.write_bytes(body[: body.index(b"Amended filing.")].rstrip(b"\r\n"))


def test_open_questions_appear_under_the_limits_of_the_report(tmp_path):
    finished_run(tmp_path)
    page = pipeline.layout(tmp_path).read_text(encoding="utf-8")
    limits = page.partition('<h2 id="limits">')[2].partition("</ul>")[0]
    assert "Research questions left unanswered" in limits


@pytest.mark.parametrize("figures", [4, 3], ids=["four-visible-rivals", "one-rival-without-figures"])
def test_final_needs_rivals_the_reader_can_see(tmp_path, monkeypatch, figures):
    finished_run(tmp_path)
    if figures == 3:  # Delta is still named as a rival, but no figure of its own survives
        table = pipeline.rival_table

        def without_delta(company, rivals, kept, calcs, figs):
            """Build the table after Delta's calculations lost their evidence."""
            left = [row for row in calcs if not row["id"].startswith("rival_Delta")]
            return table(company, rivals, kept, left, figs)

        monkeypatch.setattr(pipeline, "rival_table", without_delta)
    page = pipeline.layout(tmp_path).read_text(encoding="utf8")
    shown = page[page.index("<tbody>", page.index("The company and its named rivals")) :].partition("</tbody>")[0]
    assert shown.count("<tr>") == figures + 1
    assert pipeline.publication(tmp_path)[0] == ("verified" if figures == 4 else "partial")
    checks = json.loads((tmp_path / "acceptance.json").read_text(encoding="utf-8"))
    assert checks["the company and at least four verified named rivals"] == (figures == 4)
    assert ("A verified peer comparison is unavailable." in page) == (figures == 3)


def test_every_record_an_evidence_panel_names_is_in_the_file(tmp_path):
    finished_run(tmp_path)
    page = pipeline.layout(tmp_path).read_text(encoding="utf8")
    panels = json.loads(re.search(r'<script type="application/json" id="ev">(.*?)</script>', page, re.S)[1])
    named = {ref for panel in panels.values() for ref in panel.get("inputs") or []}
    named |= {ref for refs in re.findall(r'data-c="([^"]*)"', page) for ref in refs.split()}
    assert named and named <= panels.keys()


def test_a_cell_that_failed_its_check_does_not_look_like_missing_data():
    blank = report._text_cell(dict(text="not found in the sources", cites=[]))
    failed = report._text_cell(dict(text="not found in the sources", cites=[], failed=True))
    assert "Not found" in blank and "Not found" not in failed and "check" in failed
    assert "—" in report._text_cell(dict(text="not found in the sources", cites=[]), numeric=True)


def test_a_question_closed_as_not_applicable_is_counted_in_the_report(tmp_path):
    kept = answers(
        tmp_path, None, skip=("G08.10",), unanswered=[said("G08.10", "not_applicable", "No rivals sell this.")]
    )
    (line,) = research.open_questions(tmp_path, None, kept)
    assert "not applicable" in line and line.endswith(": 1.") and "unanswered" not in line


def test_a_search_that_found_nothing_is_not_a_statement_about_the_company(tmp_path):
    kept = answers(tmp_path, None, skip=("G05.04",), unanswered=[said("G05.04", "not_disclosed")])
    line = research.open_questions(tmp_path, None, kept)[1]
    assert "does not disclose" not in line and "found no disclosure" in line


def test_only_the_agent_that_was_asked_a_question_can_close_it(tmp_path):
    kept = answers(tmp_path, None, skip=("G09.06",), unanswered=[said("G09.06", "not_found")])
    other = dict(claims=[], unanswered=[said("G09.06", "not_applicable", "Belongs to the risks agent.")])
    (tmp_path / "agents/business.json").write_text(json.dumps(other), encoding="utf-8")
    assert research.question_outcomes(tmp_path, None, kept)["G09.06"] == "not_found"


def test_an_answer_that_failed_its_check_is_not_closed_as_not_applicable(tmp_path):
    kept = answers(tmp_path, None, skip=("G05.04",))
    lost = dict(claims=[dict(id="C1", question="G05.04")], unanswered=[said("G05.04", "not_applicable")])
    (tmp_path / "agents/financials.json").write_text(json.dumps(lost), encoding="utf-8")
    assert research.question_outcomes(tmp_path, None, kept)["G05.04"] == "failed"


def test_a_report_names_each_part_for_which_it_shows_no_checked_fact(tmp_path):
    finished_run(tmp_path)
    page = pipeline.layout(tmp_path).read_text(encoding="utf-8")
    limits = page.partition('<h2 id="limits">')[2].partition("</ul>")[0]
    missing = re.search(r"No checked fact is shown about: ([^<]*)\.</li>", limits)[1]
    assert "management and governance" in missing and "rivals" not in missing.split(", ")


def test_a_part_is_covered_by_a_shown_claim_or_figure_and_not_by_one_left_out():
    claims = [dict(id="risks.a", question="G09.03 (tariffs)"), dict(id="leadership.b", question="g06.01")]
    figures = [dict(id="sec.x", question="figures", metric="operating_cash_flow")]
    page = '<span data-c="risks.a">.</span><button data-c="sec.x calc:revenue_growth_2025-12-31">9%</button>'
    missing = report.uncovered_parts(claims, figures, page)
    assert not {"risks", "cash flow", "growth"} & set(missing)
    assert {"management and governance", "rivals", "debt", "upcoming events"} <= set(missing)


def test_a_section_without_checked_text_says_so():
    run = dict(company=dict(ticker="T", sic=""), calcs=[], figures=[], claims=[])
    page = "".join(report._narrative(run, [dict(key="risks", paragraphs=[], tables=[])]))
    assert "id='leadership'" in page and page.count(report.REPORT_LABELS["empty_section"]) >= 2


@pytest.mark.parametrize("playbook", [None, *(name for name in research.QUESTIONS if name != "core")])
def test_every_question_is_assigned_to_an_agent(playbook):
    asked = {q for spec in research.SPECS for q, _ in research.questions_for(spec, playbook)}
    assert asked == {q for q, _ in research.QUESTIONS["core"] + research.QUESTIONS.get(playbook, [])}


def test_pages_that_could_not_be_opened_are_counted_under_the_limits(tmp_path, monkeypatch):
    class Closed:
        def open(self, req, timeout=40):
            """Refuse every page but one."""
            if "opens" in req.full_url and opened:
                return FakePage()
            raise OSError("HTTP Error 403: Forbidden")

    class FakePage(io.BytesIO):
        headers, status = {"Content-Type": "text/plain"}, 200

        def __init__(self):
            super().__init__(b"The regulator closed the matter. " * 20)

        def geturl(self):
            return "https://opens.example/page"

    opened, found, run = [], tmp_path / "found", tmp_path / "run"
    monkeypatch.setattr(web, "public_host", lambda _: True)
    monkeypatch.setattr(web.urllib.request, "build_opener", lambda *_: Closed())
    addresses = [
        "https://www.bls.gov/cpi",
        "https://www.bls.gov/cpi",
        "https://survey.example/a",
        "https://opens.example/page",
    ]
    for address in (*addresses, "https://finviz.com/quote.ashx?t=EXM"):  # the last is refused by rule, not by the site
        assert "error" in web.fetch_page(address, found, tmp_path / "cache")
    opened.append(True)
    assert "error" not in web.fetch_page("https://opens.example/page", found, tmp_path / "cache")
    line = research.unopened_pages(found)
    assert "could not open: 2." in line and "bls.gov" in line and "survey.example" not in line
    assert research.unopened_pages(tmp_path / "none") == ""
    run.mkdir()
    finished_run(run)
    for path in (found / "sources/web").glob("*.unopened"):
        if not path.with_suffix(".json").exists():
            (run / "sources/web").mkdir(exist_ok=True)
            (run / "sources/web" / path.name).write_bytes(path.read_bytes())
    assert line in pipeline.layout(run).read_text(encoding="utf-8")
