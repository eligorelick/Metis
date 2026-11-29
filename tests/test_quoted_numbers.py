import pytest

from metis_lite.narrative_checks import check_sentence

# Passages taken from three issuers' own 10-K text in saved development and trial runs.
PASSAGES = {
    "cost.c37": "Paid members 84,100 76,200 at the end of fiscal 2026 and 2024, in thousands.",
    "kalu.c12": "We shipped 1,163.3 million pounds of fabricated aluminum products in 2025.",
    "eog.c4": "During 2025, EOG repurchased 20.6 million shares of common stock for $2.5 billion.",
}


def evidence(*, rival: bool = False) -> dict:
    return {
        cid: {"kind": "claim", "text": text, "label_text": text, **({} if rival else {"filed_passage": text})}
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
def test_a_number_quoted_from_the_issuers_own_checked_filing_passage_is_accepted(cid, sentence):
    assert check_sentence({"text": sentence, "cites": [cid]}, evidence()) == ""


@pytest.mark.parametrize("cid", list(PASSAGES))
def test_a_number_absent_from_the_passage_or_from_a_rival_filing_is_rejected(cid):
    assert check_sentence({"text": "The amount was 9,999 million.", "cites": [cid]}, evidence())
    text = PASSAGES[cid]
    assert check_sentence({"text": text, "cites": [cid]}, evidence(rival=True))


def test_a_sentence_whose_only_number_is_a_year_needs_no_typed_fact():
    sentence = "An open question is how much of fiscal 2026 sales growth came from gasoline prices."
    assert check_sentence({"text": sentence, "cites": ["cost.c37"]}, evidence()) == ""
