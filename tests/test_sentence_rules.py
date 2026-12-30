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


def test_a_heading_is_judged_on_every_paragraph_it_covers():
    draft, ev = draft_with("Antitrust case and suppliers", *TEXTS)
    first, second = draft["sections"][0]["paragraphs"][0]["sentences"]
    apart = dict(
        heading="Another subject", sentences=[dict(text="The company leases its offices.", cites=["risks.c2"])]
    )
    draft["sections"][0]["paragraphs"] = [
        dict(heading="Antitrust case and suppliers", sentences=[first]), dict(heading="", sentences=[second]), apart,
    ]  # fmt: skip
    section, jobs, _ = reviewed(draft, ev)
    (job,) = [j for j in jobs if "Antitrust case and suppliers" in j["block"]]
    assert all(text in job["block"] for text in TEXTS)
    assert section["paragraphs"][0]["heading_cites"] == ["risks.c1", "risks.c2"]


def test_a_heading_passes_to_the_next_paragraph_it_covers_when_its_own_is_removed():
    draft, ev = draft_with("Antitrust case pending", *TEXTS)
    first, second = draft["sections"][0]["paragraphs"][0]["sentences"]
    draft["sections"][0]["paragraphs"] = [
        dict(heading="Antitrust case pending", sentences=[first]), dict(heading="", sentences=[second])]  # fmt: skip
    section, _, _ = reviewed(draft, ev, reject=TEXTS[:1])
    assert [(p["heading"], p["sentences"][0]["text"]) for p in section["paragraphs"]] == [
        ("Antitrust case pending", TEXTS[1])
    ]


def test_a_repair_that_holds_a_checked_sentence_does_not_cost_the_section_its_repairs():
    kept = "Management expects demand for memory products to exceed industry supply."
    merged = "Management expects demand for memory products to exceed industry supply through the decade."
    draft, ev = draft_with("", kept, merged, TEXTS[0])
    after = writer.check_report(draft, ev)[0]
    assert [s["text"] for s in after["sections"][0]["paragraphs"][0]["sentences"]] == [merged, TEXTS[0]]
    before = dict(sections=[dict(draft["sections"][0], paragraphs=[dict(heading="", sentences=draft["sections"][0]["paragraphs"][0]["sentences"][:1])])])  # fmt: skip
    assert writer.retain_verified(before, draft, before, after)["sections"] == draft["sections"]
    lost = dict(sections=[dict(after["sections"][0], paragraphs=[dict(heading="", sentences=after["sections"][0]["paragraphs"][0]["sentences"][1:])])])  # fmt: skip
    assert writer.retain_verified(before, draft, before, lost)["sections"] == before["sections"]


def judged(text, passage, **item):
    """The code check of a sentence that cites one claim with the given passage."""
    ev = {"c": dict(kind="claim", text=passage, quoted_passage=passage) | item}
    return writer.check_sentence(dict(text=text, cites=["c"]), ev)


RATED = "S&P Global Ratings affirmed the A- rating on the senior unsecured notes."


@pytest.mark.parametrize(
    ("text", "passes"),
    [
        ("The senior notes are rated A-, according to S&P.", True),
        ("S&P affirmed its A- rating on the notes.", True),
        ("S&P affirmed its A rating on the notes.", False),
        ("The balance sheet earns an A- rating.", False),
        ("Cash generation is rated A-.", False),
        ("S&P would give the business an A- rating.", False),
    ],
    ids=["rated", "rating", "another-symbol", "no-agency", "a-factor", "no-debt"],
)
def test_a_credit_rating_is_told_from_a_grade_of_the_report(text, passes):
    assert (judged(text, RATED) == "") is passes


def test_a_grade_of_the_report_is_never_a_credit_rating():
    assert "scorecard" in judged("S&P affirmed its A- rating on the notes.", RATED, kind="grade")


@pytest.mark.parametrize(
    ("text", "passage", "passes"),
    [
        ("The plant opened in May 2026.", "The plant opened on May 20, 2026.", True),
        ("The plant opened in June 2026.", "The plant opened on May 20, 2026.", False),
        ("The plant opened on May 20, 2026.", "The plant opened in May 2026.", False),
        ("The plant opened in fiscal 2026.", "The plant opened on May 20, 2026.", False),
        ("Sales grew in December 2025.", "Sales grew in the year ended December 31, 2025.", False),
        ("Sales grew in September 2026.", "Sales grew in the thirteen weeks ended September 27, 2026.", False),
        ("The stake is dated March 31, 2026.", "Common Stock 03/31/2026 Vanguard 7836754 7.48 IA", True),
        ("The stake is dated March 4, 2026.", "Common Stock 03/04/2026 Vanguard 7836754 7.48 IA", False),
    ],
    ids=["event", "another-month", "finer-than-cited", "fiscal", "year-end", "period-end", "form-date", "two-readings"],
)
def test_a_month_passes_when_the_evidence_prints_a_day_in_it(text, passage, passes):
    assert (judged(text, passage) == "") is passes


def test_a_publication_month_is_only_the_month_of_filing():
    source = dict(publication_dates=["2026-04-09"])
    assert judged("The proxy statement was filed in April 2026.", "The board has ten members.", **source) == ""
    assert judged("The plant opened in April 2026.", "The plant opened.", **source)


def own_figure(year, value, issuer="Example NV", **item):
    """A foreign company's own filed revenue."""
    atom = dict(metric="revenue", basis="as_reported", value=value, currency="EUR", unit="EUR")
    return dict(kind="claim", atom=atom, issuer=issuer, currency="EUR", text=f"Revenue in {year}") | item


def test_a_foreign_company_can_compare_its_own_figures(monkeypatch):
    monkeypatch.setattr(narrative_checks, "typed_statement", lambda item: item["text"])
    monkeypatch.setattr(narrative_checks.binding, "display", lambda atom: f"EUR {atom['value']} billion")
    ev = {"new": own_figure(2025, 28.3), "old": own_figure(2024, 27.6), "other": own_figure(2024, 27.6, "Rival NV")}
    ev["plain"] = dict(
        kind="claim", text="Rival sales were $717 billion.", quoted_passage="Rival sales were $717 billion."
    )

    def why(text, *cites):
        """The code's reason to refuse the sentence."""
        return writer.check_sentence(dict(text=text, cites=list(cites)), ev)

    assert why("Net sales of EUR 28.3 billion were higher than EUR 27.6 billion a year earlier.", "new", "old") == ""
    assert "currencies" in why("Net sales of EUR 28.3 billion were higher than EUR 27.6 billion.", "new", "other")
    assert "currencies" in why("Net sales of EUR 28.3 billion were higher than $717 billion.", "new", "plain")
    assert "currencies" in why("The company is the leading supplier.", "new")


def test_a_publisher_named_with_a_digit_brings_no_new_number():
    # AMZN, 2026-12-29: "NY1 reported" read as the number 1, so Google Cloud's growth was refused.
    said = "Google Cloud's revenue increased 103% to $30.7 billion."
    claim = {"id": "g", "text": said, "passage": said, "source": "w"}
    for host, name, passes in (("ny1.com", "NY1", True), ("www.law360.com", "Law360", True), ("ny1.com", "NY2", False),
                               ("ny1.com", "1", False), ("1.com", "1", False), ("3m.com", "3M", False), ("news.example", "NY1", False)):  # fmt: skip
        sources = {"w": {"id": "w", "kind": "web", "host": host, "published": "2026-10-28", "content": said}}
        ev = writer.evidence([claim], [], sources)
        sentence = {"text": f"Google Cloud's revenue increased 103% to $30.7 billion, {name} reported.", "cites": ["g"]}
        assert (writer.check_sentence(sentence, ev) == "") == passes, name


def test_a_repair_hears_which_facts_only_the_refused_sentence_carried():
    # AMZN, 2026-12-29: OpenAI and Anthropic, the customers behind $578 billion, left the report with a refused conclusion.
    texts = ["OpenAI expanded its commitment.", "Anthropic expanded its commitment.", "Chip supply is limited."]
    ev = writer.evidence([{"id": i, "text": t, "passage": t} for i, t in zip("abc", texts, strict=True)], [])
    kept = {"text": texts[2], "cites": ["c"]}
    refused = {"text": "Commitments concentrate revenue in OpenAI and Anthropic.", "cites": ["a", "b", "c"]}
    draft = {"sections": [{"key": "business", "paragraphs": [{"sentences": [kept, refused]}], "tables": [],
                           "meaning": {"sentences": [kept]}}]}  # fmt: skip
    verdicts = {writer.unit_key(kept): {"verdict": "supported"},
                writer.unit_key(refused): {"verdict": "unsupported", "reason": "No concentration is stated."}}  # fmt: skip
    clean, dropped = writer.check_report(draft, ev, review={"verdicts": verdicts})
    targets = writer.repair_targets(draft, clean, ev, {"verdicts": verdicts}, dropped)
    [target] = [t for t in targets if t["kind"] == "sentence"]
    assert "No concentration is stated.). Only this carried a, b: keep those facts" in target["reason"]
    ev["b"]["late"] = True  # dated after the cutoff, so never to be restated
    clean, dropped = writer.check_report(draft, ev, review={"verdicts": verdicts})
    targets = writer.repair_targets(draft, clean, ev, {"verdicts": verdicts}, dropped)
    [target] = [t for t in targets if t["kind"] == "sentence"]
    assert "dated after the report cutoff" in target["reason"] and "carried a: keep" in target["reason"]
