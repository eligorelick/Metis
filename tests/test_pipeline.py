import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import pipeline, verify, writer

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
        "id": "sources/sec/10-K_item-8.txt", "kind": "sec", "title": "Annual report: Item 8", "url": "https://sec.gov/x",
        "chars": len(FILING)}]), encoding="utf-8")  # fmt: skip
    (tmp / "sources" / "web" / "abc.txt").write_text(WEB, encoding="utf-8")
    (tmp / "sources" / "web" / "abc.json").write_text(json.dumps({
        "id": "sources/web/abc.txt", "kind": "web", "url": "https://news.example/w", "title": "News",
        "host": "news.example"}), encoding="utf-8")  # fmt: skip
    claims = [
        {"id": "c1", "question": "G01.03", "text": "The company sells widgets to retailers.",
         "source": "sources/sec/10-K_item-8.txt", "passage": "The company sells widgets to retailers in North America"},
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
    assert "word for word" in status["business.c2"][1]
    assert status["business.c3"][0] == "passage ok"
    assert "quotation limit" in status["business.c4"][1]  # 15 + 26 words from one page
    assert status["financials.f1"][0] == "passage ok"
    assert "not printed" in status["financials.f2"][1]


def test_writer_sentence_checks() -> None:
    ev = writer.evidence(
        [{"id": "a.c1", "text": "Revenue was 1,200 million.", "passage": "Total revenue | 1,200", "display": "$1.20 billion"}],
        [{"id": "g", "label": "Revenue growth", "display": "20.0%"}],
    )  # fmt: skip
    ok = {"text": "Revenue was $1.20 billion, up 20.0%.", "cites": ["a.c1", "calc:g"]}
    assert writer.check_sentence(ok, ev) == ""
    assert "numbers" in writer.check_sentence({"text": "Revenue was 1,300.", "cites": ["a.c1"]}, ev)
    assert writer.check_sentence({"text": "Revenue was high.", "cites": []}, ev) == "cites nothing"
    assert "unknown" in writer.check_sentence({"text": "x", "cites": ["zz"]}, ev)
    assert "banned" in writer.check_sentence({"text": "The stock looks undervalued.", "cites": ["a.c1"]}, ev)


def test_layout_from_saved_files(tmp_path: Path, monkeypatch: Any) -> None:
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
    review = {"complete": True, "version": pipeline.REVIEW_VERSION, "draft_sha": None, "rewrites": {},
              "verdicts": {writer.unit_key(first): {"verdict": "supported", "reason": "ok"}}}  # fmt: skip
    (run / "writer_review.json").write_text(json.dumps(review), encoding="utf-8")
    out = pipeline.layout(run)
    page = out.read_text(encoding="utf-8")
    assert "Example Co" in page and "Not investment advice" in page
    assert "The company sells widgets to retailers." in page
    assert "99 percent" not in page  # removed: a number not in its cited claim
    assert "Writer sentences removed by the checks: 1" in page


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
    assert writer.label_found("Non-interest income", ["Noninterest income for the year was 5."])
    assert writer.label_found("2024-02-03", ["Revenue for the fiscal year ended 2024-02-03 was 10."])
    assert not writer.label_found("2025-02-01", ["Revenue for the fiscal year ended 2024-02-03 was 10."])
    assert writer.check_sentence({"text": "Revenue $999 billion", "cites": []}, ev, allow_empty=True, label=names) != ""
    assert writer.check_sentence({"text": "Net loss was $12 million.", "cites": ["a.c1"]}, ev) == ""
    assert "negative" in writer.check_sentence({"text": "Net income was $12 million.", "cites": ["a.c1"]}, ev)
    assert "size" in writer.check_sentence({"text": "Net income was $12 billion.", "cites": ["a.c1"]}, ev)


def test_assumption_reasons_are_not_a_source_of_numbers() -> None:
    a = {"operating_margin": {"lower": 10, "base": 12, "upper": 14, "reason": "An implied margin of 11.8%."}}
    ev = writer.evidence([], [], None, a)
    assert (
        writer.check_sentence({"text": "The base case uses 12%.", "cites": ["assumption:operating_margin"]}, ev) == ""
    )
    assert "numbers" in writer.check_sentence(
        {"text": "The margin is 11.8%.", "cites": ["assumption:operating_margin"]}, ev
    )


def test_calculations_must_trace_to_kept_evidence() -> None:
    ev = {"f.1": {}, "f.2": {}, "calc:total": {}, "calc:growth": {}}
    calcs = [{"id": "total", "inputs": ["f.1", "f.2"]}, {"id": "growth", "inputs": ["calc:total", "f.1"]}]
    assert pipeline.traces_to_evidence(ev, calcs)
    assert not pipeline.traces_to_evidence(ev, [*calcs, {"id": "bad", "inputs": ["total"]}])  # no "calc:" prefix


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


def test_codex_watch_stops_a_second_turn_or_a_tool(tmp_path: Path) -> None:
    from metis_lite.agents import codex_watch

    log = tmp_path / "c.jsonl"
    watch = codex_watch(1, 0.50)

    def events(*evs: str) -> str:
        log.write_text("".join(e + chr(10) for e in evs))
        return watch(log)

    assert events('{"type":"turn.started"}', '{"type":"item.completed","item":{"type":"agent_message"}}') == ""
    assert "tool" in events('{"type":"turn.started"}', '{"type":"item.started","item":{"type":"command_execution"}}')
    assert "turn" in events(
        '{"type":"turn.started"}', '{"type":"turn.completed","usage":{}}', '{"type":"turn.started"}'
    )
    assert "cost" in events('{"type":"turn.started"}', '{"type":"turn.completed","usage":{"output_tokens":100000}}')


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


def test_rival_table_keeps_rows_with_evidence() -> None:
    company = {"name": "Example Co", "ticker": "EXM"}
    kept = [{"id": "peers.c1", "agent": "peers", "type": "claim", "question": "G08.01", "text": "x"},
            {"id": "rivals.c1", "agent": "rivals", "type": "claim", "question": "sells:RVA", "text": "Rival A sells widgets."}]  # fmt: skip
    rivals = [{"name": "Rival A", "ticker": "RVA", "basis": "competitor named in the annual report", "claim": "peers.c1"},
              {"name": "Rival B", "ticker": "", "basis": "named as a competitor elsewhere", "claim": "peers.c9"}]  # fmt: skip
    calcs = [{"id": "rival_RVA_revenue_2025-12-31", "display": "$1.0 billion"},
             {"id": "rival_RVA_operating_margin_2025-12-31", "display": "10.0%"}]  # fmt: skip
    rows = pipeline.rival_table(company, rivals, kept, calcs, [])
    assert [r["name"] for r in rows] == ["Example Co", "Rival A (RVA)"]  # Rival B has no evidence that passed
    assert rows[1]["sells"]["cites"] == ["rivals.c1"] and rows[1]["margin"]["text"] == "10.0%"


def test_a_positive_amount_cannot_become_negative() -> None:
    ev = writer.evidence(
        [{"id": "a.c1", "text": "Net income was 12.", "passage": "Net income | 12", "near": "(In millions)"}], []
    )
    assert "negative" in writer.check_sentence({"text": "Net income was -$12 million.", "cites": ["a.c1"]}, ev)
    label = {"text": "Example (2029 revenue doubled)", "cites": []}
    assert writer.check_sentence(label, ev, allow_empty=True, label=["Example Co"]) == "cites nothing"


def test_headings_may_hold_dates_and_form_names() -> None:
    assert writer.check_heading("Jan 31, 2026") == ""
    assert writer.check_heading("Annual results (from the 10-K)") == ""
    assert writer.check_heading("Revenue up 12 percent") != ""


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
    assert writer.style_amounts("Revenue was $3,219,500 thousand.") == "Revenue was $3.22 billion."
    assert writer.style_amounts("It spent $412.5 million.") == "It spent $412.5 million."
    assert writer.style_amounts("It had 3,500 thousand shares.") == "It had 3.5 million shares."  # a count
    assert writer.style_amounts("It had 84,100 thousand paid members.") == "It had 84.1 million paid members."
    assert writer.style_amounts("It had 950 thousand members.") == "It had 950 thousand members."


def test_review_keeps_supported_rewrites_marked_and_drops_the_rest() -> None:
    ev = writer.evidence([{"id": "a.c1", "text": "Revenue was 1,200 million.", "passage": "Total revenue | 1,200"}], [])
    good = {"text": "Revenue was 1,200 million.", "cites": ["a.c1"]}
    over = {"text": "Revenue was 1,200 million, a record.", "cites": ["a.c1"]}
    gone = {"text": "Revenue rose to 1,200 million.", "cites": ["a.c1"]}
    fixed = {"text": "Revenue was 1,200 million in the year.", "cites": ["a.c1"]}
    draft = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [good, over, gone]}],
                           "meaning": {"sentences": []}}]}  # fmt: skip
    k = writer.unit_key
    review = {"verdicts": {k(good): {"verdict": "supported"}, k(over): {"verdict": "unsupported", "reason": "record"},
                           k(gone): {"verdict": "unsupported", "reason": "rose"}, k(fixed): {"verdict": "supported"}},
              "rewrites": {k(over): fixed}}  # fmt: skip
    clean, dropped = writer.check_report(draft, ev, (), review)
    texts = [x["text"] for x in clean["sections"][0]["paragraphs"][0]["sentences"]]
    assert texts == [good["text"], fixed["text"]] and len(dropped) == 1


def test_retyped_header_is_replaced_by_the_sources_own() -> None:
    text = "Year Ended June 30, | 2026 | 2025\n(In millions)\nTotal revenue | 331,839 | 281,724\n"
    assert verify.header_lines("Total revenue | 331,839 | 281,724", text) == "Year Ended June 30, | 2026 | 2025"


def test_bank_rivals_get_bank_measures() -> None:
    from metis_lite import research

    assert "net_interest_income" in research.system_prompt(research.RIVALS, bank=True)
    assert "net_interest_income" not in research.system_prompt(research.RIVALS, bank=False)


def test_units_stated_once_for_a_section_reach_the_checker() -> None:
    text = ("Unless otherwise noted, all tabular data is presented in thousands, except per share data.\n"
            + "Text.\n" * 80 + "Year Ended March 31,\n2026 | 2025\nNet sales | $ 4,966 | $ 5,164\n")  # fmt: skip
    assert "presented in thousands" in verify.context_for("Net sales | $ 4,966 | $ 5,164", text)


def test_a_verdict_is_not_reused_after_its_evidence_changes() -> None:
    s = {"text": "Sales rose.", "cites": ["a.c1"]}
    rep = {"sections": [{"key": "business", "tables": [], "paragraphs": [{"sentences": [s]}]}]}
    one = writer.review_jobs(rep, [{"id": "a.c1", "text": "Sales rose.", "passage": "Sales rose."}], [], {})
    two = writer.review_jobs(rep, [{"id": "a.c1", "text": "Sales fell.", "passage": "Sales fell."}], [], {})
    assert one[0]["unit"] == two[0]["unit"] and one[0]["key"] != two[0]["key"]


def test_only_section_wide_units_and_same_table_headers() -> None:
    text = "The following table is presented in thousands.\n" + "Text.\n" * 80 + "Revenue | 1,200 | 1,000\n"
    assert "Stated earlier" not in verify.context_for("Revenue | 1,200 | 1,000", text)
    other = (
        "2025 | 2024\nSales | 5 | 4\n"
        + "A paragraph that is long enough to end the table above it, by far. " * 2
        + "\nRevenue | 1,200 | 1,000\n"
    )
    assert verify.header_lines("Revenue | 1,200 | 1,000", other) == ""


def test_a_claims_context_line_must_stand_above_its_passage() -> None:
    text = "\n".join(["Results by segment", "(in millions) | 2026 | 2025", "Widgets | 410 | 380",
                      *["filler line"] * 200, "Other table | 2026", "Gadgets | 55"])  # fmt: skip
    assert verify.context_above("(in millions) | 2026 | 2025", "Widgets | 410 | 380", text)
    assert not verify.context_above("Other table | 2026", "Widgets | 410 | 380", text)  # it stands below
    assert not verify.context_above("(in millions) | 2026 | 2025", "Gadgets | 55", text)  # too far above
    assert not verify.context_above("(in billions) | 2026 | 2025", "Widgets | 410 | 380", text)  # not in the source
    assert not verify.context_above(" ".join(["word"] * 41), "Widgets | 410 | 380", text)  # too long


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


def test_brackets_round_a_whole_amount_are_not_a_minus_sign() -> None:
    assert writer.scaled_values("deals such as one purchase ($340 million) and others") == {340e6}
    assert writer.scaled_values("net cash was -$1.2 billion") == {-1.2e9}


def test_a_second_research_pass_is_merged_without_reusing_ids() -> None:
    from metis_lite import research

    spec = next(s for s in research.SPECS if s.name == "peers")
    first = {"claims": [{"id": "c1", "text": "A competes.", "question": "G08.01"}, {"id": "c2", "text": "B is a peer."}],
             "rivals": [{"name": "A Corp", "ticker": "AAA", "basis": research.BASES[0], "claim": "c1"}],
             "notes": "step 3 not done", "calls": 5, "passes": 1}  # fmt: skip
    assert research.needs_second_pass(spec, first)
    assert not research.needs_second_pass(spec, {**first, "calls": spec.tool_calls})
    assert not research.needs_second_pass(spec, {"claims": []})  # saved before tool calls were counted
    prompt = research.second_pass_prompt(spec, first)
    assert "Number your claims from c3" in prompt and "- c1 [G08.01]: A competes." in prompt
    more = {"claims": [{"id": "c1", "text": "C names it."}, {"id": "c4", "text": "D names it."}], "notes": "done",
            "rivals": [{"name": "A Corp", "ticker": "AAA", "basis": research.BASES[0], "claim": "c9"},
                       {"name": "C Corp", "ticker": "CCC", "basis": research.BASES[0], "claim": "c1"}]}  # fmt: skip
    out = research.merge_passes(first, more)
    assert [c["id"] for c in out["claims"]] == ["c1", "c2", "c3", "c4"]
    assert out["claims"][2]["text"] == "C names it."
    assert out["rivals"] == [first["rivals"][0], {**more["rivals"][1], "claim": "c3"}]  # each rival keeps its own claim
    assert out["passes"] == 2 and out["notes"] == "done"
    assert not research.needs_second_pass(spec, out)


def test_row_labels_and_empty_cells() -> None:
    items = ["GAAP diluted earnings per share were $16.70 in fiscal 2025.", "The 2.30% senior notes are due in 2030."]
    assert writer.label_found("GAAP EPS", items)
    assert writer.label_found("2.30% senior notes", items)
    assert not writer.label_found("4.85% senior notes", items)  # a number the row's items do not hold
    assert not writer.label_found("Non-GAAP EPS", items)  # a word the row's items do not hold
    assert not writer.label_found("Total", [])
    claim = {"id": "a.c1", "text": items[0], "passage": items[0], "source": "s"}
    ev = writer.evidence([claim], [])
    row = {"cells": [{"text": "GAAP EPS", "cites": []}, {"text": "$16.70", "cites": ["a.c1"]},
                     {"text": "Not given", "cites": []}]}  # fmt: skip
    draft = {"sections": [{"key": "financials", "paragraphs": [], "meaning": {"heading": "", "sentences": []},
                           "tables": [{"title": "Earnings", "columns": ["Measure", "FY2025", "FY2024"], "rows": [row]}]}]}  # fmt: skip
    clean, dropped = writer.check_report(draft, ev)
    cells = clean["sections"][0]["tables"][0]["rows"][0]["cells"]
    assert [c["text"] for c in cells] == ["GAAP EPS", "$16.70", writer.MISSING] and dropped == []
    bad = {"cells": [{"text": "Non-GAAP EPS", "cites": []}, {"text": "$16.70", "cites": ["a.c1"]}]}
    draft["sections"][0]["tables"][0]["rows"] = [row, bad]
    clean, dropped = writer.check_report(draft, ev)
    assert len(clean["sections"][0]["tables"][0]["rows"]) == 1  # a row whose label fails is removed whole
    assert dropped[-1]["reason"] == "table row removed: its label did not pass"
    assert writer.style_amounts("exposure of \u20ac3,430 million") == "exposure of \u20ac3.43 billion"


def test_units_stated_once_above_the_notes_reach_a_table_far_below() -> None:
    head = ["Notes to the financial statements", "(amounts in millions, except share and per share data)"]
    table = ["Revenue by segment", "Segment | 2026 | 2025", "Widgets | 410 | 380"]
    text = chr(10).join([*head, *["A sentence of the notes."] * 300, *table])
    near = verify.context_for("Widgets | 410 | 380", text)
    assert "(amounts in millions, except share and per share data)" in near
    mixed = chr(10).join(["(in thousands)", *head, *["A sentence of the notes."] * 300, *table])
    assert "units line" not in verify.context_for("Widgets | 410 | 380", mixed)  # two scales above: not guessed
    assert not verify.UNITS_LINE_RE.fullmatch("Revenue in millions rose because of higher volume in the year.")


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
    saved = {"claims": [{"id": "c1"}], "figures": [], "withdrawn": ["c2"]}  # a file from before ids were kept
    (tmp_path / "agents" / "repairs" / "business.json").write_text(json.dumps(saved), encoding="utf-8")
    assert research.repair_pending(tmp_path, "business", failed) == [{"id": "business.c3"}]
    saved["asked"] = ["c1", "c2", "c3"]  # c3 was asked about and the agent returned nothing for it
    (tmp_path / "agents" / "repairs" / "business.json").write_text(json.dumps(saved), encoding="utf-8")
    assert research.repair_pending(tmp_path, "business", failed) == []


def test_a_sentence_that_repeats_its_neighbour_is_removed() -> None:
    long = "According to the trade body, trucking is a 906 billion dollar industry, and motor carriers delivered more than 72% of all domestic freight tonnage."
    short = "According to the trade body, motor carriers delivered more than 72% of all domestic freight tonnage."
    other = "According to the trade body, motor carriers delivered more than 68% of all domestic freight tonnage."
    assert writer.repeats(short, long) and not writer.repeats(long, short)
    assert not writer.repeats(other, long)  # another number is another fact
    assert not writer.repeats("Revenue rose.", "Revenue rose in the year.")  # too short to judge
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
    text = "GAAP diluted earnings per share were $16.70 in fiscal 2025."
    ev = writer.evidence([{"id": "a.c1", "text": text, "passage": text, "source": "s"}], [])
    rows = [{"cells": [{"text": "GAAP EPS", "cites": []}, {"text": "$16.70", "cites": ["a.c1"]}, {"text": "n/a", "cites": []}]},
            {"cells": [{"text": "GAAP diluted earnings per share", "cites": ["a.c1"]}, {"text": "-", "cites": []},
                       {"text": "not given", "cites": []}]}]  # fmt: skip
    draft = {"sections": [{"key": "financials", "paragraphs": [], "meaning": {"heading": "", "sentences": []},
                           "tables": [{"title": "Earnings", "columns": ["Measure", "FY2025", "FY2024"], "rows": rows}]}]}  # fmt: skip
    clean, _ = writer.check_report(draft, ev)
    kept = clean["sections"][0]["tables"][0]["rows"]
    assert [[c["text"] for c in r["cells"]] for r in kept] == [["GAAP EPS", "$16.70", writer.MISSING]]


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


def test_beta_is_the_slope_of_weekly_returns() -> None:
    import datetime as dt

    from metis_lite import market

    days = [(dt.date(2023, 1, 6) + dt.timedelta(weeks=n)).isoformat() for n in range(140)]
    moves = [0.01, -0.02, 0.015, 0.0, -0.005, 0.03, -0.01]
    index, stock = [(days[0], 100.0)], [(days[0], 50.0)]
    for n, day in enumerate(days[1:]):
        r = moves[n % len(moves)]
        index.append((day, index[-1][1] * (1 + r)))
        stock.append((day, stock[-1][1] * (1 + 2 * r)))  # the share moves twice as far as the index each week
    found = market.weekly_beta(stock, index)
    assert found and found["raw"] == pytest.approx(2.0) and found["weeks"] == 139 and found["end"] == days[-1]
    gap = market.weekly_beta(stock[:60] + stock[61:], index)
    assert gap and gap["weeks"] == 137 and gap["raw"] == pytest.approx(2.0)
    split = [(d, p / 2 if d >= days[70] else p) for d, p in stock]  # a two-for-one split in unadjusted prices
    after = market.weekly_beta(split, index)
    assert after and after["raw"] == pytest.approx(2.0) and after["weeks"] == 138  # the split week is left out
    assert market.weekly_beta(stock[:60], index[:60]) is None  # less than two years of weeks


def test_market_data_is_saved_once_and_fails_plainly(tmp_path: Path, monkeypatch: Any) -> None:
    from metis_lite import market

    calls = []

    def fake(path: str, **params: str) -> Any:
        calls.append(path)
        return [{"date": "2026-11-13", "year10": 4.9}, {"date": "2026-11-17", "year10": 5.1}, {"date": "2026-11-16"}]

    monkeypatch.setattr(market, "_get", fake)
    want = {"rate": 5.1, "date": "2026-11-17", "source": market.RATES_SOURCE}
    assert market.risk_free(tmp_path, "2026-11-17") == want
    assert market.risk_free(tmp_path, "2026-11-17") == want and calls == ["treasury-rates"]  # the saved copy is reused
    monkeypatch.undo()  # the real request function again, with no key set
    monkeypatch.setattr(market, "api_key", lambda: "")
    other = tmp_path / "other"
    other.mkdir()
    assert market.risk_free(other, "2026-11-17") == {"error": "no Treasury yield was fetched: no FMP_API_KEY is set"}
    assert market.beta("EXM", other, "2026-11-17") == {"error": "no beta was worked out: no FMP_API_KEY is set"}
    assert market.latest_close("EXM", other) == {"error": "no price was fetched: no FMP_API_KEY is set"}


def test_agents_are_asked_only_for_what_they_quote() -> None:
    from metis_lite import calc, research

    spec = next(s for s in research.SPECS if s.name == "financials")
    asked = research.schema_for(spec, bank=False)["properties"]["figures"]["items"]["properties"]["metric"]["enum"]
    assert "revenue" in asked and not set(asked) & set(calc.EXTRA_METRICS)  # code reads those from SEC data
    assert "interest_expense" not in research.system_prompt(spec, bank=False)
    company = {"name": "Example Co", "ticker": "EXM", "cik": 1, "sic_description": "Widgets", "fiscal_year_end": "1231",
               "as_of": "2026-11-17"}  # fmt: skip
    sources = [{"id": "sources/sec/10-K_item-8.txt", "title": "Annual report: Item 8", "chars": 10},
               {"id": "sources/sec/structured-data.txt", "title": "SEC structured data", "chars": 10, "structured": True}]  # fmt: skip
    prompt = research.task_prompt(spec, company, None, sources)
    assert "10-K_item-8.txt" in prompt and "structured-data.txt" not in prompt


def test_the_valuation_agent_does_not_choose_a_rate_code_worked_out(tmp_path: Path, monkeypatch: Any) -> None:
    from metis_lite import agents, research

    seen: dict[str, Any] = {}

    def fake(name: str, **kw: Any) -> agents.RunResult:
        seen.update(kw)
        names = kw["schema"]["properties"]["assumptions"]["items"]["properties"]["name"]["enum"]
        return agents.RunResult(name, kw["model"], True, 1.0, 0.1, output={"assumptions": [
            {"name": n, "lower": 2, "base": 2.5, "upper": 3, "reason": "r", "evidence": ["calc:x"]} for n in names]})  # fmt: skip

    monkeypatch.setattr(agents, "run_claude", fake)
    company = {"name": "Example Co", "ticker": "EXM", "playbook": None}
    rate = {"name": "discount_rate", "lower": 8.2, "base": 8.2, "upper": 8.2, "evidence": ["calc:cost_of_capital"],
            "derived": True, "reason": "Worked out by code."}  # fmt: skip
    latest = [{"id": "ttm_revenue", "label": "Revenue, twelve months to 2026-09-30", "display": "$1.28 billion"}]
    out = research.choose_assumptions(tmp_path, company, {}, [], lambda a: "", log=lambda m: None, fixed=[rate],
                                      latest=latest)  # fmt: skip
    assert out is not None
    by = {a["name"]: a for a in out}
    assert by["discount_rate"] == rate and set(by) == set(research.DCF_ASSUMPTIONS)
    assert "discount_rate" not in seen["schema"]["properties"]["assumptions"]["items"]["properties"]["name"]["enum"]
    assert "discount_rate: worked out by code from market data at 8.2%" in seen["prompt"]
    assert "calc:ttm_revenue | Revenue, twelve months to 2026-09-30 | $1.28 billion" in seen["prompt"]
    assert by["terminal_growth"]["evidence"] == ["calc:x"] and "terminal_growth (reason needed" in seen["prompt"]
    seen.clear()  # asked again with the same task: the saved answer is used and no agent runs
    again = research.choose_assumptions(tmp_path, company, {}, [], lambda a: "", log=lambda m: None, fixed=[rate],
                                        latest=latest)  # fmt: skip
    assert again == out and seen == {}
    cache = tmp_path / "assumptions.json"
    legacy = json.loads(cache.read_text("utf8"))
    del legacy["reason_check_version"]
    for a in legacy["assumptions"]:
        if a["name"] == "revenue_growth":
            a.update(plain=True, evidence=[], reason="no company-specific basis found")
        if a["name"] == "operating_margin":
            a["base"] = 17
    cache.write_text(json.dumps(legacy), encoding="utf8")
    reconsidered = research.choose_assumptions(
        tmp_path, company, {}, [], lambda a: "", log=lambda _: None, fixed=[rate], latest=latest
    )
    assert "Reconsider only these assumptions: revenue_growth." in seen["prompt"]
    by = {a["name"]: a for a in reconsidered}
    assert not by["revenue_growth"].get("plain") and by["operating_margin"]["base"] == 17


def test_report_shows_how_the_rate_was_worked_out_and_what_it_moves() -> None:
    from dataclasses import asdict

    from metis_lite import calc, report

    def fig(metric: str, end: str, value: float, ptype: str = "fiscal_year") -> dict[str, Any]:
        return {"id": f"{metric}-{end}", "metric": metric, "period_type": ptype, "period_end": end, "value": value}

    figs = [fig("revenue", "2024-12-31", 100.0), fig("revenue", "2025-12-31", 110.0),
            fig("operating_income", "2025-12-31", 22.0), fig("diluted_shares", "2025-12-31", 10.0),
            fig("diluted_eps", "2025-12-31", 1.1), fig("interest_expense", "2025-12-31", 1.0),
            fig("cash_and_equivalents", "2025-12-31", 30.0, "balance_sheet_date"),
            fig("long_term_debt", "2025-12-31", 20.0, "balance_sheet_date")]  # fmt: skip
    hist = calc.history(figs, bank=False)
    price = {"price": 26.0, "date": "2026-11-17", "source": "a price source"}
    at_close = calc.market_calcs(figs, hist, price, bank=False)
    capital = calc.cost_of_capital(figs, [*hist, *at_close], {"rate": 4.0, "date": "2026-11-17", "source": "a rates source"},
                                   {"raw": 1.0, "weeks": 260, "end": "2026-11-14", "index": "an index", "source": "s"}, False)  # fmt: skip
    rate = calc.derived_rate(capital, bank=False)
    assert rate is not None
    chosen = [{"name": n, "lower": v[0], "base": v[1], "upper": v[2], "reason": "r", "evidence": []} for n, v in
              {"revenue_growth": (2, 5, 8), "operating_margin": (15, 20, 25), "tax_rate": (20, 20, 20),
               "reinvestment_rate": (40, 30, 20), "terminal_growth": (2.5, 2.5, 2.5)}.items()]  # fmt: skip
    val = calc.valuation(figs, hist, [*chosen, rate], False, price)
    assert val["problems"] == []
    calcs = [asdict(k) for k in [*hist, *at_close, *capital]]
    page = report.valuation_block(val, price, calcs)
    assert "Discount rate (worked out by code from market data)" in page and "Equity beta" in page
    assert "Model value per share at other rates" in page and f"{rate['base']:g}% (base)" in page
    assert "worked out by code from market data</span>" in page  # in place of a company history for the rate
    assert (
        'data-c="calc:risk_free_rate calc:equity_beta calc:cost_of_equity calc:cost_of_debt calc:cost_of_capital">discount rate'
        in page
    )
    assert "It starts from the fiscal year to 2025-12-31." in page
    assert "Illustrative model value per share" not in page
    val["assumptions"]["operating_margin"].update(plain=True, reason="no company-specific basis found")
    illustrative = report.valuation_block(val, price, calcs)
    assert "Illustrative model value per share" in illustrative
    assert "Company-specific support is missing for operating margin." in illustrative
    old = {k: v for k, v in val.items() if k not in ("sensitivity", "base_period")}  # a run saved before this change
    assert "at other rates" not in report.valuation_block(old, price, [asdict(k) for k in [*hist, *at_close]])


def test_report_states_what_code_found_in_the_figures(tmp_path: Path) -> None:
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
    review = {"complete": True, "version": pipeline.REVIEW_VERSION, "draft_sha": None, "rewrites": {},
              "verdicts": {writer.unit_key(first): {"verdict": "supported", "reason": "ok"}}}  # fmt: skip
    (run / "writer_review.json").write_text(json.dumps(review), encoding="utf-8")
    checks = {"checked": 5, "confirmed": 3, "filled": 12, "differs": ["Net income for the period to 2025-12-31: x."],
              "derived_operating_income": ["2025-12-31"], "tax_signs_fixed": 2,
              "figure_checks": ["Gross profit is larger than revenue for the year to 2025-12-31."]}  # fmt: skip
    (run / "data_checks.json").write_text(json.dumps(checks), encoding="utf-8")
    page = pipeline.layout(run).read_text(encoding="utf-8")
    assert "Code confirmed 3 of the 5 figures the agents quoted" in page and "read 12 more figures from it" in page
    assert "3 stand there with the same value, and 1 was not found under the data tags code looks for" in page
    assert "A quoted figure differs from the structured data. Net income for the period to 2025-12-31: x." in page
    assert "prints no operating income line" in page and "2 income tax figures are printed in brackets" in page
    assert "A check by code on the figures: Gross profit is larger than revenue" in page
    (run / "data_checks.json").write_text(json.dumps({"tax_signs_fixed": 0, "figure_checks": []}), encoding="utf-8")
    assert "was not read for this report" in pipeline.layout(run).read_text(encoding="utf-8")


def test_formula_only_keeps_saved_claims_and_checker_results(tmp_path: Path, monkeypatch: Any) -> None:
    run = make_run(tmp_path)
    original = {"claims": [{"saved": "verified evidence"}], "data_checks": {"original": True}}
    for name, data in original.items():
        pipeline._write(run / f"{name}.json", data)
    pipeline._write(run / "valuation.json", {"assumptions": {}})
    pipeline._write(run / "assumptions.json", {})
    monkeypatch.setattr(pipeline.market, "fiscal_close", lambda *args: None)
    company = {"name": "Example", "ticker": "TEST", "cik": 1, "playbook": "", "as_of": "2026-11-18"}
    assert pipeline.finish(run, company, [], [], lambda _: None, lambda _: None, refresh=True, formula_only=True)
    assert (run / "valuation-fixed.json").exists()
    assert {name: pipeline._read(run / f"{name}.json") for name in original} == original
    assert not (run / "consensus.json").exists()
