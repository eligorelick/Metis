import json

import pytest

from metis_lite import agents, output_schema, report, run_settings, scorecard, writer
from metis_lite.assumptions import parameter

ISSUERS = [
    (
        "COST",
        "909832",
        "Costco Wholesale Corporation",
        "2026-10-07",
        "000090983226000093",
        "cost-20260830.htm",
        "Damage to our brands, reputation, or culture may negatively impact comparable sales, diminish member trust, "
        "and reduce renewal rates and, accordingly, net sales and membership fee revenue, negatively impacting our results of operations.",
        "Costco reports that weaker membership renewals could hurt sales and fee revenue.",
        "revenue_growth",
        "revenue growth",
        "In the lower scenario, weaker membership renewals could weigh on revenue growth through lower sales and fee revenue.",
    ),
    (
        "JPM",
        "19617",
        "JPMorgan Chase & Co",
        "2026-02-13",
        "000162828026008131",
        "jpm-20251231.htm",
        "Changes in interest rates and credit spreads could adversely affect JPMorganChase\u2019s earnings or its liquidity and capital levels.",
        "JPMorganChase identifies interest-rate and credit-spread changes as risks to earnings.",
        "return_on_equity",
        "return on equity",
        "In the lower scenario, pressure on earnings from rate and spread changes could reduce return on equity.",
    ),
]


def test_uncited_grade_does_not_survive_code_checks():
    ev = writer.evidence(
        [{"id": "business.c1", "text": "The company reports repeat orders.", "passage": "Repeat orders"}],
        [],
    )
    assert writer.check_sentence({"text": "The moat earns a grade of A.", "cites": ["business.c1"]}, ev)


def test_case_explanation_cannot_borrow_another_cases_basis():
    ev = writer.evidence([], [])
    ev["scenario:upper"] = {"kind": "scenario", "case": "upper", "numbers": set(), "text": "Upper scenario"}
    assert writer.check_sentence(
        {"text": "The lower scenario assumes stronger demand.", "cites": ["scenario:upper"]}, ev
    )


@pytest.mark.parametrize("issuer", ISSUERS, ids=["costco", "jpmorgan"])
def test_draft_and_independent_review_receive_saved_judgment_evidence(tmp_path, monkeypatch, issuer):
    ticker, cik, name, filed, accession, filing, passage, fact, driver, metric, driver_link = issuer
    company = {
        "ticker": ticker,
        "name": name,
        "cik": cik,
        "as_of": "2026-11-26",
        "fiscal_year_end": "1231",
        "sic_description": "Development fixture",
    }
    source = "sources/sec/excerpt.txt"
    web = "sources/web/synthetic.txt"
    sources = {
        source: {
            "kind": "sec",
            "title": "Annual report",
            "filed": filed,
            "accession": accession[:10] + "-" + accession[10:12] + "-" + accession[12:],
            "content": passage,
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{filing}",
        },
        web: {
            "kind": "web",
            "host": "synthetic.example",
            "published": "2026-11-14",
            "content": "The synthetic policy review remains open.",
        },
    }
    claims = [
        {"id": "business.c1", "agent": "business", "source": source, "type": "claim", "text": fact, "passage": passage},
        {
            "id": "risks.c1",
            "agent": "risks",
            "source": web,
            "type": "claim",
            "text": "A synthetic policy review remains open.",
            "passage": sources[web]["content"],
        },
    ]
    derived = scorecard.build(company, [], [])
    derived["market"]["valuation"]["status"] = "graded"  # the writer receives case values only with a graded letter
    archive = tmp_path / scorecard.FILENAME
    archive.write_text(json.dumps(derived), encoding="utf8")
    original = archive.read_bytes()
    # Synthetic model assumptions exercise three distinct precomputed case bindings.
    cases = ("lower", "base", "upper")
    val = {
        "assumptions": {driver: parameter(driver, (3, 5, 8), "company", "Synthetic rule", company["as_of"], [])},
        "scenarios": {
            case: {"per_share": per_share, "primary_driver": driver}
            for case, per_share in zip(cases, (40, 70, 100), strict=True)
        },
    }
    grade = {
        "text": "The business grade is withheld because the rubric has no eligible observations.",
        "cites": ["grade:business"],
    }
    risk = {
        "text": "In its November 14, 2026 report, synthetic.example says the synthetic policy review remains open.",
        "cites": ["risks.c1"],
    }
    unsupported = {"text": "The synthetic policy review reduced cash flow.", "cites": ["risks.c1"]}
    sentences = [
        {"text": f"The {case} scenario uses the synthetic rule for {metric}.", "cites": [f"scenario:{case}"]}
        for case in cases
    ]
    link = {"text": driver_link, "cites": ["scenario:lower", f"assumption:{driver}", "business.c1"]}
    unrelated = {"text": f"In the lower scenario, the policy review raises {metric}.", "cites": link["cites"]}
    swapped = {"text": f"The lower scenario assumes higher {metric}.", "cites": ["scenario:upper"]}

    def section(key, units):
        return {
            "key": key,
            "paragraphs": [{"heading": "", "sentences": [x]} for x in units],
            "tables": [],
            "meaning": {"heading": "", "sentences": []},
        }

    sections = [
        section("business", [{"text": fact, "cites": ["business.c1"]}]),
        section("financials", [grade]),
        section("outlook", [*sentences, link, unrelated, swapped]),
        section("risks", [risk, unsupported]),
    ]
    calls = []

    def write_stage(run, role, stage, **kwargs):
        assert (run, role, stage) == (tmp_path, "writing", "writer")
        prompt = kwargs["prompt"]
        calls.append(prompt)
        assert all(s in prompt for s in (filed, fact, "2026-11-14", '"status": "withheld"', "grade:factor:moat"))
        assert all(f"scenario:{case}" in prompt for case in cases)
        return agents.RunResult(stage, run_settings.OPUS, True, 0.0, 0.0, {"sections": sections})

    monkeypatch.setattr(agents, "run_stage", write_stage)
    assert writer.write(tmp_path, company, claims, [], val, sources).ok
    assert writer.write(tmp_path, company, claims, [], val, sources) is None
    assert len(calls) == 1
    draft = json.loads((tmp_path / "writer.json").read_bytes())
    contexts = writer.judgment_context(tmp_path, company, val)
    assert contexts["grade:business"]["record"]["grade"] == derived["business"]
    display_score = scorecard.load(tmp_path)
    display_score["market"]["technicals"].update(source_url="https://synthetic.example", instrument=ticker)
    assert writer.judgment_context(tmp_path, company, val, score=display_score) == contexts
    assert [
        contexts[f"scenario:{case}"]["record"]["assumptions"][f"assumption:{driver}"]["value"] for case in cases
    ] == ["3.0%", "5.0%", "8.0%"]
    ev = writer.evidence(claims, [], sources, val["assumptions"], judgments=contexts)
    # A scenario sentence follows the ordinary number rule: its own case's values are cited numbers, others are not.
    own = {"text": f"The lower scenario assumes {metric} of 3.0% and a value of $40.00.", "cites": ["scenario:lower"]}
    assert not writer.check_sentence(own, ev)
    assert writer.check_sentence({**own, "text": f"The lower scenario assumes {metric} of 5.0%."}, ev)
    assert writer.check_sentence({**own, "text": f"The lower scenario assumes {metric} of 3%."}, ev)
    shared = {"text": f"The {metric} assumption is 3.0%, 5.0% and 8.0%.", "cites": [f"assumption:{driver}"]}
    assert not writer.check_sentence(shared, ev)
    assert "(assumption worked out by code): lower 3.0%, base 5.0%, upper 8.0%. Method: Synthetic rule" in calls[0]
    assert writer.check_sentence({**own, "text": "The lower scenario is weaker than the upper scenario."}, ev) == ""
    assert writer.check_sentence({**own, "text": "The upper scenario is stronger than the lower scenario."}, ev)
    draft_clean, dropped = writer.check_report(draft, ev)
    assert [r["text"] for r in dropped] == [swapped["text"]]
    jobs = writer.bound_review_jobs(draft_clean, ev, sources, "review", writer.sentence_rules(contexts))
    link_job = next(job["block"] for job in jobs if driver_link in job["block"])
    assert all(item in link_job for item in (filed, passage, f"assumption:{driver}", "scenario:lower"))
    assert any("Published: 2026-11-14" in job["block"] and risk["text"] in job["block"] for job in jobs)
    assert all(
        any(f'"case": "{case}"' in job["block"] and s["text"] in job["block"] for job in jobs)
        for case, s in zip(cases, sentences, strict=True)
    )
    verdicts = {
        j["unit"]: (
            {"verdict": "unsupported", "reason": "No effect size or causation is established."}
            if any(bad["text"] in j["block"] for bad in [unsupported, unrelated])
            else {"verdict": "supported"}
        )
        for j in jobs
    }
    clean, discarded = writer.check_report(draft, ev, review={"verdicts": verdicts})
    published = [x["text"] for sec in clean["sections"] for p in sec["paragraphs"] for x in p["sentences"]]
    assert published == [fact, grade["text"], *(x["text"] for x in sentences), driver_link, risk["text"]]
    assert [r["text"] for r in discarded] == [unrelated["text"], swapped["text"], unsupported["text"]]
    html = report.build(
        {
            "company": company,
            "report": clean,
            "calcs": [],
            "figures": [],
            "sources": sources,
            "valuation": {},
            "scorecard": derived,
            "wall_minutes": 0,
            "usage": [],
            "review": {"verdicts": verdicts},
            "judgments": contexts,
            "claims": [{**c, "status": "kept", "checker": "Fixture"} for c in claims],
        }
    )
    assert all(report.esc(unit) in html for unit in published)
    assert report.esc(swapped["text"]) not in html
    assert report.esc(unsupported["text"]) not in html
    assert report.esc(unrelated["text"]) not in html
    (tmp_path / f"{ticker}-checked.html").write_text(html, encoding="utf8")
    assert archive.read_bytes() == original


def test_identical_date_cell_repair_gets_an_independent_verdict_after_resume(tmp_path, monkeypatch):
    from metis_lite import verify, writer_review

    company = {"name": "Fixture Co", "ticker": "FIX", "as_of": "2026-11-26"}
    passage = "Lee became President in January 2024."
    claim = {"id": "officer", "agent": "leadership", "text": passage, "passage": passage, "source": "proxy"}
    source = {"proxy": {"kind": "sec", "content": passage}}
    name = {"text": "Lee", "cites": ["officer"]}
    date = {"text": "January 2024", "cites": ["officer"]}
    table = {"title": "Officers", "columns": ["Name", "Since"], "rows": [{"cells": [name, date]}]}
    draft = {"sections": [{"key": "leadership", "paragraphs": [], "tables": [table]}]}
    verify.write_json(tmp_path / "writer.json", draft)
    repairs, date_jobs = [], []

    def request(_run, targets, *_args):
        target = next(t for t in targets if t["kind"] == "cell")
        repairs.append(target)
        return {target["id"]: {"heading": "", "sentences": [date]}}

    def judge(_run, jobs, _rules, _header, cache, cache_file, *_args, tag):
        for job in jobs:
            verdict = "supported"
            if 'column "Since"' in job["block"]:
                date_jobs.append((tag, job["key"]))
                if tag == "sentences":
                    verdict = "unclear"
                elif len(date_jobs) == 2:
                    continue  # Lost the first response to the independent repair check.
            cache[job["key"]] = {"verdict": verdict}
        cache_file.parent.mkdir(exist_ok=True)
        verify.write_json(cache_file, cache)

    monkeypatch.setattr(writer, "request_repairs", request)
    monkeypatch.setattr(verify, "judge", judge)
    args = (tmp_path, company, [claim], [], {}, source, [], lambda _: None, lambda _: None)
    assert not writer_review.review(*args)
    assert writer_review.review(*args)
    assert writer_review.review(*args)
    assert len(repairs) == 1
    assert [stage for stage, _ in date_jobs] == ["sentences", "targeted-repair", "targeted-repair"]
    assert date_jobs[0][1] != date_jobs[1][1] == date_jobs[2][1]
    review = json.loads((tmp_path / "writer_review.json").read_bytes())
    clean, _ = writer.check_report(review["repaired_draft"], writer.evidence([claim], [], source), review=review)
    assert clean["sections"][0]["tables"][0]["rows"][0]["cells"] == [name, date]


def test_report_instructions_keep_measure_scope_and_status_with_the_claim():
    research = output_schema.stage_instructions("research")
    writing = output_schema.stage_instructions("write-report")
    assert "project milestones" in research and "reversals" in research
    assert "named products" in writing and "whole category" in writing
    assert "taxable-equivalent" in writing and "base year" in writing
    assert "latest dated status" in writing and "once across sections" in writing
