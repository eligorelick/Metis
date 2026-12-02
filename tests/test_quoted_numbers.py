import pytest

from metis_lite.narrative_checks import check_sentence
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
