import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import narrative_checks, pipeline, publication, verify, writer, writer_review

FILING = (
    "Item 8. Financial Statements\n(In millions, except per share data) | 2025 | 2024\n"
    "Total revenue | 1,200 | 1,000\nOperating income | 300 | 240\n"
    "The company sells widgets to retailers in North America and Europe.\n"
)
WEB = "Example Industry News\nThe widget market grew to 50 billion dollars in 2025, according to a trade survey.\n" * 3


def make_run(tmp: Path) -> Path:
    (tmp / "sources" / "sec").mkdir(parents=True)
    (tmp / "sources" / "web").mkdir(parents=True)
    (tmp / "agents").mkdir()
    (tmp / "sources" / "sec" / "10-K_item-8.txt").write_text(FILING, encoding="utf-8")
    (tmp / "sources" / "sec_index.json").write_text(json.dumps([{
        "id": "sources/sec/10-K_item-8.txt", "kind": "sec", "form": "10-K", "title": "Annual report: Item 8", "url": "https://sec.gov/x",
        "chars": len(FILING)}]), encoding="utf-8")  # fmt: skip
    (tmp / "sources" / "web" / "abc.txt").write_text(WEB, encoding="utf-8")
    (tmp / "sources" / "web" / "abc.json").write_text(json.dumps({
        "id": "sources/web/abc.txt", "kind": "web", "url": "https://news.example/w", "title": "News",
        "host": "news.example"}), encoding="utf-8")  # fmt: skip
    claims = [
        {"id": "c1", "question": "G01.03", "text": "The company sells widgets to retailers.",  # DUK: a described source
         "source": "sources/sec/10-K_item-8.txt (Annual report, Item 8)", "passage": "The company sells widgets to retailers in North America"},
        {"id": "c2", "question": "G01.03", "text": "Made up.", "source": "sources/sec/10-K_item-8.txt",
         "passage": "The company sells gadgets to retailers"},
        {"id": "c3", "question": "G07.02", "text": "A trade survey put the market at 50 billion dollars in 2025.",
         "source": "sources/web/abc.txt", "passage": "The widget market grew to 50 billion dollars in 2025, according to a trade survey."},
        {"id": "c4", "question": "G07.02", "text": "Again.", "source": "sources/web/abc.txt",
         "passage": "according to a trade survey. Example Industry News The widget market grew to 50 billion dollars in 2025, according to a trade survey. Example Industry News"},
    ]  # fmt: skip
    figures = [
        {"id": "f1", "metric": "revenue", "period_type": "fiscal_year", "period_end": "2025-12-31", "value": "1,200",
         "scale": "millions", "source": "sources/sec/10-K_item-8.txt", "passage": "Total revenue | 1,200 | 1,000",
         "context": "(In millions, except per share data) | 2025 | 2024"},
        {"id": "f2", "metric": "revenue", "period_type": "fiscal_year", "period_end": "2024-12-31", "value": "1,100",
         "scale": "millions", "source": "sources/sec/10-K_item-8.txt", "passage": "Total revenue | 1,200 | 1,000",
         "context": "(In millions, except per share data) | 2025 | 2024"},
    ]  # fmt: skip
    (tmp / "agents" / "business.json").write_text(json.dumps({"claims": claims, "notes": ""}), encoding="utf-8")
    (tmp / "agents" / "financials.json").write_text(json.dumps({"claims": [], "figures": figures, "notes": "",
                                                               "assumptions": []}), encoding="utf-8")  # fmt: skip
    return tmp


def test_code_check_drops_bad_passages_and_enforces_web_cap(tmp_path: Path) -> None:
    run = make_run(tmp_path)
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    status = {it["id"]: (it["status"], it.get("reason", "")) for it in items}
    assert status["business.c1"][0] == "passage ok"
    assert {it["id"]: it["source"] for it in items}["business.c1"] == "sources/sec/10-K_item-8.txt"
    assert "word for word" in status["business.c2"][1]
    assert status["business.c3"][0] == "passage ok"
    assert "quotation limit" in status["business.c4"][1]  # 15 + 26 words from one page
    assert not {"financials.f1", "financials.f2"} & status.keys()  # legacy model figures are ignored
    assert status["business.c4"][1].startswith(pipeline.REPAIRABLE)  # the agent may quote a shorter passage
    meta = run / "sources" / "web" / "abc.json"  # a U.S. government page carries no copyright quotation cap
    meta.write_text(meta.read_text(encoding="utf-8").replace("news.example", "www.census.gov"), encoding="utf-8")
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    assert {it["id"]: it["status"] for it in items}["business.c4"] == "passage ok"


def test_writer_sentence_checks() -> None:
    ev = writer.evidence(
        [{"id": "a.c1", "text": "Revenue was 1,200 million.", "passage": "Total revenue | 1,200", "display": "$1.20 billion"}],
        [{"id": "g", "label": "Revenue growth", "display": "20.0%"}],
    )  # fmt: skip
    ok = {"text": "Revenue was $1.20 billion, up 20.0%.", "cites": ["a.c1", "calc:g"]}
    assert "unknown" in writer.check_sentence(ok, ev)
    assert "typed" in writer.check_sentence({"text": "Revenue was 1,300.", "cites": ["a.c1"]}, ev)
    assert writer.check_sentence({"text": "Revenue was high.", "cites": []}, ev) == "cites nothing"
    assert "unknown" in writer.check_sentence({"text": "x", "cites": ["zz"]}, ev)
    assert "banned" in writer.check_sentence({"text": "The stock looks undervalued.", "cites": ["a.c1"]}, ev)


def test_layout_from_saved_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = make_run(tmp_path)
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    for it in items:
        if it["status"] == "passage ok":
            it["status"], it["checker"] = "kept", "gpt-6.1-sol"
    (run / "claims.json").write_text(json.dumps(items), encoding="utf-8")
    kept = [it for it in items if it["status"] == "kept"]
    (run / "claims_for_writer.json").write_text(json.dumps(kept), encoding="utf-8")
    (run / "company.json").write_text(json.dumps({"name": "Example Co", "ticker": "EXM", "as_of": "2026-11-17",
        "sic_description": "Widgets", "fiscal_year_end": "1231", "playbook": None, "exchanges": ["NYSE"]}), encoding="utf-8")  # fmt: skip
    draft = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [
        {"text": "The company sells widgets to retailers.", "cites": ["business.c1"]},
        {"text": "It earns 99 percent margins.", "cites": ["business.c1"]}]}]}]}  # fmt: skip
    (run / "writer.json").write_text(json.dumps(draft), encoding="utf-8")
    with pytest.raises(RuntimeError, match="has not read"):  # no sentence review yet: nothing is published
        pipeline.layout(run)
    first = draft["sections"][0]["paragraphs"][0]["sentences"][0]
    review_sha = writer_review.review_digest(
        draft,
        *pipeline.review_context(
            pipeline._read(run / "company.json"),
            pipeline._read(run / "claims_for_writer.json"),
            [],
            {},
            verify.load_sources(run),
            [],
            {},
        ),
    )
    review = {"complete": True, "version": writer_review.REVIEW_VERSION, "draft_sha": review_sha, "rewrites": {},
              "verdicts": {writer.unit_key(first): {"verdict": "supported", "reason": "ok"}}}  # fmt: skip
    (run / "writer_review.json").write_text(json.dumps(review), encoding="utf-8")
    out = pipeline.layout(run)
    page = out.read_text(encoding="utf-8")
    assert "Example Co" in page and "Not investment advice" in page
    assert "The company sells widgets to retailers." in page
    assert "99 percent" not in page  # removed: a number not in its cited claim
    assert pipeline._read(run / "writer_checked.json")["dropped"][0]["text"] == "It earns 99 percent margins."

    # Grades worked out by an earlier version's rules may not reproduce. Its published report then stays as it is.
    score = dict(status="unbound", reason="changed", market={})
    monkeypatch.setattr(pipeline.report_inputs.Inputs, "score", lambda *_: score)
    receipt = pipeline._read(run / "publication.json")
    pipeline._write(run / "publication.json", {**receipt, "version": 8})
    with pytest.raises(RuntimeError, match="published report is unchanged"):
        pipeline.layout(run)
    assert out.read_text(encoding="utf-8") == page and pipeline.publication(run)[1] == out


def test_layout_refuses_a_run_saved_by_an_earlier_method_in_plain_words(tmp_path: Path) -> None:
    run = make_run(tmp_path)
    (run / "company.json").write_text(json.dumps({"ticker": "EXM", "as_of": "2026-11-17"}), encoding="utf-8")
    (run / "valuation.json").write_text(json.dumps({"schema_version": "m3-3"}), encoding="utf-8")
    (run / "scorecard.json").write_text(json.dumps({"status": "calculated", "rubric_version": "0.8"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="earlier valuation method. Run the report again"):
        pipeline.layout(run)


def test_layout_refuses_a_research_only_run_whose_saved_grades_have_another_shape(tmp_path: Path) -> None:
    # An insurer's valuation has no method version, so only the scorecard's version tells that its record changed.
    run = make_run(tmp_path)
    (run / "valuation.json").write_text(
        json.dumps({"research_only": True, "problems": ["An insurer."]}), encoding="utf-8"
    )
    (run / "scorecard.json").write_text(json.dumps({"status": "calculated", "rubric_version": "1.1"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="earlier grading rules"):
        pipeline._uses_earlier_method(run)
    # Its figures can no longer be traced once the way of reading them has changed.
    (run / "scorecard.json").write_text(json.dumps({"rubric_version": pipeline.scorecard.VERSION}), encoding="utf-8")
    (run / "company.json").write_text(json.dumps({"ticker": "EXM", "statement_method": "3"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="read the company's filed figures by earlier rules"):
        pipeline._uses_earlier_method(run)


def test_context_for_table_row_gives_headings() -> None:
    text = "Statement of income\n(In millions)\nYears ended | 2025 | 2024\nRevenue | 10 | 9\nCost | 4 | 3\n"
    ctx = verify.context_for("Cost | 4 | 3", text)
    assert "(In millions)" in ctx and "Years ended | 2025 | 2024" in ctx
    assert verify.context_for("not in the text at all", text) == ""


def test_published_date_from_page_metadata() -> None:
    from metis_lite.web import published_date

    assert published_date('<meta property="article:published_time" content="2026-02-18T10:00:00Z">') == "2026-02-18"
    assert published_date('<script>{"datePublished": "2026-08-05"}</script>') == "2026-08-05"
    assert published_date("<p>no date</p>") == ""


def test_uncited_cells_and_amount_sizes() -> None:
    ev = writer.evidence(
        [{"id": "a.c1", "text": "Net income was (12).", "passage": "Net income | (12)", "near": "(In millions)"}], []
    )
    sneaky = {"text": "Revenue was $999 billion; detail not found", "cites": []}
    names = ["Five Below competes on price."]  # the row's cited items name the rival
    assert writer.check_sentence(sneaky, ev, allow_empty=True, label=names) == "cites nothing"
    assert writer.check_sentence({"text": "Five Below", "cites": []}, ev, allow_empty=True, label=names) == ""
    assert writer.check_sentence({"text": "Five Below", "cites": []}, ev, allow_empty=True) == "cites nothing"
    made_up = {"text": "Competition eliminated its pricing power", "cites": []}
    assert writer.check_sentence(made_up, ev, allow_empty=True, label=names) == "cites nothing"
    assert narrative_checks.label_found("Non-interest income", ["Noninterest income for the year was 5."])
    assert narrative_checks.label_found("2024-02-03", ["Revenue for the fiscal year ended 2024-02-03 was 10."])
    assert not narrative_checks.label_found("2025-02-01", ["Revenue for the fiscal year ended 2024-02-03 was 10."])
    assert writer.check_sentence({"text": "Revenue $999 billion", "cites": []}, ev, allow_empty=True, label=names) != ""
    assert "typed" in writer.check_sentence({"text": "Net loss was $12 million.", "cites": ["a.c1"]}, ev)
    assert "typed" in writer.check_sentence({"text": "Net income was $12 million.", "cites": ["a.c1"]}, ev)
    assert "typed" in writer.check_sentence({"text": "Net income was $12 billion.", "cites": ["a.c1"]}, ev)


def test_assumption_reasons_are_not_a_source_of_numbers() -> None:
    a = {"operating_margin": {"lower": 10, "base": 12, "upper": 14, "reason": "An implied margin of 11.8%."}}
    ev = writer.evidence([], [], None, a, judgments={"scenario:base": {"kind": "scenario", "label": "Base scenario"}})
    assert "typed" in writer.check_sentence(
        {"text": "The base case uses 12%.", "cites": ["assumption:operating_margin"]}, ev
    )
    assert "typed" in writer.check_sentence(
        {"text": "The margin is 11.8%.", "cites": ["assumption:operating_margin"]}, ev
    )


def test_calculations_must_trace_to_kept_evidence() -> None:
    ev = {"f.1": {}, "f.2": {}, "calc:total": {}, "calc:growth": {}}
    calcs = [{"id": "total", "inputs": ["f.1", "f.2"]}, {"id": "growth", "inputs": ["calc:total", "f.1"]}]
    assert publication.traces_to_evidence(ev, calcs)
    assert not publication.traces_to_evidence(ev, [*calcs, {"id": "bad", "inputs": ["total"]}])  # no "calc:" prefix


def test_same_page_at_two_addresses_shares_one_quote_allowance() -> None:
    sources = {"a": {"sha256": "x", "final_url": "https://n.example/p"}, "b": {"sha256": "y", "final_url": "https://n.example/p"},
               "c": {"sha256": "x", "final_url": "https://n.example/q"}, "d": {"sha256": "z", "final_url": "https://n.example/r"}}  # fmt: skip
    pages = verify.page_groups(sources)
    assert pages["a"] == pages["b"] == pages["c"] != pages["d"]


def test_only_filed_documents_count_as_sec_filings() -> None:
    from metis_lite.web import sec_filing, sec_host

    assert sec_host("www.sec.gov") and sec_host("sec.gov") and not sec_host("notsec.gov")
    assert sec_filing("/Archives/edgar/data/1/0001/a.htm")
    assert not sec_filing("/cgi-bin/browse-edgar") and not sec_filing("/edgar/search/")


def test_filing_cover_names_the_filer() -> None:
    head = "FORM 10-K\nANNUAL REPORT\nFor the fiscal year ended January 31, 2026\nCommission File Number: 001-1\nExample, Inc.\n(Exact name of registrant as specified in its charter)\n"
    assert verify.filing_cover(head) == "Form 10-K of Example, Inc. for the fiscal year ended January 31, 2026"
    assert verify.filing_cover("no cover here") == ""


def test_page_groups_join_chains_of_duplicates() -> None:
    sources = {"a": {"sha256": "x", "final_url": "u1"}, "b": {"sha256": "y", "final_url": "u2"},
               "c": {"sha256": "x", "final_url": "u2"}}  # fmt: skip
    pages = verify.page_groups(sources)
    assert pages["a"] == pages["b"] == pages["c"]


def test_context_names_the_subheading_of_a_balance_sheet_row() -> None:
    text = "(In millions)\nAssets | 2026 | 2025\nCash | 5 | 4\nCurrent liabilities:\nPayables | 1 | 1\nDebt | 9 | -\nLong-term liabilities:\nDebt | 7 | 8\n"
    assert "Current liabilities:" in verify.context_for("Debt | 9 | -", text)
    assert "Long-term liabilities:" in verify.context_for("Debt | 7 | 8", text)


def test_scorecard_and_writer_accept_the_same_issuer_identifier(tmp_path):
    company = {"ticker": "TEST", "cik": "CIK000001", "as_of": "2026-01-30"}
    score = pipeline.scorecard.build(company, [], [])
    assert score["cik"] == "1"
    told = writer.judgment_context(tmp_path, {**company, "cik": 1}, {}, score=score)
    assert "grade:business" in told
    # The writer turned a raw reason into "capital headroom lacks a like-for-like measure", so it gets the printed one.
    record = told["grade:factor:growth"]["record"]
    assert "unavailable" not in record and "No eligible" not in record["reason"]
    assert record["reason"].endswith("The grade is withheld to avoid guessing.")
    leaders = next(f for f in score["factors"] if f["id"] == "leadership")
    leaders["grade"] = {"status": "graded", "letter": "B", "score": 70.0}  # on two of its three areas
    leaders["reason"] = "The areas with checked findings average 70 points."
    told = writer.judgment_context(tmp_path, {**company, "cik": 1}, {}, score=score)
    assert told["grade:factor:leadership"]["record"]["reason"] == leaders["reason"]


@pytest.mark.parametrize(
    ("sic", "saved", "bank"), [("6021", None, True), ("7371", "banks", False), ("", "banks", True)]
)
def test_required_figures_use_the_same_sector_as_the_grade(tmp_path, sic, saved, bank):
    from metis_lite.publication import KEY_METRICS, _layout_coverage

    company = {"sic": sic, "playbook": saved, "cik": 1}
    figs = [dict(metric=m, period_end="2025-12-31", period_type="fiscal_year") for m in KEY_METRICS["banks"]]
    missing, covered = _layout_coverage(tmp_path, company, {}, figs, {}, 5)
    assert covered is bank and bool(missing) is not bank


def test_peer_identity_normalizes_sec_prefixes_without_grouping_unknown_issuers(tmp_path):
    peers = [
        dict(name=symbol, ticker=symbol, report={"cik": cik})
        for symbol, cik in [("OWN", "CIK0001"), ("PR", "CIK0003"), ("PR-B", 3), ("ONE", None), ("TWO", None)]
    ]
    selected = list(pipeline.report_inputs.distinct_rivals({"ticker": "EXM", "cik": 1}, peers))
    assert [p["ticker"] for p in selected] == ["PR", "ONE", "TWO"]
    assert pipeline.structured.peer_figures(tmp_path, tmp_path, {"cik": 1}, selected) == []


def test_research_omits_filings_of_rejected_peer_aliases(tmp_path, monkeypatch):
    research = pipeline.research
    company = {"ticker": "EXM", "cik": 1}
    rivals = [dict(name=t, ticker=t, report={"cik": c}) for t, c in [("OWN", 1), ("PRA", 2), ("PRB", 2)]]
    sources = [{"id": "issuer"}] + [{"id": r["ticker"], "rival": r["ticker"]} for r in rivals]
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources/sec_index.json").write_text(json.dumps(sources), encoding="utf-8")
    (tmp_path / "rivals.json").write_text(json.dumps(rivals), encoding="utf-8")

    def check_prompt(spec, company, playbook, selected, *args):
        assert [s["id"] for s in selected] == ["issuer", "PRA"]
        raise StopIteration

    monkeypatch.setattr(research, "task_prompt", check_prompt)
    monkeypatch.setattr(research, "_codex_research", lambda _: True)
    with pytest.raises(StopIteration):
        research.run_all(tmp_path, tmp_path, company, specs=[next(s for s in research.SPECS if s.name == "business")])


def test_peer_selection_and_saved_reports_count_distinct_issuers(tmp_path, monkeypatch):
    company = dict(ticker="EXM", listed_tickers=["EXM", "EXM-B"], cik=1, name="Example", as_of="2026-11-30")
    symbols = ["EXM.B", "OTHER", "PRA", "PRB", "NEXT", "LAST"]
    named = [
        dict(name=f"Competitor {i}", ticker=t, basis="named as a competitor elsewhere", claim=f"C{i}")
        for i, t in enumerate(symbols)
    ]
    reports = {t: {"ticker": t, "cik": cik} for t, cik in zip(symbols, [1, "0000000001", 2, 2, 3, 4], strict=True)}
    saved_reports = []

    def find_rival(name, ticker, *args, **kwargs):
        return {"report": reports[ticker]}

    (tmp_path / "agents").mkdir()
    (tmp_path / "agents/peers.json").write_text(json.dumps({"rivals": named}), encoding="utf-8")
    monkeypatch.setattr(pipeline.sec, "find_rival", find_rival)
    monkeypatch.setattr(pipeline.sec, "add_rival", lambda report, *_: saved_reports.append(report["ticker"]))
    monkeypatch.setattr(pipeline, "MAX_RIVALS", 3)
    chosen = pipeline.pick_rivals(tmp_path, company, tmp_path, lambda *_: None)
    assert [r["ticker"] for r in chosen] == ["PRA", "NEXT", "LAST"]
    assert saved_reports == ["PRA", "NEXT", "LAST"]  # one annual report per issuer, none of the company itself
    saved = [dict(r, report=reports[r["ticker"]]) for r in named]
    (tmp_path / "rivals.json").write_text(json.dumps(saved), encoding="utf-8")
    assert [r["ticker"] for r in pipeline.pick_rivals(tmp_path, company, tmp_path, print)] == ["PRA", "NEXT", "LAST"]
    kept = [{"id": r["claim"]} for r in saved if r["ticker"] != "PRA"]
    table = pipeline.rival_table(company, saved, kept, [], [])
    assert [row["name"] for row in table] == [
        "Example",
        "Competitor 3 (PRB)",
        "Competitor 4 (NEXT)",
        "Competitor 5 (LAST)",
    ]


@pytest.mark.parametrize(
    ("sic", "playbook", "bank"), [("6021", None, True), ("", "banks", True), ("7371", "banks", False)]
)
def test_competitor_margins_follow_the_financial_method(sic, playbook, bank):
    company = dict(name="Example", ticker="EXM", sic=sic, playbook=playbook)
    calcs = [{"id": "total_revenue_2025-12-31", "display": "$145 million"}]
    row = pipeline.rival_table(company, [], [], calcs, [])[0]
    assert row["margin_kind"] == ("Net margin" if bank else "Operating margin")
    assert row["revenue"]["text"] == ("$145 million" if bank else "")


def test_the_rival_table_never_calls_an_older_year_the_latest_one():
    sales, loss = (dict(id=f"s.{metric}", metric=metric, period_type="fiscal_year", period_end=end, value=value)
                   for metric, end, value in (("revenue", "2023-12-31", 237), ("net_income", "2025-12-31", -83)))  # fmt: skip
    company = dict(name="Example", ticker="EXM", sic="2834")
    [row] = pipeline.rival_table(company, [], [], [], [sales])
    assert (row["year"], row["revenue"]["cites"]) == ("2023-12-31", ["s.revenue"])
    [row] = pipeline.rival_table(company, [], [], [], [sales, loss])
    assert (row["year"], row["revenue"]["cites"]) == ("2025-12-31", [])


@pytest.mark.parametrize(
    ("playbook", "codes"),
    [
        ("banks", (6021, 6022, 6029, 6035, 6036, 6710, 6711, 6712)),
        ("software", (7370, 7379)),
        ("drugs", (2833, 2836)),
        ("consumer", (5200, 5999)),
        ("insurers", (6311, 6399)),
        ("reits", (6798,)),
        ("semis", (3674,)),
        (None, (2832, 2837, 5199, 6000, 6020, 6037, 6310, 6411, 6797, 7380)),
    ],
)
def test_sic_ranges_select_consistent_research_questions(playbook, codes):
    for code in codes:
        assert pipeline.research.playbook_for(str(code)) == playbook
        assert pipeline.research.bank_method({"sic": str(code)}) is (playbook == "banks")


def test_rival_table_keeps_rows_with_evidence() -> None:
    company = {"name": "Example Co", "ticker": "EXM"}
    kept = [{"id": "peers.c1", "agent": "peers", "type": "claim", "question": "G08.01", "text": "x"}]
    rivals = [{"name": "Rival A", "ticker": "RVA", "basis": "competitor named in the annual report", "claim": "peers.c1"},
              {"name": "Rival B", "ticker": "", "basis": "named as a competitor elsewhere", "claim": "peers.c9"}]  # fmt: skip
    calcs = [{"id": "rival_RVA_revenue_2025-12-31", "display": "$1.0 billion"},
             {"id": "rival_RVA_operating_margin_2025-12-31", "display": "10.0%"}]  # fmt: skip
    rivals[0]["report"] = {"period": "2025-12-31"}
    rows = pipeline.rival_table(company, rivals, kept, calcs, [])
    assert [r["name"] for r in rows] == ["Example Co", "Rival A (RVA)"]  # Rival B has no evidence that passed
    assert rows[1]["basis"]["cites"] == ["peers.c1"] and rows[1]["margin"]["text"] == "10.0%"


def test_a_positive_amount_cannot_become_negative() -> None:
    ev = writer.evidence(
        [{"id": "a.c1", "text": "Net income was 12.", "passage": "Net income | 12", "near": "(In millions)"}], []
    )
    assert "typed" in writer.check_sentence({"text": "Net income was -$12 million.", "cites": ["a.c1"]}, ev)
    label = {"text": "Example (2029 revenue doubled)", "cites": []}
    assert writer.check_sentence(label, ev, allow_empty=True, label=["Example Co"]) == "cites nothing"


def test_headings_may_hold_dates_and_form_names() -> None:
    assert narrative_checks.check_heading("Jan 31, 2026") == ""
    assert narrative_checks.check_heading("Net sales by segment (fiscal years ended December 31)") == ""  # AMZN
    assert narrative_checks.check_heading("Annual results (from the 10-K)") == ""
    assert narrative_checks.check_heading("Revenue up 12 percent") != ""


def test_heading_rows_and_source_facts() -> None:
    assert verify.heading_row("Name | Occupation | Age | Director Since | Independent")
    assert verify.heading_row("Name and Principal Position | Year | Salary ($) | Stock Awards(1) ($)")
    assert not verify.heading_row("Frank Example DIRECTOR | Former CEO, Example | 68 | May 2012 | Yes")
    assert not verify.heading_row("Gross profit | 21,218 | 19,147")
    src = {"kind": "sec", "form": "10-Q", "period": "2026-08-28", "filed": "2026-09-22"}
    assert verify.source_facts(src, "Example Co") == (
        "filer Example Co; quarterly report (Form 10-Q) for the quarter ended 2026-08-28; filed with the SEC on 2026-09-22"
    )


def test_amounts_in_one_style() -> None:
    assert (
        writer.style_amounts("Revenue was $3,219,500 thousand.") == "Revenue was $3.2195 billion."
    )  # every digit given, none added
    assert writer.style_amounts("It spent $412.5 million.") == "It spent $412.5 million."
    assert writer.style_amounts("It had 3,500 thousand shares.") == "It had 3.5 million shares."  # a count
    assert writer.style_amounts("It had 84,100 thousand paid members.") == "It had 84.1 million paid members."
    assert writer.style_amounts("It had 950 thousand members.") == "It had 950 thousand members."
    assert writer.style_amounts("It owed $0.75 billion.") == "It owed $750 million."


def test_units_stated_once_for_a_section_reach_the_checker() -> None:
    text = ("Unless otherwise noted, all tabular data is presented in thousands, except per share data.\n"
            + "Text.\n" * 80 + "Year Ended March 31,\n2026 | 2025\nNet sales | $ 4,966 | $ 5,164\n")  # fmt: skip
    assert "presented in thousands" in verify.context_for("Net sales | $ 4,966 | $ 5,164", text)


def test_a_verdict_is_not_reused_after_its_evidence_changes() -> None:
    s = {"text": "Sales rose.", "cites": ["a.c1"]}
    rep = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [s]}]}]}

    def jobs(passage: str) -> list:
        bound = writer.evidence([{"id": "a.c1", "text": passage, "passage": passage}], [])
        return writer.bound_review_jobs(rep, bound, {}, "review", writer.sentence_rules())

    one, two = jobs("Sales rose."), jobs("Sales fell.")
    assert one[0]["unit"] == two[0]["unit"] and one[0]["key"] != two[0]["key"]


def test_only_section_wide_units_and_same_table_headers() -> None:
    text = "The following table is presented in thousands.\n" + "Text.\n" * 80 + "Revenue | 1,200 | 1,000\n"
    assert "Stated earlier" not in verify.context_for("Revenue | 1,200 | 1,000", text)


def test_a_claims_context_line_must_stand_above_its_passage() -> None:
    text = "\n".join(["Results by segment", "(in millions) | 2026 | 2025", "Widgets | 410 | 380",
                      *["filler line"] * 200, "Other table | 2026", "Gadgets | 55"])  # fmt: skip
    assert verify.context_problem("(in millions) | 2026 | 2025", "Widgets | 410 | 380", text) == ""
    assert "not close above" in verify.context_problem("Other table | 2026", "Widgets | 410 | 380", text)  # below
    assert "not close above" in verify.context_problem("(in millions) | 2026 | 2025", "Gadgets | 55", text)  # too far
    assert "not in the source" in verify.context_problem("(in billions) | 2026 | 2025", "Widgets | 410 | 380", text)
    assert "over 40 words" in verify.context_problem(" ".join(["word"] * 41), "Widgets | 410 | 380", text)
    # An answer may leave the passage empty. The claim is then refused, and the run goes on.
    assert "the passage is not" in verify.context_problem("(in millions) | 2026 | 2025", " ", text)


def test_paragraph_headings_are_kept_only_when_short_and_plain() -> None:
    ev = writer.evidence([{"id": "a.c1", "text": "Revenue rose.", "passage": "Revenue rose.", "source": "s"}], [])
    sent = {"text": "Revenue rose.", "cites": ["a.c1"]}

    def para(heading: str) -> dict[str, Any]:
        return {"heading": heading, "sentences": [dict(sent)]}

    draft = {"sections": [{"key": "business", "tables": [], "meaning": {"heading": "", "sentences": []},
                           "paragraphs": [para("Growth and its drivers"), para("Revenue up 12% this year"),
                                          para("Why the shares look cheap"), para("")]}]}  # fmt: skip
    clean, _ = writer.check_report(draft, ev)
    assert [p["heading"] for p in clean["sections"][0]["paragraphs"]] == ["Growth and its drivers", "", "", ""]


def test_row_labels_and_empty_cells() -> None:
    items = ["GAAP diluted earnings per share were $16.70 in fiscal 2025.", "The 2.30% senior notes are due in 2030."]
    assert narrative_checks.label_found("GAAP EPS", items)
    assert narrative_checks.label_found("2.30% senior notes", items)
    assert not narrative_checks.label_found("4.85% senior notes", items)  # a number the row's items do not hold
    assert not narrative_checks.label_found("Non-GAAP EPS", items)  # a word the row's items do not hold
    assert not narrative_checks.label_found("Total", [])
    claim = {"id": "a.c1", "text": items[0], "passage": items[0], "source": "s"}
    ev = writer.evidence([claim], [])
    row = {"cells": [{"text": "GAAP EPS", "cites": []}, {"text": "Increased", "cites": ["a.c1"]},
                     {"text": "Not given", "cites": []}]}  # fmt: skip
    draft = {"sections": [{"key": "financials", "paragraphs": [], "meaning": {"heading": "", "sentences": []},
                           "tables": [{"title": "Earnings", "columns": ["Measure", "Latest period", "Prior period"], "rows": [row]}]}]}  # fmt: skip
    clean, dropped = writer.check_report(draft, ev)
    checked_table = clean["sections"][0]["tables"][0]
    checked_row = checked_table["rows"][0]
    cells = checked_row["cells"]
    assert [c["text"] for c in cells] == ["GAAP EPS", "Increased", writer.MISSING] and dropped == []
    assert cells[0]["cites"] == ["a.c1"]
    # The writer is told to use these words for an unavailable value, and it may capitalize them in a cell.
    row["cells"][2] = {"text": "Not found in the sources", "cites": []}
    clean, dropped = writer.check_report(draft, ev)
    cells = clean["sections"][0]["tables"][0]["rows"][0]["cells"]
    assert cells[2] == {"text": writer.MISSING, "cites": []} and dropped == []
    assert [kind for kind, *_ in writer._units(clean["sections"][0])].count("cell") == 2
    checks = writer.bound_review_jobs(clean, ev, {}, "review", "rules")
    assert len(checks) == 2 and any('"GAAP EPS"' in check["block"] for check in checks)
    result = {"verdict": "supported"}
    key = writer.unit_key(cells[1], writer.cell_where(checked_table, checked_row, 1))
    without_label_review, _ = writer.check_report(draft, ev, review={"verdicts": {key: result}})
    assert without_label_review["sections"][0]["tables"] == []
    bad = {"cells": [{"text": "Non-GAAP EPS", "cites": []}, {"text": "Increased", "cites": ["a.c1"]}]}
    draft["sections"][0]["tables"][0]["rows"] = [row, bad]
    clean, dropped = writer.check_report(draft, ev)
    assert len(clean["sections"][0]["tables"][0]["rows"]) == 1  # a row whose label fails is removed whole
    assert dropped[-1]["reason"] == "table row removed: its label did not pass"
    assert writer.style_amounts("exposure of \u20ac3,430 million") == "exposure of \u20ac3.43 billion"


@pytest.mark.parametrize(
    "units",
    [
        "(amounts in millions, except share and per share data)",
        "(Tables present dollars in millions, except per-share data, and numbers may not add due to rounding)",
        "(Dollars in millions, except per share data; numbers may not add due to rounding)",
        "(Dollars and shares in millions)",
        "($ in millions)",
        "$ in millions",
    ],
)
def test_units_stated_once_above_the_notes_reach_a_table_far_below(units: str) -> None:
    """Eli Lilly's 62,135 of rebates was refused because the second of these wordings was not known."""
    head = ["Notes to the financial statements", units]
    table = ["Revenue by segment", "Segment | 2026 | 2025", "Widgets | 410 | 380"]
    text = chr(10).join([*head, *["A sentence of the notes."] * 300, *table])
    near = verify.context_for("Widgets | 410 | 380", text)
    assert units in near
    mixed = chr(10).join(["(in thousands)", *head, *["A sentence of the notes."] * 300, *table])
    assert "units line" not in verify.context_for("Widgets | 410 | 380", mixed)  # two scales above: not guessed
    assert not verify.UNITS["alone"].fullmatch("Revenue in millions rose because of higher volume in the year.")


def test_bare_dollar_amounts_in_prose_get_the_filings_units_line() -> None:
    head = ["Management's discussion", "(amounts in millions, except per share data)"]
    text = chr(10).join([*head, *["A sentence."] * 200, "We spent $6,435 on capital expenditures in 2026."])
    assert "amounts in millions" in verify.context_for("We spent $6,435 on capital expenditures in 2026.", text)
    said = chr(10).join([*head, *["A sentence."] * 200, "We spent $6.4 billion on capital expenditures in 2026."])
    assert "units line" not in verify.context_for("We spent $6.4 billion on capital expenditures in 2026.", said)
    share = chr(10).join([*head, *["A sentence."] * 200, "The dividend was $1.30 per share."])
    assert "units line" not in verify.context_for("The dividend was $1.30 per share.", share)


def test_units_in_brackets_at_the_end_of_a_heading() -> None:
    head = "Item 7 - Discussion of Results (amounts in millions, except per share data)"
    text = chr(10).join([head, *["A sentence."] * 200, "Net sales increased $27,335 or 10% during 2026."])
    near = verify.context_for("Net sales increased $27,335 or 10% during 2026.", text)
    assert '"(amounts in millions, except per share data)"' in near


def test_each_claim_gets_one_repair_even_on_a_later_resume(tmp_path: Path) -> None:
    from metis_lite import research

    (tmp_path / "agents" / "repairs").mkdir(parents=True)
    failed = [{"id": "business.c1"}, {"id": "business.c2"}, {"id": "business.c3"}]
    assert research.repair_pending(tmp_path, "business", failed) == failed
    saved = {"asked": ["c1", "c2"], "claims": [{"id": "c1"}], "figures": [], "withdrawn": ["c2"]}
    (tmp_path / "agents" / "repairs" / "business.json").write_text(json.dumps(saved), encoding="utf-8")
    assert research.repair_pending(tmp_path, "business", failed) == [{"id": "business.c3"}]
    saved["asked"] = ["c1", "c2", "c3"]  # c3 was asked about and the agent returned nothing for it
    (tmp_path / "agents" / "repairs" / "business.json").write_text(json.dumps(saved), encoding="utf-8")
    assert research.repair_pending(tmp_path, "business", failed) == []


def test_a_sentence_that_repeats_its_neighbour_is_removed() -> None:
    long = "According to the trade body, trucking is a large industry, and motor carriers delivered more than most domestic freight tonnage."
    short = "According to the trade body, motor carriers delivered more than most domestic freight tonnage."
    other = "According to the trade body, motor carriers delivered more than 68% of all domestic freight tonnage."
    assert narrative_checks.repeats(short, long) and not narrative_checks.repeats(long, short)
    assert not narrative_checks.repeats(other, long)  # another number is another fact
    assert not narrative_checks.repeats("Revenue rose.", "Revenue rose in the year.")  # too short to judge
    claim = {"id": "a.c1", "text": long, "passage": long, "source": "s"}
    ev = writer.evidence([claim], [])
    sents = [{"text": t, "cites": ["a.c1"]} for t in (short, long, long)]
    draft = {"sections": [{"key": "sector", "tables": [], "paragraphs": [{"heading": "", "sentences": sents}],
                           "meaning": {"heading": "", "sentences": [{"text": short, "cites": ["a.c1"]}]}}]}  # fmt: skip
    clean, dropped = writer.check_report(draft, ev)
    kept = [x["text"] for x in clean["sections"][0]["paragraphs"][0]["sentences"]]
    assert kept == [long]  # the shorter one and the second copy are gone; the first full sentence stays
    assert [d["reason"] for d in dropped] == ["repeats another sentence in this section"] * 2
    assert len(clean["sections"][0]["meaning"]["sentences"]) == 1  # the closing paragraph may draw on the section


def test_a_table_row_with_nothing_found_is_removed() -> None:
    from metis_lite import report

    text = "The company reported a notable increase in GAAP diluted earnings per share."
    ev = writer.evidence([{"id": "a.c1", "text": text, "passage": text, "source": "s"}], [])
    rows = [{"cells": [{"text": "GAAP EPS", "cites": []}, {"text": "Increased", "cites": ["a.c1"]}, {"text": "n/a", "cites": []}]},
            {"cells": [{"text": "GAAP diluted earnings per share", "cites": ["a.c1"]}, {"text": "-", "cites": []},
                       {"text": "not given", "cites": []}]}]  # fmt: skip
    draft = {"sections": [{"key": "financials", "paragraphs": [], "meaning": {"heading": "", "sentences": []},
                           "tables": [{"title": "Earnings", "columns": ["Measure", "Latest period", "Prior period"], "rows": rows}]}]}  # fmt: skip
    clean, _ = writer.check_report(draft, ev)
    kept = clean["sections"][0]["tables"][0]["rows"]
    assert [[c["text"] for c in r["cells"]] for r in kept] == [["GAAP EPS", "Increased", writer.MISSING]]
    content = report._narrative({"company": {}, "calcs": [], "figures": []}, clean["sections"])
    assert "Not found" in "".join(content) and writer.MISSING not in "".join(content)


def test_second_hand_sites_are_not_sources(tmp_path: Path) -> None:
    from metis_lite import web

    assert web.second_hand("finviz.com") and web.second_hand("www.StockAnalysis.com")
    assert not web.second_hand("www.sec.gov") and not web.second_hand("notfinviz.com") and not web.second_hand("")
    assert "not used as a source" in web.fetch_page("https://finviz.com/quote.ashx?t=EXM", tmp_path, tmp_path)["error"]
    run = make_run(tmp_path / "run")
    meta = run / "sources" / "web" / "abc.json"
    meta.write_text(meta.read_text(encoding="utf-8").replace("news.example", "simplywall.st"), encoding="utf-8")
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    status = {it["id"]: (it["status"], it.get("reason", "")) for it in items}
    assert status["business.c3"] == ("dropped", "the source repackages data or opinion; it is not an original source")
    assert status["business.c1"][0] == "passage ok"  # a filing is untouched


def test_agents_are_asked_only_for_what_they_quote() -> None:
    from metis_lite import research

    spec = next(s for s in research.SPECS if s.name == "financials")
    assert "figures" not in research.schema_for(spec)["properties"]
    assert "figures" not in research.schema_for(research.RIVALS)["properties"]
    assert "net_interest_income" not in research.system_prompt(research.RIVALS)
    company = {"name": "Example Co", "ticker": "EXM", "cik": 1, "sic_description": "Widgets", "fiscal_year_end": "1231",
               "as_of": "2026-11-17"}  # fmt: skip
    sources = [{"id": "sources/sec/10-K_item-8.txt", "title": "Annual report: Item 8", "chars": 10},
               {"id": "sources/sec/structured-data.txt", "title": "SEC structured data", "chars": 10, "structured": True}]  # fmt: skip
    prompt = research.task_prompt(spec, company, None, sources)
    assert "10-K_item-8.txt" in prompt and "structured-data.txt" not in prompt


def test_report_limits_state_how_figures_were_derived(tmp_path: Path) -> None:
    run = make_run(tmp_path)
    items = verify.collect(run)
    verify.code_check(items, verify.load_sources(run), run)
    for it in items:
        if it["status"] == "passage ok":
            it["status"], it["checker"] = "kept", "gpt-6.2-sol"
    (run / "claims.json").write_text(json.dumps(items), encoding="utf-8")
    (run / "claims_for_writer.json").write_text(
        json.dumps([it for it in items if it["status"] == "kept"]), encoding="utf-8"
    )
    (run / "company.json").write_text(json.dumps({"name": "Example Co", "ticker": "EXM", "as_of": "2026-11-17",
        "sic_description": "Widgets", "fiscal_year_end": "1231", "playbook": None, "exchanges": ["NYSE"]}), encoding="utf-8")  # fmt: skip
    first = {"text": "The company sells widgets to retailers.", "cites": ["business.c1"]}
    draft = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [first]}]}]}
    (run / "writer.json").write_text(json.dumps(draft), encoding="utf-8")
    review_sha = writer_review.review_digest(
        draft,
        *pipeline.review_context(
            pipeline._read(run / "company.json"),
            pipeline._read(run / "claims_for_writer.json"),
            [],
            {},
            verify.load_sources(run),
            [],
            {},
        ),
    )
    review = {"complete": True, "version": writer_review.REVIEW_VERSION, "draft_sha": review_sha, "rewrites": {},
              "verdicts": {writer.unit_key(first): {"verdict": "supported", "reason": "ok"}}}  # fmt: skip
    (run / "writer_review.json").write_text(json.dumps(review), encoding="utf-8")
    checks = {"checked": 5, "confirmed": 3, "exact": 3, "filled": 12, "differs": ["Net income for the period to 2025-12-31: x."],
              "derived_operating_income": ["2025-12-31"], "tax_signs_fixed": 2,
              "figure_checks": ["Gross profit is larger than revenue for the year to 2025-12-31."]}  # fmt: skip
    (run / "data_checks.json").write_text(json.dumps(checks), encoding="utf-8")
    page = pipeline.layout(run).read_text(encoding="utf-8")
    assert (
        "prints no operating income line" in page and "Income tax shown in brackets was treated as an expense" in page
    )
    (run / "data_checks.json").write_text(json.dumps({"tax_signs_fixed": 0, "figure_checks": []}), encoding="utf-8")
    assert "was not read for this report" in pipeline.layout(run).read_text(encoding="utf-8")


@pytest.mark.parametrize("missing", [key for key, _ in writer.SECTIONS])
def test_required_section_endings_cannot_pass_with_sections_missing(missing: str) -> None:
    paragraph = {"sentences": [{"text": "Fixture.", "cites": []}]}
    sections = [{"key": key, "paragraphs": [paragraph], "meaning": paragraph} for key, _ in writer.SECTIONS]
    html = "".join(f"<h2 id='{s['key']}'>Section</h2>" for s in sections)

    def acceptance(shown):
        run = {
            "report": {"sections": shown},
            "sources": {},
            "valuation": {},
            "review": None,
            "calcs": [],
            "rival_table": [],
        }
        return publication.acceptance(run, [], {}, html)

    assert acceptance(sections)["every section ends with a What this means paragraph"]
    assert acceptance(sections)["every section is present"]
    checks = acceptance([s for s in sections if s["key"] != missing])
    assert not checks["every section is present"]
    assert not checks["every section ends with a What this means paragraph"]
    incomplete = [s if s["key"] != missing else {**s, "meaning": {}} for s in sections]
    assert not acceptance(incomplete)["every section ends with a What this means paragraph"]


def test_missing_endings_take_priority_and_explain_each_rejection() -> None:
    claim = {"id": "fees", "text": "The company raised fees.", "passage": "The company raised fees."}
    ev = writer.evidence([claim], [])
    accepted = {"text": "The company raised fees.", "cites": ["fees"]}
    unbound = {"text": "The company raised fees by 30%.", "cites": ["fees"]}
    causal = {"text": "The fee increase drove stronger renewals.", "cites": ["fees"]}
    draft = {
        "sections": [
            {
                "key": "business",
                "paragraphs": [{"sentences": [accepted, causal]}],
                "meaning": {"sentences": [unbound, causal]},
                "tables": [],
            },
        ]
    }
    review = {
        "verdicts": {
            writer.unit_key(accepted): {"verdict": "supported"},
            writer.unit_key(causal): {"verdict": "unsupported", "reason": "The claim gives no renewal outcome."},
        }
    }
    clean, _ = writer.check_report(draft, ev, review=review)
    targets = writer.repair_targets(draft, clean, ev, review, [])
    ending = next(target for target in targets if target["kind"] == "ending" and target["section"] == "business")
    sentence = next(target for target in targets if target["kind"] == "sentence")
    assert targets.index(ending) < targets.index(sentence)
    assert "typed fact" in ending["rejected"][0]
    assert "no renewal outcome" in ending["rejected"][1]
    assert not clean["sections"][0]["meaning"]["sentences"]


def test_targeted_writer_repair_resumes_at_checker(tmp_path, monkeypatch) -> None:
    company = {"name": "Fixture Widgets", "ticker": "FWT", "as_of": "2026-01-01"}
    passage = "The company sells widgets to retailers and sources steel from regional suppliers."
    claim = {"id": "business.c1", "text": passage, "passage": passage, "agent": "business", "source": "filing"}
    supported = {"text": "The company sells widgets to retailers.", "cites": [claim["id"]]}
    failed = {"text": "The company sells gadgets.", "cites": [claim["id"]]}
    fixed = {"text": "The company sources steel from regional suppliers.", "cites": [claim["id"]]}
    ending = {"text": "The company's operations depend on selling widgets to retailers.", "cites": [claim["id"]]}
    draft = {
        "sections": [
            {
                "key": "business",
                "tables": [],
                "meaning": {"sentences": []},
                "paragraphs": [{"heading": "", "sentences": [supported, failed]}],
            }
        ]
    }
    pipeline._write(tmp_path / "writer.json", draft)
    calls = []

    def repair(_run, targets, *_args):
        calls.append(targets)
        return {
            t["id"]: {"heading": "", "sentences": [fixed if t["kind"] == "sentence" else ending]}
            for t in targets
            if t["section"] in ("business", "sector")
        }

    def judge(_run, jobs, _rules, _header, cache, path, *_args, tag):
        if tag == "targeted-repair" and len(calls) == 1 and not judge.resumed:
            return
        for job in jobs:
            cache[job["key"]] = {
                "verdict": "unsupported" if failed["text"] in job["block"] else "supported",
                "reason": "Compare the products with the claim.",
            }
        path.parent.mkdir(exist_ok=True)
        pipeline._write(path, cache)

    judge.resumed = False
    monkeypatch.setattr(writer, "request_repairs", repair, raising=False)
    monkeypatch.setattr(verify, "judge", judge)
    args = (tmp_path, company, [claim], [], {}, {}, [], lambda _: None, lambda _: None)
    assert not pipeline.review(*args)
    judge.resumed = True
    assert pipeline.review(*args)
    assert pipeline.review(*args)
    assert len(calls) == 1
    clean, *_ = pipeline._check_saved_draft(
        tmp_path,
        company,
        writer.evidence([claim], []),
        pipeline.review_context(company, [claim], [], {}, {}, [], {}),
    )
    section = clean["sections"][0]
    assert section["paragraphs"][0]["sentences"] == [supported, fixed]
    assert section["meaning"]["sentences"] == [ending]
    assert [s["key"] for s in clean["sections"]] == ["business", "sector"]
    # The fixture returned the same prose for the missing sector body and ending.
    sector = clean["sections"][1]
    assert sector["paragraphs"][0]["sentences"] == [ending]
    assert not sector["meaning"]["sentences"]


def test_unfinished_writer_draft_prints_a_valid_report_command(tmp_path, monkeypatch):
    from metis_lite import cli

    (tmp_path / "writer.json").write_text('{"sections": [{}]}', encoding="utf-8")
    with pytest.raises(RuntimeError) as exc:
        pipeline._check_saved_draft(tmp_path, {"name": "Example", "ticker": "EXM"}, {}, ({}, {}))
    invocation = str(exc.value).split("(python -m metis_lite ")[1].split(")")[0]
    assert invocation == "report TICKER RUN_DIR"
    command, _, _ = invocation.split()
    assert "python -m metis_lite report TICKER RUN_DIR" in cli.__doc__
    resumed = []
    monkeypatch.setattr(pipeline, "run", lambda ticker, path, log: resumed.append((ticker, path)) or path)
    monkeypatch.setattr(pipeline, "publication", lambda path: ("done", ""))
    monkeypatch.setattr(publication, "print_acceptance", lambda path: 0)
    assert cli.main([command, "EXM", str(tmp_path)]) == 0
    assert resumed == [("EXM", tmp_path)]


def test_sec_outage_for_one_rival_does_not_stop_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "agents").mkdir()
    basis = "named as a competitor elsewhere"
    named = [{"name": "Listed Rival Inc.", "ticker": "LSTD", "basis": basis, "claim": "C01"},
             {"name": "Private Rival", "ticker": "", "basis": basis, "claim": "C02"}]  # fmt: skip
    (tmp_path / "agents" / "peers.json").write_text(json.dumps({"rivals": named}), encoding="utf-8")
    report = {"ticker": "LSTD", "filed": "2026-02-01"}

    def find_rival(name: str, ticker: str, *_: Any, **__: Any) -> dict[str, Any]:
        if not ticker:
            raise ConnectionError("The SEC could not provide the address (<HTTPError 500>)")
        return {"report": report}

    monkeypatch.setattr(pipeline.sec, "find_rival", find_rival)
    monkeypatch.setattr(pipeline.sec, "add_rival", lambda *_: None)
    logged: list[str] = []
    rivals = pipeline.pick_rivals(tmp_path, {"ticker": "EXM", "as_of": "2026-11-30"}, tmp_path, logged.append)
    assert [(r["name"], r["report"]) for r in rivals] == [("Listed Rival Inc.", report), ("Private Rival", None)]
    assert rivals[1]["no_report"] == "download"
    assert any("Private Rival" in line and "HTTPError 500" in line for line in logged)


def test_local_file_error_while_saving_a_rival_stops_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "agents").mkdir()
    named = [{"name": "Listed Rival Inc.", "ticker": "LSTD", "basis": "named as a competitor elsewhere", "claim": "C1"}]
    (tmp_path / "agents" / "peers.json").write_text(json.dumps({"rivals": named}), encoding="utf-8")

    def add_rival(*_: Any, **__: Any) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(pipeline.sec, "find_rival", lambda *_, **__: {"report": {"ticker": "LSTD", "cik": 9}})
    monkeypatch.setattr(pipeline.sec, "add_rival", add_rival)
    with pytest.raises(PermissionError):  # not a download failure: the rival must not be recorded as having no filing
        pipeline.pick_rivals(tmp_path, {"ticker": "EXM", "as_of": "2026-11-30"}, tmp_path, lambda *_: None)
    assert not (tmp_path / "rivals.json").exists()


def test_only_research_that_did_work_counts_toward_failed_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    agent = pipeline.research.SPECS[0].name
    attempts = []

    def run_all(run_dir, cache, company, log, *, on_done, specs, **_):
        tokens = {"input_tokens": 9, "output_tokens": 4} if attempts.count(agent) >= 2 else None  # a usage limit
        attempts.extend(s.name for s in specs if not (run_dir / "agents" / f"{s.name}.json").exists())
        result = pipeline.agents.RunResult(
            agent, "m", False, 1.0, None, error="Claude exited with code 1.", tokens=tokens
        )
        on_done(result)
        return {agent: result}

    monkeypatch.setattr(pipeline.reader, "check_stop", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.agents, "require_history", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "_prepare_filings", lambda *a: {"name": "Example Co", "playbook": None})
    monkeypatch.setattr(pipeline.scorecard, "prior_evidence", lambda *a: {})
    monkeypatch.setattr(pipeline.research, "run_all", run_all)
    for _ in range(5):  # two usage-limit stops, then two runs that did work and failed, then the agent is left out
        pipeline.run_held("EXM", tmp_path, log=lambda *_: None)
    assert attempts.count(agent) == 4
    assert pipeline._read(tmp_path / "agents" / f"{agent}.json")["notes"] == "failed twice"


def test_foreign_currency_checks_apply_to_quantitative_sentences():
    from metis_lite import narrative_checks

    ev = {
        "eur": {"kind": "claim", "currency": "EUR", "text": "Revenue was 500.", "quoted_passage": "Revenue was 500."},
        "usd": {"kind": "claim", "currency": "USD", "text": "Revenue was 400.", "quoted_passage": "Revenue was 400."},
    }
    assert (
        narrative_checks.check_sentence({"text": "Revenue was 500 versus 400.", "cites": ["eur", "usd"]}, ev)
        == "not comparable: different reporting currencies"
    )
    assert (
        narrative_checks.check_sentence({"text": "Revenue was 500.", "cites": ["eur"]}, ev)
        == "name the reporting currency"
    )
    assert narrative_checks.check_sentence({"text": "Revenue was EUR 500.", "cites": ["eur"]}, ev) == ""
    assert narrative_checks.check_sentence({"text": "Management expanded operations.", "cites": ["eur"]}, ev) == ""


def test_failed_claim_repair_stops_pipeline_for_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    items = [
        {"id": "business.c1", "agent": "business", "status": "dropped", "reason": "checker: needs context"},
    ]
    monkeypatch.setattr(pipeline.verify, "verify", lambda *a, **k: (items, {}))
    monkeypatch.setattr(pipeline.research, "repair", lambda *a, **k: False)
    logged: list[str] = []
    assert pipeline._check_research(tmp_path, {"name": "Example", "ticker": "EXM"}, {}, logged.append, None) is None
    assert any("Claim repair failed: business" in line for line in logged)


def test_runner_records_stop_reason_and_accounts_wall_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from metis_lite import runner

    def stop_early(ticker, run_dir, log):
        log("Research agents failed: leadership. Run the same command again to resume.")
        status = runner.read_status(run_dir)
        pipeline._write(
            run_dir / "state.json", {"wall_seconds": 12.0, "failures": {}, "accounted_app_start": status["started"]}
        )
        return run_dir

    monkeypatch.setattr(pipeline, "run_held", stop_early)
    monkeypatch.setattr(pipeline, "publication", lambda _: ("none", None))
    assert runner.main(["EXM", str(tmp_path)]) == 1
    status = runner.read_status(tmp_path)
    assert status["state"] == "stopped" and status["error"] == "Research agents failed: leadership."


def test_web_fetch_handles_unclosed_title_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from metis_lite import web

    body = b"<html><body>" + b"words " * 80 + b"<title unclosed"

    class FakeResp:
        headers = {"Content-Type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, n=-1):
            return body[:n] if n >= 0 else body

        def geturl(self):
            return "https://example.com/page"

    class FakeOpener:
        def open(self, req, timeout=40):
            return FakeResp()

    monkeypatch.setattr(web.urllib.request, "build_opener", lambda *_: FakeOpener())
    monkeypatch.setattr(web, "public_host", lambda *_: True)
    result = web.fetch_page("https://example.com/page", tmp_path, tmp_path / "cache")
    assert "error" not in result and result["title"] == ""
