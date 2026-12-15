import pytest

from metis_lite.narrative_checks import check_report, check_sentence
from metis_lite.narrative_checks import evidence as bound

# Passages taken from three issuers' own 10-K text in saved development and trial runs.
PASSAGES = {
    "cost.c37": "Paid members 84,100 76,200 at the end of fiscal 2026 and 2024, in thousands.",
    "kalu.c12": "We shipped 1,163.3 million pounds of fabricated aluminum products in 2025.",
    "eog.c4": "During 2025, EOG repurchased 20.6 million shares of common stock for $2.5 billion.",
}


def evidence(*, found: bool = True) -> dict:
    return {
        cid: {"kind": "claim", "text": text, "label_text": text, **({"quoted_passage": text} if found else {})}
        for cid, text in PASSAGES.items()
    }


@pytest.mark.parametrize(
    ("cid", "sentence"),
    [
        ("cost.c37", "Paid members rose from 76,200 thousand in fiscal 2024 to 84,100 thousand in fiscal 2026."),
        ("kalu.c12", "Shipments were 1,163.3 million pounds in 2025."),
        ("eog.c4", "EOG repurchased 20.6 million shares for $2.5 billion in 2025."),
    ],
)
def test_a_number_quoted_from_a_checked_passage_is_accepted(cid, sentence):
    assert check_sentence({"text": sentence, "cites": [cid]}, evidence()) == ""


@pytest.mark.parametrize("cid", list(PASSAGES))
def test_a_number_absent_from_the_passage_or_from_a_passage_not_found_in_its_source_is_rejected(cid):
    assert check_sentence({"text": "The amount was 9,999 million.", "cites": [cid]}, evidence())
    text = PASSAGES[cid]
    assert check_sentence({"text": text, "cites": [cid]}, evidence(found=False))


def test_a_year_in_the_passage_does_not_vouch_for_an_amount_with_the_same_digits():
    assert check_sentence({"text": "EOG repurchased shares for $2,025 million.", "cites": ["eog.c4"]}, evidence())
    assert check_sentence({"text": "EOG repurchased 2,025 shares in 2025.", "cites": ["eog.c4"]}, evidence())


@pytest.mark.parametrize("amount", ["$2025 million", "2025 shares", "2025%", "2025 percent", "$ 2025", "USD 2025"])
def test_year_alone_cannot_substantiate_an_ungrouped_amount(amount):
    assert check_sentence({"text": f"EOG repurchased {amount} in 2025.", "cites": ["eog.c4"]}, evidence())
    passage = f"EOG repurchased {amount} in 2025."
    cited = {"eog.c4": dict(evidence()["eog.c4"], quoted_passage=passage, text=passage)}
    assert not check_sentence({"text": passage, "cites": ["eog.c4"]}, cited)


def test_a_sentence_whose_only_number_is_a_year_needs_no_typed_fact():
    sentence = "An open question is how much of fiscal 2026 sales growth came from gasoline prices."
    assert check_sentence({"text": sentence, "cites": ["cost.c37"]}, evidence()) == ""


def test_a_cited_filing_may_be_named_by_its_filed_date_and_form_but_not_by_an_unstated_fiscal_year():
    passage = "The Vanguard Group 1,415,826,462 9.63%"
    claim = {"id": "c", "text": "Vanguard held 1,415,826,462 shares (9.63%).", "passage": passage, "source": "proxy"}
    ev = bound([claim], [], {"proxy": {"kind": "sec", "filed": "2026-01-08", "content": passage}})
    sentence = "In the proxy filed January 8, 2026, Vanguard held 1,415,826,462 shares (9.63%)."
    assert check_sentence({"text": sentence, "cites": ["c"]}, ev) == ""
    assert check_sentence({"text": sentence.replace("January 8", "January 9"), "cites": ["c"]}, ev)
    assert check_sentence({"text": "Its 10-K lists Vanguard at 9.63%.", "cites": ["c"]}, ev) == ""
    assert check_sentence({"text": "Its FY2025 10-K lists Vanguard at 9.63%.", "cites": ["c"]}, ev)


def test_the_checked_statement_supplies_the_period_and_scale_its_passage_only_implies():
    # COST: the 10-K says "at the end of 2026" in thousands; the checked claim says FY2026 and 84.1M.
    passage = "Membership at the end of 2026 was made up of the following (in thousands): Paid members | 84,100"
    statement = "Total paid members were 84.1M at FY2026 year end."
    ev = {"c": {"kind": "claim", "text": statement, "label_text": statement, "quoted_passage": passage}}
    sentence = "Paid members were 84.1M at the end of fiscal 2026."
    assert check_sentence({"text": sentence, "cites": ["c"]}, ev) == ""
    for old, changed in (("2026", "2025"), ("84.1M", "85.1M")):
        assert check_sentence({"text": sentence.replace(old, changed), "cites": ["c"]}, ev)
    assert check_sentence({"text": sentence, "cites": ["c"]}, {"c": {**ev["c"], "quoted_passage": ""}})  # not found


def test_a_late_excluded_or_undated_source_fails_closed():
    text = "The review remains open."
    company = {"name": "Co", "as_of": "2026-11-26", "excluded_accessions": ["0000000001-26-000009"]}
    sec = {"kind": "sec", "filed": "2026-11-20", "content": text}
    url = "https://www.sec.gov/Archives/edgar/data/1/000000000126000009/x.htm"
    sources = {
        "early": {"kind": "web", "host": "news.example", "published": "2026-11-14", "content": text},
        "filing": sec,
        "late": {"kind": "web", "host": "news.example", "published": "2026-11-27", "content": text},
        "excluded": {**sec, "accession": "0000000001-26-000009"},
        "excluded-by-url": {**sec, "url": url},  # no accession field: it is read from the filing address
        "undated": {"kind": "web", "host": "news.example", "content": text},
        "unfiled": {"kind": "sec", "content": text},
        "malformed": {**sec, "filed": "20 November 2026"},
    }
    claims = [{"id": sid, "text": text, "passage": text, "source": sid} for sid in sources]
    ev = bound(claims, [], sources, company=company, judgments={"scenario:lower": {
        "kind": "scenario", "case": "lower", "label": "Lower scenario", "record": {}}})  # fmt: skip
    sentences = [{"text": text, "cites": [sid]} for sid in sources]
    draft = {"sections": [{"key": "risks", "paragraphs": [{"sentences": sentences}], "tables": []}]}
    clean, dropped = check_report(draft, ev)
    kept = [x["cites"][0] for x in clean["sections"][0]["paragraphs"][0]["sentences"]]
    assert kept == ["early", "filing", "undated", "unfiled", "malformed"]  # undated sources may support prose
    assert len(dropped) == 3
    scenario = {"text": "The lower scenario assumes the review stays open.", "cites": ["scenario:lower"]}
    assert check_sentence({**scenario, "cites": ["scenario:lower", "early"]}, ev) == ""
    assert check_sentence({**scenario, "cites": ["scenario:lower", "filing"]}, ev) == ""
    for sid in ("late", "excluded", "excluded-by-url", "undated", "unfiled", "malformed"):
        assert check_sentence({**scenario, "cites": ["scenario:lower", sid]}, ev), sid
    # Under a historical cutoff nothing shows an undated source was not written later, so it supports nothing.
    ev = bound(claims, [], sources, company={**company, "cutoff": "2026-11-26"})
    assert [sid for sid in sources if not check_sentence({"text": text, "cites": [sid]}, ev)] == ["early", "filing"]


def test_assumption_and_scenario_values_keep_their_sign_period_and_unit():
    rows = [{"end": "2025-09-27", "value": 1.0}, {"end": "2026-06-27", "value": -2.8, "trailing": True}]
    growth = {"lower": -2.8, "base": 1.0, "upper": 3.0, "observations": rows}
    case = {"kind": "scenario", "case": "base", "label": "Base scenario",
            "record": {"per_share": "$185.32", "assumptions": {}}}  # fmt: skip
    ev = bound([], [], {}, {"revenue_growth": growth}, judgments={"scenario:base": case})

    def reason(text: str, cite: str = "assumption:revenue_growth") -> str:
        return check_sentence({"text": text, "cites": [cite]}, ev)

    for kept in (
        "Sales growth of -2.8% is the low end.",
        "Sales fell 2.8% at the low end.",
        "A 2.8% decline is the low end.",
    ):
        assert reason(kept) == "", kept
    assert reason("Sales grew 2.8% at the low end.")  # the sign may not be dropped
    assert reason("Sales grew 1.0% in fiscal 2025.") == ""
    assert reason("Sales fell 2.8% in fiscal 2026.")  # the trailing twelve months are not a fiscal year
    assert reason("The base case is worth $185.32 per share.", "scenario:base") == ""
    assert reason("The base case is worth $185.32.", "scenario:base") == ""
    assert reason("The base case is worth $185.32 million.", "scenario:base")
