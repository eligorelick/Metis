"""Report sentences: what counts as a repeat, what is too late to cite, and who checks a heading."""

import pytest

from metis_lite import narrative_checks, writer

COMPANY = dict(ticker="EX", cik=1, as_of="2026-01-10", name="Example")


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Operating cash flow covered capital spending and dividends in the latest fiscal year.",
         "Operating cash flow did not cover capital spending and dividends in the latest fiscal year.", False),
        ("Management expects demand for memory products to exceed industry supply through the end of the decade.",
         "Management no longer expects demand for memory products to exceed industry supply through the end of the decade.", False),
        ("Comparable store sales in Asia grew faster than the company average during the latest quarter.",
         "Comparable store sales in Europe grew faster than the company average during the latest quarter.", False),
        ("Asia sales grew faster than the company average during the latest reported quarter.",
         "Europe sales grew faster than the company average during the latest reported quarter.", False),
        ("Comparable sales rose in Asia and fell in Europe during the latest reported quarter.",
         "Comparable sales fell in Asia and rose in Europe during the latest reported quarter.", False),
        ("The segment margin increased because the company sold more premium products to retailers.",
         "The segment margin decreased because the company sold more premium products to retailers.", False),
        ("Management expects demand for memory products to exceed industry supply.",
         "Management expects demand for memory products to exceed industry supply through the decade.", True),
        ("The segment margin rose because the company sold more premium products to retailers.",
         "The segment margin increased because the company sold more premium products to retailers.", False),
        ("According to the trade body, sales in Asia grew faster than sales elsewhere.",
         "Sales in Asia grew faster than sales elsewhere, according to the trade body.", False),
        ("The company won the antitrust case that the state attorney general filed last year.",
         "The company lost the antitrust case that the state attorney general filed last year.", False),
        ("Quarterly revenue came in above the guidance range that management gave in May.",
         "Quarterly revenue came in below the guidance range that management gave in May.", False),
        ("The company earned more from licensing than from product sales in the latest fiscal year.",
         "The company earned less from licensing than from product sales in the latest fiscal year.", False),
        ("The segment reported an operating profit in the latest fiscal year after new pricing.",
         "The segment reported an operating loss in the latest fiscal year after new pricing.", False),
        ("Prices went up in the main market during the latest reported quarter.",
         "Prices went down in the main market during the latest reported quarter.", False),
        ("Most customers renewed their contracts during the latest fiscal year of the company.",
         "Few customers renewed their contracts during the latest fiscal year of the company.", False),
        ("Customers can cancel the contract before the end of the first full year.",
         "Customers can cancel the contract after the end of the first full year.", False),
        ("Sales rose 5% in Asia and 3% in Europe during the latest quarter.",
         "Sales rose 3% in Asia and 5% in Europe during the latest quarter.", False),
        ("Customers can cancel the contract before the end of the first full year.",
         "Customers can not cancel the contract before the end of the first full year.", False),
        ("Management expects demand to exceed industry supply this year.",
         "Management expects demand to exceed industry supply this year, and prices to follow.", True),
    ],
    ids=["negation", "reversal", "another-place", "another-first-word", "places-swapped", "direction", "shortened", "synonym", "reordered",
         "won-lost", "above-below", "more-less", "profit-loss", "up-down", "most-few", "before-after", "numbers-swapped", "cannot", "ending"],
)  # fmt: skip
def test_only_a_sentence_with_the_same_meaning_is_a_repeat(a, b, same):
    assert (narrative_checks.repeats(a, b) or narrative_checks.repeats(b, a)) is same


def cited(**source):
    """The evidence entry of one web claim whose page has the given record."""
    record = dict(id="sources/web/a.txt", kind="web", url="https://news.example/w", host="news.example", title="News")
    text = "The firm agreed a merger."
    claim = dict(id="risks.c1", type="claim", text=text, passage=text, source=record["id"], source_kind="web",
                 status="kept", checker="x")  # fmt: skip
    return writer.evidence([claim], [], {record["id"]: record | source}, company=COMPANY)["risks.c1"]


@pytest.mark.parametrize(
    ("source", "late"),
    [
        (dict(fetched="2026-03-01T09:00:00+00:00"), True),
        (dict(fetched="2026-01-09T09:00:00+00:00"), False),
        (dict(fetched="2026-01-11T02:30:00+00:00"), False),  # the evening of January 10 in the United States
        (dict(fetched="2026-03-01T09:00:00+00:00", published="2026-01-08"), False),  # dated before the cutoff
        ({}, False),  # a page saved before fetch times were recorded
    ],
    ids=["after", "before", "same-evening-in-utc", "dated-page", "no-fetch-time"],
)
def test_an_undated_page_saved_after_the_cutoff_supports_nothing(source, late):
    assert bool(cited(**source)["late"]) is late


HEADING = "Court dismissed every antitrust claim"


def draft_with(heading, *texts):
    """A one-paragraph draft in which each sentence cites its own claim."""
    sentences = [dict(text=t, cites=[f"risks.c{n}"]) for n, t in enumerate(texts, 1)]
    paragraph = dict(heading=heading, sentences=sentences)
    ev = writer.evidence([dict(id=f"risks.c{n}", text=t, passage=t, source="s") for n, t in enumerate(texts, 1)], [])
    return dict(sections=[dict(key="risks", paragraphs=[paragraph], tables=[], meaning=dict(sentences=[]))]), ev


def reviewed(draft, ev, reject=()):
    """Check the draft, judge its jobs with a stub that rejects the given texts, and check it again."""
    clean, _ = writer.check_report(draft, ev)
    jobs = writer.bound_review_jobs(clean, ev, {}, "digest", "rules")
    verdicts = {j["unit"]: dict(verdict="unsupported" if any(f': "{t}"\nCited items' in j["block"] for t in reject) else "supported",
                                reason="r") for j in jobs}  # fmt: skip
    return writer.check_report(draft, ev, review=dict(verdicts=verdicts))[0]["sections"][0], jobs, verdicts


TEXTS = ("The antitrust case against the company is pending.", "The company denies the antitrust claims in full.")


def test_a_heading_is_checked_against_the_evidence_of_its_paragraph():
    draft, ev = draft_with(HEADING, *TEXTS)
    section, jobs, _ = reviewed(draft, ev, reject=(HEADING,))
    (job,) = [j for j in jobs if HEADING in j["block"]]
    assert "heading" in job["block"].splitlines()[1].lower() and all(t in job["block"] for t in TEXTS)
    assert section["paragraphs"][0]["heading"] == "" and len(section["paragraphs"][0]["sentences"]) == 2


def test_a_supported_heading_stays_when_one_of_its_sentences_is_rejected():
    draft, ev = draft_with("Antitrust case pending", *TEXTS)
    section, _, _ = reviewed(draft, ev, reject=TEXTS[1:])
    assert section["paragraphs"][0]["heading"] == "Antitrust case pending"
    assert [s["text"] for s in section["paragraphs"][0]["sentences"]] == [TEXTS[0]]


def test_a_saved_heading_stays_when_a_later_version_passes_a_sentence_the_review_never_saw(monkeypatch):
    """Relaxing a code check must not cost a finished report the headings its review accepted."""
    draft, ev = draft_with("Antitrust case pending", *TEXTS)
    real = narrative_checks.check_sentence
    with monkeypatch.context() as older:  # the version that made the review refused the second sentence
        older.setattr(narrative_checks, "check_sentence",
                      lambda x, *a, **k: "refused" if x["text"] == TEXTS[1] else real(x, *a, **k))  # fmt: skip
        *_, verdicts = reviewed(draft, ev)
    section = writer.check_report(draft, ev, review=dict(verdicts=verdicts))[0]["sections"][0]
    assert [s["text"] for s in section["paragraphs"][0]["sentences"]] == [TEXTS[0]]
    assert section["paragraphs"][0]["heading"] == "Antitrust case pending"


def test_a_repeated_sentence_costs_neither_its_heading_nor_a_repair():
    """The checker never sees a repeat, so its missing verdict is no rejection."""
    longer = "Management expects demand for memory products to exceed industry supply through the decade."
    repeat = "Management expects demand for memory products to exceed industry supply."
    draft, ev = draft_with("Memory demand outlook", longer, repeat)
    *_, verdicts = reviewed(draft, ev)
    clean, dropped = writer.check_report(draft, ev, review=dict(verdicts=verdicts))
    (paragraph,) = clean["sections"][0]["paragraphs"]
    assert paragraph["heading"] == "Memory demand outlook"
    assert [s["text"] for s in paragraph["sentences"]] == [longer]
    assert [(d["text"], d["reason"]) for d in dropped] == [(repeat, "repeats another sentence in this section")]
    targets = writer.repair_targets(draft, clean, ev, dict(verdicts=verdicts), dropped)
    assert not [t for t in targets if t["section"] == "risks" and t["kind"] == "sentence"]


def test_a_heading_nobody_checked_is_not_shown():
    draft, ev = draft_with(HEADING, *TEXTS)
    _, _, verdicts = reviewed(draft, ev)
    draft["sections"][0]["paragraphs"][0]["heading"] = "Every antitrust claim was won"
    clean = writer.check_report(draft, ev, review=dict(verdicts=verdicts))[0]["sections"][0]
    assert clean["paragraphs"][0]["heading"] == ""


def test_repairing_a_sentence_keeps_the_section_although_its_heading_needs_a_new_check():
    draft, ev = draft_with("Antitrust case pending", *TEXTS)
    clean = writer.check_report(draft, ev)[0]
    patched, _ = draft_with("Antitrust case pending", TEXTS[0])
    after = writer.check_report(patched, ev)[0]
    before = dict(sections=[{**clean["sections"][0], "paragraphs": after["sections"][0]["paragraphs"]}])
    before["sections"][0]["paragraphs"][0] = {**after["sections"][0]["paragraphs"][0], "heading": "Old heading"}
    assert writer.retain_verified(draft, patched, before, after)["sections"] == patched["sections"]
