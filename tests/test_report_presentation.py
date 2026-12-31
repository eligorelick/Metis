"""Presentation and publication tests for the saved M5 records."""

import re
from pathlib import Path
from xml.etree import ElementTree

import pytest
from test_report_integrity import saved_run

from metis_lite import market, pipeline, report, report_presentation, scorecard, verify


@pytest.mark.parametrize(
    ("close", "letter"),
    [(80, "A"), (80.01, "B"), (100, "B"), (100.01, "C"), (130, "C"), (130.01, "D"), (260, "D"), (260.01, "F")],
)
def test_valuation_letter_places_the_close_against_the_case_values(close: float, letter: str) -> None:
    company = {"ticker": "TEST", "cik": 1, "as_of": "2026-10-01"}
    cases = {"lower": {"per_share": 80}, "base": {"per_share": 100}, "upper": {"per_share": 130}}
    valuation = {
        "ticker": "TEST",
        "currency": "USD",
        "scenarios": cases,
        "valuation_date": "2026-09-30",
        "shares": {"confidence": "Standard"},
        "share_basis": "common",
        "market_rate": {"status": "derived", "confidence": "Verified"},
        "calcs": [{"id": "value_per_share_base", "inputs": ["filed"]}],
    }
    price = {
        "ticker": "TEST",
        "date": "2026-09-30",
        "price": close,
        "basis": "as_traded_close",
        "security_type": "common_share",
        "instrument": "XNYS:TEST",
        "equivalence_source": "matched SEC issuer and share class",
        "share_basis": "common",
        "source": "test quote",
        "currency": "USD",
    }
    grade = scorecard._market_score(company, valuation, price, [], "general", {"filed"})["valuation"]
    assert grade["grade"]["letter"] == grade["letter"] == letter and grade["value"] == close / 100
    evidence: dict = {}
    html = report_presentation._market_grade_block({"valuation": grade}, evidence)
    assert scorecard.VALUATION_RULE in html and "Bear $80.00 · base $100.00 · bull $130.00" in html
    assert ("premium" if close > 100 else "discount" if close < 100 else "at parity") in html
    notes = evidence["report:market:valuation"]["text"]
    assert "market:valuation_close" in evidence["report:market:valuation"]["inputs"]
    assert evidence["market:valuation_close"]["value"] == close
    assert "2026-09-30" in evidence["market:valuation_close"]["label"]
    assert "share_basis" not in notes and "model_quote" not in notes and "2026-09-30" in notes
    if close == 130.01:
        assert "The close is $0.01 above the bull value" in html
    if close == 130:
        assert "at the bull value" in html
    # A bear case without a value counts as zero, and one without a bull case leaves no room above the base.
    del cases["lower"], cases["upper"]
    thin = scorecard._market_score(company, valuation, price, [], "general", {"filed"})["valuation"]
    assert thin["letter"] == ("B" if close <= 100 else "D" if close <= 200 else "F")
    thin_html = report_presentation._market_grade_block({"valuation": thin}, {})
    assert "Bear unavailable, counted as $0 · base $100.00 · bull unavailable, counted as the base value" in thin_html
    rejected = scorecard._market_score(company, valuation, {**price, "currency": "EUR"}, [], "general", {"filed"})
    assert rejected["valuation"]["letter"] is None


def test_case_sales_use_the_last_explicit_year_before_the_perpetuity() -> None:
    rows = [{"end": f"{2027 + i}-09-30", "revenue": (i + 1) * 1e12} for i in range(11)]
    text = report_presentation._projected_sales(rows)
    assert "$1.00 trillion for the fiscal year ending 2027-09-30" in text
    assert "$10.00 trillion for the fiscal year ending 2036-09-30" in text
    assert "2037" not in text
    assert report_presentation._projected_sales([{"common_equity": 500.0}] * 11) == ""
    stub = report_presentation._projected_sales([{**rows[0], "duration": 0.25}, *rows[1:]])
    assert "for the remainder of the fiscal year ending 2027-09-30" in stub


def test_prose_keeps_small_share_counts_and_the_punctuation_after_an_amount() -> None:
    text = "Awards of up to 63,743 shares vest. A grant of $1,605,345, gross of tax. Cash was $1,605,345."
    assert report_presentation.readable_text(text) == text  # an amount as a source wrote it keeps its digits
    # AAPL, 2026-12-01: the filing's coupons and the MD&A's total printed as "0.5%–4.8%" and "$136.90 billion".
    quoted = "Notes at 0.500%–4.850%, 4.650% notes due 2028, about 60% of sales and $136.9 billion of cash."
    assert report_presentation.readable_text(quoted) == quoted
    assert report_presentation.readable_text("A margin of 33.0412345%.") == "A margin of 33.0%."  # a machine value
    assert report_presentation.amount(6_300, "shares") == "6,300 shares"


def _slot(slot_id: str, score: float | None, reason: str) -> dict:
    keys = ("findings", "adverse", "inventory_gaps", "searches", "candidates", "unresolved_hits")
    return {"id": slot_id, "score": score, "reason": reason, **{key: [] for key in keys}}


def _factor(factor_id: str, status: str, slots: list[dict] | None = None, **fields) -> dict:
    grade = {
        "status": status,
        "letter": "B",
        "coverage": 100.0,
        "score": 50.0,
        "observed_weight": 1,
        "weight": 1,
    }
    shape = {"slots": slots} if slots is not None else {"label": "Reported operating margin", "unit": "percent"}
    return {"id": factor_id, "label": factor_id, "grade": grade, "reason": "Three five-point evidence slots.",
            "calculation_ids": [], "positive": [], "negative": [], **shape, **fields}  # fmt: skip


def test_qualitative_factors_explain_their_slots_without_internal_wording() -> None:
    worst = "Worst applicable anchor from the dated findings."
    slots = [_slot("retention", 0, worst), _slot("pricing", None, "No substantiated economic finding.")]
    html = report_presentation.factor_block(_factor("moat", "graded", slots), {}, {})
    assert '<b data-grade="moat">B</b> · Graded on 1 of 2 evidence areas</p>' in html
    assert "missing or could not be verified" not in html and worst not in html
    assert "<h4>Customer retention and switching costs</h4><p>Scored on the weakest finding below.</p>" in html
    assert "</h4><p>The research found too little checked evidence for this grade.</p>" in html


def test_the_matter_that_decides_a_letter_stands_right_under_the_grade() -> None:
    note = "Without this one matter the letter would be B instead of F: A payment."
    factor = _factor("leadership", "graded", [_slot("controls_audit", 0, "Checked")], notes=[note])
    html = report_presentation.factor_block(factor, {}, {})
    assert note in html and html.index(note) < html.index("<h4>")


def test_factor_evidence_preserves_zero_and_explains_missing_areas_as_text() -> None:
    slots = [_slot("retention", 0, "Checked"), _slot("pricing", None, "No substantiated economic finding.")]
    slots[1]["inventory_gaps"] = ["Missing renewal data"]
    factor = _factor("moat", "graded", slots, positive=["Existing contracts renewed."])
    ev: dict = {}
    report_presentation.factor_block(factor, {}, ev)
    text = ev["report:factor:moat"]["text"]
    assert "Customer retention and switching costs" in text and "0 points" in text
    assert "ungraded" in text and "Missing renewal data" in text
    assert "Existing contracts renewed." in text and "[" not in text and "None" not in text


def test_business_note_keeps_the_capital_of_a_name_after_a_colon() -> None:
    reason = "Same-period external industrial debt, liquidity and assets for captive finance could not be reconciled."
    blank = {"id": "balance_sheet", "label": "Balance sheet", "score": None, "reason": reason, "unavailable": [reason]}
    note = report_presentation.business_note({"business": {"status": "graded"}, "factors": [blank]})  # type: ignore
    assert "Balance sheet was not graded: Métis could not read" in note


def test_business_note_says_in_plain_sentences_what_could_not_be_graded() -> None:
    none, hit = "No substantiated economic finding.", "One or more adverse checklist candidates remain unclassified."
    moat = [_slot("retention", None, none), _slot("pricing", None, hit), _slot("cost_distribution", 100, "")]
    lead = [_slot(slot, None, none) for slot in ("controls_audit", "rights_related", "delivery")]
    acquisition = "Material acquisition affects comparability; comparable organic revenue is unavailable."
    factors = [
        _factor("growth", "withheld", score=None, unavailable=[acquisition]),
        *(
            _factor(key, "graded", score=60.0)
            for key in ("profitability", "cash_generation", "balance_sheet", "capital_allocation")
        ),
        _factor("moat", "graded", moat, score=100.0, label="Moat"),
        _factor("leadership", "withheld", lead, score=None, label="Leadership and governance"),
    ]
    card = {"business": {"status": "graded", "letter": "B", "reason": ""}, "factors": factors}
    assert report_presentation.business_note(card) == (  # type: ignore[arg-type]
        "Graded on 5 of 7 factors. Growth was not graded: an acquisition may account for much of the sales growth, "
        "so a rule withholds the growth grade. Leadership and governance was not graded: the research found too little checked "
        "evidence for this grade. Within moat, customer retention and switching costs was not graded: the research "
        "found too little checked evidence for this grade. Within moat, pricing durability was not graded: a filing "
        "passage that may show a weakness was not settled by a checked finding."
    )
    full = [_factor(f["id"], "graded", f.get("slots"), score=60.0, label=f["label"]) for f in factors]
    full[-1]["slots"] = [_slot(slot, 100, "") for slot in ("controls_audit", "rights_related", "delivery")]
    assert report_presentation.business_note({**card, "factors": full}) == (  # type: ignore[arg-type]
        "Graded on all 7 factors. Within moat, customer retention and switching costs was not graded: the research "
        "found too little checked evidence for this grade. Within moat, pricing durability was not graded: a filing "
        "passage that may show a weakness was not settled by a checked finding."
    )
    withheld = {"status": "withheld", "letter": None, "reason": "Only 3 of the 5 financial factors could be measured."}
    assert report_presentation.business_note({**card, "business": withheld}) == withheld["reason"]  # type: ignore[arg-type]


def test_summary_names_a_qualitative_factor_once_and_labels_its_finding() -> None:
    finding = "Management concluded internal control over financial reporting was effective."
    leadership = _factor("leadership", "graded", [], score=90.0, label="Leadership", positive=[finding])
    margin = _factor("profitability", "graded", score=20.0, value=3.9)
    html = report_presentation.explain({"factors": [leadership, margin]}, {"name": "Costco"}, {}, {})  # type: ignore[typeddict-item]
    assert (
        "strongest measured factor was leadership. Profitability was the weakest. Reported operating margin was 3.9%."
        in html
    )
    assert f'<span class="origin">AI judgment</span>{finding}' in html
    for factors in ([margin], [margin, {**leadership, "score": 20.0}]):  # one factor or a tie has no strongest
        assert "strongest" not in report_presentation.explain({"factors": factors}, {"name": "Costco"}, {}, {})  # type: ignore[typeddict-item]


def test_grade_box_prints_each_finding_once_without_a_repeated_stance_or_calculated_tag() -> None:
    # AAPL, 2026-12-01: "CalculatedB", and the Fortune finding printed twice as "Adverse · Adverse: Fortune reported ...".
    text = "Adverse: Fortune reported that Apple faced supply constraints."
    found = {"id": "f", "fingerprint": "f", "stance": "adverse", "reason": text, "passage": "Supply was constrained.",
             "url": "https://fortune.example/a", "filed": "2026-11-02", "source": "web"}  # fmt: skip
    slot = {**_slot("cost_distribution", 0, ""), "adverse": [found], "findings": [found]}
    moat = _factor("moat", "graded", [slot], score=0.0, label="Moat", negative=[text])
    cash = _factor("cash_generation", "graded", score=100.0, value=26.7)
    sources = {"web": {"kind": "web", "host": "fortune.example"}}
    html = report_presentation.explain({"factors": [cash, moat]}, {"name": "Apple"}, sources, {})  # type: ignore[typeddict-item]
    assert html.count("Fortune reported") == 1 and "Adverse · Fortune reported that Apple" in html
    assert "Calculated" not in html and "AI judgment" in html
    card = {"status": "calculated", "business": {"status": "graded", "letter": "B", "reason": "", "score": 65.0, "coverage": 100.0}, "factors": [cash],
            "fundamentals": {"status": "graded", "letter": "A"}, "market": {}}  # fmt: skip
    assert "Calculated" not in report_presentation.scorecard_block(card, {"name": "Apple"}, {}, {})  # type: ignore[arg-type]


def test_orders_read_as_compliance_and_an_industry_wide_cost_shows_no_position() -> None:
    # AAPL, 2026-12-01: the EU fine and the Epic injunction appeared under "Delivery on commitments", and a supply
    # shortage every phone maker faced was read as Apple's cost weakness.
    from metis_lite import scorecard_evidence

    assert report_presentation.SLOT_NAMES["delivery"] == "Commitments and compliance"
    assert "hits rivals equally shows nothing" in scorecard_evidence.GUIDES["cost_distribution"]


def test_rival_table_leaves_out_dash_only_rows_and_says_once_how_rivals_were_named() -> None:
    from metis_lite import report

    def row(name, **cells):
        return {"name": name, "year": "2025-12-31", "basis": {"text": "named as a competitor elsewhere", "cites": [name]},
                **{k: {"text": v, "cites": [k]} for k, v in cells.items()}, "pe": {"text": "—", "cites": []}}  # fmt: skip

    html = report.rival_block([row("Apple", revenue="$416.16 billion"), row("Alphabet", revenue="$402.84 billion"),
                               row("Samsung"), row("Xiaomi")])  # fmt: skip
    assert "Alphabet" in html and "Samsung" not in html and "Xiaomi" not in html
    assert "How it is named" not in html and html.count("named as a competitor elsewhere") == 1
    assert 'data-c="Alphabet">Alphabet</button>' in html and "A dash means" in html
    assert "For a bank" not in html  # AMZN, December 2026: the bank definition appeared under a retailer's table
    bank = report.rival_block([{**row("JPM", revenue="$182.45 billion"), "margin_kind": "Net margin"}, row("Citi")])
    assert "For a bank, revenue is net interest income" in bank
    css = report.CSS
    assert "td.n{white-space:nowrap}" in css and ".narrative td.n" not in css and ".analyst tbody th{" not in css


def test_cover_labels_the_three_model_values_and_puts_the_close_on_its_own_row() -> None:
    from metis_lite import report

    graded = {"status": "withheld", "market": {"valuation": {"status": "graded", "value": 2.4, "inputs": [
        {"price": {"price": 351.19, "date": "2026-12-01"}}]}}}  # fmt: skip
    model = {
        "valuation_date": "2026-09-30",
        "scenarios": {case: {"per_share": v} for case, v in (("lower", 100.05), ("base", 118.39), ("upper", 146.17))},
    }
    cover = report._cover_data(graded, model)  # type: ignore[arg-type]
    assert "The close is $205.02 above the bull value." in cover
    values = cover.split('<p class="cover-label">Model value per share · 2026-09-30</p><dl>', 1)[1].split("</dl>", 1)[0]
    assert [n for n in ("$100.05", "$118.39", "$146.17", "$351.19") if n in values] == ["$100.05", "$118.39", "$146.17"]
    assert '<dl class="cover-price"><div><dt>Closing price</dt><dd>$351.19<small> on 2026-12-01</small>' in cover


def test_large_amounts_read_in_trillions() -> None:
    from metis_lite.figures import fmt

    assert fmt(5_103_557_032_058.96, "usd") == "$5.10 trillion"
    assert report_presentation.amount(1.24e12, "USD") == "$1.24 trillion"


def test_withheld_reasons_keep_the_saved_cause_and_read_as_sentences() -> None:
    missing = "Métis could not establish the discount rate. It needs a dated Treasury yield."
    assert (
        report_presentation._plain_reason([missing, "The Treasury feed is down."])
        == missing + " The grade is withheld."
    )
    dated = report_presentation._plain_reason(["No eligible fiscal-year observations at 2026-03-31."], grade=False)
    assert dated == "The financial figures needed for this grade are missing or cannot be compared for March 31, 2026."
    undated = report_presentation._plain_reason(["No eligible fiscal-year observations."], grade=False)
    assert undated == "The financial figures needed for this grade are missing or cannot be compared."


@pytest.mark.parametrize(
    ("reason", "printed"),
    [
        ("Filed carrying borrowings could not be established", "Métis could not work out from the filings how much the company owed"),
        ("Filed cash and current liquid investments could not be established", "Métis could not work out from the filings how much cash and short-term investments the company held"),
        ("Filed preferred equity could not be established", "Métis found no reliable balance in the filings for an item that affects share value"),
        ("No eligible cet1_ratio for", "Métis could not read both the bank's CET1 capital ratio and its required minimum with all buffers from the filings for"),
        ("No eligible common_cash_dividends_declared for", "Métis could not read the dividends declared on common shares from the filings for"),
        ("No eligible dividends_paid for", "Métis could not read the dividends paid on common shares from the filings for"),
        ("The filed cash flow statement does not settle the buybacks of the year ended", "Métis could not read the dividends or buybacks on the filed cash flow statement for"),
        ("No eligible gross_loans for", "Métis could not read the bank's total loans from the filings for"),
        ("No eligible filed capital spending or zero for", "Métis could not read capital spending from the filings for"),
        ("No eligible operating income for", "The filings give no operating income for the whole company that can be used for"),
    ],
)  # fmt: skip
def test_a_figure_that_was_not_read_is_not_blamed_on_the_filings(reason: str, printed: str) -> None:
    dated = reason if reason.endswith(" for") else reason + " at"
    when = " December 31, 2025." if printed.endswith(" for") else " on December 31, 2025."
    assert report_presentation._plain_reason([f"{dated} 2025-12-31."], grade=False) == printed + when


def test_financial_inputs_show_each_dated_amount_once_and_label_reader_rows_plainly() -> None:
    authority = {"start": "2023-04-01", "end": "2024-03-31", "source": "reader-inventory/10-K.txt"}
    row = {"metric": "dividends_paid", "value": 35_298_000.0, "unit": "USD", "authority": authority}
    inputs = [
        {**row, "id": "sec_data.dividends_paid", "confidence": "Standard"},
        {**row, "id": "reader:1", "confidence": "Verified"},
    ]
    sources = {"reader-inventory/10-K.txt": {"reader_inventory": True}}
    html = report_presentation.factor_block(_factor("capital_allocation", "graded", inputs=inputs), sources, {})
    assert html.count("Dividends paid $35.3 million") == 1
    assert "Verified · Located by AI</span>" in html


def test_estimated_historical_balance_displays_sensitivity_beside_component() -> None:
    basis = "No separate borrowings reported. Assigning all unclassified liabilities to debt would deduct 35,529,000 USD from equity."
    row = {
        "name": "carrying borrowings",
        "value": 0,
        "inputs": [],
        "confidence": "Estimated",
        "basis": basis,
        "period_end": "2025-12-31",
    }
    case = {"per_share": 10, "delta_from_base": 0, "rows": [], "driver_delta_from_base": {}}
    val = {
        "method": "discounted cash flow",
        "valuation_date": "2025-12-31",
        "knowledge_cutoff": "2026-02-01",
        "starting_state": {"value": 100, "inputs": [], "period": "2025-12-31"},
        "shares": {"value": 10, "inputs": [], "period_end": "2025-12-31"},
        "equity_bridge": {"components": [row]},
        "scenarios": {k: case for k in ("lower", "base", "upper")},
        "assumptions": {},
    }
    rendered = report_presentation.case_block(val, {})
    assert "carrying borrowings $0 as of 2025-12-31." in rendered
    assert "would deduct $35.5 million from equity." in rendered


def test_case_changes_give_small_percentage_point_deltas_enough_precision() -> None:
    case = {"per_share": 10, "delta_from_base": 0, "rows": [], "drivers": {"growth": 2.5}}
    deltas = {"lower": -0.1581, "base": 0, "upper": 0.2507}
    val = {
        "method": "discounted cash flow",
        "valuation_date": "2025-12-31",
        "knowledge_cutoff": "2026-02-01",
        "starting_state": {"value": 100, "inputs": [], "period": "2025-12-31"},
        "shares": {"value": 10, "inputs": [], "period_end": "2025-12-31"},
        "scenarios": {key: dict(case, driver_delta_from_base={"growth": delta}) for key, delta in deltas.items()},
        "assumptions": {
            "growth": {
                "reason": "Based on annual sales.",
                "cases": {
                    k: {"value": 2.5 + delta, "inputs": [], "source_type": "company"} for k, delta in deltas.items()
                },
            }
        },
    }
    rendered = report_presentation.case_block(val, {})
    assert rendered.index("Assumptions and rates") < rendered.index("+0.25 percentage points")
    assert "+0.25 percentage points" in rendered
    assert "-0.16 percentage points" in rendered


@pytest.mark.parametrize("changed", ["issuer", "cutoff", "grade"])
def test_layout_withholds_swapped_scorecard(tmp_path: Path, changed: str) -> None:
    run = saved_run(tmp_path)
    pipeline._write(run / "writer.json", {"sections": []})
    company = pipeline._read(run / "company.json")
    sources = verify.load_sources(run)
    scorecard.save(run, company, [], [], [], sources, {}, market.scorecard_price(run, company, {}))
    path = run / "scorecard.json"
    before = path.read_bytes()
    page = pipeline.layout(run).read_text(encoding="utf8")
    assert 'id="business-grade"' in page
    assert "Only 0 of the 5 financial factors could be measured" in page and "weighted coverage" not in page
    assert path.read_bytes() == before
    score = scorecard.load(run)
    if changed == "issuer":
        score["ticker"] = "WRONG"
    elif changed == "cutoff":
        score["cutoff"] = "2027-01-01"
    else:
        score["business"].update(letter="A", status="graded")
    pipeline._write(path, score)
    output = pipeline.layout(run)
    assert "Saved scorecard could not be bound" in output.read_text(encoding="utf8")
    assert pipeline.publication(run) == ("partial", output)
    assert pipeline._read(run / "acceptance.json")["saved scorecard matches report evidence"] is False


@pytest.mark.parametrize("issuer_fields", [{"annual_form": "20-F"}, {"sic": "6798"}])
def test_layout_withholds_per_share_values_on_research_routes(tmp_path: Path, issuer_fields: dict) -> None:
    run = saved_run(tmp_path)
    company = {**pipeline._read(run / "company.json"), **issuer_fields}
    pipeline._write(run / "company.json", company)
    pipeline._write(run / "writer.json", {"sections": []})
    pipeline._write(run / "valuation.json", {"scenarios": {"base": {"per_share": 9_999.0}}})
    page = pipeline.layout(run).read_text(encoding="utf8")
    assert "No valuation offered." in page
    assert "$9,999" not in page
    assert 'data-c="calc:value_per_share_' not in page


@pytest.mark.parametrize(
    ("ticker", "reasons", "expected"),
    [
        (
            "UHAL",
            ["The company-specific rate depends on an Estimated input. Scenario values are illustrative."],
            "The rate used to value the shares relies on an estimate",
        ),
        (
            "NTCT",
            [
                "Filed carrying borrowings could not be established at 2026-09-30",
                "Filed carrying borrowings could not be established at 2026-03-31",
            ],
            "Métis could not work out from the filings how much the company owed on September 30, 2026 and March 31, 2026",
        ),
        (
            "NWSA",
            ["aligned operating profit and sales from a comparable starting period are unavailable at 2026-09-30"],
            "Comparable operating profit and sales figures are missing for the period ending September 30, 2026",
        ),
    ],
)
def test_market_grade_plain_reason(ticker: str, reasons: list[str], expected: str) -> None:
    evidence = {}
    raw = " ".join(reasons)
    html = report_presentation._market_grade_block(
        {"valuation": {"status": "unavailable", "reason": raw, "unavailable": [*reasons, *reasons]}}, evidence
    )
    assert html.count(expected) == 1, ticker
    assert raw not in html
    assert raw in evidence["report:market:valuation"]["text"]


def test_missing_price_history_and_unknown_business_evidence_stay_readable() -> None:
    evidence = {}
    raw = "A full year of comparable split-adjusted prices is required. Dividends are excluded."
    market = {"technicals": {"status": "unavailable", "reason": raw, "unbound": True}}
    page = report_presentation.scorecard_block(
        {"status": "unbound", "reason": "Internal reason without a mapping", "market": market}, {}, {}, evidence
    )
    assert "The information needed to make a reliable assessment is missing or could not be verified." in page
    assert "A full year of reliable closing prices that account for stock splits is missing." in page
    assert "Internal reason" not in page and raw not in page
    assert evidence["report:business"]["text"] == "Internal reason without a mapping"
    assert evidence["report:market:technicals"]["text"] == raw


def test_scenarios_point_to_valuation_card_when_reasons_match() -> None:
    raw = "Filed carrying borrowings could not be established at 2026-09-30"
    html = report_presentation.case_block({"problems": [raw]}, {}, valuation_reasons=[raw])
    assert 'href="#valuation-grade"' in html
    assert raw not in html and "September 30" not in html


def test_a_finding_carried_from_an_earlier_report_is_listed_once():
    """The first one counts: Eli Lilly's 2025 earnings, quoted from the same line, stood beside its plan for sales."""
    current = {"fingerprint": "a", "passage": "The Commission fined the Company 500 million and issued\nan order."}
    carried = {"fingerprint": "b", "passage": "The Commission fined the Company 500 million and issued an order."}
    other = {"fingerprint": "c", "passage": "The District Court found the Company in violation of the injunction."}
    assert report_presentation._distinct([current, carried, other]) == [current, other]
    opposite = {**carried, "stance": "adverse"}  # the same words read the other way are a second reading, so both show
    assert report_presentation._distinct([current, opposite]) == [current, opposite]


def test_a_year_before_the_word_shares_is_not_restyled_as_a_share_count() -> None:
    text = "JPMorganChase reported 2025 shares of 11.8% in Markets revenue."
    assert report_presentation.readable_text(text) == text
    assert report_presentation.readable_text("It bought back 296699 shares.") == "It bought back 296,699 shares."
    assert report_presentation.readable_text("Guidance is $10-$15B.") == "Guidance is $10 billion-$15 billion."


def test_charts_deduplicate_fiscal_years_across_issuer_cik_padding():
    figs = [
        {
            "metric": "revenue",
            "period_type": "fiscal_year",
            "period_end": "2024-12-31",
            "value": 100.0,
            "issuer": "0002023554",
            "currency": "USD",
        },
        {
            "metric": "revenue",
            "period_type": "fiscal_year",
            "period_end": "2024-12-31",
            "value": 100.0,
            "issuer": "2023554",
            "currency": "USD",
        },
        {
            "metric": "revenue",
            "period_type": "fiscal_year",
            "period_end": "2025-12-31",
            "value": 120.0,
            "issuer": "0002023554",
            "currency": "USD",
        },
        {
            "metric": "revenue",
            "period_type": "fiscal_year",
            "period_end": "2025-12-31",
            "value": 120.0,
            "issuer": "2023554",
            "currency": "USD",
        },
    ]
    calcs = [
        {"id": "operating_margin_2024-12-31", "value": 20.0, "unit": "percent"},
        {"id": "operating_margin_2025-12-31", "value": 25.0, "unit": "percent"},
        {"id": "free_cash_flow_2024-12-31", "value": 15.0, "unit": "usd"},
        {"id": "free_cash_flow_2025-12-31", "value": 22.0, "unit": "usd"},
    ]
    html = report.charts(figs, calcs)
    assert html.count(">2024-12</text>") == 3 and html.count(">2025-12</text>") == 3


def test_verification_strip_excludes_filing_figures():
    run = {
        "integrity": "verified",
        "claims": [
            {"id": "b.c1", "type": "claim", "agent": "business", "status": "kept", "checker": "claude-sonnet-5-5"},
            {
                "id": "f.1",
                "type": "figure",
                "agent": "filing",
                "status": "kept",
                "checker": "code, filing row and year column",
            },
            {"id": "s.1", "type": "figure", "agent": "sec_data", "status": "kept", "checker": "code"},
        ],
    }
    strip = report._verification_strip(run)
    assert "1 research claims checked, 0 dropped." in strip
    assert "filing row" not in strip


@pytest.mark.parametrize("values", [(-5.0, 7.0, 9.0), (5.0, -7.0, 9.0), (5.0, 7.0, -9.0), (-5.0, -7.0, -9.0)])
def test_a_negative_year_does_not_hide_the_bars_after_it(values: tuple[float, ...]) -> None:
    years = ("2023-12-31", "2024-12-31", "2025-12-31")
    figs = [
        {"metric": "revenue", "period_type": "fiscal_year", "period_end": end, "value": 100.0 + i, "currency": "USD"}
        for i, end in enumerate(years)
    ]
    calcs = [{"id": f"free_cash_flow_{end}", "value": v, "unit": "usd"} for end, v in zip(years, values, strict=True)]
    for drawing in re.findall(r"<svg.*?</svg>", report.charts(figs, calcs)):
        # A browser drops everything after an attribute value that runs into the closing slash.
        ElementTree.fromstring(drawing)
        assert drawing.count("<rect") == 3


def test_two_fiscal_years_ending_in_one_calendar_year_are_labelled_apart() -> None:
    figs = [
        {"metric": "revenue", "period_type": "fiscal_year", "period_end": end, "value": value, "currency": "USD"}
        for end, value in (("2022-01-01", 90.0), ("2022-12-31", 95.0), ("2023-12-30", 99.0))
    ]
    html = report.charts(figs, [])
    assert ">2022-01</text>" in html and ">2022-12</text>" in html and ">2023-12</text>" in html
