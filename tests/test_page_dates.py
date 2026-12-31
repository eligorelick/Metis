"""A saved page carries only the date of its own article. An unclear page carries none."""

import time

import pytest

from metis_lite import narrative_checks, report, verify, writer
from metis_lite.web import published_date, updated_date

HEAD = "Cloud spending jumped 55% in the third quarter"


def page(*body, title=f"{HEAD} - Example News", meta="", h1=HEAD, above=""):
    """A news page: metadata, what stands above the headline, the headline and what follows it."""
    text = "".join(part if part.startswith("<") else f"<p>{part}</p>" for part in body)
    heading = f"<h1 class='title'><span>{h1}</span></h1>" if h1 else ""
    return f"<html><head><title>{title}</title>{meta}</head><body>{above}{heading}{text}</body></html>"


def published(when):
    """The usual article metadata."""
    return f'<meta property="article:published_time" content="{when}"/>'


def ld(*days):
    """Structured data that lists one or more stories."""
    return "".join(f'<script>{{"@type":"Article","datePublished": "{day}"}}</script>' for day in days)


STORY = "<div class='card'><h3>Oracle opens a campus in Texas</h3><time datetime='2026-12-15'>15 Dec 2026</time></div>"
STORY = STORY.replace("'2026-12-15'", '"2026-12-15"')
BODY = "Enterprise spending on cloud services jumped 55 percent on October 9, 2026, said Synergy Research Group. " * 7


# A time element
def test_the_date_comes_from_the_article_and_not_from_a_promoted_story():
    own = '<time class="intro" datetime="2026-10-30" itemprop="datePublished">October 30, 2026</time>'
    assert published_date(page("The 12th quarter of growth", own, BODY, STORY, above=STORY)) == "2026-10-30"
    logo = "<h1><img src='logo.svg'/></h1>" + STORY.replace("h3", "h1")  # the logo and the promoted story are headings
    assert published_date(page(own, BODY, above=logo)) == "2026-10-30"


@pytest.mark.parametrize("where", ["above", "far below"])
def test_a_page_that_shows_no_date_of_its_own_is_undated(where):
    if where == "above":
        assert published_date(page(BODY, above=STORY)) == ""
    else:
        assert published_date(page(*[f"Paragraph {n} of the article." for n in range(40)], STORY)) == ""


def test_the_date_a_reader_sees_wins_over_the_tags_attribute():
    assert published_date(page('<time datetime="2026-02-05">November 19, 2025</time>', BODY)) == "2025-11-19"
    assert published_date(page('<time datetime="2026-10-30T09:00:00Z">7 hours ago</time>', BODY)) == "2026-10-30"


def test_a_list_of_dated_stories_is_not_dated_by_its_first_story():
    rows = [f'<li><time datetime="2026-12-{d}">December {d}, 2026</time> Story {d}</li>' for d in (20, 18, 11)]
    assert published_date(page(*rows, title="Press releases | Example", h1="Press releases")) == ""


# Metadata
@pytest.mark.parametrize(
    ("value", "day"),
    [
        ("2026-10-28T20:03:59+00:00", "2026-10-28"),
        ("11/18/2026 5:30:00 AM", "2026-11-18"),
        ("18.11.2026", "2026-11-18"),
        ("5/5/2026", "2026-05-05"),
        ("May 11, 2026", "2026-05-11"),
        ("11 Sept 2026", "2026-09-11"),
        ("3/4/2026", ""),  # March 4 or April 3
        ("2026-02-30", ""),
        ("yesterday", ""),
    ],
)
def test_a_metadata_date_is_read_only_when_it_can_mean_one_day(value, day):
    assert published_date(page(BODY, meta=published(value))) == day
    assert published_date(page(BODY, meta=ld(value))) == day


def test_metadata_without_a_date_line_is_kept():
    meta = published("2026-12-24T10:00:00Z")
    assert published_date(page(BODY, STORY, meta=meta, above=STORY)) == "2026-12-24"  # the text names October 9
    subhead = "Results for the quarter ended September 30, 2026"
    assert published_date(page(subhead, BODY, meta=meta)) == "2026-12-24"


@pytest.mark.parametrize(
    "line",
    [
        "PUBLISHED 10:35 PM ET Oct. 29, 2026",
        "Thursday, October 29, 2026",
        "By Jane Doe | Oct 29 2026 - 7:35 pm PT",
        "Updated October 29, 2026 · 4 min read",
        "<div>By The Example News Staff on <time>October 29, 2026</time></div>",
    ],
)
def test_the_date_line_wins_when_a_time_zone_moves_the_metadata_by_a_day(line):
    meta = ld("2026-10-30T02:35:00.000Z")
    assert published_date(page(line, BODY, meta=meta)) == "2026-10-29"
    assert published_date(page(line, "Updated: October 30, 2026", BODY, meta=meta)) == "2026-10-30"  # both are shown


def test_a_date_line_just_above_the_headline_counts():
    above = (
        "<p>Monday, 28 December 2026</p>" + "<p>Menu</p>" * 5 + "<p>UPDATED 21:34 EDT / OCTOBER 28 2026</p><p>CLOUD</p>"
    )
    assert published_date(page(BODY, meta=published("2026-10-29T01:34:50+00:00"), above=above)) == "2026-10-28"


def test_the_one_date_beside_the_headline_dates_a_page_without_metadata():
    # FDIC and U.S. Bancorp, December 2026: releases whose date stands in a plain paragraph were called undated.
    assert published_date(page("November 24, 2026", BODY)) == "2026-11-24"
    assert (
        published_date(page("EMBARGOED UNTIL RELEASE AT 8:30 a.m. EST, Tuesday, November 24, 2026", BODY))
        == "2026-11-24"
    )
    assert published_date(page("Issued on: 2022/12/06", BODY)) == "2022-12-06"  # TSMC's releases
    assert published_date(page("Last updated: November 24, 2026", BODY)) == ""
    assert published_date(page("November 24, 2026", "December 1, 2026", BODY)) == ""
    for told in ("As of", "Quarter ended", "Data through", "Next release", "Effective"):  # another day than the page's
        assert published_date(page(f"{told} November 24, 2026", BODY)) == ""


def test_a_large_data_file_is_not_searched_for_a_headline():
    started = time.monotonic()
    assert published_date("20261115|ABCD|Example Corp|1000|1200\n" * 60_000) == ""
    assert time.monotonic() - started < 2


def test_metadata_that_contradicts_the_date_line_leaves_the_page_undated():
    assert published_date(page(BODY[:315], "October 30, 2026", BODY, meta=ld("2026-10-03"))) == ""


def test_a_headline_that_is_worded_differently_from_the_title_is_still_found():
    other = "Cloud spending offers cautious view after a strong third quarter"
    body = page("PUBLISHED October 29, 2026", BODY, h1=other, meta=ld("2026-10-30T02:35:00Z"))
    assert published_date(body) == "2026-10-29"


def test_structured_data_about_several_stories_does_not_date_the_page():
    assert published_date(page(BODY, meta=ld("2026-12-20", "2026-11-02"))) == ""
    assert published_date(page("October 30, 2026", BODY, meta=ld("2026-12-20", "2026-10-30"))) == "2026-10-30"
    assert published_date(page(BODY, meta=published("2026-10-30") + ld("2026-12-20", "2026-10-30"))) == "2026-10-30"


def test_repeated_tags_and_dates_are_read_in_reasonable_time():
    started = time.monotonic()
    for part in ("<time>", "<h1>", "<time datetime=''>", '"datePublished"', "October 1, 2026 ", "<p>May 1, 2026</p>"):
        assert published_date(part * (200_000 // len(part))) == ""
    assert time.monotonic() - started < 30


@pytest.mark.parametrize(
    "line",
    ["Conference call: October 30, 2026", "Annual meeting: October 30, 2026", "Webcast on October 30, 2026"],
)
def test_the_day_of_an_event_beside_the_headline_is_not_the_articles(line):
    assert published_date(page(line, BODY, meta=published("2026-10-29"))) == "2026-10-29"


def test_a_site_clock_above_the_headline_is_not_the_articles_date():
    clock = "<p>Friday, October 30, 2026</p>"
    assert published_date(page(BODY, meta=published("2026-10-29"), above=clock)) == "2026-10-29"


def test_a_later_update_leaves_the_day_of_publication():
    for line in ("Updated December 1, 2026", "Last modified: December 1, 2026"):
        assert published_date(page(line, BODY, meta=published("2026-10-29"))) == "2026-10-29"
    assert published_date(page("Updated October 1, 2026", BODY, meta=published("2026-10-29"))) == ""  # impossible


def test_a_time_inside_a_link_to_another_story_does_not_date_the_page():
    related = '<div>Related: Beta falls <time datetime="2026-12-20">Dec. 20, 2026</time></div>'
    assert published_date(page("A summary of the article.", related, BODY)) == ""
    byline = '<div>By The Example News Staff on <time datetime="2026-10-29">October 29, 2026</time></div>'
    assert published_date(page(byline, related, BODY)) == "2026-10-29"


def test_structured_data_that_names_only_another_story_does_not_date_the_page():
    other = (
        '<script>{"@type":"Article","headline":"Oracle opens a campus in Texas","datePublished":"2026-12-20"}</script>'
    )
    assert published_date(page(BODY, meta=other)) == ""
    assert published_date(page(BODY, meta=other.replace("Oracle opens a campus in Texas", HEAD))) == "2026-12-20"


def changed(when):
    """Structured data that gives the day a page was last changed."""
    return f'<script>{{"dateModified": "{when}"}}</script>'


def test_a_page_kept_up_to_date_carries_the_day_of_its_last_change():
    """Market-size pages keep the date of their first version while their figures are renewed each year."""
    assert updated_date(page(BODY, meta=ld("2020-02-17") + changed("2026-08-03"))) == "2026-08-03"
    meta = published("2024-12-13") + '<meta property="article:modified_time" content="2026-11-19T15:38:00+0100"/>'
    assert updated_date(page(BODY, meta=meta)) == "2026-11-19"
    # A correction within days is no new version, an undated page stays undated, and other stories' days say nothing.
    assert updated_date(page(BODY, meta=ld("2026-08-01") + changed("2026-08-03"))) == ""
    assert updated_date(page(BODY, meta=changed("2026-08-03"))) == ""
    assert updated_date(page(BODY, meta=ld("2020-02-17") + changed("2026-08-03") + changed("2026-09-09"))) == ""


def test_the_writer_the_checker_and_the_source_list_see_the_day_of_the_last_change():
    source = dict(kind="web", id="w", host="example.com", title="Market size", url="https://example.com/m",
                  published="2020-02-17", updated="2026-08-03", content="The market is worth $3.69 billion in 2026.")  # fmt: skip
    claim = dict(id="c", type="claim", status="kept", source="w", agent="sector", text=source["content"],
                 passage=source["content"])  # fmt: skip
    shown = writer.evidence([claim], [], {"w": source}, company={"as_of": "2026-12-29"})
    for text in (writer._evidence_text("c", shown["c"], {"w": source}, checking=False), verify.item_block(claim, {"w": source}),
                 report._source_title(source, "")):  # fmt: skip
        assert "2020-02-17, last updated 2026-08-03" in text
    named = "The market is worth $3.69 billion, on a page updated on August 3, 2026."
    assert "2026" not in narrative_checks._without_bound_dates(named, [shown["c"]]).split("page")[1]
    assert writer.evidence([claim], [], {"w": source}, company={"as_of": "2026-01-31"})["c"]["late"]
