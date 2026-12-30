"""Evidence that a matter ended after the company's own filing described it as open."""

import html

import pytest
from test_scorecard import COMPANY, check_findings, factors, source

from metis_lite import report_presentation, scorecard, scorecard_evidence, verify, writer

ACTIVE = "The bank remains subject to a consent order with the OCC over its trade surveillance program."
ENDED = "The OCC terminated its 2024 consent order over the bank's trade surveillance program on February 10."
AGAIN = "In the quarter the bank remained subject to the OCC consent order over its trade surveillance program."
FILING, PAGE = "_item-9A.txt", "sources/web/end.txt"


def evidence(host="news.example.com", published="2026-02-12", event="occ surveillance order", url=""):
    """A filed weakness and a later page saying that the matter ended."""
    sources = {f"_item-{i}.txt": source(f"_item-{i}.txt", "Annual filing.") for i in (8, 9, "1A")}
    sources[FILING] = source(FILING, ACTIVE)
    sources[PAGE] = dict(id=PAGE, kind="web", host=host, published=published, content=ENDED,
                         url=url or f"https://{host}/end")  # fmt: skip
    claims = [
        dict(id=name, type="claim", status="passage ok", source=sid, passage=text, text=text, score_event=label,
             question=f"scorecard.delivery.{stance}")
        for name, sid, text, label, stance in (
            ("open", FILING, ACTIVE, "occ surveillance order", "adverse"), ("end", PAGE, ENDED, event, "resolution"))
    ]  # fmt: skip
    for event_row in scorecard_evidence.checklist(COMPANY, sources)["delivery"]["candidates"]:
        claims[0]["score_candidate"] = event_row["id"]
    return sources, claims


def judged(sources, claims, history=None, kept=("open", "end")):
    check_findings(sources, claims, history=history)
    for claim in claims:
        claim["status"] = "kept" if claim["id"] in kept else "dropped"
    result = scorecard.build(COMPANY, [], [], sources=sources, claims=claims, evidence_history=history)
    [slot] = [s for s in factors(result)["leadership"]["slots"] if s["id"] == "delivery"]
    return result, slot


def test_a_news_report_that_a_filed_matter_ended_is_shown_beside_the_finding_it_does_not_clear():
    sources, claims = evidence()
    result, slot = judged(sources, claims)
    assert [f["id"] for f in slot["adverse"]] == ["open"] and slot["score"] == 0
    assert [f["id"] for f in slot["reported_ends"]] == ["end"]
    card = report_presentation.factor_block(factors(result)["leadership"], sources, {})
    assert "Reported ended, not yet confirmed in a company filing or by the regulator" in card
    assert "published 2026-02-12" in card and "remains subject" in card


@pytest.mark.parametrize(
    "label", ["", "scorecard.delivery.mixed"], ids=["statement-only", "mixed-reading-that-does-not-count"]
)
def test_what_else_was_checked_about_the_same_event_stands_beside_the_finding(label):
    sources, claims = evidence()
    claims[1].update(question=label, label_refused=not label)  # overturned, but sent back to the regulator
    result, slot = judged(sources, claims)
    assert slot["score"] == 0 and [d["id"] for f in slot["adverse"] for d in f["developments"]] == ["end"]
    leadership = factors(result)["leadership"]
    shown = report_presentation.factor_block(leadership, sources, {})
    for page in (shown, report_presentation.explain(result, COMPANY, sources, {})):
        assert page.index("remains subject") < page.index("Also reported") < page.index("The OCC terminated its 2024")
    for changes in ({"event": "a different order"}, {"published": "2026-01-15"}):  # another matter, an older page
        sources, claims = evidence(**changes)
        claims[1].update(question="", label_refused=True)
        assert not any("developments" in f for f in judged(sources, claims)[1]["adverse"])


def test_the_grade_summary_does_not_present_an_overturned_order_as_standing():
    sources, claims = evidence()
    result, slot = judged(sources, claims)
    alone = report_presentation.explain(result, COMPANY, sources, {})
    assert "Reported ended" in alone and "The OCC terminated its 2024" in alone and "remains subject" not in alone
    # Of the orders still in force, the latest word stands for the area: a court's cut and not the first amount.
    [ended] = slot["adverse"]
    fine = {
        **ended,
        "id": "fine",
        "reason": "In 2021 a regulator fined it $9 million.",
        "passage": "A fine of $9 million.",
    }
    cut = {
        **fine,
        "id": "cut",
        "reason": "In 2025 a court cut the fine to $7 million.",
        "passage": "It was cut to $7 million.",
    }
    old = {
        **fine,
        "id": "old",
        "reason": "It paid a fine.",
        "passage": "It paid a fine in 2020.",
        "filed": "2020-02-01",
    }
    for listed in ([ended, fine, cut, old], [cut, old, fine, ended]):  # one filing can state both
        slot["adverse"] = slot["findings"] = listed
        factors(result)["leadership"]["negative"] = [f["reason"] for f in listed]
        page = report_presentation.explain(result, COMPANY, sources, {})
        assert "cut the fine to $7 million" in page
        assert not any(words in page for words in ("remains subject", "fined it $9 million", "It paid a fine", "OCC"))


def test_the_regulators_own_document_confirms_the_end():
    sources, claims = evidence(host="www.occ.gov")
    _, slot = judged(sources, claims)
    assert not slot["adverse"] and len(slot["resolved_findings"]) == 1
    assert [f["id"] for f in slot["checked_resolutions"]] == ["end"] and "reported_ends" not in slot


@pytest.mark.parametrize(
    "changes",
    [
        {"published": "2026-01-15"},
        {"event": "a different order"},
        {"host": "www.occ.gov", "published": "2026-01-15"},
        {"host": "occ.gov.example.com"},
        {"host": "www.sec.gov", "url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000012/index.htm"},
    ],
    ids=[
        "page-older-than-the-filing",
        "another-matter",
        "regulator-page-older",
        "lookalike-host",
        "filing-index-page",
    ],
)
def test_other_pages_do_not_clear_the_finding(changes):
    _, slot = judged(*evidence(**changes))
    assert [f["id"] for f in slot["adverse"]] == ["open"] and slot["score"] == 0
    assert bool(slot.get("reported_ends")) == (changes.get("host") in ("occ.gov.example.com", "www.sec.gov"))


def test_a_report_with_an_earlier_cutoff_ignores_a_later_regulator_page():
    ended = dict(official=True, filed="2026-02-12")
    assert scorecard_evidence.confirms_end(ended, {**COMPANY, "as_of": "2026-02-12"})
    assert not scorecard_evidence.confirms_end(ended, {**COMPANY, "as_of": "2026-02-11"})


@pytest.mark.parametrize("kept", [("open",), ("end",)], ids=["end-rejected", "finding-rejected"])
def test_both_sides_need_their_own_checker_verdict(kept):
    _, slot = judged(*evidence(host="www.occ.gov"), kept=kept)
    assert [f["id"] for f in slot["adverse"]] == [i for i in kept if i == "open"]
    assert not slot["checked_resolutions"] and "reported_ends" not in slot


def test_a_filing_carried_from_an_earlier_report_ends_the_same_way(tmp_path, monkeypatch):
    sources, claims = evidence()
    for run, host, active in (("TEST-1", "", True), ("TEST-2", "www.occ.gov", False), ("TEST-3", "", False)):
        (tmp_path / run).mkdir()
        history = scorecard.prior_evidence(tmp_path / run, COMPANY, tmp_path)
        items = [dict(c) for c in claims if c["id"] == ("end" if host else "open")]
        if host:
            sources[PAGE].update(host=host, url=f"https://{host}/end")
            items[0]["score_candidate"] = history["adverse"]["delivery"][0]["resolution_id"]
        check_findings(sources, items, history=history)
        for item in items:
            item["status"] = "kept"
        scorecard.save(tmp_path / run, COMPANY, [], [], items, sources, {}, {}, history_root=tmp_path)
        [slot] = [s for s in factors(scorecard.load(tmp_path / run))["leadership"]["slots"] if s["id"] == "delivery"]
        assert bool(slot["adverse"]) == active


def test_a_result_that_met_a_plan_is_shown_with_that_plan():
    texts = {"plan": "In February the bank forecast net income of $4 billion to $5 billion for 2025.",
             "other": "The bank plans to open 40 branches by 2028.", "result": "Net income was $4.8 billion in 2025."}  # fmt: skip
    items = dict(zip(texts, ("_item-8.txt", "_item-9A.txt", "_item-9.txt"), strict=True))
    sources = {
        sid: source(sid, texts[name], "2026-02-01" if name == "result" else "2025-02-01") for name, sid in items.items()
    }
    sources["_item-1A.txt"] = source("_item-1A.txt", "Annual filing.")
    claims = [
        dict(id=name, type="claim", status="passage ok", source=items[name], passage=text, text=text,
             score_event="branches" if name == "other" else "net income 2025",
             question="scorecard.delivery." + ("favorable" if name == "result" else "screened"))
        for name, text in texts.items()
    ]  # fmt: skip
    result, slot = judged(sources, claims, kept=tuple(texts))
    assert slot["score"] == 100
    card = report_presentation.factor_block(factors(result)["leadership"], sources, {})
    assert f"Earlier plan · {texts['plan']}" in card and card.index(texts["plan"]) < card.index(texts["result"])
    assert texts["other"] not in card  # a plan without a result shows nothing


FILED = "The bank expects adjusted expense of about $105 billion in 2026."
OTHER = "Long-term debt due in 2031 totals $105 billion."


@pytest.mark.parametrize(
    ("reported", "rival", "noted"),
    [
        ("The bank will invest $105 billion on growth initiatives in 2026.", "", True),
        ("The bank will invest $105.0 billion on growth initiatives in 2026.", "", True),
        ("The bank will invest $10.5 billion on growth initiatives in 2026.", "", False),
        ("The bank opened 105 branches in 2026.", "", False),
        ("The bank will invest $105 billion on growth initiatives in 2026.", "RVL", False),
    ],
    ids=["same-amount", "same-amount-printed-differently", "other-amount", "a-count", "a-rivals-filing"],
)
def test_a_reported_amount_carries_the_filings_own_description_of_it(reported, rival, noted):
    sources = {
        "filing": {**source("filing", FILED), "rival": rival},
        "debt": {**source("debt", OTHER), "rival": rival},
        "page": dict(id="page", kind="web", host="news.example.com", published="2026-02-12", content=reported),
    }
    claims = [dict(id=i, type="claim", status="kept", source=i, text=t, passage=t)
              for i, t in (("filing", FILED), ("debt", OTHER), ("page", reported))]  # fmt: skip
    items = writer.evidence(claims, [], sources, company=COMPANY)
    for checking in (True, False):
        shown = {i: writer._evidence_text(i, items[i], sources, checking=checking) for i in items}
        assert ("same amount" in shown["page"] and FILED in shown["page"]) == noted
        assert (OTHER in shown["page"]) == noted  # every matching filing statement, not only the last
        assert "same amount" not in shown["filing"]


def second(sources, claims, filed="2026-01-25", form="10-Q"):
    """Another filed statement of the same matter."""
    sources["_item-Q.txt"] = {**source("_item-Q.txt", AGAIN, filed), "form": form, "accession": "another"}
    row = {key: value for key, value in claims[0].items() if key != "score_candidate"}
    claims.insert(1, dict(row, id="again", source="_item-Q.txt", passage=AGAIN, text=AGAIN))


@pytest.mark.parametrize("filed", ["2026-01-25", "2026-02-01", "2026-02-05"], ids=["older", "same-day", "newer"])
def test_a_confirmed_end_covers_every_earlier_filing_of_the_matter(filed):
    sources, claims = evidence(host="www.occ.gov")
    second(sources, claims, filed)
    result, slot = judged(sources, claims, kept=("open", "again", "end"))
    assert not slot["adverse"] and len(slot["resolved_findings"]) == 2
    shown = verify.item_block(claims[2], sources, "Example")
    assert ACTIVE in shown and AGAIN in shown  # the checker judged the end against both
    retired = scorecard_evidence.retirement_dates({}, slot["checked_resolutions"])
    assert len(retired) == 2 and set(retired.values()) == {"2026-02-12"}  # neither returns in a later report


def test_a_filing_after_the_end_keeps_the_matter_open():
    sources, claims = evidence(host="www.occ.gov")
    second(sources, claims, "2026-02-20")
    _, slot = judged(sources, claims, kept=("open", "again", "end"))
    assert [f["id"] for f in slot["adverse"]] == ["again"] and slot["score"] == 0
    assert AGAIN not in verify.item_block(claims[2], sources, "Example")


@pytest.mark.parametrize("when", ["before-the-checker", "by-the-checker"])
def test_an_end_still_counts_when_the_newest_statement_of_the_matter_was_dropped(when):
    sources, claims = evidence(host="www.occ.gov")
    second(sources, claims, "2026-02-05")
    if when == "before-the-checker":
        claims[1]["status"] = "dropped"
    _, slot = judged(sources, claims, kept=("open", "end"))
    assert not slot["adverse"] and len(slot["resolved_findings"]) == 1
    assert (AGAIN in verify.item_block(claims[2], sources, "Example")) == (when == "by-the-checker")


def test_an_end_named_for_last_years_finding_also_covers_this_years():
    sources, claims = evidence(host="www.occ.gov", event="order terminated")
    row = {key: value for key, value in claims[0].items() if key != "score_candidate"}
    old = scorecard_evidence._open_finding(row, {**sources[FILING], "filed": "2025-02-01"}, "delivery", [])
    old |= {"stance": "adverse", "fingerprint": "old", "event": "occ surveillance order"}
    history = {"adverse": {"delivery": [old]}, "retired": {}}
    claims[1]["score_candidate"] = old["resolution_id"]
    check_findings(sources, claims, history=history)
    assert ACTIVE in verify.item_block(claims[1], sources, "Example")
    dates = {f["filed"] for f in _targets(claims[1])}
    assert dates == {"2025-02-01", "2026-02-01"}


def _targets(claim):
    binding = claim["scorecard_binding"]
    return [binding["target"], *binding.get("also", [])]


@pytest.mark.parametrize("amount", ["$1 billion", "$1.0 billion", "$500 million"])
def test_a_round_amount_does_not_link_unrelated_statements(amount):
    filed = f"The company repurchased {amount} of its common stock in fiscal 2025."
    news = f"The company will spend {amount} on a plant in Ohio."
    sources = {"filing": source("filing", filed),
               "page": dict(id="page", kind="web", host="news.example.com", published="2026-02-12", content=news)}  # fmt: skip
    claims = [dict(id=i, type="claim", status="kept", source=i, text=t, passage=t)
              for i, t in (("filing", filed), ("page", news))]  # fmt: skip
    shown = writer.evidence(claims, [], sources, company=COMPANY)
    assert not shown["page"].get("filed_as")


@pytest.mark.parametrize(
    ("filed", "open_still"), [("2026-02-12", False), ("2026-02-20", True)], ids=["same-day", "after"]
)
@pytest.mark.parametrize("carried", [False, True], ids=["quoted-now", "from-an-earlier-report"])
def test_a_filing_that_repeats_the_weakness_after_its_end_keeps_it_open(filed, open_still, carried, tmp_path):
    sources, claims = evidence(host="www.occ.gov")
    history = None
    if carried:  # an earlier report quoted the older filing, and this report quotes only the end
        items = [dict(claims[0], status="passage ok")]
        check_findings(sources, items)
        (tmp_path / "TEST-1").mkdir()
        scorecard.save(tmp_path / "TEST-1", COMPANY, [], [], [dict(items[0], status="kept")], sources, {}, {},
                       history_root=tmp_path)  # fmt: skip
        history = scorecard.prior_evidence(tmp_path / "TEST-2", COMPANY, tmp_path)
        claims = [dict(claims[1], score_candidate=history["adverse"]["delivery"][0]["resolution_id"])]
    # The agent quotes only the older copy of the sentence. The code's own search finds the newer one.
    sources["_item-Q.txt"] = {**source("_item-Q.txt", ACTIVE), "filed": filed, "form": "10-Q"}
    _, slot = judged(sources, claims, history=history)
    assert bool(slot["adverse"]) == open_still
    assert bool(slot["resolved_findings"]) != open_still


PAST = "In 2024 the bank entered into a consent order with the OCC over its trade surveillance program."
REPAIRED = "The bank entered into a consent order with the OCC in 2024, which the OCC terminated on February 10, 2026."


@pytest.mark.parametrize("quoted", ["_item-Q1.txt", "_item-Q2.txt"], ids=["same-filing", "later-filing"])
def test_a_filing_that_recalls_the_weakness_and_repeats_its_end_does_not_reopen_it(quoted):
    """Risk factors repeat an old weakness and its repair, in the same words, in each filing after it."""
    sources, claims = evidence()
    for sid, filed in (("_item-Q1.txt", "2026-02-12"), ("_item-Q2.txt", "2026-02-17")):
        sources[sid] = {**source(sid, PAST + "\n\n" + REPAIRED), "filed": filed, "form": "10-Q"}
    found = scorecard_evidence.checklist(COMPANY, sources)["delivery"]["candidates"]
    named = {row["sightings"][0]["passage"]: row["id"] for row in found}
    claims[0].update(source=quoted, passage=PAST, text=PAST, score_candidate=named[PAST])
    claims[1].update(source="_item-Q1.txt", passage=REPAIRED, text=REPAIRED, score_candidate=named[REPAIRED])
    _, slot = judged(sources, claims)
    assert PAST in verify.item_block(claims[1], sources, "Example")  # the checker judges the end against it
    assert not slot["adverse"] and len(slot["resolved_findings"]) == 1


NEWS = "Regulators imposed a consent order on the bank over its trade surveillance in 2024."


def reported(sources, claims, published="2026-01-10"):
    """A news report of the same matter, quoted beside the filing."""
    sources["sources/web/news.txt"] = dict(id="sources/web/news.txt", kind="web", host="news.example.com", content=NEWS,
                                           published=published, url="https://news.example.com/a")  # fmt: skip
    row = {key: value for key, value in claims[0].items() if key != "score_candidate"}
    claims.insert(1, dict(row, id="news", source="sources/web/news.txt", passage=NEWS, text=NEWS))


@pytest.mark.parametrize("host", ["www.occ.gov", "news.example.com"], ids=["regulator", "news"])
def test_an_end_covers_a_news_report_of_the_same_matter(host):
    sources, claims = evidence(host=host)
    reported(sources, claims)
    result, slot = judged(sources, claims, kept=("open", "news", "end"))
    assert NEWS in verify.item_block(claims[2], sources, "Example")  # the checker judges the end against it too
    ended = host.endswith(".gov")
    assert {f["id"] for f in slot["adverse"]} == (set() if ended else {"open", "news"})
    assert len(slot["resolved_findings"]) == (2 if ended else 0)
    if not ended:  # the grade summary tells the end, and neither report of the open matter
        page = report_presentation.explain(result, COMPANY, sources, {})
        assert "Reported ended" in page and ENDED in html.unescape(page) and NEWS not in page and ACTIVE not in page
        slot["reported_ends"][0]["also"][0]["filed"] = "2024-01-10"  # an earlier report's finding under the same ID
        assert NEWS in report_presentation.explain(result, COMPANY, sources, {})


def test_a_news_report_dated_after_the_end_keeps_the_matter_open():
    sources, claims = evidence(host="www.occ.gov")
    reported(sources, claims, published="2026-02-20")
    _, slot = judged(sources, claims, kept=("open", "news", "end"))
    assert [f["id"] for f in slot["adverse"]] == ["news"]


def test_an_end_covers_two_findings_that_share_a_claim_id():
    sources, claims = evidence(host="www.occ.gov")
    also = "A consent order issued by the OCC in 2024 requires the bank to improve trade surveillance."
    sources[FILING] = source(FILING, ACTIVE + "\n\n" + also)
    row = {key: value for key, value in claims[0].items() if key != "score_candidate"}
    old = scorecard_evidence._open_finding(row, sources[FILING], "delivery", [])  # an earlier report used this ID too
    old |= {"stance": "adverse", "fingerprint": "old", "event": "occ surveillance order"}
    claims = [dict(row, passage=also, text=also), dict(claims[1], score_candidate=old["resolution_id"])]
    history = {"adverse": {"delivery": [old]}, "retired": {}}
    _, slot = judged(sources, claims, history=history)
    assert len(_targets(claims[1])) == 2 and not slot["adverse"]
