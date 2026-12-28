"""The coverage tool counts what became of each assigned research question in saved runs."""

import json

from test_open_questions import answers, said

from metis_lite import report
from metis_lite.reference_data import REPORT_LABELS
from tools import question_coverage


def saved_run(path):
    """A run with one question without a source, one whose answer was dropped and one that does not apply."""
    gone = [said("G04.07", "not_found"), said("G01.15", "not_applicable", "It has no website.")]
    kept = answers(path, None, skip=("G04.07", "G05.04", "G01.15"), unanswered=gone)
    lost = dict(id="financials.C1", question="G05.04", status="dropped", reason="passage not found in the source")
    agent = path / "agents/financials.json"
    agent.write_text(json.dumps({**json.loads(agent.read_text("utf-8")), "claims": [lost]}), encoding="utf-8")
    (path / "claims.json").write_text(json.dumps([*kept, lost]), encoding="utf-8")
    (path / "company.json").write_text(json.dumps(dict(ticker="TEST", sic="")), encoding="utf-8")


def test_each_question_is_counted_once_by_what_became_of_it(tmp_path):
    saved_run(tmp_path)
    row = question_coverage.measure(tmp_path)
    assert row["ticker"] == "TEST" and row["assigned"] == row["answered"] + 3 and row["closed"] == 1
    assert row["open"] == {"G04.07": "not_found", "G05.04": "failed"}
    assert row["dropped_claims"] == 1 and row["kept_claims"] == row["assigned"] - 3
    assert sorted(row["important_open"]) == ["G04.07", "G05.04"]


def test_the_tool_prints_each_run_and_skips_one_without_research(tmp_path, capsys):
    for name in ("done", "empty"):
        (tmp_path / name).mkdir()
    saved_run(tmp_path / "done")
    assert question_coverage.main([tmp_path / "done", tmp_path / "empty"]) == 1
    shown = capsys.readouterr().out
    assert "TEST" in shown and "1 closed as not applicable, 2 open" in shown and "empty: no saved research" in shown


def test_the_report_says_one_model_can_find_and_check_a_claim():
    run = dict(company=dict(as_of="2026-01-30"), valuation={})
    assert any("same AI model" in line for line in report._report_limits(run)) and REPORT_LABELS["report_limits"]
