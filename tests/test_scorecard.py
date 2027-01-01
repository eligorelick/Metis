"""Scorecard tests with synthetic filing and market fixtures."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from metis_lite import (
    agents,
    binding,
    filing_recovery,
    financial_factors,
    financial_history,
    input_confidence,
    meaning,
    pipeline,
    report_inputs,
    report_presentation,
    scorecard,
    scorecard_evidence,
    scorecard_inputs,
    structured,
    verify,
    writer,
    xbrl_facts,
)
from metis_lite.figures import filed_authority
from metis_lite.report_presentation import _plain_reason
from metis_lite.scorecard import BANK, GENERAL, PAYOUT_POINTS, POINTS, build, interpolate
from metis_lite.scorecard_evidence import assess, qualitative
from tools import check_score_dispersion
from tools.check_score_dispersion import ceiling_ok

COMPANY = {"ticker": "TEST", "cik": 1, "as_of": "2026-02-20", "playbook": None, "sic": "5331"}
YEARS = ["2022-12-31", "2023-12-31", "2024-12-31", "2025-12-31"]


def check_findings(sources, claims, company=COMPANY, history=None):
    scorecard_evidence.bind_claims(claims, company, sources, history or {})
    for claim in claims:
        claim.update(checker="fixture", check_reason="The source supports the classification.")
        claim["scorecard_verdict"] = scorecard_evidence.verdict_digest(claim, sources[claim["source"]])


@pytest.mark.parametrize("change", ["duplicate", "verdict", "text", "checker", "source"])
def test_pricing_requires_distinct_findings_with_their_own_unchanged_verdict(change):
    passages = ["Unit prices rose 5% without a drop in orders.", "Gross margin held through higher input costs."]
    pages = ["sources/web/prices.txt", "sources/web/margins.txt"]
    sid = pages[0]
    sources = {
        page: dict(
            kind="web",
            host="example.org",
            published="2026-01-16",
            url="https://example.org/" + page,
            content=" ".join(passages),
            id=page,
        )
        for page in pages
    }
    claims = [
        dict(
            id=str(i),
            source=pages[i],
            status="kept",
            question="scorecard.pricing.favorable",
            passage=p,
            text=p,
            score_event=str(i),
        )
        for i, p in enumerate(passages)
    ]
    check_findings(sources, claims)
    assert qualitative(COMPANY, sources, claims, {})["pricing"]["score"] == 100
    if change == "duplicate":
        claims[1]["passage"] = claims[1]["text"] = passages[0]
        check_findings(sources, claims)
    elif change == "source":
        sources[sid]["content"] += " Updated after the review."
    else:
        claims[1].update(
            {"verdict": {"scorecard_verdict": "wrong"}, "text": {"text": "Changed."}, "checker": {"checker": "none"}}[
                change
            ]
        )
    assert qualitative(COMPANY, sources, claims, {})["pricing"]["score"] is None
    assert qualitative(COMPANY, sources, claims, {}, {})["pricing"]["score"] is None


def test_checker_receives_proposed_scorecard_classification():
    source = {"kind": "sec", "form": "10-K", "filed": "2026-02-01"}
    finding = {
        "id": "controls.1",
        "type": "claim",
        "text": "Management identified a material weakness.",
        "source": "annual",
        "passage": "Management identified a material weakness.",
        "question": "scorecard.controls_audit.adverse",
        "score_event": "control failure",
    }
    adverse = verify.item_block(finding, {"annual": source})
    favorable = verify.item_block({**finding, "question": "scorecard.controls_audit.favorable"}, {"annual": source})
    assert "scorecard.controls_audit.adverse" in adverse
    assert "scorecard.controls_audit.favorable" in favorable
    assert "control failure" in favorable
    pricing = verify.item_block(dict(finding, question="scorecard.pricing.mixed"), {"annual": source})
    assert scorecard_evidence.GUIDES["pricing"] in pricing
    assert "ASC 280" not in pricing and "10%" in pricing


@pytest.mark.parametrize("verdict, expected", [("supported", 100), ("unsupported", None)])
def test_structured_leadership_finding_requires_its_own_checker_verdict(tmp_path, monkeypatch, verdict, expected):
    sid = "sources/sec/annual_item-8.txt"
    quote = "In our opinion, the company maintained effective internal control over financial reporting."
    sources = {
        name: source(name, content)
        for name, content in {
            sid: quote,
            "sources/sec/annual_item-9.txt": "Changes in accountants.",
            "sources/sec/annual_item-9A.txt": "Management evaluated controls.",
        }.items()
    }
    for name, src in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src["content"], encoding="utf-8")
    verify.write_json(tmp_path / "sources/sec_index.json", list(sources.values()))
    ordinary = {
        "id": "ordinary",
        "question": "G06.13",
        "text": "Scorecard (controls_audit, favorable): " + quote,
        "source": sid,
        "passage": quote,
    }
    finding = {
        **ordinary,
        "id": "audit",
        "question": "scorecard.controls_audit.favorable",
        "score_event": "effective_controls",
        "score_candidate": "",
    }
    verify.write_json(tmp_path / "agents/leadership.json", {"claims": [ordinary], "scorecard_findings": [finding]})
    repair = {**finding, "question": "G06.13", "text": quote}
    verify.write_json(tmp_path / "agents/repairs/leadership.json", {"claims": [repair], "asked": [repair["id"]]})

    def judge(_directory, jobs, _rules, _header, cache, *_args, **_kwargs):
        assert len(jobs) == 2
        for job in jobs:
            scoped = job["id"] == "leadership.audit"
            assert ("scorecard.controls_audit.favorable" in job["block"]) == scoped
            cache[job["key"]] = {
                "model": "fixture",
                "verdict": verdict if scoped else "supported",
                "reason": "Fixture independent review.",
            }
        return []

    monkeypatch.setattr(verify, "judge", judge)
    checked, _ = verify.verify(tmp_path, "Fixture", scorecard_company=COMPANY)
    slot = qualitative(COMPANY, sources, checked, {}, {})["controls_audit"]
    assert slot["score"] == expected
    assert [f["id"] for f in slot["findings"]] == (["leadership.audit"] if expected is not None else [])


@pytest.mark.parametrize(
    ("answers", "kept"),
    [
        (["statement only"], True),
        (["statement only", "unsupported"], False),
        (["unsupported", "statement only"], False),
        (["unclear", "statement only"], False),
        (["supported", "statement only"], True),
        (["statement only", "supported"], True),
    ],
)
def test_a_true_statement_whose_label_is_refused_stays_as_research_without_a_grade(
    tmp_path, monkeypatch, answers, kept
):
    """The checker could once only accept or refuse a fact and its label together."""
    sid, quote = "sources/sec/annual_item-7.txt", "In a survey, 97% of members said that they plan to renew."
    path = tmp_path / sid
    path.parent.mkdir(parents=True)
    path.write_text(quote, encoding="utf-8")
    verify.write_json(tmp_path / "sources/sec_index.json", [source(sid, quote)])
    finding = {"id": "f", "question": "scorecard.retention.favorable", "text": quote, "source": sid, "passage": quote,
               "score_event": "renewal", "score_candidate": ""}  # fmt: skip
    ordinary = {"id": "o", "question": "G06.13", "text": quote, "source": sid, "passage": quote}
    verify.write_json(tmp_path / "agents/business.json", {"claims": [ordinary], "scorecard_findings": [finding]})

    def stage(_run, _stage, name, **k):
        """Give the same answers for every item, as the checker's own schema allows them."""
        allowed = k["schema"]["properties"]["verdicts"]["items"]["properties"]["verdict"]["enum"]
        assert set(answers) <= set(allowed)
        rows = [dict(id=f"business.{i}", verdict=v, reason="r") for i in "fo" for v in answers]
        return agents.RunResult(name, "m", True, 1.0, 0.1, output={"verdicts": rows}, tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    items = {i["id"]: i for i in verify.verify(tmp_path, "Fixture", scorecard_company=COMPANY)[0]}
    assert items["business.o"]["status"] == "dropped"  # an ordinary claim has no label to refuse
    fact = items["business.f"]
    assert (fact["status"] == "kept") == kept
    if kept:
        assert not fact["question"] and "scorecard_verdict" not in fact
    slot = qualitative(COMPANY, {sid: source(sid, quote)}, list(items.values()), {}, {})["retention"]
    assert slot["score"] is None and not slot["findings"]


def test_scorecard_research_repairs_a_finding_quoted_from_another_issuers_filing(tmp_path, monkeypatch):
    from metis_lite import research

    company = {**COMPANY, "name": "Fixture"}
    prior = "sources/sec/rival_item-7.txt"
    current = "sources/sec/current_item-7.txt"
    passage = "Member renewal rates were negatively affected by a growing share of online sign-ups."
    filings = {
        name: source(name, text)
        for name, text in {
            **{f"sources/sec/current_item-{item}.txt": "Annual report section." for item in ("1", "1A", "8")},
            current: passage,
        }.items()
    }
    filings[prior] = {**source(prior, passage), "accession": "rival", "rival": "RIV"}
    for name, filing in filings.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(filing["content"], encoding="utf-8")
    verify.write_json(tmp_path / "sources/sec_index.json", list(filings.values()))
    claim = {
        "id": "renewal",
        "question": "scorecard.retention.adverse",
        "score_event": "online_signups",
        "score_candidate": "",
        "source": prior,
        "text": passage,
        "passage": passage,
    }
    (tmp_path / "agents/repairs").mkdir(parents=True)
    verify.write_json(tmp_path / "agents/business.json", {"claims": [claim]})
    seen = []

    def judge(_directory, jobs, _rules, _header, cache, *_args, **_kwargs):
        for job in jobs:
            seen.append(job["block"])
            cache[job["key"]] = {"model": "fixture", "verdict": "supported", "reason": "The filed passage supports it."}
        return []

    def repair(run, _company, agent, failed, *_):
        [old] = failed
        assert old["source"] == prior and old["reason"] == scorecard_evidence.INELIGIBLE
        saved = {"claims": [{**claim, "source": current}], "asked": [claim["id"]]}
        verify.write_json(run / f"agents/repairs/{agent}.json", saved)

    monkeypatch.setattr(verify, "judge", judge)
    monkeypatch.setattr(research, "repair", repair)
    [verified] = pipeline._check_research(tmp_path, company, {}, lambda _: None, None)
    assert len(seen) == 1 and f"Cited source ID: {current}" in seen[0]
    assert verified["source"] == current and verified["status"] == "kept"
    slot = qualitative(company, filings, [verified], {}, {})["retention"]
    assert slot["findings"][0]["passage"] == passage
    assert (
        slot["score"] is None and slot["reason"] == scorecard_evidence.TOO_FEW
    )  # one finding cannot decide a moat area


@pytest.mark.parametrize(
    ("page", "counted"),
    [
        ({}, True),
        ({"published": ""}, False),
        ({"published": "2026-03-01"}, False),
        ({"published": "15 January 2026"}, False),
        ({"host": ""}, False),
        ({"kind": "sec", "url": "https://www.sec.gov/Archives/edgar/data/2/0002/x.htm"}, False),
    ],
    ids=["dated-named", "undated", "after-cutoff", "unparsed-date", "no-publisher", "other-issuer-filing"],
)
def test_dated_attributed_web_research_can_fill_a_slot_and_pull_it_down(page, counted):
    web = "sources/web/survey.txt"
    churn = "Member churn doubled after the fee increase, according to the survey."
    sources = {
        web: {
            "id": web,
            "kind": "web",
            "host": "www.example-news.com",
            "published": "2026-01-15",
            "url": "https://www.example-news.com/survey",
            "content": churn,
            **page,
        },
        "_item-7.txt": source("_item-7.txt", "Renewal rates stayed at 93%."),
    }
    filed = {
        "id": "filed",
        "question": "scorecard.retention.favorable",
        "source": "_item-7.txt",
        "passage": "Renewal rates stayed at 93%.",
        "text": "Renewal rates of 93% show members stay.",
        "status": "kept",
    }
    found = {**filed, "id": "web", "question": "scorecard.retention.adverse", "source": web, "passage": churn}
    found["text"] = "Churn doubled after a price rise, which shows weak retention."
    items = [{**found, "status": "passage ok"}]
    scorecard_evidence.bind_claims(items, COMPANY, sources, {})
    assert bool(items[0]["question"] and items[0]["status"] == "passage ok") is counted  # an undated page has no label
    check_findings(sources, [filed, found])
    assert qualitative(COMPANY, sources, [filed], {})["retention"]["score"] is None  # one finding cannot decide
    slot = qualitative(COMPANY, sources, [filed, found], {})["retention"]
    assert slot["score"] == (50 if counted else None)  # the balance of a favorable and an adverse finding
    if counted:
        [adverse] = slot["adverse"]
        assert (adverse["filed"], adverse["url"], adverse["source"]) == ("2026-01-15", sources[web]["url"], web)
        html = report_presentation.finding(adverse, sources, {})
        assert ">www.example-news.com, published 2026-01-15</a>" in html


def test_checked_financial_finding_renders_from_the_saved_scorecard(tmp_path):
    company = {**COMPANY, "ticker": "COST", "cik": 909832}
    sid = "sources/sec/10-K_2026-10-07_item-7.txt"
    passage = (
        "The increase was primarily due to higher operating\nincome, as well as reduced net investment "
        "in merchandise inventories. The latter was a result of faster inventory turns and improved "
        "payment terms with suppliers."
    )
    filing = {
        **source(sid, passage, "2026-10-07"),
        "accession": "0000909832-26-000093",
        "url": "https://www.sec.gov/Archives/edgar/data/909832/000090983226000093/cost.htm",
    }
    company["as_of"] = "2026-11-27"
    claim = {
        "id": "financials.SC-working-capital",
        "question": "scorecard.feature.working_capital",
        "score_event": "inventory_turns",
        "score_candidate": "",
        "status": "kept",
        "checker": "fixture",
        "check_reason": "The filing identifies the causes of the reduced inventory investment.",
        "source": sid,
        "text": "Faster inventory turns and better supplier terms lowered inventory investment.",
        "passage": passage,
    }
    claim["scorecard_verdict"] = scorecard_evidence.verdict_digest(claim, filing)
    rows = [
        fig(metric, day, value)
        for day in YEARS
        for metric, value in (("revenue", 100), ("operating_cash_flow", 15), ("capital_expenditures", 5))
    ]
    for row in rows:
        row["authority"]["cik"] = str(company["cik"])
    sources = {sid: filing}
    result = scorecard.save(tmp_path, company, rows, [], [claim], sources, {}, {})
    factor = factors(result)["cash_generation"]
    [record] = factor["evidence"]
    assert factor["grade"]["status"] == "graded"
    assert record["passage"] == passage and record["source"] == sid
    fingerprint = record["fingerprint"]
    assert fingerprint
    inputs = report_inputs.Inputs(tmp_path, company, rows, [], [claim], sources)
    assert inputs.score({})["status"] == "calculated"
    context_id = "grade:factor:cash_generation"
    prior_judgment = writer.judgment_context(tmp_path, company, {}, score=result)[context_id]
    archive = tmp_path / "scorecard.json"
    verify.write_json(archive, result)
    before = archive.read_bytes()
    replayed = inputs.score({})
    assert replayed["status"] == "calculated"
    assert writer.judgment_context(tmp_path, company, {}, score=replayed)[context_id] == prior_judgment
    ev = {}
    html = report_presentation.factor_block(factors(replayed)["cash_generation"], sources, ev)
    assert "Quoted passage" in html and filing["url"] in html and claim["text"] in html
    assert ev["report:finding:" + fingerprint]["text"] == passage
    assert archive.read_bytes() == before
    for invalid in ({"fingerprint": "altered"}, {"passage": ""}, {"passage": "different passage"}):
        factor["evidence"] = [{**record, **invalid}]
        verify.write_json(archive, result)
        assert inputs.score({})["status"] == "unbound"


@pytest.mark.parametrize(
    ("cik", "identifier", "passage", "rival"),
    [
        (
            104169,
            "rivals.WMT-strategy-1",
            "our commitment to price leadership, which has been and will remain a cornerstone of our business",
            "WMT",
        ),
        (
            1018724,
            "rivals.AMZN-comp-1",
            "We believe that the principal competitive factors in our retail businesses include selection, price, "
            "and convenience, including fast and reliable fulfillment.",
            "AMZN",
        ),
        (909832, "financials.SC-working-capital", "", ""),
    ],
    ids=["walmart-rival", "amazon-rival", "costco-missing-passage"],
)
def test_finding_without_eligible_bound_passage_supplies_no_score_evidence(cik, identifier, passage, rival):
    company = {**COMPANY, "cik": 909832, "ticker": "COST"}
    sid = "sources/sec/annual_item-7.txt"
    filing = {
        **source(sid, passage or "Cash from operations rose."),
        "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/annual.htm",
        "rival": rival,
    }
    claim = {
        "id": identifier,
        "question": "scorecard.feature.working_capital",
        "status": "kept",
        "passage": passage,
        "source": sid,
        "text": "Proposed working capital modifier.",
    }
    if not rival:
        claim.pop("passage")
    result = build(company, [], [], sources={sid: filing}, claims=[claim])
    assert not factors(result)["cash_generation"]["evidence"]


@pytest.mark.parametrize(
    ("ticker", "cik", "question", "replacement_question", "statement", "passage", "verdict", "expected"),
    [
        (
            "COST",
            909832,
            "scorecard.pricing.favorable",
            "",
            "The fee increase added to membership income growth in both years.",
            "The fee income increase accounted for approximately 30% and 40% of membership income growth during "
            "2026 and 2025.",
            "supported",
            100,
        ),
        (
            "WMT",
            104169,
            "scorecard.pricing.favorable",
            "G08.03",
            "Walmart calls price leadership a cornerstone of its business.",
            "our commitment to price leadership, which has been and will remain a cornerstone of our business",
            "unsupported",
            None,
        ),
        (
            "AMZN",
            1018724,
            "scorecard.cost_distribution.favorable",
            "scorecard.retention.favorable",
            "Amazon identifies fast and reliable fulfillment as a competitive factor.",
            "We believe that the principal competitive factors in our retail businesses include selection, price, "
            "and convenience, including fast and reliable fulfillment.",
            "unsupported",
            None,
        ),
    ],
    ids=["costco-fee-increase", "walmart-price-strategy", "amazon-fulfillment"],
)
def test_repaired_research_requires_a_verdict_on_the_original_classification(
    tmp_path, monkeypatch, ticker, cik, question, replacement_question, statement, passage, verdict, expected
):
    company = {**COMPANY, "ticker": ticker, "cik": cik, "name": ticker}
    slot = question.split(".")[1]
    sid = "sources/sec/annual_item-7.txt"
    filings = {
        name: {**source(name, content), "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/filing"}
        for name, content in {
            **{f"sources/sec/annual_item-{item}.txt": "Annual report section." for item in ("1", "1A", "8")},
            sid: passage,
        }.items()
    }
    for name, record in filings.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record["content"], encoding="utf-8")
    verify.write_json(tmp_path / "sources/sec_index.json", list(filings.values()))
    claim = {
        "id": "finding",
        "question": question,
        "text": statement + " This is a stronger claim than the passage supports.",
        "source": sid,
        "passage": passage,
        "score_event": "original_event",
        "score_candidate": "",
    }
    (tmp_path / "agents/repairs").mkdir(parents=True)
    verify.write_json(tmp_path / "agents/business.json", {"claims": [claim]})
    fix = {"id": "finding", "question": replacement_question, "text": statement, "source": sid, "passage": passage}
    verify.write_json(tmp_path / "agents/repairs/business.json", {"claims": [fix], "asked": ["finding"]})

    def judge(_directory, jobs, _rules, _header, cache, *_args, **_kwargs):
        [job] = jobs
        assert f"Proposed scorecard classification: {question}. Event: original_event." in job["block"]
        assert f"Statement: {statement}" in job["block"]
        cache[job["key"]] = {"model": "fixture", "verdict": verdict, "reason": "Checked classification fixture."}
        return []

    monkeypatch.setattr(verify, "judge", judge)
    [checked], _ = verify.verify(tmp_path, company["name"], scorecard_company=company)
    assert ("scorecard_verdict" in checked) == (expected is not None)
    found = qualitative(company, filings, [checked], {}, {})[slot]["findings"]  # one finding alone grades no moat area
    assert [scorecard_evidence.ANCHORS[f["stance"]] for f in found] == ([] if expected is None else [expected])


def test_saved_adverse_evidence_crosses_report_directories(tmp_path, monkeypatch):
    sid = "update_main.txt"
    passage = "We identified a material weakness in inventory reporting."
    filings = {f"_item-{i}.txt": source(f"_item-{i}.txt", "Annual filing.") for i in (8, 9, "9A")}
    filings[sid] = {**source(sid, passage, "2026-02-10"), "form": "8-K", "accession": "update"}
    claims = [
        {
            "id": "weakness",
            "type": "claim",
            "source": sid,
            "passage": passage,
            "text": passage,
            "question": "scorecard.controls_audit.adverse",
            "score_event": "inventory",
        }
    ]
    _attach_candidate_ids(COMPANY, filings, claims, "controls_audit")
    target = claims[0]["score_candidate"]
    rows = [
        fig(metric, day, value)
        for day, revenue in zip(YEARS, (150, 130, 110, 90), strict=True)
        for metric, value in (
            ("revenue", revenue),
            ("operating_income", -10),
            ("common_income", 10),
            ("operating_cash_flow", 1),
            ("capital_expenditures", 4),
        )
    ]
    rows.extend(
        fig(metric, YEARS[-1], value, stock=True)
        for metric, value in (
            ("total_assets", 100),
            ("cash_investments_total", 1),
            ("long_term_debt_total", 70),
            ("finance_lease_total", 0),
        )
    )
    rows.extend(
        fig("common_shares_outstanding", day, value, stock=True, unit="shares")
        for day, value in zip((YEARS[0], YEARS[-1]), (100, 145), strict=True)
    )

    def judge(_dir, jobs, _rules, _header, cache, _file, *_args, **_kwargs):
        for job in jobs:
            block = job["block"]
            if job["id"] == "wrong-resolution":
                assert target in block and passage in block and "payroll" in block
            if job["id"] == "weakness":
                assert target in block and "Candidate trigger: identified a material weakness" in block
            verdict = "unsupported" if job["id"] in ("wrong-resolution", "irrelevant-screen") else "supported"
            cache[job["key"]] = {"model": "fixture", "verdict": verdict, "reason": "Fixture checker verdict."}
        return []

    monkeypatch.setattr(verify, "judge", judge)

    def save(name, company, sources, items=(), *, history_root=tmp_path, after_check=None):
        run = tmp_path / name
        run.mkdir()
        items = [dict(item) for item in items]
        for key, value in sources.items():
            (run / key).write_text(value["content"], encoding="utf-8")
        verify.code_check(items, sources, run)
        prior = scorecard.prior_evidence(run, company, history_root)
        scorecard_evidence.bind_claims(items, company, sources, prior)
        verify.run_checker(run, items, sources, "Fixture")
        if after_check:
            after_check(items)
        scorecard.save(run, company, rows, [], items, sources, {}, {}, history_root=history_root)
        return scorecard.load(run)

    def controls(result):
        return factors(result)["leadership"]["slots"][0]

    first = save("TEST-2026-02-20", COMPANY, filings, claims)
    assert first["qualitative_history"]["status"] == "no_prior_report"
    assert first["business"]["letter"] == "F"

    later = {**COMPANY, "as_of": "2027-02-20"}
    annual = {key: {**value, "filed": "2027-02-01", "accession": "new"} for key, value in filings.items() if key != sid}
    aged = save("TEST-2027-02-20", later, annual)
    for key in ("score", "letter"):
        assert aged["business"][key] == first["business"][key]
    assert controls(aged)["adverse"][0]["accession"] == "update"
    sparse = save("sparse", later, {"_item-8.txt": annual["_item-8.txt"]})
    assert controls(sparse)["score"] == 0  # an active adverse finding is the floor, whatever else is missing
    assert sparse["business"]["score"] == first["business"]["score"]
    isolated = save("validation", later, annual, history_root=None)
    assert isolated["qualitative_history"]["status"] == "disabled"
    assert not controls(isolated)["adverse"]
    holdout = save("holdout", {**later, "excluded_accessions": []}, annual)
    assert holdout["qualitative_history"]["status"] == "disabled"
    assert not controls(holdout)["adverse"]

    repeat = {**filings[sid], "filed": "2027-02-10", "accession": "repeat"}
    repeated = save("repeat", later, {**annual, sid: repeat}, [{**claims[0], "id": "repeat"}])
    assert len({f["event"] for f in controls(repeated)["retained_findings"]}) == 1
    assert repeated["business"]["score"] == aged["business"]["score"]
    assert {f["accession"] for f in controls(repeated)["adverse"]} == {"update", "repeat"}

    def resolve(name, text, filed="2027-02-12", candidate=target):
        return save(
            name,
            later,
            {**annual, sid: {**repeat, "content": text, "filed": filed, "accession": name}},
            [
                {
                    "id": name,
                    "type": "claim",
                    "source": sid,
                    "passage": text,
                    "text": text,
                    "question": "scorecard.controls_audit.resolution",
                    "score_candidate": candidate,
                    "score_event": "inventory",
                }
            ],
        )

    assert controls(resolve("wrong-resolution", "We completed remediation of the payroll control issue."))["adverse"]
    assert controls(
        resolve(
            "wrong-target", "We completed remediation of the inventory reporting control.", candidate="unrelated-id"
        )
    )["adverse"]
    assert controls(
        resolve("too-early", "We completed remediation of the inventory reporting control.", filed="2026-02-10")
    )["adverse"]
    resolved = resolve("correct-resolution", "We completed remediation of the inventory reporting control.")
    assert len(controls(resolved)["resolved_findings"]) == 2
    assert not controls(resolved)["adverse"]
    assert not controls(save("after-resolution", later, annual))["adverse"]
    resurrected = save("old-excerpt", later, filings, [{**claims[0], "id": "old-excerpt"}])
    assert not controls(resurrected)["adverse"]
    earlier = save("backdated", {**COMPANY, "as_of": "2026-02-15"}, filings)
    assert earlier["qualitative_history"]["status"] == "no_prior_report"
    assert not controls(earlier)["adverse"]
    in_between = save("pre-resolution", {**COMPANY, "as_of": "2027-02-11"}, annual)
    assert {f["accession"] for f in controls(in_between)["adverse"]} == {"update"}

    other = save("other", {**later, "cik": 2}, annual)
    assert other["qualitative_history"]["status"] == "no_prior_report"
    assert not controls(other)["adverse"]
    assert any(
        "controls_audit" in row["checked_negative_slots"]
        for row in resurrected["qualitative_history"]["reports"][later["as_of"]]
    )

    # A correct-looking candidate ID cannot clear a hit with an unsupported dismissal.
    screened = {
        **claims[0],
        "id": "irrelevant-screen",
        "text": "Management filed its report.",
        "question": "scorecard.controls_audit.screened",
    }
    clean_root = tmp_path / "clean"
    clean_root.mkdir()
    failed = save("clean/rejected", COMPANY, filings, [screened], history_root=clean_root)
    assert controls(failed)["unresolved_hits"] == [target]
    assert not controls(failed)["adverse"]
    mismatched = {**claims[0], "id": "unbound", "score_candidate": "wrong"}
    missing = save("clean/incomplete", COMPANY, filings, [mismatched], history_root=clean_root)
    assert controls(missing)["unresolved_hits"] == [target]
    changed = save(
        "clean/replayed",
        COMPANY,
        filings,
        [{**screened, "id": "changed-disposition"}],
        history_root=clean_root,
        after_check=lambda items: items[0].update(question="scorecard.controls_audit.favorable"),
    )
    assert controls(changed)["unresolved_hits"] == [target]
    assert not controls(save("clean/next", later, annual, history_root=clean_root))["adverse"]

    concurrent_root = tmp_path / "concurrent"
    concurrent_root.mkdir()

    def report(accession):
        update = {**filings[sid], "accession": accession}
        save(f"concurrent/{accession}", COMPANY, {**filings, sid: update}, claims, history_root=concurrent_root)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(report, ["one", "two"]))
    active = save("concurrent/next", later, annual, history_root=concurrent_root)
    assert {f["accession"] for f in controls(active)["adverse"]} == {"one", "two"}


def test_pipeline_start_carries_evidence_from_custom_run_to_default_sibling(tmp_path, monkeypatch, fake_clis):
    monkeypatch.setattr(
        pipeline,
        "_reader_figures",
        lambda _r, _c, _i, figures, history, _checks, sources, _log: (figures, history, sources),
    )
    monkeypatch.setenv("EDGAR_CONTACT", "Fixture contact fixture@example.test")
    root = tmp_path / "runs"
    root.mkdir()
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    monkeypatch.setattr(pipeline.research, "run_all", lambda *args, **kwargs: {})
    monkeypatch.setattr(pipeline, "pick_rivals", lambda *args: [])
    monkeypatch.setattr(pipeline, "financial_figures", lambda *args, **kwargs: ([], [], {"figure_checks": []}))
    monkeypatch.setattr(pipeline, "estimate", lambda *args: {"calcs": [], "research_only": "fixture"})
    monkeypatch.setattr(pipeline.writer, "write", lambda *args: None)

    def judge(_dir, jobs, _rules, _header, cache, _file, *_args, **_kwargs):
        for job in jobs:
            assert "Candidate trigger: identified a material weakness" in job["block"]
            cache[job["key"]] = {
                "model": "fixture",
                "verdict": "supported",
                "reason": "The cited weakness is material.",
            }
        return []

    monkeypatch.setattr(verify, "judge", judge)

    def stage(run, day, annual_date, adverse):
        (run / "sources").mkdir(parents=True)
        company = {**COMPANY, "as_of": day, "name": "Fixture", "history": True, "statement_method": structured.METHOD}
        verify.write_json(run / "company.json", company)
        sources = {
            f"_item-{key}.txt": source(f"_item-{key}.txt", "Annual filing.", annual_date) for key in (8, 9, "9A")
        }
        if adverse:
            sid = "update.txt"
            quote = "We identified a material weakness in inventory reporting."
            sources[sid] = {**source(sid, quote, "2026-02-10"), "form": "8-K", "accession": "update"}
            claim = {
                "id": "weakness",
                "source": sid,
                "passage": quote,
                "text": quote,
                "question": "scorecard.controls_audit.adverse",
                "score_event": "inventory",
            }
            _attach_candidate_ids(company, sources, [claim], "controls_audit")
            (run / "agents").mkdir()
            verify.write_json(run / "agents" / "leadership.json", {"claims": [claim]})
        for key, filing in sources.items():
            (run / key).write_text(filing["content"], encoding="utf-8")
        verify.write_json(run / "sources" / "sec_index.json", list(sources.values()))

    first = root / "custom-report"
    stage(first, "2026-02-20", "2026-02-01", True)
    pipeline.run("TEST", first)
    default = root / f"TEST-{date.today().isoformat()}"
    stage(default, "2027-02-20", "2027-02-01", False)
    assert pipeline.run("TEST") == default
    result = scorecard.load(default)
    assert result["qualitative_history"]["reports"]["2026-02-20"][0]["run"] == first.name
    assert factors(result)["leadership"]["slots"][0]["adverse"][0]["accession"] == "update"


def fig(
    metric, end, value, *, start=None, stock=False, basis=None, filed="2026-02-01", accession="0001-26-001", unit="USD"
):
    if start is None:
        start = "" if stock else end[:4] + "-01-01"
    authority = filed_authority(
        cik="1",
        metric=metric,
        basis=basis
        or ("dei:EntityCommonStockSharesOutstanding" if metric == "common_shares_outstanding" else "us-gaap:" + metric),
        start=start,
        end=end,
        filed=filed,
        accession=accession,
        unit=unit,
        scale="units",
        value=value,
        source="source",
        passage=f"{metric} {value}",
    )
    return {
        "id": f"{metric}.{end}.{accession}.{value}",
        "authority": authority,
        "value": value,
        "metric": metric,
        "period_end": end,
        "period_start": start,
        "currency": authority["currency"],
        "unit": unit,
        "period_type": "balance_sheet_date" if stock else "fiscal_year",
    }


def _years_of(metric, values):
    return [fig(metric, day, value) for day, value in zip(YEARS[-len(values) :], values, strict=True)]


def factors(result):
    return {f["id"]: f for f in result["factors"]}


@pytest.mark.parametrize("stub", [True, False])
def test_growth_across_a_changed_fiscal_year_needs_the_filed_transition_period(stub):
    # June year ends until 2023, a filed half year, then December year ends.
    years = [("2021-07-01", "2022-06-30", 100), ("2022-07-01", "2023-06-30", 110),
             ("2024-01-01", "2024-12-31", 130), ("2025-01-01", "2025-12-31", 140)]  # fmt: skip
    rows = [fig("revenue", end, value, start=start) for start, end, value in years]
    if stub:
        rows.append({**fig("revenue", "2023-12-31", 58, start="2023-07-01"), "period_type": "part_year"})
    growth = factors(build(COMPANY, rows, [], fiscal_years=[end for _, end, _ in years]))["growth"]
    if stub:
        assert growth["value"] == pytest.approx(100 * (1.4 ** (365.2425 / 1280) - 1))  # 1,280 days, not three years
        assert growth["reason"] == "Revenue CAGR (2022-06-30 to 2025-12-31, annualized)."
        assert any("transition period 2023-07-01 to 2023-12-31" in note for note in growth["notes"])
    else:
        assert growth["score"] is None and "Fiscal-year gap" in growth["reason"]


def test_selects_one_total_revenue_concept_before_filing_dates():
    total = [fig("revenue", y, v, basis="us-gaap:Revenues") for y, v in zip(YEARS, (100, 109, 118, 130), strict=True)]
    contracts = [
        fig("revenue", y, 85, basis="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax") for y in YEARS
    ]
    revision = fig("revenue", YEARS[-2], 119, basis="us-gaap:Revenues", filed="2026-02-10", accession="revision")
    income = _years_of("operating_income", (10.9, 11.9, 13))
    result = build(COMPANY, total + contracts + [revision, *income], [])
    growth = factors(result)["growth"]
    assert result["rubric_version"] == scorecard.VERSION
    assert growth["value"] == pytest.approx(100 * (1.3 ** (1 / 3) - 1))
    assert [row["value"] for row in growth["inputs"]] == [100, 109, 119, 130]
    assert "revision" in " ".join(growth["notes"])
    assert factors(result)["profitability"]["value"] == pytest.approx(100 * 35.8 / 358)


@pytest.mark.parametrize(("opening", "ending", "expected"), [(100, 0, -100), (100, -1, None), (0, 120, None)])
def test_growth_domain(opening, ending, expected):
    rows = [fig("revenue", y, v) for y, v in zip(YEARS, (opening, 0, 110, ending), strict=True)]
    assert factors(build(COMPANY, rows, []))["growth"]["value"] == expected


def test_rejects_a_change_in_business_perimeter():
    rows = [fig("revenue", y, 100) for y in YEARS]
    rows[0]["scope"] = "includes discontinued operations"
    rows[1]["scope"] = rows[2]["scope"] = rows[3]["scope"] = "continuing operations"
    assert factors(build(COMPANY, rows, []))["growth"]["score"] is None


def test_cash_margin_counts_total_or_disjoint_parts_and_requires_capex():
    rows = [
        fig(metric, end, value)
        for end in YEARS[1:]
        for metric, value in (("revenue", 100), ("operating_cash_flow", 20), ("common_income", -30))
    ]
    first, middle, latest = YEARS[1:]
    rows += [
        fig("capital_expenditures", first, 15, basis="us-gaap:PaymentsToAcquireProductiveAssets"),
        fig("capital_expenditures", first, 12, basis="us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"),
        fig("capital_expenditures", middle, 10, basis="us-gaap:PaymentsToAcquireOilAndGasProperty"),
        fig("capital_expenditures", middle, 5, basis="us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment"),
        fig("capital_expenditures", middle, 3, basis="us-gaap:PaymentsToDevelopSoftware"),
        fig("capital_expenditures", middle, 7, basis="us-gaap:PaymentsToAcquireIntangibleAssets"),
    ]
    assert factors(build(COMPANY, rows, []))["cash_generation"]["score"] is None
    scored = factors(build(COMPANY, rows + [fig("capital_expenditures", latest, 0)], []))["cash_generation"]
    assert scored["value"] == 9
    assert scored["score"] == pytest.approx(50 + 25 * 5 / 6)
    assert "general" in scored["label"].lower()
    assert [r["value"] for r in scored["inputs"] if r["metric"] == "capital_expenditures"] == [15, 5, 10, 3, 0]


@pytest.mark.parametrize(
    "capex",
    [
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets",
        "issuer:PaymentsToAcquirePropertyAndEquipment",
    ],
)
def test_accepts_preexisting_filed_property_purchases(capex):
    rows = [
        fig(metric, day, value, basis=basis)
        for day in YEARS[1:]
        for metric, value, basis in (
            ("revenue", 100, "ifrs-full:Revenue"),
            ("operating_cash_flow", 20, "ifrs-full:CashFlowsFromUsedInOperatingActivities"),
            ("capital_expenditures", 10, capex),
        )
    ]
    assert factors(build(COMPANY, rows, []))["cash_generation"]["value"] == 10


def test_a_combined_foreign_spending_line_is_a_total_and_not_another_part():
    from metis_lite.scorecard_inputs import with_spending_totals

    property_only = "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"
    combined = "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"
    rows = [fig("capital_expenditures", YEARS[-1], value, basis=b) for value, b in ((6, property_only), (10, combined))]
    assert [r["value"] for r in with_spending_totals(rows)] == [10]


def _margin_grade(sic, margin, **company):
    rows = [fig(metric, day, value, filed="2026-01-20")
            for day in YEARS[-3:] for metric, value in (("revenue", 100), ("operating_income", margin))]  # fmt: skip
    return factors(build({**COMPANY, "sic": sic, **company}, rows, []))["profitability"]


@pytest.mark.parametrize(
    "neighbours",
    [("7372", "7370", "7371", "7374"), ("3674", "3672", "3576"), ("3531", "3523", "3537"), ("3711", "3713", "3751")],
)
@pytest.mark.parametrize("margin", [2, 12, 30])
def test_the_same_margin_earns_the_same_grade_under_neighbouring_industry_codes(neighbours, margin):
    assert len({_margin_grade(sic, margin)["score"] for sic in (*neighbours, "9995")}) == 1


def test_stores_that_resell_goods_share_one_named_margin_scale():
    merchandise, food = (
        [_margin_grade(sic, 4) for sic in codes] for codes in (("5311", "5331", "5399"), ("5400", "5411", "5412"))
    )
    assert [f["score"] for f in merchandise] == pytest.approx([25 + 25 * 4 / 6.8] * 3)
    assert [f["score"] for f in food] == pytest.approx([50 + 25 * (4 - 2.29) / 2] * 3)
    assert "general merchandise stores" in " ".join(merchandise[0]["notes"])
    assert "food stores" in " ".join(food[0]["notes"]) and "2.29%" in " ".join(food[0]["notes"])
    # The table is dated January 2026, so a report with an earlier cutoff uses the general scale and says so.
    earlier = _margin_grade("5411", 4, as_of="2026-01-31")
    assert earlier["score"] == 37.5 and "general scale" in " ".join(earlier["notes"])
    assert "general scale" in " ".join(_margin_grade("3021", 4)["notes"])


def test_an_operating_loss_is_graded():
    loss = _margin_grade("5331", -5)
    assert loss["value"] == -5 and loss["score"] == 0
    assert _margin_grade("3021", -5)["score"] == 12.5


def test_exposes_borrowing_and_capex_concepts_from_saved_facts():
    from metis_lite.scorecard_inputs import typed_rows
    from metis_lite.xbrl_facts import paired_statement_tags

    tags = {
        "LinesOfCreditCurrent": "line_of_credit",
        "CommercialPaper": "commercial_paper",
        "ShortTermBankLoansAndNotesPayable": "short_borrowings",
        "PaymentsToAcquireOilAndGasPropertyAndEquipment": "capital_expenditures",
        "PaymentsToAcquireOtherPropertyPlantAndEquipment": "capital_expenditures",
        "PaymentsToDevelopSoftware": "capital_expenditures",
        "LongTermDebtAndCapitalLeaseObligations": "long_term_debt",
    }
    rows = []
    for tag, metric in tags.items():
        assert xbrl_facts.statement_concepts().get(tag, ("", ""))[0] == metric
        rows.append(
            dict(
                tag=tag,
                row_id=tag,
                issuer="1",
                accession="test",
                start="",
                end=YEARS[-1],
                filed="2026-02-01",
                unit="USD",
                scale="units",
                val=10,
                line=tag,
                kind="instant",
            )
        )
    assert {r["definition"]: r["metric"] for r in typed_rows(rows, set(tags))} == tags
    assert "us-gaap:LongTermDebtAndCapitalLeaseObligations" not in paired_statement_tags()["long_term_debt"]
    assert (
        "us-gaap:PaymentsToAcquireOilAndGasPropertyAndEquipment" not in paired_statement_tags()["capital_expenditures"]
    )


def test_supplemental_flows_exclude_rolling_twelve_months(tmp_path):
    import json

    from metis_lite.scorecard_inputs import SOURCE, saved_inputs

    tag = "PaymentsToAcquireProductiveAssets"
    dates = (YEARS[-1], "2025-09-30")
    rows = [
        dict(
            tag=tag,
            row_id=day,
            issuer="1",
            accession="same",
            start=start,
            end=day,
            filed="2026-02-01",
            unit="USD",
            scale="units",
            val=10,
            line=day,
            kind="fiscal_year",
        )
        for day, start in zip(dates, ("2025-01-01", "2024-10-01"), strict=True)
    ]
    (tmp_path / "structured.json").write_text(json.dumps({"rows": rows, "fiscal_years": YEARS}), encoding="utf-8")
    supplemental = saved_inputs(tmp_path, {SOURCE: {"content": "\n".join(dates)}})
    assert [r["period_end"] for r in supplemental] == [YEARS[-1]]


def test_growth_and_cash_generation_are_never_graded_on_years_before_the_latest_one():
    # Geron's annual reports for 2024 and 2025 file no total revenue: 2020 to 2023 say nothing about it now.
    ends = ["2020-12-31", "2021-12-31", *YEARS]
    complete = [fig(metric, end, value) for end in ends for metric, value in
                (("revenue", 100), ("operating_cash_flow", 20), ("capital_expenditures", 10))]  # fmt: skip
    graded = factors(build(COMPANY, complete, []))
    assert (graded["growth"]["value"], graded["cash_generation"]["value"]) == (0, 10)
    unknown = [row for row in complete if (row["metric"], row["period_end"]) != ("revenue", YEARS[-1])]
    for key in ("growth", "cash_generation"):
        assert factors(build(COMPANY, unknown, []))[key]["score"] is None


@pytest.mark.parametrize(
    ("ticker", "cik", "accession", "filed", "sales", "cfo", "spending", "margin", "letter"),
    [
        (
            "GLW",
            24741,
            "0000024741-26-000124",
            "2026-02-12",
            (12588000, 13118000, 15629000),
            (2005000, 1939000, 2695000),
            (("Capital expenditures", "us-gaap:PaymentsForCapitalImprovements", (1390000, 965000, 1282000)),),
            7.263,
            "C",
        ),
        (
            "MTDR",
            1520006,
            "0001520006-26-000002",
            "2026-02-26",
            (2806785, 3504981, 3696277),
            (1867828, 2246885, 2425015),
            (
                (
                    "Drilling, completion and equipping capital expenditures",
                    "us-gaap:PaymentsToExploreAndDevelopOilAndGasProperties",
                    (1192800, 1222831, 1542253),
                ),
                (
                    "Acquisition of oil and natural gas properties",
                    "us-gaap:PaymentsToAcquireOilAndGasProperty",
                    (187655, 454443, 339126),
                ),
                (
                    "Midstream capital expenditures",
                    "mtdr:PaymentsToAcquireMidstreamCapitalExpenditures",
                    (165719, 283881, 297746),
                ),
                (
                    "Expenditures for other property and equipment",
                    "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment",
                    (3636, 5691, 4246),
                ),
            ),
            8.390,
            "B",
        ),
        (
            "CAT",
            18230,
            "0000018230-26-000008",
            "2026-02-13",
            (67060000, 64809000, 67589000),
            (12885000, 12035000, 11739000),
            (
                (
                    "Capital expenditures – excluding equipment leased to others",
                    "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
                    (1597000, 1988000, 2821000),
                ),
                (
                    "Expenditures for equipment leased to others",
                    "us-gaap:PaymentsToAcquireEquipmentOnLease",
                    (1495000, 1227000, 1465000),
                ),
            ),
            13.068,
            "A",
        ),
    ],  # fmt: skip
)
def test_cash_generation_sums_separately_filed_investing_lines(
    tmp_path, ticker, cik, accession, filed, sales, cfo, spending, margin, letter
):
    years = YEARS[1:]
    contexts = "".join(
        f'<context id="y{i}"><identifier>{cik}</identifier><startDate>{end[:4]}-01-01</startDate>'
        f"<endDate>{end}</endDate></context>"
        for i, end in enumerate(years)
    )

    def row(label, tag, values):
        cells = "".join(
            f'<td><nonFraction name="{tag}" contextRef="y{i}" unitRef="usd" scale="3">{value}</nonFraction></td>'
            for i, value in enumerate(values)
        )
        return f"<tr><td>{label}</td>{cells}</tr>"

    cash = [row("Cash from operations", "us-gaap:NetCashProvidedByUsedInOperatingActivities", cfo)]
    cash.extend(row(*details) for details in spending)
    cash.append(row("Leasehold improvements", "us-gaap:PaymentsForCapitalImprovements", (7, 7, 7)))
    cash.append(row("Net investing cash flow", "us-gaap:NetCashProvidedByUsedInInvestingActivities", (1, 1, 1)))
    # A noncash component after the investing subtotal must stay out of the sum.
    cash.append(row("Supplemental capital expenditures", "us-gaap:PaymentsToAcquireProductiveAssets", (7, 7, 7)))
    xml = f'<html>{contexts}<unit id="usd"><measure>USD</measure></unit><table>{"".join(cash)}</table></html>'
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/annual.htm"
    source = dict(cik=cik, accession=accession, form="10-K", filed=filed, period=years[-1], url=url, kind="sec")
    company = dict(COMPANY, cik=cik, ticker=ticker, as_of="2026-03-01", reporting_currency="USD")
    items = []
    (tmp_path / "sources/sec").mkdir(parents=True)
    observed = filing_recovery.primary_observations(meaning.InlineFiling(xml.encode(), cik), source, "", "USD")
    filing_recovery.save_report_rows(observed, source, tmp_path, items, primary=True)
    sources = verify.load_sources(tmp_path)
    bound = binding.authorities(items, sources, company)
    rows = [{**item, "value": item["number"]} for item in items if item["id"] in bound]
    for end, value in zip(years, sales, strict=True):
        entry = fig("revenue", end, value * 1_000)
        entry["authority"].update(cik=str(cik), filed=filed)
        rows.append(entry)
    factor = factors(build(company, rows, [], sources=sources))["cash_generation"]
    assert factor["value"] == pytest.approx(margin, abs=0.0005)
    assert factor["grade"]["letter"] == letter
    assert sum(r["value"] for r in factor["inputs"] if r["metric"] == "capital_expenditures") == 1_000 * sum(
        sum(values) for _, _, values in spending
    )
    # Annual history and reinvestment must use every distinct spending line, just as the grade does.
    from metis_lite import scenario_drivers

    rows.extend(
        fig(m, years[-1], value * 1000)
        for m, value in [
            ("operating_income", 100),
            ("depreciation_amortization", 5),
            ("working_capital_investment", 3),
            ("pretax_income", 90),
            ("income_tax_expense", 20),
        ]
    )
    capex = sum(values[-1] for _, _, values in spending) * 1_000
    refs = {r["id"] for r in rows if r["metric"] == "capital_expenditures" and r["period_end"] == years[-1]}
    fcf = next(c for c in financial_history.history(rows, False) if c.id == "free_cash_flow_" + years[-1])
    assert fcf.value == cfo[-1] * 1000 - capex and refs <= set(fcf.inputs)
    notes = []
    assert pipeline.contexts.checked([fcf], rows, notes) == [fcf], notes
    [investment] = scenario_drivers.observations(rows, years[-1], False)["new_capital"]
    assert investment["value"] == capex - 2000 and refs <= set(investment["inputs"])


@pytest.mark.parametrize(
    "caption, spending_tag, same_column, accepted",
    [
        ("Capital expenditures", "PaymentsForCapitalImprovements", True, True),
        ("Additions to property, equipment and leasehold improvements", "PaymentsForCapitalImprovements", True, True),
        ("Leasehold improvements", "PaymentsForCapitalImprovements", True, False),
        ("Improvements to property and equipment", "PaymentsForCapitalImprovements", True, False),
        ("Capital expenditures", "PaymentsForCapitalImprovements", False, False),
        ("Capital expenditures", "PaymentsToAcquireIntangibleAssets", True, False),
        ("Equipment", "PaymentsToAcquirePropertyPlantAndEquipment", True, True),
        ("Equipment", "PaymentsToAcquireEquipmentOnLease", True, True),
        ("Software", "PaymentsToDevelopSoftware", True, True),
        ("Software", "PaymentsToDevelopSoftware", False, False),
    ],
)
def test_interim_capital_spending_requires_the_investing_statement_line(
    tmp_path, caption, spending_tag, same_column, accepted
):
    xml = """<html><context id="other"><identifier>24741</identifier><startDate>2026-07-01</startDate>
    <endDate>2026-09-30</endDate></context>
    <context id="ytd"><identifier>24741</identifier><startDate>2026-01-01</startDate>
    <endDate>2026-09-30</endDate></context><unit id="usd"><measure>USD</measure></unit><table>"""
    for label, tag, value in (
        ("Operating cash", "NetCashProvidedByUsedInOperatingActivities", 3140),
        (caption, spending_tag, 1299),
        ("Investing cash", "NetCashProvidedByUsedInInvestingActivities", 1251),
        ("Capital expenditures", "PaymentsForCapitalImprovements", 7),
    ):
        context = "other" if not same_column and value == 1251 else "ytd"
        xml += f'<tr><td>{label}</td><td><nonFraction name="us-gaap:{tag}" contextRef="{context}" unitRef="usd" scale="6">{value}</nonFraction></td></tr>'
    doc = meaning.InlineFiling((xml + "</table></html>").encode(), 24741)
    source = dict(
        cik=24741,
        accession="0000024741-26-000279",
        form="10-Q",
        filed="2026-10-29",
        period="2026-09-30",
        url="https://www.sec.gov/Archives/edgar/data/24741/quarter.htm",
        kind="sec",
    )
    observations = filing_recovery.primary_observations(doc, source, "", "USD", fiscal_ends=["2025-12-31"])
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text("[]", encoding="utf8")
    items = []
    filing_recovery.save_report_rows(observations, source, tmp_path, items, primary=True)
    bound = binding.authorities(items, verify.load_sources(tmp_path), dict(COMPANY, cik=24741, as_of="2026-11-01"))
    spending = [r for r in bound.values() if r["metric"] == "capital_expenditures"]
    assert [(r["period_type"], r["value"]) for r in spending] == ([("year_to_date", 1299e6)] if accepted else [])


def test_consolidated_revenue_is_the_same_in_the_table_history_and_forecast():
    from metis_lite import input_confidence, report, scenario_drivers

    end = YEARS[-1]
    sales = fig("revenue", end, 950e6, basis="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")
    total = fig("revenue", end, 1000e6, basis="us-gaap:Revenues")
    income = fig("operating_income", end, 200e6, basis="us-gaap:OperatingIncomeLoss")
    for row in [sales, total, income]:
        row.update(id="sec_data.primary_" + row["id"], issuer="1", definition=row["authority"]["basis"])
        row["authority"].update(column="annual", accession="0000000001-26-000001")
    for rows in ([sales, total, income], [total, sales, income]):
        checked = input_confidence.assess(rows, COMPANY)
        financials = financial_history.history(checked, False)
        margin = next(k for k in financials if k.id == "operating_margin_" + end)
        history = scenario_drivers.observations(scenario_drivers.eligible(checked, COMPANY), end, False)
        assert margin.value == history["operating_margin"][0]["value"] == 20
        assert total["id"] in margin.inputs
        table = report.figures_table(checked, [])
        assert total["id"] in table and sales["id"] not in table
    # A later total cannot suppress an earlier filing's component for its own period comparison.
    other = {**total, "authority": {**total["authority"], "accession": "other"}}
    assert not input_confidence.assess([sales, other], COMPANY)[0].get("confidence_blocker")


def test_spending_is_displayed_and_audited_with_all_its_filed_components():
    from metis_lite import report
    from tools.accuracy import observations

    end = YEARS[-1]
    items = [
        fig("revenue", end, 100e6),
        fig("operating_cash_flow", end, 50e6),
        fig("capital_expenditures", end, 20e6, basis="us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"),
        fig("capital_expenditures", end, 3e6, basis="us-gaap:PaymentsToDevelopSoftware"),
    ]
    for r in items:
        r.update(issuer="1", definition=r["authority"]["basis"])
    equipment, software = [r["id"] for r in items[-2:]]
    table = report.figures_table(items, [])
    assert f'data-c="{equipment} {software}"' in table
    assert "Calculated" in table and "$23 million" in table
    amounts = observations(items, [])
    for name in ("capex.fy", "capex.ttm"):
        assert amounts[name][0]["value"] == 23e6
        assert amounts[name][0]["inputs"] == [equipment, software]
    for name in ("fcf.fy", "fcf.ttm"):
        assert amounts[name][0]["value"] == 27e6
        assert amounts[name][0]["inputs"] == [items[1]["id"], equipment, software]


def test_checked_spending_requires_the_same_components_in_every_period():
    from metis_lite.figures import Calc

    rows = []
    for end in YEARS[-2:]:
        for index, tag in enumerate(("PaymentsToAcquireOtherPropertyPlantAndEquipment", "PaymentsToDevelopSoftware")):
            row = fig("capital_expenditures", end, index + 1, basis="us-gaap:" + tag)
            rows.append(dict(row, issuer="1", definition=tag))
    for observations in (rows, rows[:-1]):
        amounts = [Calc("sum", "Total capex", 6, "usd", "sum", [r["id"] for r in observations])]
        checked = pipeline.contexts.checked(amounts, observations, [])
        assert bool(checked) == (len(observations) == 4)


def test_one_filed_total_printed_in_two_tables_counts_once():
    # Harley-Davidson prints its capital spending in the cash flow statement and again in a table by business.
    tag = "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"
    rows = [fig("capital_expenditures", YEARS[-1], 207, basis=tag) for _ in range(2)]
    for n, row in enumerate(rows):
        row.update(id=f"sec_data.primary_{n}", context=f"Column c-5. Filing row: Capital expenditures, table {n}")
        row["authority"]["column"] = "c-5"
    assert [r["value"] for r in scorecard_inputs.with_spending_totals(rows)] == [207]
    rows[1].update(value=20, number=20)
    assert [r["value"] for r in scorecard_inputs.with_spending_totals(rows)] == [227]  # two lines of one statement


def test_spending_never_combines_different_issuers_or_unsupported_alternatives():
    first = fig("capital_expenditures", YEARS[-1], 20, basis="us-gaap:PaymentsToAcquireProductiveAssets")
    second = fig("capital_expenditures", YEARS[-1], 10, basis="us-gaap:PaymentsToDevelopSoftware")
    second["authority"]["cik"] = "2"
    assert not scorecard_inputs.with_spending_totals([first, second])
    for row in (first, second):
        del row["authority"]
    assert not scorecard_inputs.with_spending_totals([first, second])


def test_balance_sheet_keeps_a_letter_when_unknown_leases_can_only_worsen_net_debt():
    end = YEARS[-1]
    rows = [
        fig("total_assets", end, 1000, stock=True),
        fig("cash_investments_total", end, 10, stock=True),
        fig("long_term_debt_total", end, 500, stock=True),
    ]
    factor = factors(build(COMPANY, rows, []))["balance_sheet"]
    assert factor["grade"]["letter"] == "F"
    assert factor["confidence"] == "Estimated"


def test_net_debt_counts_a_declared_dividend_as_money_owed():
    end = YEARS[-1]
    lines = dict(total_assets=1000, cash_investments_total=300, long_term_debt_total=60, finance_lease_total=0)
    rows = [fig(metric, end, value, stock=True) for metric, value in lines.items()]
    owed = fig("dividends_payable", end, 140, stock=True)
    assert [factors(build(COMPANY, r, []))["balance_sheet"]["value"] for r in (rows, [*rows, owed])] == [-24, -10]


def test_an_estimated_preferred_claim_leaves_net_debt_confidence_alone():
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_investments_total", day, 20, stock=True),
        fig("long_term_debt_total", day, 300, stock=True, basis="us-gaap:LongTermDebt"),
        fig("finance_lease_total", day, 0, stock=True),
    ]
    plain = factors(build(COMPANY, rows, []))["balance_sheet"]
    bounded = dict(rows[0], context="x [Preferred equity upper bound 50 USD: test]")
    factor = factors(build(COMPANY, [bounded, *rows[1:]], []))["balance_sheet"]
    assert (factor["value"], factor["score"]) == (plain["value"], plain["score"])
    assert factor["confidence"] == plain["confidence"] == "Standard"


def test_return_on_equity_needs_positive_equity():
    rows = [fig("revenue", "2025-12-31", 1000), fig("net_income", "2025-12-31", 100)]
    calcs = {
        equity: {
            c.id
            for c in financial_history.history([*rows, fig("total_equity", "2025-12-31", equity, stock=True)], False)
        }
        for equity in (-50, 500)
    }
    assert "return_on_equity_2025-12-31" not in calcs[-50]
    assert "return_on_equity_2025-12-31" in calcs[500]


def test_requires_positive_debt_evidence_and_counts_a_revolver():
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_and_equivalents", day, 20, stock=True),
        fig("short_term_investments", day, 0, stock=True),
    ]
    no_lease = fig("finance_lease_total", day, 0, stock=True)
    unknown = factors(build(COMPANY, rows, []))["balance_sheet"]
    assert unknown["score"] is None
    current_zero = fig("current_borrowings", day, 0, stock=True)
    assert factors(build(COMPANY, rows + [current_zero], []))["balance_sheet"]["score"] is None
    zero = fig("long_term_debt_total", day, 0, stock=True)
    assert factors(build(COMPANY, rows + [zero, no_lease], []))["balance_sheet"]["value"] == -2
    revolver = fig("line_of_credit", day, 120, stock=True, basis="us-gaap:LineOfCredit")
    assert factors(build(COMPANY, rows + [zero, revolver, no_lease], []))["balance_sheet"]["value"] == 10
    lease = fig("finance_lease_total", day, 25, stock=True, basis="us-gaap:FinanceLeaseLiability")
    assert factors(build(COMPANY, rows + [zero, revolver, lease], []))["balance_sheet"]["value"] == 12.5


def test_uses_two_intervals_of_diluted_counts_in_one_annual_report():
    rows = [
        fig("diluted_shares", day, value, unit="shares") for day, value in zip(YEARS[1:], (100, 105, 110), strict=True)
    ]
    latest = dict(rows[-1], authority={**rows[-1]["authority"], "form": "10-K"})
    rows = [
        dict(r, authority={**r["authority"], "passage": "Annual diluted shares | 10-K filed 2026-02-01 0001-26-001"})
        for r in rows
    ]
    conflict = dict(latest, authority={**latest["authority"], "accession": "other", "form": "10-Q"})
    change = factors(build(COMPANY, [*rows, conflict], [], sources={"source": {"form": "XBRL"}}))["share_count_change"]
    assert change["value"] == pytest.approx(100 * (1.1**0.5 - 1))
    assert "2" in change["label"] and "diluted" in change["label"]
    assert factors(build(COMPANY, rows[1:], []))["share_count_change"]["score"] is None


@pytest.mark.parametrize(
    ("filing", "ratio"),
    [
        ("Finance leases are included in current maturities of long-term debt and in long-term debt.", 28),
        (
            "Current maturities of finance lease liabilities | 5\nFinance lease liabilities, less current maturities | 15",
            30,
        ),
        ("We have finance leases.", 28),
    ],
)
def test_reconciles_finance_lease_placement_from_the_same_filing(filing, ratio):
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_investments_total", day, 20, stock=True),
        fig("long_term_debt_total", day, 300, stock=True, basis="us-gaap:LongTermDebt"),
        fig("finance_lease_total", day, 20, stock=True, basis="us-gaap:FinanceLeaseLiability"),
    ]
    sources = {"source": {"form": "10-K", "accession": "0001-26-001", "content": filing}}
    assert factors(build(COMPANY, rows, [], sources=sources))["balance_sheet"]["value"] == ratio


def test_checks_finance_lease_overlap_for_each_debt_term():
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_investments_total", day, 20, stock=True),
        fig("long_term_debt", day, 235, stock=True, basis="us-gaap:LongTermDebtAndCapitalLeaseObligations"),
        fig("current_debt", day, 30, stock=True, basis="us-gaap:LongTermDebtCurrent"),
        fig("finance_lease_total", day, 20, stock=True, basis="us-gaap:FinanceLeaseLiability"),
        fig("finance_lease_noncurrent", day, 17, stock=True, basis="us-gaap:FinanceLeaseLiabilityNoncurrent"),
    ]
    factor = factors(build(COMPANY, rows, []))["balance_sheet"]
    assert factor["score"] is None and "crosses a factor letter" in factor["reason"]


def test_prefers_reconciled_face_carrying_debt_to_note_amounts():
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_investments_total", day, 20, stock=True),
        fig("finance_lease_total", day, 0, stock=True),
        fig("statement_debt", day, 330, stock=True),
        fig("long_term_debt", day, 300, stock=True),
        fig("current_debt", day, 30, stock=True),
        fig("long_term_debt_total", day, 340, stock=True),
        fig("line_of_credit", day, 75, stock=True, basis="us-gaap:LineOfCredit"),
    ]
    f = factors(build(COMPANY, rows, []))["balance_sheet"]
    assert f["value"] == 31
    assert any(r["metric"] == "statement_debt" for r in f["inputs"])


def test_a_share_count_within_half_a_percent_a_year_is_flat():
    # 25,929.3m to 25,930.6m diluted shares over two years must not fall under the C floor.
    rows = [fig("common_shares_outstanding", day, 100, stock=True, unit="shares") for day in (YEARS[0], YEARS[-1])]
    rows[-1] = fig("common_shares_outstanding", YEARS[-1], 100.01, stock=True, unit="shares")
    flat = factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]
    assert 0 < flat["value"] <= scorecard.FLAT_SHARE_CHANGE and flat["score"] == 50
    rows[-1] = fig("common_shares_outstanding", YEARS[-1], 104, stock=True, unit="shares")
    assert factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]["score"] < 50
    rows[-1] = fig("common_shares_outstanding", YEARS[-1], 99.99, stock=True, unit="shares")  # a small buyback
    shrink = factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]
    assert shrink["value"] < 0 and "flat share count" not in " ".join(shrink.get("notes", []))


def test_scores_flat_shares_at_neutral_and_caps_unfunded_shrinkage():
    rows = [fig("common_shares_outstanding", day, 100, stock=True, unit="shares") for day in (YEARS[0], YEARS[-1])]
    assert factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]["score"] == 50
    rows[-1] = fig("common_shares_outstanding", YEARS[-1], 90, stock=True, unit="shares")
    change = factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]
    assert change["score"] == change["score_cap"] == 50


def _buybacks(repurchases, dividends, *lines, **company):
    """Grade a shrinking share count: free cash flow is 80 a year, None is an untagged amount, `lines` the statement."""
    rows = [fig("common_shares_outstanding", day, count, stock=True, unit="shares")
            for day, count in ((YEARS[0], 100), (YEARS[-1], 90))]  # fmt: skip
    amounts = {"operating_cash_flow": 100, "capital_expenditures": 20, "dividends_paid": dividends,
               "share_repurchases": repurchases}  # fmt: skip
    rows += [fig(metric, end, value) for end in YEARS[-3:] for metric, value in amounts.items() if value is not None]
    printed = ["Cash flows from financing activities:", *(f"{label} | ({value}) | ({value})" for label, value in lines),
               f"Net cash used in financing activities | ({sum(v for _, v in lines)}) | ({sum(v for _, v in lines)})"]  # fmt: skip
    filings = {f"_{end}.txt": {**source(f"_{end}.txt", "\n".join(printed)), "period": end} for end in YEARS[-3:]}
    result = build({**COMPANY, **company}, rows, [], fiscal_years=YEARS, sources=filings if lines else {})
    return factors(result)["share_count_change"]


def test_the_share_count_grade_is_named_for_what_it_measures():
    assert report_presentation.factor_name(_buybacks(30, 10)) == "Share count change"
    bank = factors(build({**COMPANY, "sic": "6021"}, [], []))
    assert "capital_allocation" in bank and "share_count_change" not in bank


def test_buyback_credit_grows_from_ninety_percent_cover_to_full():
    # Shares fall 3.5% a year, worth 87 points. Cover of 99.9% used to earn 50 of them, and cover of 100% all.
    full = _buybacks(70, 10)
    assert full["score_cap"] is None and full["score"] > 80
    for repurchases, cap in ((80 / 0.98 - 10, 74), (80 / 0.95 - 10, 65), (80 / 0.90 - 10, 50), (90, 50)):
        part = _buybacks(repurchases, 10)
        assert part["score"] == pytest.approx(cap) and part["grade"]["letter"] != "A"
        assert "Free cash flow covered" in " ".join(part["notes"])
    assert "covered 98% of" in " ".join(_buybacks(80 / 0.985 - 10, 10)["notes"])  # never rounded up to full cover


def test_grades_on_cash_flow_say_that_they_include_a_large_financing_business():
    flows = dict(revenue=1000, operating_cash_flow=100, capital_expenditures=20, dividends_paid=0, share_repurchases=90)
    rows = [fig(metric, end, value) for end in YEARS[-3:] for metric, value in flows.items()]
    rows += [fig("common_shares_outstanding", day, count, stock=True, unit="shares")
             for day, count in ((YEARS[0], 100), (YEARS[-1], 90))]  # fmt: skip
    for scope in (1, 0):
        arm = fig("captive_finance_scope", YEARS[-1], scope, stock=True, basis="filing:scope", unit="ratio")
        graded = factors(build(COMPANY, [*rows, arm], [], fiscal_years=YEARS))
        for name in ("cash_generation", "share_count_change"):
            assert graded[name]["score"] is not None
            assert ("financing business" in " ".join(graded[name]["notes"])) == bool(scope)


def test_a_missing_payout_line_counts_as_zero_only_when_the_filed_statement_prints_none():
    none_printed = _buybacks(30, None, ("Repurchases of common stock", 30), ("Repayment of debt", 5), ("Other", 1))
    assert none_printed["score_cap"] is None and none_printed["score"] > 80
    printed = _buybacks(30, None, ("Repurchases of common stock", 30), ("Dividend payments", 60), ("Other", 1))
    unread = _buybacks(30, None)
    untagged = _buybacks(None, 10, ("Repurchase of Class A common stock", 90), ("Dividends", 10), ("Other", 1))
    for factor, line in ((printed, "dividends"), (unread, "dividends"), (untagged, "buybacks")):
        assert factor["score"] == 50
        assert f"does not settle the {line}" in " ".join(factor["notes"])
    assert "show no dividends or buybacks" in " ".join(_buybacks(None, None, ("Debt", 5), ("Leases", 2))["notes"])


def test_a_bank_is_graded_on_dividends_paid_when_the_declared_amount_is_not_filed():
    # U.S. Bancorp, Wells Fargo, Regions and Northern Trust tag only the common dividends they paid.
    common = "us-gaap:PaymentsOfDividendsCommonStock"

    def graded(basis, declared=(), paid=40, unread=False):
        """Grade a bank that earns 100 a year, pays 40 in dividends and prints no buyback."""
        rows = [fig("common_income", end, 100, basis="us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic")
                for end in YEARS[-3:]]  # fmt: skip
        rows += [fig("dividends_paid", end, paid, basis=basis) for end in YEARS[-3:]]
        rows += [fig("common_cash_dividends_declared", end, 50, basis="us-gaap:DividendsCommonStockCash")
                 for end in declared]  # fmt: skip
        bought = "Repurchase of common stock | (5)\n" if unread else ""
        printed = f"Cash flows from financing activities:\nCash dividends paid | ({paid})\n{bought}Net cash used in financing activities | ({paid})"
        filings = {f"_{end}.txt": {**source(f"_{end}.txt", printed), "period": end} for end in YEARS[-3:]}
        built = build({**COMPANY, "sic": "6021"}, rows, [], fiscal_years=YEARS, sources=filings)
        return factors(built)["capital_allocation"]

    for some in ((), YEARS[-2:]):  # one basis for all three years
        factor = graded(common, some)
        assert factor["value"] == 40 and factor["score"] and "dividends paid" in " ".join(factor["notes"])
    assert graded(common, YEARS[-3:])["value"] == 50
    unnamed = graded("us-gaap:PaymentsOfDividends")  # may hold the preferred dividends too
    assert unnamed["score"] is None and not unnamed["notes"]
    missed = graded(common, unread=True)  # the statement prints a buyback that no figure gives
    assert missed["score"] is None and not missed["notes"]
    # Wells Fargo returned spare capital: 113% of what it earned. That alone does not make its decisions an F.
    generous = graded(common, paid=113)
    reason = _plain_reason(generous["unavailable"])
    assert (
        generous["score"] is None and "paid out 113.0% of its common earnings" in reason and "spare capital" in reason
    )


def test_an_insurer_earns_no_buyback_credit_from_cash_that_may_be_its_policyholders():
    insurer = _buybacks(30, 10, sic="6331")
    assert insurer["score"] == 50 and "different grading method" in " ".join(insurer["notes"])


def test_payout_cannot_replace_share_counts():
    rows = [
        fig(metric, end, value, basis="us-gaap:" + basis)
        for end in YEARS[-3:]
        for metric, value, basis in (
            ("operating_cash_flow", 100, "NetCashProvidedByUsedInOperatingActivities"),
            ("capital_expenditures", 20, "PaymentsToAcquirePropertyPlantAndEquipment"),
            ("dividends_paid", 10, "PaymentsOfDividendsCommonStock"),
            ("share_repurchases", 30, "PaymentsForRepurchaseOfCommonStock"),
        )
    ]
    measured = factors(build(COMPANY, rows, []))["share_count_change"]
    assert measured["score"] is None
    assert "diluted share counts" in measured["reason"]


def test_profitability_pools_three_fiscal_years_so_one_charge_does_not_decide_it():
    company = {**COMPANY, "sic": "3021"}
    sales = _years_of("revenue", (90, 100, 110))
    steady, charged = (
        factors(build(company, [*sales, *_years_of("operating_income", income)], []))["profitability"]
        for income in ((18, 20, 22), (18, 20, 4))
    )
    assert steady["value"] == pytest.approx(20) and charged["value"] == pytest.approx(14)
    assert all(day in charged["label"] for day in YEARS[-3:])
    assert "3.6%" in " ".join(charged["notes"]) and YEARS[-1] in " ".join(charged["notes"])  # the last year is shown
    # One good or bad year is not a record: without three years the grade is withheld, and the reason names the gap.
    short = factors(build(company, [*sales, *_years_of("operating_income", (20, 22))], []))["profitability"]
    assert short["score"] is None and YEARS[1] in short["reason"]
    new = factors(build(company, [*sales[1:], *_years_of("operating_income", (20, 22))], []))["profitability"]
    assert new["score"] is None and "Need 3 consecutive" in new["reason"]


def test_profitability_uses_only_matched_operating_income_and_revenue():
    day = YEARS[-1]
    rows = [*_years_of("operating_income", [20] * 3), *_years_of("revenue", [200] * 3)]
    profit = factors(build(COMPANY, rows, []))["profitability"]
    assert profit["value"] == 10
    assert len(profit["inputs"]) == 6
    assert profit == factors(build(COMPANY, [*rows, fig("long_term_debt", day, 30, stock=True)], []))["profitability"]
    conflict = fig("operating_income", day, 21, accession="different")
    result = build(COMPANY, rows + [conflict], [])
    assert factors(result)["profitability"]["conflict"]
    assert result["business"]["letter"] is None


def test_business_grade_needs_four_financial_factors_and_an_applicable_route():
    rows = [*_years_of("operating_income", [12] * 3), *_years_of("revenue", [100] * 3)]
    grade = build(COMPANY, rows, [])["business"]
    assert grade["coverage"] == 15 and grade["score"] is not None
    assert grade["status"] == "withheld" and grade["letter"] is None
    assert grade["reason"].startswith("Only 1 of the 5 financial factors could be measured")
    assert build(COMPANY, [], [])["business"]["letter"] is None
    research_only = build({**COMPANY, "sic": "6798"}, rows, [])["business"]
    assert research_only["letter"] is None and "different grading method" in research_only["reason"]


def test_cash_margin_interpolates_above_ten_percent():
    scores = [interpolate(x, GENERAL["cash_generation"][1]) for x in (10, 12, 14)]
    assert len(set(scores)) == 3
    assert scores[0] == 75


def test_defect_8_withdrawal_of_adverse_evidence_cannot_award_favorable_points():
    adverse = {"id": "risk", "stance": "adverse"}
    favorable = {"id": "strength", "stance": "favorable"}
    result = assess([favorable], [adverse, favorable], "")
    assert result["score"] == 0
    assert result["adverse"] == [adverse]
    assert not result["conflict"]


def test_only_one_event_judged_both_ways_is_conflicting_evidence():
    adverse = {"id": "risk", "stance": "adverse", "event": "modem supply to one customer"}
    favorable = {"id": "strength", "stance": "favorable", "event": "licence renewals"}
    separate = assess([adverse, favorable], [], "")
    assert separate["score"] == 0 and not separate["conflict"]
    same = assess([adverse, {**favorable, "event": adverse["event"]}], [], "")
    assert same["score"] == 0 and same["conflict"]
    grades = scorecard._summary([{"score": separate["score"], "weight": 5}, {"score": 100, "weight": 95}])
    assert grades["status"] == "graded" and grades["letter"] == "A"


@pytest.mark.parametrize("rubric", [GENERAL, BANK])
def test_all_financial_knots(rubric):
    for metric, (_, knots) in rubric.items():
        if metric == "profitability" and rubric is GENERAL:
            continue
        anchors = PAYOUT_POINTS if rubric is BANK and metric == "capital_allocation" else POINTS
        assert [interpolate(x, knots, anchors) for x in knots] == list(anchors)
        assert 0 <= interpolate(min(knots) - 1, knots, anchors) <= 100
        assert 0 <= interpolate(max(knots) + 1, knots, anchors) <= 100


@pytest.mark.parametrize(
    ("factor", "knot", "observations"),
    [
        ("growth", 50, [0, 9, 20, 35, 50, 70]),
        ("profitability", 11.9, [0, 6.8, 8.8, 10, 11.9, 20]),
    ],
)
def test_general_growth_and_margin_keep_upper_range(factor, knot, observations):
    entries = []
    for value in observations:
        revenue = [100, 100, 100, 100 * (1 + value / 100) ** 3] if factor == "growth" else [100] * 4
        rows = [fig("revenue", y, rev) for y, rev in zip(YEARS, revenue, strict=True)]
        if factor == "profitability":
            rows += _years_of("operating_income", [value] * 3)
        result = build(COMPANY, rows, [])
        entries.append(factors(result)[factor])

    scores = [entry["score"] for entry in entries]
    assert scores == sorted(scores)
    assert scores[2] < scores[3] < 100
    assert scores[-2:] == pytest.approx([100, 100])
    assert entries[-1]["knots"][-1] == pytest.approx((knot, 100))
    missing_metric = "revenue" if factor == "growth" else "operating_income"
    unknown = build(COMPANY, [row for row in rows if row["metric"] != missing_metric], [])
    assert factors(unknown)[factor]["score"] is None
    assert unknown["business"]["observed_weight"] < result["business"]["observed_weight"]


def test_costco_growth_and_profitability_scores():
    filed = "2026-10-07"
    start = "2022-08-29"
    rows = []
    for end, revenue, income in zip(
        ("2023-09-03", "2024-09-01", "2025-08-31", "2026-08-30"),
        (242290, 254453, 275235, 303154),
        (8114, 9285, 10383, 11685),
        strict=True,
    ):
        rows.append(fig("revenue", end, revenue, start=start, filed=filed))
        rows.append(fig("operating_income", end, income, start=start, filed=filed))
        start = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    entries = factors(build({**COMPANY, "as_of": "2026-10-08"}, rows, []))
    growth = entries["growth"]
    assert growth["value"] == pytest.approx(8.442648)
    assert growth["score"] == pytest.approx(72.677699)
    assert [row["value"] for row in growth["inputs"]] == [242290, 254453, 275235, 303154]
    assert "52/53" in " ".join(growth["notes"])
    assert entries["profitability"]["value"] == pytest.approx(100 * (9285 + 10383 + 11685) / (254453 + 275235 + 303154))


@pytest.mark.parametrize(
    ("durations", "expected", "adjusted"),
    [
        ((364, 364, 364, 371), 0.0, True),
        ((364, 371, 364, 364), 0.0, False),
        ((365, 365, 365, 366), 100 * ((366 / 365) ** (1 / 3) - 1), False),
        ((364, 365, 364, 371), 100 * ((371 / 364) ** (1 / 3) - 1), False),
        ((364, 364, 364, 370), 100 * ((370 / 364) ** (1 / 3) - 1), False),
        ((364, 364, 364, 379), None, False),
    ],
)
def test_weekly_growth_uses_only_supported_unequal_endpoints(durations, expected, adjusted):
    start = date(2021, 1, 3)
    rows = []
    for days in durations:
        end = start + timedelta(days=days - 1)
        rows.append(fig("revenue", end.isoformat(), days, start=start.isoformat()))
        start = end + timedelta(days=1)
    growth = factors(build(COMPANY, rows, []))["growth"]
    if expected is None:
        assert growth["score"] is None
    else:
        assert growth["value"] == pytest.approx(expected)
    assert ("52/53" in " ".join(growth["notes"])) is adjusted


def test_dispersion_check_requires_enough_observations_and_strict_ceiling_limit():
    assert not ceiling_ok([50] * 9)
    assert ceiling_ok([50] * 9 + [100])
    assert not ceiling_ok([50] * 8 + [100] * 2)
    assert ceiling_ok([50] * 11 + [100] * 2)


def test_dispersion_tool_replays_operating_companies(tmp_path, monkeypatch, capsys):
    rows = [*_years_of("revenue", [100] * 3), *_years_of("operating_income", [12] * 3)]
    monkeypatch.setattr(check_score_dispersion, "replay_inputs", lambda *_: (COMPANY, rows, [], {}))
    monkeypatch.setattr(
        "sys.argv", ["tool", str(tmp_path), "--additional-runs", str(tmp_path), "--sec-cache", str(tmp_path)]
    )
    with pytest.raises(SystemExit, match="at least four distinct scores"):  # one made-up company, eight times
        check_score_dispersion.main()
    assert "12.000% (" in capsys.readouterr().out


def test_fixed_weights_and_consecutive_years():
    rows = [
        fig(m, end, v)
        for end, rev in zip(YEARS, [100, 105, 110, 120], strict=True)
        for m, v in (
            ("revenue", rev),
            ("operating_income", 12),
            ("common_income", 10),
            ("operating_cash_flow", 14),
            ("capital_expenditures", 2),
        )
    ]
    result = build(COMPANY, rows, [])
    entries = factors(result)
    cash_margin = 100 * 36 / 335
    assert entries["cash_generation"]["value"] == pytest.approx(cash_margin)
    assert entries["cash_generation"]["score"] == pytest.approx(75 + 25 * (cash_margin - 10) / 15)
    assert entries["growth"]["value"] == pytest.approx(100 * (1.2 ** (1 / 3) - 1))
    assert entries["profitability"]["value"] == pytest.approx(100 * 36 / 335)
    grade = result["business"]
    assert grade["observed_weight"] == 45
    assert grade["letter"] is None and grade["status"] == "withheld"
    assert result["fundamentals"]["weight"] == 70
    missing = build(COMPANY, [r for r in rows if r["period_end"] != YEARS[1]], [])
    assert factors(missing)["growth"]["score"] is None
    losses = [
        {**r, "value": -10, "authority": {**r["authority"], "value": -10}} if r["metric"] == "common_income" else r
        for r in rows
    ]
    assert factors(build(COMPANY, losses, []))["cash_generation"]["score"] == entries["cash_generation"]["score"]


@pytest.mark.parametrize("amount", [101, 200])
def test_latest_comparable_restatement_respects_cutoff_and_exclusions(amount):
    rows = [fig("revenue", y, 100) for y in YEARS]
    latest = fig("revenue", YEARS[-1], amount, filed="2026-02-10", accession="0001-26-002")
    future = fig("revenue", YEARS[-1], 1, filed="2026-02-21")
    latest.update(reader_verification=True, reader_evidence={"test": True})
    observations = [future, latest, *rows]
    revision = factors(build(COMPANY, observations, []))["growth"]
    assert revision["value"] == pytest.approx(100 * ((amount / 100) ** (1 / 3) - 1))
    current = next(r for r in revision["inputs"] if r["period_end"] == YEARS[-1])
    assert current["id"] == latest["id"] and current["confidence"] == "Standard"
    detail = current["confidence_reason"]
    assert all(
        x in detail for x in ("Restated", "2026-02-01", "0001-26-001", "100", "2026-02-10", "0001-26-002", str(amount))
    )
    cutoff = {**COMPANY, "excluded_accessions": ["0001-26-002"]}
    assert factors(build(cutoff, observations, []))["growth"]["value"] == 0
    assert factors(build({**COMPANY, "as_of": "2026-02-09"}, observations, []))["growth"]["value"] == 0


def test_an_amount_the_readers_took_from_the_filing_that_was_revised_later_is_not_used():
    """Macy's revised fiscal 2022. The readers had read the old report, so two profits stood for one year."""
    old = fig("operating_income", YEARS[0], 1730, basis="us-gaap:OperatingIncomeLoss", filed="2024-03-22")
    new = {"filed": "2025-03-21", "accession": "0001-25-002"}
    revised = fig("operating_income", YEARS[0], 1689, basis="us-gaap:OperatingIncomeLoss", **new)
    reader = fig("operating_income", YEARS[0], 1730, basis="operating_income", filed="2024-03-22")
    reader.update(id="reader:1", reader_verification=True, reader_evidence={"test": True})
    other = {**fig("operating_income", YEARS[1], 1730, basis="operating_income"), "id": "reader:2"}
    other.update(reader_verification=True, reader_evidence={"test": True})
    rows = input_confidence.assess([old, revised, reader, other], COMPANY)
    assert [r.get("confidence_blocker") for r in rows] == [input_confidence.SUPERSEDED, None] * 2
    # A note added to the tagged rows would change the saved grades of finished reports.
    alone = input_confidence.assess([old, revised], COMPANY)
    history = [[c for c in r["cross_checks"] if c["name"] == input_confidence.RESTATED] for r in [*rows, *alone]]
    assert [len(notes) for notes in history] == [1, 1, 1, 0, 1, 1]


@pytest.mark.parametrize("change", [{"filed": "2026-02-01"}, {"accession": "0001-26-001"}])
def test_different_scope_or_contradiction_is_not_a_restatement(change):
    rows = [fig("revenue", y, 100) for y in YEARS]
    other = fig("revenue", YEARS[-1], 101, **({"filed": "2026-02-10", "accession": "0001-26-002"} | change))
    growth = factors(build(COMPANY, [*rows, other], []))["growth"]
    assert growth["score"] is None and growth["conflict"]
    assert not any("Restated" in r["confidence_reason"] for r in growth["inputs"])


def test_new_date_cannot_resolve_a_contradiction_in_an_older_filing():
    from metis_lite import input_confidence

    original = fig("common_shares_outstanding", YEARS[-1], 100, stock=True, unit="shares")
    duplicate = fig("common_shares_outstanding", YEARS[-1], 101, stock=True, unit="shares")
    latest = fig(
        "common_shares_outstanding",
        YEARS[-1],
        120,
        stock=True,
        unit="shares",
        filed="2026-02-10",
        accession="0001-26-002",
    )
    for field, value in [("dimensions", {"StockAxis": "ClassB"}), ("security_class", "B"), ("scope", "parent")]:
        other = {**latest, "authority": {**latest["authority"], field: value}}
        assessed = input_confidence.assess([original, other], COMPANY)
        assert not any("Restated" in r["confidence_reason"] for r in assessed)
    ambiguous = input_confidence.assess([latest, original, duplicate], COMPANY)
    assert all(r.get("confidence_blocker") for r in ambiguous)
    assert input_confidence.standard_balance(ambiguous, "shares", YEARS[-1]) is None


def test_a_share_count_filed_at_another_scale_than_the_covers_is_refused():
    from metis_lite import input_confidence

    def cover(day, value, accession):
        return fig("common_shares_outstanding", day, value, stock=True, unit="shares", filed=day, accession=accession)

    # McDonald's tags 716.4 million diluted shares as 716.4 shares, in every year of its annual report.
    covers = [cover("2025-01-31", 714_461_139, "0001-25-001"), cover("2025-10-31", 712_154_350, "0001-25-002")]
    diluted = [
        fig("diluted_shares", day, n, unit="shares") for day, n in zip(YEARS[-3:], (732.3, 721.9, 716.4), strict=True)
    ]
    assessed = input_confidence.assess([*covers, *diluted], COMPANY)
    assert [r.get("confidence_blocker") for r in assessed] == [None] * 2 + [input_confidence.SCALE_CONFLICT] * 3
    # One cover filed in thousands does not price the company on a thousandth of its shares.
    covers.append(cover("2026-01-31", 710_398.642, "0001-26-001"))
    assessed = input_confidence.assess(covers, COMPANY)
    assert [bool(r.get("confidence_blocker")) for r in assessed] == [False, False, True]
    # A small class of shares is a real count, and so is a total stated in shares of that class.
    small = cover("2026-01-31", 511_820, "0001-26-001")
    small["authority"]["dimensions"] = {"us-gaap:StatementClassOfStockAxis": "us-gaap:CommonClassAMember"}
    large = cover("2026-01-31", 1_408_035_161, "0001-26-001")
    large["authority"]["dimensions"] = {"us-gaap:StatementClassOfStockAxis": "us-gaap:CommonClassBMember"}
    total = fig("diluted_shares", YEARS[-1], 1_438_223, unit="shares")
    assessed = input_confidence.assess([small, large, total], COMPANY)
    assert not any(r.get("confidence_blocker") for r in assessed)


def test_matching_structured_numerals_with_different_scales_require_printed_support():
    from metis_lite import input_confidence

    rows = [
        fig("diluted_shares", YEARS[-1], 321000, unit="shares"),
        fig("diluted_shares", YEARS[-1], 321, unit="shares", filed="2026-02-10", accession="0001-26-002"),
    ]
    for r, scale in zip(rows, ["thousands", "units"], strict=True):
        r["authority"].update(source="sources/sec/structured-data.txt", scale=scale)
    first = input_confidence.assess(rows, COMPANY)
    assert all(r["confidence_blocker"] == input_confidence.SCALE_CONFLICT for r in first)
    verified = {
        **rows[-1],
        "id": "reader",
        "reader_verification": True,
        "reader_evidence": {"test": True},
        "authority": {**rows[-1]["authority"], "source": "filing-table"},
    }
    verified["number"] = verified["value"]
    current = [r for r in input_confidence.assess([*rows, verified], COMPANY) if not r.get("confidence_blocker")]
    assert {(r["value"], r["confidence"]) for r in current} == {(321, "Standard")}


def test_bank_credit_and_deterioration():
    company = {**COMPANY, "sic": "6021"}
    rows = [fig("gross_loans", y, 1000, stock=True) for y in YEARS]
    rows += [fig("net_chargeoffs", y, 10) for y in YEARS[1:]]
    rows += [fig("past_due_loans", y, past, stock=True) for y, past in zip(YEARS[-2:], [20, 30], strict=True)]
    rows += [fig("loan_allowance", y, 24, stock=True) for y in YEARS[-2:]]
    result = build(company, rows, [], fiscal_years=YEARS)
    credit = factors(result)["credit_quality"]
    assert credit["value"] == 1 and credit["score"] == 50
    assert any("Delinquencies rose" in text for text in credit["negative"])
    assert "cash_generation" not in factors(result)
    more_losses = [r if r["metric"] != "net_chargeoffs" else fig("net_chargeoffs", r["period_end"], 20) for r in rows]
    assert factors(build(company, more_losses, [], fiscal_years=YEARS))["credit_quality"]["score"] == 25
    assert build({**company, "sic": "6199"}, rows, [])["route"] == "research_only"


def source(sid, content, filed="2026-02-01"):
    return {
        "kind": "sec",
        "filed": filed,
        "accession": "current",
        "url": "https://www.sec.gov/Archives/edgar/data/1/f",
        "period": YEARS[-1],
        "form": "10-K",
        "content": content,
        "id": sid,
    }


def test_a_withdrawn_adverse_finding_stays_in_the_balance_and_a_removed_source_leaves_the_area_ungraded():
    sids = [f"_item-{item}.txt" for item in ("1", "1A", "8")]
    passages = [
        "Customer switching costs preserve renewals.",
        "Customer concentration caused a material loss.",
        "The revenue note describes deferred revenue.",
    ]
    sources = {sid: source(sid, text) for sid, text in zip(sids, passages, strict=True)}
    claims = [
        {
            "id": str(i),
            "source": sid,
            "passage": text,
            "question": f"scorecard.retention.{stance}",
            "score_event": str(i),
            "text": text,
            "status": "kept",
        }
        for i, (sid, text, stance) in enumerate(zip(sids, passages, ["favorable", "adverse", "screened"], strict=True))
    ]
    sources["_item-7.txt"] = source("_item-7.txt", "Management discussion.")
    _attach_candidate_ids(COMPANY, sources, claims, "retention")
    check_findings(sources, claims)
    old = build(COMPANY, [], [], sources=sources, claims=claims)
    slot = factors(old)["moat"]["slots"][0]
    assert slot["score"] == 50 and not slot["conflict"]  # the balance of a favorable and an adverse event
    revised = build(COMPANY, [], [], sources=sources, claims=claims[:1], previous=old)
    revised_slot = factors(revised)["moat"]["slots"][0]
    # A withdrawn adverse finding stays in the balance.
    assert revised_slot["score"] == 50 and revised_slot["adverse"][0]["id"] == "1"
    gone = qualitative(COMPANY, {sids[0]: sources[sids[0]]}, claims, old)["retention"]
    assert gone["score"] is None and "Previously checked source" in " ".join(gone["inventory_gaps"])


def _findings(*filed, page=False):
    """Grade (slot, stance, event) findings: one filing or web page each, or all from one web page."""
    sources, claims = {}, []
    for i, (slot, stance, event) in enumerate(filed):
        sid = "sources/web/0.txt" if page else f"sources/web/{i}.txt"
        text = f"Statement {i} about {event}."
        site = dict(kind="web", host="example.org", published="2026-01-16", url=f"https://example.org/{sid}", id=sid, content="")  # fmt: skip
        sources.setdefault(sid, site)["content"] += text + " "
        claims.append(dict(id=str(i), source=sid, status="kept", question=f"scorecard.{slot}.{stance}", passage=text,
                           text=text, score_event=event))  # fmt: skip
    check_findings(sources, claims)
    slots = qualitative(COMPANY, sources, claims, {})
    return slots, {f["id"]: f["score"] for f in scorecard._qualitative_families(slots)}


def test_a_shared_good_finding_counts_in_one_area_and_leaves_the_other_findings_alone():
    # One supplier contract filed under two areas used to blank both, although each had two findings of its own.
    own = [("cost_distribution", "favorable", e) for e in "ab"] + [("retention", "favorable", e) for e in "cd"]
    slots, _ = _findings(*own, ("cost_distribution", "favorable", "contract"), ("retention", "favorable", "contract"))
    assert slots["cost_distribution"]["score"] == slots["retention"]["score"] == 100
    assert [len(slots[key]["findings"]) for key in ("cost_distribution", "retention")] == [3, 2]
    slots, _ = _findings(("cost_distribution", "favorable", "contract"), ("retention", "favorable", "contract"), own[2])
    assert slots["cost_distribution"]["score"] is None and slots["retention"]["score"] is None  # one finding each


def test_a_shared_adverse_finding_counts_in_every_area_it_was_filed_under():
    fraud = [("controls_audit", "adverse", "fraud"), ("rights_related", "adverse", "fraud")]
    good = [(slot, "favorable", slot) for slot in ("controls_audit", "rights_related", "delivery")]
    slots, families = _findings(*fraud, *good)
    assert [slots[key]["score"] for key in ("controls_audit", "rights_related")] == [0, 0]
    assert scorecard._band(families["leadership"]) == "F"
    # Praise for the same matter in another area is no credit, whichever of the two was found first.
    slots, _ = _findings(("rights_related", "favorable", "fraud"), ("controls_audit", "adverse", "fraud"))
    assert slots["controls_audit"]["score"] == 0 and slots["rights_related"]["score"] is None


def test_an_unread_dividend_names_the_same_year_every_time():
    # Layout works the grades out again in another process, so a reason may not depend on the order of a set.
    years = [f"{year}-12-31" for year in range(1990, 2026)]
    with pytest.raises(financial_factors.Unavailable, match="year ended 2025-12-31"):
        financial_factors.Facts(COMPANY, [], years, {}).paid_out("dividends_paid", years)


def test_one_moat_area_decides_the_moat_grade_in_neither_direction():
    for stance in ("favorable", "adverse"):
        slots, families = _findings(*[("cost_distribution", stance, event) for event in "ab"])
        assert slots["cost_distribution"]["score"] == {"favorable": 100, "adverse": 0}[stance]
        assert families["moat"] is None and len(slots["cost_distribution"]["findings"]) == 2  # shown, not graded
    # One material weakness still decides leadership.
    assert _findings(("controls_audit", "adverse", "a"))[1]["leadership"] == 0


def test_one_web_page_is_one_moat_finding_per_area_and_direction():
    praise = [("pricing", "favorable", "a"), ("pricing", "favorable", "b")]
    assert _findings(*praise)[0]["pricing"]["score"] == 100
    assert _findings(*praise, page=True)[0]["pricing"]["score"] is None
    mixed = _findings(*praise, ("pricing", "adverse", "c"), page=True)[0]["pricing"]
    assert mixed["score"] == 50  # the page's good and bad statements are two findings, not one bad against two good


def test_a_company_without_an_industry_code_is_research_only(tmp_path):
    """Main Street Capital, an investment company, was graded F for its balance sheet like a manufacturer."""
    company = {**COMPANY, "sic": ""}
    rows = [*_years_of("revenue", [100] * 3), *_years_of("operating_income", [12] * 3)]
    valuation = pipeline.estimate(tmp_path, company, rows, [], [], {}, materialize=False)
    assert "no industry code" in valuation["research_only"] and not valuation["scenarios"]
    assert build(company, rows, [])["route"] == "research_only"
    unknown = {k: v for k, v in COMPANY.items() if k != "sic"}  # an older saved report may not say
    assert build(unknown, rows, [])["route"] == "general"


@pytest.mark.parametrize(("ticker", "sic"), [("IDA", "4911"), ("DUK", "4931"), ("RIVN", "3711")])
def test_utility_method_boundary_preserves_other_scores(tmp_path, ticker, sic):
    company = {**COMPANY, "ticker": ticker, "sic": sic}
    rows = [
        *_years_of("revenue", [100] * 3),
        *_years_of("operating_income", [12] * 3),
        fig("operating_cash_flow", YEARS[-1], -10),
        fig("capital_expenditures", YEARS[-1], 20),
    ]
    valuation = pipeline.estimate(tmp_path, company, rows, [], [], {}, materialize=False)
    if ticker == "RIVN":
        assert valuation["method"] == "discounted cash flow to the firm"
        assert not valuation.get("research_only")
        return
    evidence = {}
    page = report_presentation.case_block(valuation, evidence)
    assert report_presentation.esc(valuation["research_only"]) in page  # the limit itself, not a general sentence
    assert evidence["report:scenarios"]["text"] == valuation["research_only"]
    assert not valuation["scenarios"]
    result = build(company, rows, [], valuation=valuation, market_history=weekly_prices(company))
    assert "does not value" in result["market"]["valuation"]["reason"]
    assert result["market"]["valuation"]["letter"] is None
    assert result["market"]["technicals"]["letter"]
    assert factors(result)["profitability"]["value"] == 12


def weekly_prices(company):
    cutoff = date.fromisoformat(company["as_of"])
    return [
        {
            "ticker": company["ticker"],
            "source": "fixture",
            "date": (cutoff - timedelta(weeks=52 - i, days=int(i == 0))).isoformat(),
            "price": 100 + 20 * i / 52,
            "basis": "split_adjusted_close",
            "adjustment_basis": "fixture-2026",
            "currency": "USD",
        }
        for i in range(53)
    ]


def test_missing_and_saved_market_are_separate(tmp_path):
    with pytest.raises(FileNotFoundError):
        scorecard.load(tmp_path)
    history = weekly_prices(COMPANY)
    result = build(COMPANY, [], [], market_history=history)
    assert result["market"]["technicals"]["score"] == pytest.approx(75)
    assert result["market"]["valuation"]["score"] is None
    assert result["business"]["observed_weight"] == 0
    assert build(COMPANY, [], [], market_history=history[25:])["market"]["technicals"]["score"] is None


def test_pipeline_finish_saves_scorecard_before_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "financial_figures", lambda *args, **kwargs: ([], [], {"figure_checks": []}))
    monkeypatch.setattr(pipeline.verify, "load_sources", lambda *_: {})
    monkeypatch.setattr(pipeline, "estimate", lambda *args: {"calcs": [], "research_only": "fixture"})

    def write(*args):
        assert scorecard.load(tmp_path)["market"]["valuation"]["reason"] == "fixture"
        return None

    monkeypatch.setattr(pipeline.writer, "write", write)
    assert not pipeline.finish(tmp_path, COMPANY, [], [], print, None)
    assert scorecard.load(tmp_path)["business"]["status"] == "withheld"


@pytest.mark.parametrize("variant", ["complete", "adverse", "missing"])
def test_synthetic_research_grades_reach_published_report(tmp_path, monkeypatch, variant):
    company = {
        **COMPANY,
        "name": "Synthetic Retail",
        "annual_form": "10-K",
        "sic_description": "Synthetic general retail",
    }
    filings = {
        f"current_item-{item}.txt": {
            **source(f"current_item-{item}.txt", "Synthetic filing fixture."),
            "accession": "0000000001-26-000001",
        }
        for item in ("1", "1A", "3", "5", "7", "8", "9", "9A", "10", "12", "13")
    }
    previous = "previous_item-7.txt"
    filings[previous] = {
        **source(previous, "The company committed to opening ten warehouses.", "2025-02-01"),
        "accession": "previous",
        "period": YEARS[-2],
    }
    findings = [
        ("retention", "1", "Customers renewed their membership at a high rate.", "renewal"),
        ("pricing", "7", "Customers continued to renew after membership fees increased.", "fees"),
        ("cost_distribution", "1", "Cross-docking reduced handling costs.", "distribution"),
        ("controls_audit", "9A", "The auditor concluded that internal controls were effective.", "audit"),
        (
            "rights_related",
            "12",
            "Each common share carries one vote and directors stand for election annually.",
            "rights",
        ),
        ("delivery", "7", "The company opened ten warehouses and met its prior commitment.", "openings"),
    ]
    claims = []
    for slot, item, passage, event in findings:
        if variant == "missing" and slot == "rights_related":
            del filings[f"current_item-{item}.txt"]
            continue
        stance = "favorable"
        if variant == "adverse" and slot in ("controls_audit", "cost_distribution"):
            stance = "adverse"
            passage = (
                "We identified a material weakness in inventory reporting."
                if slot == "controls_audit"
                else "We rely on a single distributor for our warehouse network."
            )
        sid = f"current_item-{item}.txt"
        filings[sid]["content"] += "\n" + passage
        claims.append(
            {
                "id": slot,
                "source": sid,
                "text": passage,
                "passage": passage,
                "question": f"scorecard.{slot}.{stance}",
                "score_event": event,
            }
        )
    claims.append(
        {
            "id": "prior",
            "source": previous,
            "text": filings[previous]["content"],
            "passage": filings[previous]["content"],
            "question": "scorecard.delivery.favorable",
            "score_event": "openings",
        }
    )
    for slot in ("controls_audit", "cost_distribution"):
        _attach_candidate_ids(company, filings, claims, slot)

    raw = {"cik": 1, "facts": {"us-gaap": {}}}
    flows = (
        ("Revenues", [100, 110, 120, 135]),
        ("OperatingIncomeLoss", [5, 13, 14, 16]),
        ("NetIncomeLoss", [4, 4, 5, 7]),
        ("NetIncomeLossAvailableToCommonStockholdersBasic", [4, 4, 5, 7]),
        ("NetCashProvidedByUsedInOperatingActivities", [8, 8, 9, 11]),
        ("PaymentsToAcquirePropertyPlantAndEquipment", [2, 2, 2, 2]),
    )
    balances = (
        ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", [30, 30, 30, 31]),
        ("LongTermDebt", [10, 10, 10, 10]),
        ("FinanceLeaseLiability", [0, 0, 0, 0]),
        ("CashAndCashEquivalentsAtCarryingValue", [2, 2, 2, 2]),
        ("Assets", [70, 70, 70, 75]),
        ("CashCashEquivalentsAndShortTermInvestments", [2, 2, 2, 2]),
        ("CommonStockSharesOutstanding", [100, 100, 101, 102]),
    )
    for tag, values in (*flows, *balances):
        unit = "shares" if tag == "CommonStockSharesOutstanding" else "USD"
        raw["facts"]["us-gaap"][tag] = {
            "label": tag,
            "units": {
                unit: [
                    {
                        "val": value,
                        "end": day,
                        "filed": "2026-02-01",
                        "accn": "0000000001-26-000001",
                        "form": "10-K",
                        **({"start": day[:4] + "-01-01"} if tag in dict(flows) else {}),
                    }
                    for value, day in zip(values, YEARS, strict=True)
                ]
            },
        }
    data = xbrl_facts.extract(raw, company["as_of"], "USD")
    data_sid = scorecard.scorecard_inputs.SOURCE
    filings[data_sid] = {
        "id": data_sid,
        "kind": "sec",
        "structured": True,
        "title": "Synthetic SEC data",
        "url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json",
        "content": structured.render("Synthetic Retail", data, company["as_of"]),
    }
    for sid, filing in filings.items():
        path = tmp_path / sid
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(filing["content"], encoding="utf8")
    pipeline._write(
        tmp_path / "sources/sec_index.json",
        [{k: v for k, v in filing.items() if k != "content"} for filing in filings.values()],
    )
    pipeline._write(tmp_path / "company.json", company)
    pipeline._write(tmp_path / xbrl_facts.ROWS_FILE, data)
    (tmp_path / "agents").mkdir()
    (tmp_path / "check").mkdir()
    pipeline._write(tmp_path / "agents/business.json", {"claims": claims})

    def forbid(*args, **kwargs):
        pytest.fail("Synthetic validation attempted a provider call")

    for name in ("run_stage", "_run_stage"):
        monkeypatch.setattr(agents, name, forbid)
    sources = verify.load_sources(tmp_path)
    seed = verify.collect(tmp_path)
    verify.code_check(seed, sources, tmp_path)
    assert all(item["status"] == "passage ok" for item in seed)
    scorecard_evidence.bind_claims(seed, company, sources, {})
    verdict = {"model": "synthetic fixture", "verdict": "supported", "reason": "Synthetic validation verdict."}
    pipeline._write(
        tmp_path / "check/verdicts.json", {verify._key(item, sources, company["name"]): verdict for item in seed}
    )
    items, results = verify.verify(tmp_path, company["name"], scorecard_company=company)
    assert not results and all(item["status"] == "kept" and item["scorecard_verdict"] for item in items)

    def fixture_writer(run, *_args):
        sentence = {"text": items[0]["text"], "cites": [items[0]["id"]]}
        pipeline._write(
            run / "writer.json",
            {
                "sections": [
                    {
                        "key": key,
                        "paragraphs": [{"sentences": [sentence]}],
                        "tables": [],
                        "meaning": {"sentences": [sentence]},
                    }
                    for key, _ in writer.SECTIONS
                ]
            },
        )

    real_judge = verify.judge

    def seed_sentence_verdicts(directory, jobs, rules, header, cache, path, *args, **kwargs):
        assert kwargs.get("tag") in ("sentences", "rewrites")
        assert jobs or kwargs.get("tag") == "rewrites"
        cache.update({job["key"]: verdict for job in jobs})
        pipeline._write(path, cache)
        return real_judge(directory, jobs, rules, header, cache, path, *args, **kwargs)

    monkeypatch.setattr(writer, "write", fixture_writer)
    monkeypatch.setattr(verify, "judge", seed_sentence_verdicts)
    assert pipeline.finish(tmp_path, company, items, [], print, None)
    card = scorecard.load(tmp_path)
    grades = factors(card)
    assert "general merchandise stores" in " ".join(grades["profitability"]["notes"])
    # One finding per moat area cannot decide it, so moat is left out of the business grade.
    assert grades["moat"]["score"] is None and grades["moat"]["reason"] == scorecard.FAMILY_TOO_FEW
    assert grades["leadership"]["grade"]["letter"] == {"complete": "A", "adverse": "B", "missing": "A"}[variant]
    assert card["business"]["letter"] == "B"
    assert card["business"]["coverage"] == (80 if variant == "missing" else 85)
    out = pipeline.layout(tmp_path)
    assert pipeline.publication(tmp_path) == ("partial", out)
    page = out.read_text(encoding="utf8")
    lead = page.split('id="business-grade"', 1)[1].split("<h2 id='fundamentals'>", 1)[0]
    grade = card["business"]
    grade_label = grade["letter"]
    assert f'<strong data-grade="business">{grade_label}</strong>' in lead
    note = report_presentation.business_note(card)
    assert note.startswith("Graded on 6 of 7 factors. Moat was not graded: the research found too little checked")
    assert report_presentation.esc(note) in lead
    rights = "Within leadership and governance, shareholder rights and related parties was not graded"
    assert (rights in note) == (variant == "missing")
    assert "weighted coverage" not in page and " to B<" not in page
    assert "points out of 100" not in lead
    appendix = page.split('id="appendix"', 1)[1].split('<script type="application/json"', 1)[0]
    assert "Grading methodology" not in lead and "Grading methodology" in appendix
    cover = page.split('class="cover-data"', 1)[1].split("</dl>", 1)[0]
    assert f'<dt>Business grade</dt><dd><span class="badge">{grade_label}</span></dd>' in cover
    assert f"{grade['score']!r} points out of 100" in page
    assert "For Synthetic Retail" in lead and "AI judgment" in lead
    assert "<h3>Moat</h3>" in page and "<h3>Leadership and governance</h3>" in page
    assert "Quoted passage" in lead
    quote = (
        "material weakness in inventory reporting"
        if variant == "adverse"
        else "continued to renew after membership fees increased"
    )
    assert quote in page.split('<script type="application/json"', 1)[1]
    assert (
        page.index("Key figures")
        < page.index('id="model"')
        < page.index('id="business-grade"')
        < page.index('id="scenarios"')
    )


def test_grades_score_the_observed_weight_with_unrounded_bands():
    slots = [{"score": 79.999, "weight": 80}, {"score": None, "weight": 20}]
    grade = scorecard._summary(slots)
    assert grade["score"] == pytest.approx(79.999) and grade["coverage"] == 80
    assert grade["letter"] == "B" and grade["status"] == "graded"
    assert scorecard._summary(slots, allowed=False)["letter"] is None
    assert scorecard._summary([{"score": None, "weight": 5}])["status"] == "withheld"
    assert scorecard_evidence.ANCHORS["mixed"] == 50


def test_bank_cet1_requires_a_same_approach_and_buffered_requirement():
    company = {**COMPANY, "sic": "6021"}
    actual = "The binding CET1 ratio under the standardized approach at December 31, 2025 was 14.0%."
    minimum = "The CET1 required minimum including all buffers under the standardized approach at December 31, 2025 was 11.0%."
    sid = "_item-8.txt"
    sources = {sid: source(sid, actual + "\n" + minimum)}
    claims = [
        {"id": str(i), "source": sid, "question": f"scorecard.feature.{metric}", "status": "kept", "passage": text}
        for i, (metric, text) in enumerate(zip(("cet1_ratio", "cet1_minimum"), (actual, minimum), strict=True))
    ]
    check_findings(sources, claims, company)
    unchecked = [claims[0], {**claims[1], "scorecard_verdict": "changed"}]
    assert (
        factors(build(company, [], [], sources=sources, claims=unchecked, fiscal_years=YEARS))["balance_sheet"]["score"]
        is None
    )
    data = build(company, [], [], sources=sources, claims=claims, fiscal_years=YEARS)
    capital = factors(data)["balance_sheet"]
    assert capital["value"] == 3 and capital["score"] == 75
    # Disclosed capital losses with no ratio that reflects them cap the factor; they no longer withhold it.
    losses = "Unrealized losses on held-to-maturity securities were $20 billion at December 31, 2025."
    lossy = {sid: source(sid, "\n".join((actual, minimum, losses)))}
    flagged = {**claims[0], "id": "9", "question": "scorecard.feature.capital_loss", "passage": losses, "text": losses}
    check_findings(lossy, [*claims, flagged], company)
    capped = factors(build(company, [], [], sources=lossy, claims=[*claims, flagged], fiscal_years=YEARS))[
        "balance_sheet"
    ]
    assert capped["score"] == capped["score_cap"] == 50, capped
    unbuffered = minimum.replace(" including all buffers", "")
    changed = {sid: source(sid, actual + "\n" + unbuffered)}
    updates = [claims[0], {**claims[1], "passage": unbuffered}]
    check_findings(changed, updates, company)
    data = build(company, [], [], sources=changed, claims=updates, fiscal_years=YEARS)
    assert factors(data)["balance_sheet"]["score"] is None


def test_saved_base_case_price_requires_same_date_currency_and_share_basis():
    row = fig("revenue", YEARS[-1], 100)
    valuation = {
        "ticker": "TEST",
        "scenarios": {"base": {"per_share": 100}},
        "valuation_date": YEARS[-1],
        "shares": {"period_end": YEARS[-1], "confidence": "Standard"},
        "market_rate": {"status": "derived", "confidence": "Standard"},
        "currency": "USD",
        "share_basis": "single-common-as-traded",
        "calcs": [{"id": "value_per_share_base", "inputs": [row["id"]]}],
    }
    price = {
        "ticker": "TEST",
        "date": YEARS[-1],
        "price": 80,
        "source": "fixture",
        "equivalence_source": "matched SEC issuer and share class",
        "basis": "as_traded_close",
        "security_type": "common_share",
        "instrument": "XNYS:TEST",
        "currency": "USD",
        "share_basis": "single-common-as-traded",
    }
    for changed in (
        {"market_rate": {"status": "unavailable", "reason": "A filing-only rate is illustrative."}},
        {"market_rate": {"status": "derived", "confidence": "Estimated"}},
    ):
        result = build(COMPANY, [row], [], valuation={**valuation, **changed}, price=price)
        assert result["market"]["valuation"]["score"] is None
        assert result["market"]["valuation"]["unavailable"]
    for changed in (
        {"equity_bridge": {"components": [{"name": "carrying borrowings", "confidence": "Estimated"}]}},
        {"shares": {"period_end": YEARS[-1], "confidence": "Estimated"}},
    ):
        result = build(COMPANY, [row], [], valuation={**valuation, **changed}, price=price)
        grade = result["market"]["valuation"]
        # With only a base case, the bear value counts as zero and the bull value as the base value.
        assert grade["letter"] == "B" and grade["inputs"][0]["measurement_confidence"] == "Estimated"
    for ratio, letter in ((1, "B"), (1.4, "D"), (2, "D"), (3, "F")):
        observed = build(COMPANY, [row], [], valuation=valuation, price={**price, "price": 100 * ratio})
        assert observed["market"]["valuation"]["letter"] == letter
    # A share count proved by diluted earnings per share rests on a row in dollars a share.
    eps = fig("diluted_eps", YEARS[-1], 5, unit="USD/shares")
    counted = {**valuation, "calcs": [{"id": "value_per_share_base", "inputs": [row["id"], eps["id"]]}]}
    assert build(COMPANY, [row, eps], [], valuation=counted, price=price)["market"]["valuation"]["letter"] == "B"
    foreign = fig("diluted_eps", YEARS[-1], 5, unit="EUR/shares")
    counted = {**valuation, "calcs": [{"id": "value_per_share_base", "inputs": [row["id"], foreign["id"]]}]}
    assert build(COMPANY, [row, foreign], [], valuation=counted, price=price)["market"]["valuation"]["score"] is None
    for mismatch in (
        {"currency": "EUR"},
        {"basis": "split_adjusted"},
        {"security_type": "preferred"},
        {"instrument": "XNYS:OTHER"},
        {"equivalence_source": ""},
        {"price": 0},
    ):
        score = build(COMPANY, [row], [], valuation=valuation, price={**price, **mismatch})
        assert score["market"]["valuation"]["score"] is None
    assert (
        build({**COMPANY, "sic": "6798"}, [row], [], valuation=valuation, price=price)["market"]["valuation"]["score"]
        is None
    )


def test_resolution_must_be_later_and_keeps_the_search_record():
    sid = "_item-1.txt"
    adverse, favorable, resolution = (
        "Customer churn caused lost sales.",
        "Switching costs preserved renewal rates.",
        "The customer renewed its contract and resumed purchases.",
    )
    sources = {
        sid: source(sid, adverse + "\n" + favorable),
        "_item-1A.txt": source("_item-1A.txt", "Industry risks."),
        "_item-8.txt": source("_item-8.txt", "Accounting notes."),
        "late_main.txt": {**source("late_main.txt", resolution, "2026-02-19"), "form": "8-K", "accession": "late"},
    }
    claims = [
        {
            "id": str(i),
            "source": read_from,
            "question": f"scorecard.retention.{stance}",
            "status": "kept",
            "passage": text,
            "text": text,
            "score_event": event,
        }
        for i, (read_from, stance, text, event) in enumerate(
            [
                (sid, "adverse", adverse, "loss"),
                (sid, "favorable", favorable, "advantage"),
                ("late_main.txt", "resolution", resolution, "loss"),
            ]
        )
    ]
    sources["_item-7.txt"] = source("_item-7.txt", "Management discussion.")
    _attach_candidate_ids(COMPANY, sources, claims, "retention")
    check_findings(sources, claims)
    old = build({**COMPANY, "as_of": "2026-02-18"}, [], [], sources=sources, claims=claims)
    assert factors(old)["moat"]["slots"][0]["score"] == 50
    history = {"adverse": {"retention": factors(old)["moat"]["slots"][0]["adverse"]}}
    claims[-1]["score_candidate"] = history["adverse"]["retention"][0]["resolution_id"]
    check_findings(sources, claims, history=history)
    updated = build(COMPANY, [], [], sources=sources, claims=claims, previous=old, evidence_history=history)
    slot = factors(updated)["moat"]["slots"][0]
    assert slot["reason"] == scorecard_evidence.TOO_FEW  # the resolved adverse event leaves one finding
    assert slot["score"] is None and len(slot["resolved_findings"]) == 1 and len(slot["dispositions"]) == 1


def test_adverse_checklist_excludes_hypotheticals_and_preserves_actual_exceptions():
    actual = "We identified a material weakness in internal control over financial reporting."
    generic = "A material weakness could adversely affect our reporting and results."
    sources = {
        "_item-8.txt": source("_item-8.txt", actual),
        "_item-9.txt": source("_item-9.txt", "None."),
        "_item-9A.txt": source("_item-9A.txt", actual),
        "_item-1A.txt": source("_item-1A.txt", generic + "\nWe could fail to achieve our target."),
    }
    output = qualitative(COMPANY, sources, [], {})
    assert len(output["controls_audit"]["unresolved_hits"]) == 1
    assert not output["delivery"]["unresolved_hits"]


@pytest.mark.parametrize(
    ("ticker", "section", "slot", "rule", "passage"),
    [
        ("WMT", "7", "retention", "retention_deterioration", "Membership renewal rates declined during the year."),
        ("WMT", "7", "retention", "customer_loss", "We lost a major customer in the wholesale business."),
        ("BAC", "7", "retention", "deposit_attrition", "Significant deposit outflows reduced available funding."),
        ("BAC", "7", "pricing", "pricing_pressure", "Net interest income declined due to higher deposit costs."),
        ("BAC", "7", "pricing", "deposit_funding_pressure", "Higher funding costs reduced net interest income."),
        ("WMT", "7", "cost_distribution", "supplier_dependency", "We depend on a sole supplier for some inventory."),
        ("WMT", "7", "cost_distribution", "distribution_disruption", "Our warehouse was disrupted due to flooding."),
        ("WMT", "8", "controls_audit", "material_weakness", "Management identified a material weakness in inventory."),
        ("BAC", "8", "controls_audit", "auditor_change", "Our auditor resigned during the fiscal year."),
        ("WMT", "8", "controls_audit", "restatement", "We restated our previously issued financial statements."),
        (
            "BAC",
            "8",
            "controls_audit",
            "audit_exception",
            "We issued a qualified opinion on the consolidated financial statements.",
        ),
        ("WMT", "13", "rights_related", "related_party_transaction", "We made payments to a director-owned company."),
        ("WMT", "13", "rights_related", "restricted_shareholder_rights", "We have a classified board of directors."),
        ("WMT", "7", "delivery", "missed_commitment", "We missed our previously announced financial target."),
        ("WMT", "7", "delivery", "solvency", "We breached a financial covenant during the year."),
        ("WMT", "7", "delivery", "regulatory_order", "The subsidiary entered into a consent order."),
    ],
)
def test_saved_adverse_patterns_on_second_issuer_filings(ticker, section, slot, rule, passage):
    cik = {"WMT": 104169, "BAC": 70858}[ticker]
    company = {**COMPANY, "ticker": ticker, "cik": cik}
    sid = f"_item-{section}.txt"
    filing = {**source(sid, passage), "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/f"}
    found = scorecard_evidence.checklist(company, {sid: filing})[slot]["candidates"]
    assert any(candidate["rule"] == rule and candidate["sightings"][0]["passage"] == passage for candidate in found)


def test_walmart_style_prospective_control_disclosure_is_excluded():
    company = {**COMPANY, "ticker": "WMT", "cik": 104169}
    sid = "_item-8.txt"
    quote = "We could identify an audit exception that constituted a material weakness."
    filing = {**source(sid, quote), "url": "https://www.sec.gov/Archives/edgar/data/104169/f"}
    output = scorecard_evidence.checklist(company, {sid: filing})["controls_audit"]
    assert not output["candidates"] and output["searches"][0]["generic_exclusions"] == 1


@pytest.mark.parametrize(
    ("ticker", "feature", "passage"),
    [
        ("JPM", "acquisition", "Our acquisition increased earning assets."),
        ("BAC", "working_capital", "Collections reduced working capital needs."),
        ("JPM", "tax", "A discrete tax benefit reduced the effective tax rate."),
        ("BAC", "capital_needs", "We expect higher regulatory capital needs."),
        ("JPM", "split", "The board declared a split of the common stock."),
        ("JPM", "reserve_release", "A reserve release reduced credit loss provision."),
        ("BAC", "capital_loss", "Market losses reduced regulatory capital."),
        ("BAC", "capital_stress", "The stress test increased our required buffer."),
    ],
)
def test_filed_factor_modifier_requires_an_exact_second_issuer_passage(ticker, feature, passage):
    cik = {"JPM": 19617, "BAC": 70858}[ticker]
    sid = "_item-7.txt"
    company = {**COMPANY, "ticker": ticker, "cik": cik}
    filing = {**source(sid, passage), "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/f"}
    claim = {
        "id": feature,
        "source": sid,
        "status": "kept",
        "passage": passage,
        "text": passage,
        "question": f"scorecard.feature.{feature}",
    }
    check_findings({sid: filing}, [claim], company)
    [accepted] = scorecard_evidence.checked_features(company, {sid: filing}, [claim])[feature]
    assert accepted["passage"] == passage
    assert not scorecard_evidence.checked_features(company, {sid: filing}, [{**claim, "passage": "Different wording."}])


def test_a_large_one_off_gain_is_named_beside_the_operating_margin():
    """A third of Macy's operating profit was one settlement, and its profitability card did not say so."""
    sid = "sources/sec/10-K_2026-02-01_item-8.txt"
    passage = "Interchange fee settlement, net | 328 | - | -"
    claim = {"id": "a", "source": sid, "status": "kept", "passage": passage, "text": passage}
    claim["question"] = "scorecard.feature.one_off"
    filing = source(sid, passage)
    check_findings({sid: filing}, [claim], COMPANY)
    rows = [fig(metric, day, value) for day in YEARS for metric, value in (("revenue", 100), ("operating_income", 5))]
    card = factors(build(COMPANY, rows, [], sources={sid: filing}, claims=[claim]))["profitability"]
    assert [found["passage"] for found in card["evidence"]] == [passage]


def test_rights_findings_count_from_own_proxies_filed_by_the_cutoff():
    company = {**COMPANY, "as_of": "2026-12-06", "cutoff": "2026-11-27T23:59:59+00:00"}
    passage = "Each share of common stock has one vote."
    sources, claims = {}, []
    for day in ("2025-08-26", "2026-12-04"):
        sid = f"DEF14A_{day}_main.txt"
        text = f"Annual meeting of shareholders.\n{passage}"
        sources[sid] = {**source(sid, text, day), "form": "DEF 14A", "accession": day}
        claim = {
            "id": day,
            "question": "scorecard.rights_related.mixed",
            "source": sid,
            "passage": passage,
            "text": passage,
            "status": "kept",
            "checker": "fixture",
            "check_reason": "The filed voting rule is stated.",
        }
        claim["scorecard_verdict"] = scorecard_evidence.verdict_digest(claim, sources[sid])
        claims.append(claim)
    leadership = factors(build(company, [], [], sources=sources, claims=claims))["leadership"]
    slot = next(s for s in leadership["slots"] if s["id"] == "rights_related")
    assert slot["score"] == 50 and [f["filed"] for f in slot["findings"]] == ["2025-08-26"]
    assert "Form DEF 14A filed 2025-08-26" in report_presentation.factor_block(leadership, sources, {})


def _attach_candidate_ids(company, sources, claims, slot):
    for event in scorecard_evidence.checklist(company, sources)[slot]["candidates"]:
        for sight in event["sightings"]:
            for claim in claims:
                if claim["source"] == sight["source"] and sight["trigger"] in claim["passage"]:
                    claim["score_candidate"] = event["id"]


def test_checklist_requires_exact_checked_candidate_with_trigger_and_deduplicates_repetitions():
    passage = "Last year we identified a material weakness in inventory reporting."
    event = "inventory control"
    ids = ("_item-8.txt", "_item-9.txt", "_item-9A.txt")
    sources = {sid: source(sid, passage if i != 1 else "None.") for i, sid in enumerate(ids)}
    state = scorecard_evidence.checklist(COMPANY, sources)["controls_audit"]
    (candidate,) = state["candidates"]
    assert len(candidate["sightings"]) == 2
    claim = {
        "id": "1",
        "question": "scorecard.controls_audit.adverse",
        "status": "kept",
        "source": ids[0],
        "passage": passage,
        "text": "The company identified a material weakness.",
        "score_event": event,
        "score_candidate": candidate["id"],
    }
    check_findings(sources, [claim])
    result = qualitative(COMPANY, sources, [claim], {})["controls_audit"]
    assert result["score"] == 0 and [(f["event"], f["id"]) for f in result["retained_findings"]] == [(event, "1")]
    for changed, score in (
        ({**claim, "score_candidate": "wrong"}, 0),
        ({**claim, "passage": "Last year we identified"}, 0),
        ({**claim, "status": "dropped"}, None),
    ):
        # An unbound candidate stays open, but a checked adverse finding still sets the floor.
        check_findings(sources, [changed])
        slot = qualitative(COMPANY, sources, [changed], {})["controls_audit"]
        assert slot["score"] == score and slot["unresolved_hits"] == [candidate["id"]]


def test_control_exception_in_same_sentence_as_risk_disclaimer_is_kept():
    sid = "_item-9A.txt"
    quote = "Audits may identify issues, but we identified a material weakness in inventory reporting."
    output = scorecard_evidence.checklist(COMPANY, {sid: source(sid, quote)})
    assert len(output["controls_audit"]["candidates"]) == 1


def test_adverse_search_reads_the_latest_annual_report_and_later_filings_in_full():
    weakness = "Management identified a material weakness in inventory reporting."
    sources = {
        "old_item-9A.txt": {**source("old_item-9A.txt", weakness, "2025-02-01"), "accession": "old"},
        "_item-1A.txt": source("_item-1A.txt", "We have a classified board of directors."),
        "update_main.txt": {**source("update_main.txt", weakness, "2026-02-10"), "form": "8-K", "accession": "8k"},
    }
    output = scorecard_evidence.checklist(COMPANY, sources)
    assert [r["source"] for r in output["controls_audit"]["searches"]] == ["_item-1A.txt", "update_main.txt"]
    [weak] = output["controls_audit"]["candidates"]
    assert [s["source"] for s in weak["sightings"]] == ["update_main.txt"]
    assert len(output["rights_related"]["candidates"]) == 1


def test_research_prompt_contains_each_exact_candidate_for_the_assigned_family():
    from metis_lite import research

    company = {**COMPANY, "name": "Test", "sic_description": "Test", "fiscal_year_end": "1231"}
    sid = "_item-9A.txt"
    quote = "Management identified a material weakness in inventory reporting."
    src = {sid: {**source(sid, quote), "chars": len(quote), "title": "Controls"}}
    inventory = scorecard_evidence.checklist(company, src)
    (candidate,) = inventory["controls_audit"]["candidates"]
    specs = {s.name: s for s in research.SPECS}
    lead = research.task_prompt(specs["leadership"], company, None, list(src.values()), scorecard_inventory=inventory)
    business = research.task_prompt(specs["business"], company, None, list(src.values()), scorecard_inventory=inventory)
    assert candidate["id"] in lead and quote in lead and f"{sid}:1" in lead
    assert candidate["id"] not in business
    assert scorecard_evidence.GUIDES["controls_audit"] in lead and scorecard_evidence.GUIDES["retention"] in business
    assert scorecard_evidence.GUIDES["controls_audit"] not in business
    assert research._selected_filings(specs["leadership"], list(src.values())) == list(src.values())
    schema = research.schema_for(specs["leadership"])
    assert "scorecard_findings" in schema["required"]
    assert "score_candidate" not in schema["properties"]["claims"]["items"]["required"]
    findings = schema["properties"]["scorecard_findings"]["items"]
    assert "score_candidate" in findings["required"]
    tags = findings["properties"]["question"]["enum"]
    assert "scorecard.controls_audit.favorable" in tags
    assert "scorecard.rights_related.mixed" in tags
    assert "scorecard.delivery.screened" in tags
    assert "scorecard.retention.favorable" not in tags and "G06.13" not in tags


def test_growth_uses_primary_revenue_as_filed_and_requires_four_years():
    tag_a = "us-gaap:Revenues"
    tag_b = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
    rows = [fig("revenue", y, v, basis=tag_a) for y, v in zip(YEARS[:-1], [100, 106, 117], strict=True)]
    new = [fig("revenue", y, v, basis=tag_b, accession="new") for y, v in zip(YEARS, [100, 106, 117, 121], strict=True)]
    growth = factors(build(COMPANY, rows + new, []))["growth"]
    assert growth["value"] == pytest.approx(100 * (1.21 ** (1 / 3) - 1))
    assert len(growth["inputs"]) == 4
    assert factors(build(COMPANY, rows + new[1:], []))["growth"]["value"] == growth["value"]
    assert factors(build(COMPANY, rows[1:] + new[1:], []))["growth"]["score"] is None
    assert factors(build(COMPANY, rows[:1] + new, []))["growth"]["score"] == growth["score"]


@pytest.mark.parametrize("sic", ["6710", "6711", "6712"])
def test_holding_company_sics_use_the_same_financial_method(sic, tmp_path):
    from metis_lite import pipeline, research, scorecard

    company = {"sic": sic, "ticker": "TEST", "as_of": "2026-02-15", "market_source": "none"}
    assert research.playbook_for(sic) == "banks"
    assert not pipeline.offered_method_limit(company)
    assert scorecard.route(company) == "bank"
    result = pipeline.estimate(tmp_path, company, [], [], [], {}, materialize=False)
    assert result["method"] == "residual income on opening common equity"


@pytest.mark.parametrize(
    "metric,label",
    [
        ("preferred_equity", "preferred equity"),
        ("minority_interest", "noncontrolling equity"),
        ("statement_debt", "carrying borrowings"),
        ("long_term_debt", "carrying borrowings"),
        ("finance_lease_total", "finance leases"),
    ],
)
def test_unresolved_senior_claim_withholds_the_valuation_grade(metric, label):
    from test_calc import FIGS, fig

    from metis_lite import scenario_model, scorecard

    end = "2025-12-31"
    amounts = {"preferred_equity": 0, "minority_interest": 0, "statement_debt": 0, "finance_lease_total": 0}
    balance = [fig(name, end, amount, "balance_sheet_date") for name, amount in amounts.items()]
    rows = [item for item in FIGS if item["metric"] not in {*amounts, "current_debt", "long_term_debt"}]
    value = {
        "ticker": "TEST",
        "currency": "USD",
        "valuation_date": end,
        "share_basis": "common",
        "shares": {"period_end": end, "confidence": "Standard"},
        "scenarios": {"base": {"per_share": 100}},
        "market_rate": {"status": "derived", "confidence": "Standard"},
        "calcs": [{"id": "value_per_share_base", "inputs": [rows[0]["id"]]}],
    }
    price = {
        "ticker": "TEST",
        "date": end,
        "price": 80,
        "currency": "USD",
        "instrument": "XNYS:TEST",
        "share_basis": "common",
        "equivalence_source": "filed common listing",
        "source": "fixture",
        "basis": "as_traded_close",
        "security_type": "common_share",
    }

    def market(bridge):
        return scorecard._market_score(
            {"ticker": "TEST", "as_of": "2026-02-15"},
            {**value, "equity_bridge": bridge},
            price,
            [],
            "general",
            {rows[0]["id"]},
        )["valuation"]

    complete = scenario_model._bridge(rows + balance, end)
    assert market(complete)["letter"] == "B"
    if metric == "long_term_debt":
        rows.append(fig("long_term_debt", end, 0, "balance_sheet_date"))
        metric = "statement_debt"
    unresolved = scenario_model._bridge(rows + [f for f in balance if f["metric"] != metric], end)
    grade = market(unresolved)
    assert grade["letter"] is None and label in grade["reason"]
    assert complete["claims"][label]["state"] == "established_zero"
    assert unresolved["claims"][label]["state"] == "unresolved"


def test_saved_structured_inputs_cannot_revive_a_value_the_paired_reader_withheld(tmp_path, monkeypatch):
    class Sources(dict):
        reader_periods = {("total_debt", "balance_sheet_date", "2026-09-30")}

    withheld = {
        "type": "figure",
        "metric": "total_debt",
        "period_type": "balance_sheet_date",
        "period_end": "2026-09-30",
    }
    other = {**withheld, "metric": "total_assets"}
    monkeypatch.setattr(scorecard.scorecard_inputs, "saved_inputs", lambda run_dir, sources: [withheld, other])
    seen = {}
    monkeypatch.setattr(scorecard, "build", lambda company, rows, *a, **k: seen.setdefault("rows", rows))
    scorecard.from_run(tmp_path, {"name": "X", "cik": 1}, [], [], [], Sources(), {}, {}, {}, None)
    assert other in seen["rows"] and withheld not in seen["rows"]


def test_a_moat_area_takes_the_balance_of_two_or_more_events_and_a_leadership_area_its_worst():
    def finding(stance, event):
        return {"id": event + stance, "fingerprint": event + stance, "stance": stance, "event": event}

    def moat(*found, **kwargs):
        return scorecard_evidence.assess(list(found), [], "", balance=True, **kwargs)

    loyal, churn, supply = finding("favorable", "loyalty"), finding("mixed", "churn"), finding("adverse", "supply")
    assert moat(supply)["score"] is None and moat(supply)["reason"] == scorecard_evidence.TOO_FEW
    assert moat(loyal, {**loyal, "id": "again", "fingerprint": "again"})["score"] is None  # one event, twice
    assert moat(loyal, churn, supply)["score"] == 50 and moat(loyal, churn)["score"] == 75
    assert moat(loyal, finding("adverse", "loyalty"), churn)["score"] == 25  # an event read both ways is adverse
    assert scorecard_evidence.assess([loyal, churn, supply], [], "")["score"] == 0  # leadership: the worst decides
    # JPM, December 2026: a second report the same day fell from B to F, because the first one's adverse findings
    # were carried into the moat and zeroed an area. Carried findings decide leadership only.
    assert moat(loyal, churn, carried=[supply])["score"] == 75
    assert moat(loyal, churn, supply, carried=[supply])["score"] == 50  # found again, it is weighed like any other
    carried = scorecard_evidence.assess([loyal, churn], [], "", carried=[supply])
    assert carried["score"] == 0 and carried["reason"] == scorecard_evidence.ACTIVE_ADVERSE
    retired = scorecard_evidence.assess([loyal], [], "", carried=[finding("adverse", "old")], resolved={"oldadverse"})
    assert retired["score"] == 100  # a retired finding decides nothing


def test_a_family_is_graded_on_two_areas_or_on_one_adverse_area():
    def families(**scores):
        qual = {s: {"id": s, "score": scores.get(s), "weight": 5, "findings": [], "adverse": [], "reason": "r",
                    "confidence": "Standard"} for s in scorecard_evidence.SLOTS}  # fmt: skip
        return {f["id"]: f["score"] for f in scorecard._qualitative_families(qual)}

    assert families(retention=100) == {"moat": None, "leadership": None}
    assert families(retention=100, pricing=50)["moat"] == 75
    assert families(controls_audit=0)["leadership"] == 0  # a material weakness alone still counts


def _leadership(found, unresolved=(), quotes=None):
    """Grade leadership from (area, stance, event) findings. The areas named in `unresolved` have unread passages."""
    qual = {}
    for slot in scorecard_evidence.SLOTS:
        rows = [{"id": f"{event}-{n}", "fingerprint": f"{event}-{n}", "event": event, "stance": stance,
                 "passage": f"Quote {n} on {event}.", "reason": f"What the filing says about {event}."}
                for n, (area, stance, event) in enumerate(found) if area == slot]  # fmt: skip
        rows = [{**row, "passage": (quotes or {}).get(row["event"], row["passage"])} for row in rows]
        gaps = ["passage"] if slot in unresolved else []
        qual[slot] = {"id": slot, "weight": 5, "findings": rows, "unresolved_hits": gaps, "inventory_gaps": [],
                      **scorecard_evidence.assess(rows, [], " ".join(gaps))}  # fmt: skip
    return {f["id"]: f for f in scorecard._qualitative_families(qual)}["leadership"]


def test_the_leadership_grade_names_the_one_matter_that_decides_its_letter():
    # Amazon, December 2026: two fines and one payment to a company of its chair. Without the payment the letter rises.
    fines = [("controls_audit", "adverse", "luxembourg fine"), ("controls_audit", "adverse", "italian fine")]
    payment = ("rights_related", "adverse", "payment to a related company")
    others = [("rights_related", "favorable", "stock pay"), ("delivery", "favorable", "met its plan")]
    grade = _leadership([*fines, payment, *others])
    assert grade["grade"]["letter"] == "F"
    assert grade["notes"] == [scorecard.NOTES["one_matter"].format(
        other="B", letter="F", finding="What the filing says about payment to a related company.")]  # fmt: skip
    # A matter quoted twice, in two areas, is one matter, and a favorable reading of it goes with it.
    weakness = [(area, "adverse", "weakness") for area in ("controls_audit", "rights_related")]
    [note] = _leadership([*weakness, ("controls_audit", "favorable", "weakness"), *others])["notes"]
    assert "about weakness" in note
    # An earlier report quoted more of the same passage and gave the event another name.
    renamed = ("rights_related", "adverse", "payments of the year")
    quotes = {payment[2]: "$1.8 billion was paid.", renamed[2]: "It does business there. $1.8 billion  was paid."}
    [note] = _leadership([*fines, payment, renamed, *others], quotes=quotes)["notes"]
    assert "payment to a related company" in note
    assert _leadership([*fines, payment, renamed, *others])["notes"] == []  # two matters, and neither decides alone
    assert _leadership(others)["notes"] == []  # nothing counts against it
    assert _leadership([*fines, *others])["notes"] == []  # neither fine decides alone
    assert _leadership([payment])["notes"] == []  # without it there would be too little left to grade
    # Unread passages could hold another adverse finding, so the area would be ungraded, not favorable.
    [note] = _leadership([payment, *others, ("controls_audit", "mixed", "x")], ["rights_related"])["notes"]
    assert "would be B" in note


def test_a_readers_confirming_row_shares_the_filed_rows_basis_and_must_agree_in_amount():
    from metis_lite import financial_factors, reader_acceptance

    day = YEARS[-1]
    filed = fig("total_assets", day, 1000, stock=True, basis="us-gaap:Assets")
    read = fig("total_assets", day, 1000, stock=True, basis="total_assets")  # the filing reader names only its metric
    read["id"] = "reader:assets"
    assert financial_factors.Facts(COMPANY, [filed, read], [day], {}).pick("total_assets", day, False) == filed
    differs = {**fig("total_assets", day, 900, stock=True, basis="total_assets"), "id": "reader:assets"}
    with pytest.raises(financial_factors.Unavailable, match="Conflicting total_assets"):
        financial_factors.Facts(COMPANY, [filed, differs], [day], {}).pick("total_assets", day, False)
    # Dividends declared are read as an amount, though the equity statement prints them as a deduction.
    printed = {"value": "(12,055)", "scale": "millions"}
    amount = reader_acceptance._amount(printed, "common_cash_dividends_declared")
    assert amount is not None and amount[0] == 12_055_000_000
    # AMZN, December 2026: "Less: current portion of long-term debt (6,827)" is a borrowing, not a negative balance.
    less = reader_acceptance._amount({"value": "-6827", "scale": "millions"}, "current_borrowings")
    assert less is not None and less[0] == 6_827_000_000


def _read_twin(row, value=None):
    """The filing reader's own row for a filed amount: it names its metric where the SEC row names a tag."""
    amount = row["value"] if value is None else value
    authority = {**row["authority"], "basis": row["metric"], "value": amount}
    return {**row, "id": f"reader:{row['metric']}:{row['period_end']}", "value": amount, "authority": authority}


@pytest.mark.parametrize("missing", [None, *YEARS[1:]])
def test_share_counts_keep_their_grade_when_the_reader_confirms_only_some_years(missing):
    # AMZN, December 2026: all three diluted counts were tagged, but without the reader's answer for one year the
    # grade compared the reader's name for the measure with the tag and refused three matching numbers.
    tag = "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding"
    filed = [
        fig("diluted_shares", day, value, unit="shares", basis=tag)
        for day, value in zip(YEARS[1:], (100, 102, 104), strict=True)
    ]
    for row in filed:
        row["id"] = "sec_data." + row["id"]
        row["authority"]["form"] = "10-K"
    read = [_read_twin(row) for row in filed if row["period_end"] != missing]
    graded = factors(build(COMPANY, [*filed, *read], []))["share_count_change"]
    assert graded["value"] == pytest.approx(100 * (1.04**0.5 - 1))
    assert [row["authority"]["basis"] for row in graded["inputs"]] == [tag] * 3
    refused = factors(build(COMPANY, [*filed, _read_twin(filed[1], 95)], []))["share_count_change"]
    assert refused["score"] is None and "diluted" in refused["reason"]


def _year_end_shares(opening=100, closing=106, opening_classes=(), closing_classes=("common",)):
    rows = [
        fig("common_shares_outstanding", day, value, stock=True, unit="shares", filed=filed, accession=accession)
        for day, value, filed, accession in (
            (YEARS[0], opening, "2023-02-01", "0001-23-001"),
            (YEARS[-1], closing, "2026-02-01", "0001-26-001"),
        )
    ]
    for row, classes in zip(rows, (opening_classes, closing_classes), strict=True):
        row["share_classes"] = list(classes)
    return rows


def test_an_unlabelled_share_count_is_the_single_common_class_only_when_no_filing_names_another():
    def measured(*extra, **classes):
        rows = [*_year_end_shares(**classes), *extra]
        return factors(build(COMPANY, rows, [], fiscal_years=YEARS))["share_count_change"]

    single = measured()
    assert single["value"] == pytest.approx(100 * (1.06 ** (1 / 3) - 1)) and "Three-year" in single["label"]
    assert measured(closing_classes=("A", "B"))["score"] is None
    assert measured(closing_classes=("A",))["score"] is None  # a lone Class A implies another class
    between = fig("common_shares_outstanding", YEARS[1], 7, stock=True, unit="shares", accession="0001-24-001")
    between["share_classes"] = ["common", "B"]
    assert measured(between)["score"] is None  # another year's filing names the second class


def _filed_counts(opening, closing, scale, *others):
    """Year-end share counts beside the three diluted averages of the latest annual report."""
    rows = _year_end_shares(opening, closing, closing_classes=())
    for row in rows:
        row["authority"] |= {"scale": scale, "basis": "us-gaap:CommonStockSharesOutstanding"}
    averages = [
        fig("diluted_shares", day, value, unit="shares", basis="us-gaap:DilutedShares")
        for day, value in zip(YEARS[1:], (1e8, 1.1e8, 1.21e8), strict=True)
    ]
    for row in averages:
        row["id"], row["authority"]["form"] = "sec_data." + row["id"], "10-K"
    return factors(build(COMPANY, [*rows, *averages, *others], [], fiscal_years=YEARS))["share_count_change"]


@pytest.mark.parametrize(
    ("opening", "closing", "scale", "counted"),
    [
        (1_800_000_000, 1_716_000_000, "millions", False),  # Disney, December 2026: "Issued - 1.8 billion shares"
        (1_830_000_000, 1_700_000_000, "millions", False),
        (1_830_000_000, 1_716_000_000, "millions", True),
        (55_000_000, 54_000_000, "millions", True),  # Whirlpool: at most 0.9% off
        (180, 171, "units", True),  # written out in full, so nothing is rounded
    ],
)
def test_a_share_count_rounded_to_two_digits_does_not_measure_a_yearly_change(opening, closing, scale, counted):
    graded = _filed_counts(opening, closing, scale)
    expected = 100 * ((closing / opening) ** (1 / 3) - 1) if counted else 10
    assert graded["value"] == pytest.approx(expected) and ("diluted" in graded["label"]) is not counted


def test_a_year_end_count_that_includes_treasury_shares_does_not_measure_dilution():
    # Boeing, December 2026: 1,012,261,159 shares issued at every year end showed 0.0% while the shares outstanding
    # rose by almost 10% a year. The next cover page counts only the shares outstanding.
    def cover(day, value):
        return fig("common_shares_outstanding", day, value, stock=True, unit="shares", accession="0001-26-001")

    issued = 1_012_261_159
    graded = _filed_counts(issued, issued, "units", cover("2026-01-23", 785_347_096))
    assert graded["value"] == pytest.approx(10) and "diluted" in graded["label"]
    close = _filed_counts(issued, issued, "units", cover("2026-01-23", 1_000_000_000), cover("2026-01-30", 700_000_000))
    assert close["value"] == 0 and "diluted" not in close["label"]  # the next cover page decides, not a later one


@pytest.mark.parametrize(("day", "counted"), [(YEARS[0], True), ("2024-06-07", False)])
def test_a_filed_split_between_the_year_ends_uses_the_restated_counts_of_one_annual_report(day, counted):
    split = fig("share_split", day, 2, stock=True, unit="ratio")
    graded = _filed_counts(1_012_261_159, 1_020_000_000, "units", split)
    assert ("diluted" in graded["label"]) is not counted
    assert graded["value"] == pytest.approx(0.2542 if counted else 10, abs=1e-3)


@pytest.mark.parametrize(
    ("passage", "counts"),
    [
        ("On May 27, 2022, we effected a 20-for-1 stock split of our common stock.", True),
        ("In fiscal 2022, we effected a 20-for-1 stock split.", True),
        ("On December 31, 2022, we effected a 2-for-1 stock split.", True),
        ("On June 6, 2024, we effected a 10-for-1 stock split.", False),
        ("We effected a 5-for-4 stock split of our common stock.", False),
        ("Amounts through December 31, 2025 reflect the 20-for-1 split effected on May 27, 2022.", False),
        ("In November 2022, the board approved a 5-for-4 stock split, subject to shareholder approval.", False),
    ],
)
def test_only_a_split_before_the_first_year_end_leaves_the_share_counts_comparable(passage, counts):
    sid = "_item-8.txt"
    claim = {"id": "split", "source": sid, "status": "kept", "passage": passage, "text": "A stock split.",
             "question": "scorecard.feature.split"}  # fmt: skip
    sources = {sid: source(sid, passage)}
    check_findings(sources, [claim])
    result = build(COMPANY, _year_end_shares(), [], sources=sources, claims=[claim], fiscal_years=YEARS)
    assert (factors(result)["share_count_change"]["score"] is not None) == counts


def test_growth_pairs_use_the_equal_row_that_carries_the_later_years_tag():
    # Alphabet, December 2026: FY2022 growth was refused as a changed definition although both tags gave one amount.
    from metis_lite import financial_history

    old_tag, new_tag = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "us-gaap:Revenues"
    day, later = YEARS[0], fig("revenue", YEARS[1], 110, basis=new_tag, accession="0001-24-001")
    earlier = fig("revenue", day, 100, basis=old_tag, accession="0001-22-001")
    twin = {**fig("revenue", day, 100, basis=new_tag, accession="0001-23-001"), "id": "twin"}
    assert financial_history.revenue_pair([earlier, twin, later], earlier, later) == (twin, later)
    for changed in ({"value": 101}, {"confidence_blocker": "Conflict."}, {"scope": "continuing operations"}):
        assert financial_history.revenue_pair([earlier, twin | changed, later], earlier, later) == (earlier, later)
    segment = {**twin, "authority": {**twin["authority"], "dimensions": {"Segment": "Cloud"}}}
    assert financial_history.revenue_pair([earlier, segment, later], earlier, later) == (earlier, later)


@pytest.mark.parametrize(
    ("section", "slot", "quote"),
    [
        ("8", "controls_audit", "No material weaknesses were identified during the fiscal year."),
        ("8", "controls_audit", "Management has not identified any material weakness in internal control."),
        ("13", "rights_related", "There have been no related party transactions in which any director entered into."),
        ("7", "cost_distribution", "We do not depend on a single supplier for any of our products."),
    ],
)
def test_negated_adverse_disclosures_are_excluded(section, slot, quote):
    sid = f"_item-{section}.txt"
    output = scorecard_evidence.checklist(COMPANY, {sid: source(sid, quote)})[slot]
    assert not output["candidates"] and output["searches"][0]["generic_exclusions"] == 1


def test_adverse_sentence_split_by_text_wrapping_is_rejoined():
    from metis_lite.text import WRAP, wrap

    head = "We sell through retail partners in many regions"
    while len(head) < WRAP - 30:
        head += " and channels"
    lines = wrap(head + ", and our largest customer, Walmart Inc., accounted for 23% of net sales.")
    assert len(lines) == 2 and lines[1].startswith("Walmart")
    sid = "_item-7.txt"
    found = scorecard_evidence.checklist(COMPANY, {sid: source(sid, "\n".join(lines))})["retention"]["candidates"]
    assert [c["rule"] for c in found] == ["material_customer_concentration"]


def test_growth_is_graded_on_the_research_only_route():
    # Berkshire, December 2026: the insurance industry code withheld even revenue growth, though growth means the same
    # for an insurer or a holding company. Margins, cash flow and leverage stay withheld; so does the business grade.
    rows = [fig("revenue", y, v) for y, v in zip(YEARS, (100, 109, 118, 130), strict=True)]
    rows.append(fig("operating_income", YEARS[-1], 12))
    result = build({**COMPANY, "sic": "6331"}, rows, [], fiscal_years=YEARS)
    graded = factors(result)
    assert result["route"] == "research_only" and graded["growth"]["grade"]["letter"]
    assert graded["profitability"]["score"] is None and "different grading" in graded["profitability"]["reason"]
    assert result["business"]["letter"] is None


def _fee_business(*lines, total=900, sic="6211"):
    """Four profitable years of a company with the filed liabilities given as (label, amount) rows, or none."""
    rows = [fig(metric, day, value) for day in YEARS for metric, value in
            (("revenue", 100), ("operating_income", 30), ("operating_cash_flow", 25), ("capital_expenditures", 5))]  # fmt: skip
    balances = {
        "total_assets": 1000,
        "total_liabilities": total,
        "long_term_debt_total": 20,
        "cash_and_equivalents": 30,
    }
    rows += [fig(metric, YEARS[-1], value, stock=True) for metric, value in balances.items()]
    printed = [
        "Total assets | $ 1,000 | $ 950",
        "Liabilities and equity",
        "Liabilities:",
        *(f"{label} | {amount} | {amount}" if amount else label for label, amount in lines),
        "Total liabilities | $ 900 | $ 900",
        "Total equity | 100 | 50",
    ]
    filing = {"_item-8.txt": source("_item-8.txt", "\n".join(printed))} if lines else {}
    return build({**COMPANY, "sic": sic}, rows, [], fiscal_years=YEARS, sources=filing)


def test_a_fee_business_is_graded_like_other_companies_unless_it_holds_other_peoples_money():
    # BlackRock: pension contracts stand on both sides of its balance sheet and never enter its income or cash flow.
    adviser = _fee_business(("Accrued pay", 80), ("Borrowings", 20), ("Separate account liabilities", 780),
                            ("Separate account collateral liabilities", 10), ("Client deposits", 10))  # fmt: skip
    assert adviser["route"] == "general" and factors(adviser)["profitability"]["score"] is not None
    assert factors(adviser)["cash_generation"]["score"] is not None
    # Schwab, under the same code: clients' money would count as its own cash flow and leave its balance sheet spotless.
    broker = _fee_business(("Bank deposits", 500), ("Payables to brokerage clients", 300), ("Borrowings", 100))
    held = factors(broker)
    assert broker["route"] == "research_only" and broker["business"]["letter"] is None
    assert held["growth"]["score"] is not None  # growth means the same for every company
    for reason in (broker["business"]["reason"], *(held[k]["reason"] for k in ("profitability", "cash_generation", "balance_sheet"))):  # fmt: skip
        assert "“Bank deposits”, $500" in reason
        assert "revenue can include fees" in reason  # a margin is not blank because of a cash flow


def test_a_sub_heading_names_the_money_of_a_consolidated_fund():
    # Franklin Templeton prints the debt of the funds it consolidates as "Debt", under a heading of its own.
    funds = _fee_business(("Debt", 100), ("Liabilities of consolidated investment products", 0), ("Debt ", 800))
    assert funds["route"] == "research_only" and "consolidated investment products: Debt" in funds["business"]["reason"]


def test_a_fee_business_whose_liabilities_were_not_read_whole_stays_ungraded():
    for filed in (
        _fee_business(),
        _fee_business(("Accrued pay", 700)),  # 200 of the filed total is missing from the rows
        _fee_business(("Accrued pay", 900), total=600),  # another balance sheet than the one the figures come from
    ):
        assert filed["route"] == "research_only" and "could not be read" in filed["business"]["reason"]
        assert factors(filed)["profitability"]["score"] is None and factors(filed)["growth"]["score"] is not None


@pytest.mark.parametrize("sic", ["6153", "6331", "6726", "6770", "6798", "6199"])
def test_lenders_insurers_funds_and_unlisted_codes_keep_the_block(sic):
    assert _fee_business(("Accrued pay", 900), sic=sic)["route"] == "research_only"


def test_a_graded_fee_business_still_gets_no_valuation():
    assert _fee_business(("Accrued pay", 900))["route"] == "general"
    assert pipeline.offered_method_limit({**COMPANY, "sic": "6211"})


def test_share_growth_is_not_graded_for_companies_that_fund_themselves_with_stock():
    # Realty Income issues shares to buy properties; that is how a REIT grows, not dilution of an operating business.
    rows = [
        fig("common_shares_outstanding", day, v, stock=True, unit="shares")
        for day, v in ((YEARS[0], 100), (YEARS[-1], 140))
    ]
    reit = factors(build({**COMPANY, "sic": "6798"}, rows, [], fiscal_years=YEARS))["share_count_change"]
    assert reit["score"] is None and "issuing shares" in reit["reason"]
    # Main Street Capital, an investment company to which the SEC gives no code, got an F here.
    unknown = factors(build({**COMPANY, "sic": ""}, rows, [], fiscal_years=YEARS))
    assert {unknown[key]["reason"] for key in ("growth", "share_count_change")} == {
        "This type of company needs a different grading method."
    }
    insurer = factors(build({**COMPANY, "sic": "6331"}, rows, [], fiscal_years=YEARS))["share_count_change"]
    assert insurer["score"] is not None and insurer["score"] < 50


def _cash_left(cash, operating=(-90, -100, -110), flow=-90, debt=0, long_term=0, readable=True):
    """Grade the balance sheet of a company that spends 10 a year beside its operating cash flow."""
    rows = [fig(metric, end, value) for end, profit in zip(YEARS[-3:], operating, strict=True)
            for metric, value in (("operating_income", profit), ("operating_cash_flow", flow), ("capital_expenditures", 10))
            if value is not None]  # fmt: skip
    balances = {
        "total_assets": 1000,
        "cash_investments_total": 10,
        "finance_lease_total": 0,
        "long_term_debt_total": debt,
    }
    rows += [fig(metric, YEARS[-1], value, stock=True) for metric, value in balances.items() if value is not None]
    printed = ["Assets", "Current assets:", "Cash and cash equivalents | 5 | 1", f"Investments | {long_term} | {cash - 1}",
               "Total current assets | 9 | 9", f"Investments, non-current | {cash - 5} | {long_term}",
               f"Restricted cash and plant | {1000 - cash - long_term} | {1000 - cash - long_term}",
               "Total assets | $ 1,000 | $ 1,000"]  # fmt: skip
    sources = {"_item-1.txt": source("_item-1.txt", "\n".join(printed))} if readable else {}
    return factors(build(COMPANY, rows, [], fiscal_years=YEARS, sources=sources))["balance_sheet"]


@pytest.mark.parametrize("cash,score", [(1, 35.15), (50, 42.5), (100, 50), (150, 57.5), (199, 64.85)])
def test_the_years_of_cash_left_limit_the_balance_sheet_grade_of_a_company_that_burns_cash(cash, score):
    # Free cash flow is -100 a year. Without debt the ratio alone earned an A or a B with weeks of cash left.
    burning = _cash_left(cash)
    assert burning["score"] == pytest.approx(score)
    assert f"{cash / 100:.1f} years" in " ".join(burning["notes"])


def test_the_cash_left_never_raises_a_grade_and_needs_losses_and_cash_burn_together():
    assert _cash_left(300)["score_cap"] is None and "3.0 years" in " ".join(_cash_left(300)["notes"])
    indebted = _cash_left(150, debt=900)
    assert indebted["score"] < 57.5 and indebted["score"] == _cash_left(150, (10, 10, 10), debt=900)["score"]
    for other in (_cash_left(50, (90, 100, -110)), _cash_left(50, flow=20), _cash_left(50, (None, -100, -110))):
        assert other["score_cap"] is None and other["score"] > 65 and "years" not in " ".join(other["notes"])
        assert not {r["metric"] for r in other["inputs"]} & {"operating_income", "operating_cash_flow"}
    assert _cash_left(50, readable=False)["score_cap"] is None  # an unread balance sheet proves no shortage
    # Moderna: the ratio does not see its non-current investments, and they are part of the money it can spend.
    assert _cash_left(150, long_term=90)["score_cap"] is None
    withheld = _cash_left(50, debt=None)
    assert withheld["score"] is None and "0.5 years" in " ".join(withheld["notes"])


def test_a_withheld_balance_sheet_names_every_missing_balance():
    # Taiwan Semiconductor, December 2026: only the first missing balance was named, hiding the borrowings gap.
    rows = [fig("total_assets", YEARS[-1], 1000, stock=True)]
    reason = factors(build(COMPANY, rows, []))["balance_sheet"]["reason"]
    assert "cash and current liquid investments and carrying borrowings could not be established" in reason


def test_an_incomplete_net_cash_record_does_not_hide_a_balance_the_grade_can_read():
    # Rite Aid, December 2023: the valuation had no borrowings figure and the scorecard had one from the same filing.
    day = YEARS[-1]
    rows = [
        fig("total_assets", day, 1000, stock=True),
        fig("cash_investments_total", day, 10, stock=True),
        fig("long_term_debt_total", day, 500, stock=True),
    ]
    unread = {"carrying borrowings": {"state": "unresolved", "value": None, "inputs": []}}
    valuation = {"equity_bridge": {"period_end": day, "value": None, "claims": unread}}
    alone, beside = (factors(build(COMPANY, rows, [], valuation=v))["balance_sheet"] for v in (None, valuation))
    assert (beside["value"], beside["grade"]["letter"]) == (alone["value"], "F")


FINED = [
    "In 2021 the regulator imposed a fine of €746 million and corresponding practice revisions.",
    "In September 2025, the tribunal affirmed the decision but reduced the fine to €752 million.",
    "The Commission imposed a €4.3 billion fine and directed the termination of the conduct at issue.",
    "In March 2025, the subsidiary paid $59 million for an administrative fine assessed for delays.",
    "The Agreement requires, among other things, the Company to pay a fine of $244 and to compensate families.",
    "Pursuant to the order, a total civil penalty of $6,416,735 was assessed.",
    "In May 2025 the Company and the Department entered into a non-prosecution agreement to resolve the matter.",
    "The Company entered into a Deferred Prosecution Agreement with the Department of Justice.",
    "Our subsidiary operates under a corporate integrity agreement with the Office of Inspector General.",
    "The refinery is subject to a consent decree with the Environmental Protection Agency.",
    "In June we received a warning letter from the FDA about our manufacturing site.",
    "The plant was placed on an import alert in August.",
]
CONTROL = [
    "Our Class B stock has 10 votes per share, and our Class A stock has one vote per share.",
    "Each share of our Class B common stock is entitled to ten votes.",
    "Class C capital stock has no voting rights, except as required by applicable law.",
    "Each class A share capital amount of DKK 0.01 shall carry 10 votes.",
    "The dual class structure of our common stock concentrates voting control with our founder.",
    "We have a multi-class capital structure.",
    "The Board of Directors is currently divided into three classes with staggered, three-year terms.",
    "Our Board currently consists of nine members divided into three classes, with each director elected to a three-year term.",
    "Our board of directors is divided into three staggered classes of directors.",
    "Each Class B common share possesses voting rights equal to one-ten-thousandth (1/10,000) of the voting rights of a Class A share.",
    "Each share of Class B Stock is entitled to one-ten-thousandth (1/10,000) of one vote per share on all matters.",
]
WEAK = [
    "We did not maintain effective controls over the revenue process.",
    "We concluded that our disclosure controls and procedures were not effective as of October 25, 2026.",
    "Internal control over financial reporting was not effective at year end.",
]


@pytest.mark.parametrize(
    ("section", "slot", "rule", "passage"),
    [("8", "delivery", "regulatory_order", p) for p in FINED]
    + [("1A", "rights_related", "restricted_shareholder_rights", p) for p in CONTROL]
    + [("8", "controls_audit", "material_weakness", p) for p in WEAK],
)
def test_the_filing_search_finds_orders_votes_and_weak_controls_in_the_words_filings_use(section, slot, rule, passage):
    """Amazon's filed EU fine, and ten votes written as a word, were both missed by the first patterns."""
    sid = f"_item-{section}.txt"
    found = scorecard_evidence.checklist(COMPANY, {sid: source(sid, passage)})[slot]["candidates"]
    assert [c["rule"] for c in found] == [rule]


@pytest.mark.parametrize(
    ("section", "slot", "passage"),
    [
        ("1A", "delivery", "These claims could require us to pay substantial damages, fines, or sanctions."),
        ("1A", "delivery", "Violations may result in fines of up to 4% of worldwide revenue."),
        ("1A", "delivery", "We may face oversight if we become subject to a corporate integrity agreement."),
        ("1A", "delivery", "In 2025 we paid $40 million to settle the class action lawsuit."),
        ("1A", "delivery", "Other companies in our industry have received warning letters."),
        (
            "5",
            "rights_related",
            "Each Class B share has economic rights equal to one-fifteen-hundredth (1/1,500) of the "
            "rights of a Class A share.",
        ),
        ("5", "rights_related", "The holders of one-third of the voting power of our common stock make a quorum."),
        ("8", "rights_related", "Each stockholder is entitled to one vote per share (no dual class structure)."),
        (
            "cover",
            "rights_related",
            "The aggregate market value of the voting and non-voting common stock of the registrant "
            "held by non-affiliates was $83 million.",
        ),
        ("8", "rights_related", "Holders of Class A and Class B stock have one vote per share."),
        ("8", "rights_related", "Our products are divided into three classes."),
        ("8", "controls_audit", "The auditor concluded that internal control over financial reporting was effective."),
    ],
)
def test_the_wider_filing_search_leaves_risks_settlements_and_equal_votes_alone(section, slot, passage):
    sid = f"_item-{section}.txt"
    assert not scorecard_evidence.checklist(COMPANY, {sid: source(sid, passage)})[slot]["candidates"]


def test_separately_carried_lease_sets_a_floor_not_a_total():
    # 0001590895-26-000033. September balance sheet in USD millions.
    day = YEARS[-1]
    part = fig("finance_lease_noncurrent", day, 13188, stock=True)
    rows = [
        fig("total_assets", day, 31371, stock=True),
        fig("statement_cash", day, 864, stock=True),
        fig("statement_debt", day, 11558, stock=True),
        dict(part, id="sec_data.bridge_noncurrent", lease_placement=[("outside debt", "Separate balance-sheet lines")]),
    ]
    grade = factors(build(COMPANY, rows, []))["balance_sheet"]
    assert grade["value"] == pytest.approx(100 * (11558 + 13188 - 864) / 31371)
    assert grade["score"] == 0
    assert "lower bound" in str(grade)
    assert factors(build(COMPANY, rows[:-1] + [part], []))["balance_sheet"]["score"] is None


def test_redeemable_equity_is_outside_the_reconciled_shareholders_total():
    from metis_lite import input_confidence

    # Churchill Downs, third quarter 2026. Assets = liabilities + temporary + parent equity.
    day = YEARS[-1]
    proof = "c-22 | BalanceSheetPresentationZero | 0 USD | Reconciled face rows: "
    minority = dict(fig("minority_interest", day, 7467 - 6064 - 24 - 1379, stock=True), context=proof)
    temporary = fig("redeemable_minority", day, 24, stock=True)
    assert not input_confidence.assess([minority, temporary], COMPANY)[0].get("confidence_blocker")
    ordinary = fig("minority_interest", day, 24, stock=True)
    assert input_confidence.assess([minority, ordinary], COMPANY)[0].get("confidence_blocker")
