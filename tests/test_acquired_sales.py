"""Check what filing passages about acquisitions establish and how that decides the growth grade."""

import time

import pytest

from metis_lite import acquired_sales, report, report_presentation
from metis_lite.reference_data import REPORT_LABELS
from metis_lite.scorecard import build
from tests.test_scorecard import COMPANY, YEARS, check_findings, factors, fig, source

UNSIZED = "The filing passages cited do not say how much an acquired business added to a full year's sales"
UNCOVERED = "No filed statement was found that calls every acquisition small in the fiscal year ended "
BANK = {**COMPANY, "sic": "6021"}
EFFECTS = "The effects of the {} acquisitions, individually and in the aggregate, were not material to our results of operations."
EVERY_YEAR = [EFFECTS.format(year) for year in (2023, 2024, 2025)]


def annual_report(year, content, **fields):
    """A saved annual report of the company, filed in the February after its year."""
    sid = f"10-K_{year}_item-8.txt"
    return {sid: {**source(sid, content, f"{year + 1}-02-01"), "period": f"{year}-12-31", **fields}}


def growth(*passages, company=COMPANY, scale=1e9, sources=None, extra=(), years=YEARS):
    """Grade a company with sales of 130 units in 2025 from acquisition findings: a passage, or (passage, event)."""
    found, claims = dict(sources or {}), []
    for n, entry in enumerate(passages):
        passage, event, fields = (*entry, {})[:3] if isinstance(entry, tuple) else (entry, "", {})
        sid = f"_item-{n}.txt"
        found[sid] = {**source(sid, passage), **fields}
        claims.append({"id": f"acquisition-{n}", "source": sid, "status": "kept", "passage": passage,
                       "text": "An acquisition affects revenue comparability.", "score_event": event,
                       "question": "scorecard.feature.acquisition"})  # fmt: skip
    check_findings(found, claims, company)
    metric = "net_interest_income" if company is BANK else "revenue"
    opens = {year: f"{int(year[:4]) - 1}-02-01" if year.endswith("-01-31") else None for year in years}
    values = zip(years, (100, 109, 118, 130), strict=True)
    rows = [fig(metric, year, value * scale, start=opens[year]) for year, value in values]
    return factors(build(company, [*rows, *extra], [], sources=found, claims=claims, fiscal_years=years))["growth"]


# Sentences marked with a company are from its filings; the others follow wording that is common in annual reports.
@pytest.mark.parametrize(
    "passage",
    [
        # AMZN
        "Pro forma results of operations have not been presented because the effects of the 2025 transactions, "
        "individually and in the aggregate, were not material to our consolidated results of operations.",
        # ADBE
        "Financial results and pro forma financial information have not been presented for the Semrush acquisition as "
        "the impact to our condensed consolidated financial statements was not material.",
        # CRM
        "The Company has included the financial results of Spiff, which were not material, in its consolidated "
        "financial statements from the date of acquisition.",
        # META
        "Pro forma historical results of operations related to these business acquisitions have not been presented "
        "because they are not significant to our consolidated financial statements, either individually or in aggregate.",
        "The impact of these acquisitions on net sales was insignificant.",
        "Revenue from the acquired business was immaterial in fiscal 2025.",
        "None of these acquisitions was material to our consolidated financial statements.",
        "The acquisitions, both individually and in the aggregate, were not significant to the Company's results.",
        "On May 1, 2025, we completed the acquisition of Acme for $1.1 billion. Acme's results were not material to our "
        "consolidated results of operations.",
        "Acquisitions did not materially affect net sales in fiscal 2025.",
        "We have included the results of Acme in our consolidated results since the acquisition date. Acme's results were "
        "not material to our consolidated results of operations in fiscal 2025.",
    ],
)
def test_a_filed_statement_that_acquired_results_were_small_clears_only_what_it_speaks_for(passage):
    assert acquired_sales.read(passage, "2021-12-31", YEARS[-1], "2026-02-01", True).state == "small"
    assert growth(passage)["reason"].startswith(UNCOVERED + "2023-12-31 or 2024-12-31")


def test_statements_about_every_acquisition_of_every_year_let_growth_be_graded():
    graded = growth(*EVERY_YEAR)
    assert graded["value"] == pytest.approx(100 * (1.3 ** (1 / 3) - 1)), graded["reason"]
    notes = [note for note in graded["notes"] if note.startswith("Growth uses reported revenue.")]
    assert len(notes) == 3 and "The filing of 2026-02-01 says that acquisitions in 2023 had no material" in notes[0]
    assert growth(*EVERY_YEAR[1:])["reason"] == (UNCOVERED + "2023-12-31, so a rule withholds the growth grade.")
    assert growth(EVERY_YEAR[2])["reason"].startswith(UNCOVERED + "2023-12-31 or 2024-12-31, so")
    one = "The results of the acquisition of Acme were not material to our results of operations."
    assert growth(one)["reason"].startswith(UNCOVERED + "2023-12-31 or 2024-12-31 or 2025-12-31, so")


@pytest.mark.parametrize(
    "passage",
    [
        # CRM, which also bought Informatica, and LLY
        "The Company has included the financial results of Regrello, which were not material, in its consolidated "
        "financial statements from the date of acquisition.",
        "Pro forma information has not been included as this acquisition did not have a material impact on our "
        "consolidated statements of operations for the year ended December 31, 2025.",
        # MCD: only the acquisitions the filing has just described
        "In 2025, we acquired Acme and Beta. These acquisitions did not have a material impact on the amount of recorded "
        "revenues or net income of the Company.",
        "Several acquisitions completed in 2025 were not material to our results of operations.",
        "Certain 2025 acquisitions were not material to our results of operations.",
        "The effects of two 2025 acquisitions were not material to our results of operations.",
        "The effects of the 2025 acquisitions of Acme and Beta were not material to our results of operations.",
        "The effects of our acquisitions in Europe in 2025 were not material to our results of operations.",
        "The effects of our software acquisitions in 2025 were not material to our results of operations.",
        "The effects of our acquisitions, individually and in the aggregate, were not material to our results of operations.",
        "Apart from Informatica, the effects of the 2025 acquisitions were not material to our results of operations.",
        "Aside from Informatica, our 2025 acquisitions were not material to our results of operations.",
        "Besides Informatica, the effects of the 2025 acquisitions were not material to our results of operations.",
        "Outside of Informatica, the 2025 acquisitions were not material to our results of operations.",
        "Save for Informatica, the 2025 acquisitions were not material to our results of operations.",
        "Unlike Informatica, the 2025 acquisitions were not material to our results of operations.",
        "Not including Informatica, the 2025 acquisitions were not material to our results of operations.",
        "In addition to Informatica, we made acquisitions in 2025 that were not material to our results of operations.",
        "There were no material acquisitions in 2025 besides Informatica.",
        "In 2025, our Canadian subsidiary did not make any material acquisitions.",
        # The few weeks after a closing do not size a deal that adds a full year of sales later.
        "The results of the 2025 acquisitions included in our 2025 results of operations were not material.",
        "The effects of the 2022 acquisitions were not material to our results of operations. The results of Acme, "
        "acquired in 2025, were not material to our results of operations.",
    ],
)
def test_a_statement_about_some_deals_does_not_speak_for_the_year(passage):
    assert growth(*EVERY_YEAR[:2], passage)["reason"].startswith((UNSIZED, UNCOVERED + "2025-12-31, so a rule"))


def test_a_year_that_filings_may_name_in_two_ways_counts_only_when_both_are_covered():
    # One company calls the year ended January 2026 fiscal 2026, another calls it fiscal 2025.
    years = ["2023-01-31", "2024-01-31", "2025-01-31", "2026-01-31"]
    company = {**COMPANY, "as_of": "2026-03-20"}
    three = [EFFECTS.format(f"fiscal {year}") for year in (2024, 2025, 2026)]
    assert growth(*three, company=company, years=years)["reason"].startswith(UNCOVERED + "2024-01-31, so")
    assert growth(EFFECTS.format("fiscal 2023"), *three, company=company, years=years)["score"] is not None


def test_the_companys_saved_annual_reports_can_speak_for_a_year_no_finding_covers():
    # AMZN, December 2026: the finding covered 2025, and the two annual reports before it said the same of their years.
    earlier = annual_report(2023, f"Note 5\n{EVERY_YEAR[0]}") | annual_report(2024, f"Costs rose. {EVERY_YEAR[1]}")
    graded = growth(EVERY_YEAR[2], sources=earlier)
    assert graded["score"] is not None, graded["reason"]
    said = " ".join(graded["notes"])
    assert all(f"The filing of {year + 1}-02-01 says that acquisitions in {year} had" in said for year in (2023, 2024))
    price = "In May 2024, we acquired Acme for $2.0 billion."
    assert growth((price, "acme"), sources=earlier)["reason"].startswith(UNCOVERED + "2025-12-31, so")
    assert growth((price, "acme"), EVERY_YEAR[2], sources=earlier)["score"] is not None


@pytest.mark.parametrize(
    ("content", "fields"),
    [
        (EVERY_YEAR[1], {"form": "10-Q"}),
        (EVERY_YEAR[1], {"url": "https://www.sec.gov/Archives/edgar/data/2/f"}),
        (EVERY_YEAR[1], {"rival": "Other"}),
        (EVERY_YEAR[1], {"kind": "web"}),
        (EVERY_YEAR[1], {"filed": "2026-03-01"}),  # after the report's date
        (EFFECTS.format(2024).replace("The effects", "Other than Acme, the effects"), {}),
        (EFFECTS.format("other 2024"), {}),
        ("The results of Acme, acquired in 2024, were not material to our results of operations.", {}),
        ("The acquisition of Acme contributed significantly to net sales. " + EVERY_YEAR[1], {}),
        ("Transaction costs of the 2024 acquisitions were not material to our results of operations.", {}),
        ("Realized gains recorded in principal transactions revenue were not material for the year 2024.", {}),  # JPM
    ],
)
def test_only_the_companys_own_annual_report_on_all_deals_fills_a_year(content, fields):
    withheld = growth(EVERY_YEAR[0], EVERY_YEAR[2], sources=annual_report(2024, content, **fields))
    assert withheld["reason"] == UNCOVERED + "2024-12-31, so a rule withholds the growth grade."


@pytest.mark.parametrize(
    ("passage", "share"),
    [
        ("In May 2025, we acquired Acme for $1.2 billion in cash.", 0.9),
        ("On March 1, 2024, we completed the acquisition of Acme for a total purchase price of $1.3 billion.", 1.0),
        ("In 2024, we acquired two software companies for an aggregate purchase price of approximately $900 million.", 0.7),
        ("We acquired Acme in May 2025 for total cash consideration of $650 million, net of cash acquired.", 0.5),
    ],
)  # fmt: skip
def test_a_price_too_low_to_buy_material_sales_lets_growth_be_graded(passage, share):
    graded = growth(passage)
    assert graded["score"] is not None, graded["reason"]
    assert f"The acquisition prices filed are {share}% of revenue for the fiscal year ended 2025-12-31" in " ".join(
        graded["notes"]
    )


@pytest.mark.parametrize(
    "passage",
    [
        "In May 2025, we acquired Acme for $1.4 billion in cash.",
        "In May 2025, we acquired a 40% stake in Acme for $0.5 billion.",
        "In May 2025, we acquired the remaining interest in Acme for $0.5 billion.",
        "In May 2025, we acquired Acme for $0.5 billion and the assumption of its debt.",
        "In May 2025, we acquired Acme for $0.5 billion in cash and 20 million shares of our common stock.",
        "In May 2025, we acquired Acme for $0.5 billion plus contingent consideration.",
        "In May 2025, we acquired Acme for an initial payment of $0.5 billion.",
        "In May 2025, we acquired Acme for $0.5 billion and Beta.",
        "In 2025, we acquired several companies, including Acme for $0.5 billion.",
        "In May 2025, we acquired Acme out of bankruptcy for $0.5 billion.",
        "In May 2025, we acquired Acme for $0.5 billion. The acquisition had a material effect on net sales.",
        "In May 2025, we acquired Acme for $0.5 billion. Acme accounted for 40% of the increase in net sales.",
        "In May 2025, we acquired Acme for $0.5 billion. Its net sales have doubled since.",
        "The acquisition of Acme in 2025 resulted in goodwill of $0.5 billion.",
        "The acquisition of Acme in 2025 accounted for $0.5 billion of the change in inventories.",
        # SAVE, then the same kind of payment in other words
        "Under the Merger Agreement, JetBlue reimbursed the Company for the $25.0 million Frontier Expenses.",
        "After the acquisition of Acme in 2025, we settled a claim for $0.5 billion.",
        "Since we acquired Acme in 2025, we have sold two of its plants for $0.5 billion.",
        "To fund the acquisition of Acme in 2025, we issued notes for $0.5 billion.",
        "We recorded $0.5 billion of cash consideration payable for the acquisition of Acme.",
    ],
)
def test_a_price_that_is_high_partial_or_unclear_does_not_size_the_acquired_sales(passage):
    assert growth(passage)["reason"].startswith(UNSIZED)


@pytest.mark.parametrize(
    "passage",
    [
        # KO, then JNJ's wording for 2025
        "In 2025, the company did not make any significant acquisitions.",
        "During fiscal year 2025, the Company did not make any material acquisitions that qualified as a business "
        "combination.",
        "There were no material acquisitions in 2025.",
        "Acquisitions completed in 2025 were not material to our results of operations.",
        "The effect of our fiscal 2025 acquisitions on net sales was not material.",
    ],
)
def test_other_filed_wordings_that_speak_for_a_whole_year(passage):
    graded = growth(*EVERY_YEAR[:2], passage)
    assert graded["score"] is not None, graded["reason"]


def test_a_filing_speaks_only_for_years_that_had_ended_when_it_was_filed():
    quarter = (EVERY_YEAR[2], "", {"form": "10-Q", "filed": "2025-10-20"})
    assert growth(*EVERY_YEAR[:2], quarter)["reason"].startswith(UNCOVERED + "2025-12-31, so")
    results = (EVERY_YEAR[2], "", {"form": "8-K", "filed": "2026-01-30"})
    assert growth(*EVERY_YEAR[:2], results)["score"] is not None
    early = annual_report(2024, "The effects of the 2025 acquisitions were not material to our results of operations.")
    assert growth(*EVERY_YEAR[:2], sources=early)["reason"].startswith(UNCOVERED + "2025-12-31, so")


def test_a_measured_amount_is_not_reported_as_a_statement_that_a_years_deals_were_small():
    amount = "Our 2025 acquisitions contributed $1.3 billion of net sales in 2025."
    assert "are 1.0% of revenue" in " ".join(growth(amount)["notes"])
    mixed = growth(*EVERY_YEAR[:2], amount)
    assert mixed["reason"].startswith(UNCOVERED + "2025-12-31, so")
    card = {"business": {"status": "graded", "letter": "B", "reason": ""}, "factors": [mixed]}
    assert UNCOVERED[:20].lower() in report_presentation.business_note(card).lower()


def test_a_low_price_does_not_outweigh_a_filed_material_effect():
    price = "In May 2025, we acquired Acme for $0.8 billion in cash."
    effect = "The acquisition of Acme significantly increased our net sales."
    assert growth((price, "acme"))["score"] is not None
    assert growth((price, "acme"), (effect, "acme"))["reason"].startswith(UNSIZED)


def test_the_note_names_only_statements_about_every_acquisition():
    one = "The results of the acquisition of Acme were not material to our results of operations."
    notes = [note for note in growth(*EVERY_YEAR, (one, "acme"))["notes"] if "says that acquisitions" in note]
    assert len(notes) == 3 and all(" in 202" in note for note in notes)


def test_prices_of_separate_deals_add_up_and_a_deal_counts_once():
    acme, beta = (f"In May 2025, we acquired {name} for $0.8 billion in cash." for name in ("Acme", "Beta"))
    assert growth((acme, "acme"), (acme.replace("May", "June"), "acme"))["score"] is not None
    assert growth((acme, "acme"), (beta, "beta"))["reason"].startswith(UNSIZED)
    small = "The results of the acquisition of Acme were not material to our results of operations."
    assert growth((acme, "acme"), (small, "acme"))["score"] is not None  # the price sizes the deal
    assert growth((acme, "acme"), (small.replace("Acme", "Beta"), "beta"))["reason"].startswith(UNCOVERED)


@pytest.mark.parametrize(
    "passage",
    [
        # CRM, META and CRM: about costs, not sales
        "The transaction costs associated with the acquisition were not material.",
        "Acquisition-related costs were not material and were expensed as incurred.",
        "Expense contributions from our recent acquisitions were insignificant to our results of operations.",
        "The purchase price was not material to our consolidated financial statements.",
        "The goodwill recognized on the acquisition was not material to our financial statements.",
        "The effect of the acquisition on net income was not material.",
        "The acquisition was not material to our financial position.",
        "The effect of the acquisition on our results of operations was not immaterial.",
        "The acquisition was not insignificant to net sales.",
        "The acquisitions were not individually material to our results of operations but were material in the aggregate.",
        "Other than Acme, the 2025 acquisitions were not material to our results of operations.",
        "We acquired Acme in January 2025. We also completed other acquisitions during 2025 that were not material to "
        "our results of operations.",
        "On February 22, 2023, we acquired One Medical for $3.5 billion. The effects of the 2025 transactions were not "
        "material to our results of operations.",
        "The acquisitions were not material to our results of operations in 2024. In 2025, the acquisition of Acme had a "
        "material effect on net sales.",
        "The effect of the 2024 acquisitions on 2025 revenue was not material; we acquired Acme in 2025.",
        "We acquired Acme for $3.0 billion in 2024. Changes in foreign currency did not have a material effect on net "
        "sales.",
        "We do not expect the acquisition to have a material effect on our results of operations.",
        "The acquired company's revenue in Europe was not material.",
        "Revenue synergies from the acquisition were not material in 2025.",
        "Revenue from related parties of the acquired company was not material.",
        "In connection with the acquisition, we recorded $4 million of severance, which was not material to our results "
        "of operations.",
        "The impact on net sales in the quarter of the acquisition was not material.",
        # A price, goodwill, a mixture, a comparison without the deal, or a total does not give the size
        "We acquired Acme for $2.0 billion in cash.",
        "The acquisition resulted in goodwill of $0.2 billion.",
        "Excluding acquisitions, revenue increased 2%.",
        "Pro forma revenue including the acquired business was $5.0 billion.",
        "Net sales increased $3.2 billion, or 8%, primarily due to the acquisition of Acme.",
        "Net sales increased $0.9 billion due to higher volumes and the acquisition of Acme.",
        "Acquisitions accounted for 40% of the increase in net sales.",
        "Acquisitions, net of divestitures, contributed 3% to revenue growth.",
        "Acquisition transaction costs of $50 million represented 0.4% of net sales.",
        "The acquisition contributed $20 million of operating income.",
        # MSFT: 44 points of one product line's growth
        "Xbox content and services revenue increased 50% driven by 44 points of net impact from the Activision Blizzard "
        "acquisition.",
        # CRM: part of a year
        "The acquisition of Informatica in November 2025 contributed approximately $456 million and $900 million of "
        "total revenues for the three and six months ended July 31, 2025, respectively.",
        # One of several deals, or one of several amounts
        "In 2025 we acquired Acme for $2.0 billion and Beta for $9.0 billion; Acme contributed $100 million of net sales.",
        "We acquired Acme, Beta and Gamma during 2024. Acme contributed $50 million of net sales.",
        "Net sales increased 2% due to acquisitions and 3% due to price.",
        # JNJ: the sales of a whole franchise that includes the acquired business
        "The Cardiovascular franchise, which includes sales from Shockwave Medical (Shockwave) acquired on May 31, 2024, "
        "achieved sales of $7.7 billion in 2024, representing an increase of 21.4% from 2023.",
        "Neuroscience products, which include sales of CAPLYTA acquired with the Intra-Cellular Therapies acquisition on "
        "April 2, 2025, achieved sales of $7.8 billion in 2025, an increase of 10.1% as compared to the prior year.",
        "We expect the acquisition of Acme to contribute approximately $1.0 billion of net sales in the next year.",
        "In 2025 we generated $50.0 billion of revenue and completed the acquisition of Acme.",
    ],
)
def test_a_passage_that_does_not_size_the_acquired_sales_withholds_growth(passage):
    withheld = growth(passage)
    assert withheld["score"] is None and withheld["reason"].startswith(UNSIZED), withheld


@pytest.mark.parametrize(
    ("passage", "share"),
    [
        # CRM, then MSFT
        ("Agentforce 360 Platform, Slack and Other revenue for the year ended December 31, 2025 includes $388 million in "
         "subscription and support revenue from Informatica, which the Company acquired in November 2025.", 0.3),
        ("Activision Blizzard, Inc., which was acquired on October 13, 2023, and whose financial statements constitute "
         "less than 1 percent of total assets as of June 30, 2024 after excluding goodwill and intangible assets "
         "acquired, and 2 percent of total revenues for the year ended June 30, 2024.", 2.0),
        ("Splunk contributed $1.4 billion of total revenue in fiscal 2025 since the acquisition closed on March 18, 2024.", 1.1),
        ("The acquisition of Acme contributed $1.3 billion, or 9%, to net sales.", 1.0),
        ("Acquisitions contributed 2 percentage points to net sales growth.", 2.0),
        ("Net sales grew 9%, of which 2 percentage points came from the acquisition of Acme.", 2.0),
        ("In May 2025, we acquired Acme. Acme contributed revenues of $1.3 billion and a net loss of $15 million.", 1.0),
        ("Acme, acquired in 2023, contributed $1.3 billion and $0.9 billion of net sales in 2025 and 2024, respectively.", 1.0),
        ("Acme and Beta, both acquired in 2025, contributed $1.3 billion and $2.6 billion of net sales, respectively.", 3.0),
        ("The 2025 period includes $1.3 billion of revenue from Acme, which was acquired in the first quarter of 2025.", 1.0),
        ("Our 2025 revenue included $1.3 billion from businesses acquired in 2025 and $2.6 billion from businesses acquired "
         "in 2024.", 3.0),
        ("The Acme acquisition contributed $9.0 billion of net sales in 2025.", 6.9),
        ("Net sales increased 10%, including 6% from acquisitions.", 6.0),
    ],
)  # fmt: skip
def test_only_amounts_tied_to_sales_count_as_acquired_sales(passage, share):
    measured = growth(passage)
    if share < 5:
        assert measured["score"] is not None, measured["reason"]
        assert f"are {share}% of revenue for the fiscal year ended 2025-12-31" in " ".join(measured["notes"])
    else:
        assert measured["score"] is None
        assert measured["reason"].startswith(f"Acquired sales came to {share}% of the latest fiscal year's total")


def test_each_deal_counts_once_and_separate_deals_add_up():
    first = "The Acme acquisition contributed $3.9 billion of net sales in 2025."
    again = "Net sales included $3.9 billion from the acquisition of Acme."
    other = "The Beta acquisition contributed $3.9 billion of net sales in 2025."
    assert "are 3.0% of revenue" in " ".join(growth((first, "acme"), (again, "Acme "))["notes"])
    assert growth((first, "acme"), (other, "beta"))["reason"].startswith("Acquired sales came to 6.0%")
    price = "On May 1, 2025, we acquired Acme for $30.0 billion in cash."
    assert growth((first, "acme"), (price, "acme"))["score"] is not None  # the amount sizes the deal the price is for
    assert growth((first, "acme"), (price, "beta"))["reason"].startswith(UNSIZED)


def test_an_amount_for_the_first_weeks_or_for_less_than_a_year_does_not_size_a_deal():
    for part in ("per month in 2025", "a week in 2025", "in the month of December 2025", "monthly in 2025"):
        assert growth(f"The Acme acquisition contributed $1.0 billion of net sales {part}.")["score"] is None, part
    weeks = "Acme, acquired on December 2, {}, contributed $0.5 billion of net sales in {}."
    assert growth(weeks.format(2024, 2024))["reason"].startswith(UNSIZED)  # its first full year came in 2025
    assert growth(weeks.format(2025, 2025))["score"] is not None  # all that it added to the sales compared
    assert growth(weeks.format(2023, 2024))["score"] is not None  # a full year
    assert growth(weeks.format(2024, 2024).replace("0.5", "20.0"))["reason"].startswith("Acquired sales came to")
    older = ("Acme contributed $0.5 billion of net sales since the acquisition.", "", {"filed": "2025-02-01"})
    assert growth(older)["reason"].startswith(UNSIZED)


def test_every_company_in_a_list_must_be_sized():
    three = "In July 2021, we acquired Acme, Beta, and Gamma. "
    assert acquired_sales.read(three, "2021-12-31", YEARS[-1], "2026-02-01", True).state == "outside"
    added = "Net sales increased 10% in 2025, and acquisitions contributed 7 percentage points to net sales growth."
    assert growth(three + added)["reason"].startswith("Acquired sales came to 7.0%")
    three = "In 2025, we acquired Acme, Beta, and Gamma. "
    amounts = "Acme and Beta contributed $50 million and $60 million of net sales, respectively."
    assert growth(three + amounts)["reason"].startswith(UNSIZED)
    prices = "In 2025, we acquired Acme for $0.2 billion, and in 2025 we acquired Beta."
    assert growth(prices)["reason"].startswith(UNSIZED)


def test_a_large_percentage_counts_only_when_it_is_of_the_companys_whole_sales():
    part = "Acquisitions contributed 6 percentage points to segment net sales growth in the Tools division in 2025."
    assert growth(part)["reason"].startswith(UNSIZED)


def test_a_deal_pending_in_an_earlier_filing_is_not_taken_as_still_pending():
    old = ("We have a pending acquisition of Acme for $40 billion.", "", {"filed": "2025-02-01"})
    assert growth(old)["reason"].startswith(UNSIZED)


def test_a_saved_report_is_read_only_for_the_years_still_missing():
    saved = annual_report(2023, EVERY_YEAR[0]) | annual_report(2024, EVERY_YEAR[1])
    notes = " ".join(growth(*EVERY_YEAR[1:], sources=saved)["notes"])
    assert "The filing of 2024-02-01 says that acquisitions in 2023 had" in notes and "2025-02-01" not in notes


def test_a_statement_about_one_years_deals_does_not_clear_another_years():
    priced = "In May {}, we acquired Acme for $2.0 billion."
    assert growth(*EVERY_YEAR, (priced.format(2025), "acme"))["score"] is not None
    for passage in (priced.format(2022), "We acquired Acme for $2.0 billion."):
        assert growth(*EVERY_YEAR, (passage, "acme"))["reason"].startswith(UNSIZED)
    undated = "These acquisitions were not material to our results of operations."
    assert growth(*EVERY_YEAR, (undated, "acme"), (priced.format(2022), "acme"))["score"] is not None
    assert growth(*EVERY_YEAR, (undated, "beta"), (priced.format(2022), "acme"))["score"] is None
    one = "The effect of the acquisition of Beta in 2025 on our results of operations was not material."
    assert growth(*EVERY_YEAR[:2], (one, "beta"), (priced.format(2025), "acme"))["reason"].startswith(UNSIZED)


@pytest.mark.parametrize(
    ("passage", "graded"),
    [
        ("In January 2026, we acquired Acme, which had revenue of $90.0 billion in 2025.", True),
        ("On January 15, 2026, we completed the acquisition of Acme for $10.0 billion.", True),
        ("On January 15, 2026, we completed the previously announced Acme merger.", True),
        ("The acquisition of Acme for $10.0 billion closed on January 15, 2026.", True),
        ("Acme, a maker of tools that we acquired on June 19, 2018, sells to builders.", True),
        ("Our acquisition of Acme in 2020 expanded our offerings.", True),
        ("Costs relate to the Acme acquisition in 2020.", True),
        ("The increase was due to our acquisition of Acme in January 2026.", True),
        ("In January 2026, we agreed to acquire Acme for $40 billion.", True),
        ("The acquisition of Acme is expected to close in 2026, subject to customary closing conditions.", True),
        ("In November 2025, we agreed to acquire Acme for $40 billion. We expect to close the deal in 2026.", True),
        # Nothing says whether a deal agreed before the year ended has closed since.
        ("In November 2025, we entered into a definitive agreement to acquire Acme for $40 billion.", False),
        (
            "In January 2024, we agreed to acquire Acme for $40 billion. The transaction closed three months later.",
            False,
        ),
        (
            "In January 2024, we entered into an agreement to acquire Acme for $40 billion, which closed after "
            "regulatory approval.",
            False,
        ),
        ("In March 2025, we agreed to acquire Acme for $40 billion. We expect to close the deal in June 2025.", False),
        ("In July 2021, we acquired Slack for $27.1 billion.", True),  # both ends of the comparison include it
        ("In fiscal 2022, we acquired Acme for $4 billion.", False),
        ("On December 31, 2025, we completed the acquisition of Acme for $10.0 billion.", False),
        ("In 2021 and 2022, we acquired two companies for $4 billion.", False),
        (
            "In January 2025, we acquired Acme for $1.0 billion. In January 2026, we acquired Beta for $9.0 billion.",
            False,
        ),
        ("In 2021, we acquired a 40% stake in Acme and in 2024 we bought the rest.", False),
        ("We agreed to acquire Acme in 2024 and closed the transaction in March 2025 for $4.0 billion.", False),
    ],
)
def test_only_deals_closed_within_the_years_compared_affect_growth(passage, graded):
    assert (growth(passage)["score"] is not None) == graded


@pytest.mark.parametrize(
    "passage",
    [
        "Results are presented as if the acquisition of Acme had occurred on January 1, 2021.",
        "These are not the results that would have occurred had the acquisition of Acme been completed on January 1, 2021.",
        "Pro forma sales assume that the Acme acquisition had closed on January 1, 2021.",
        "The FTC sought to enjoin our proposed acquisition of Acme.",
        "Two states sued to block the proposed merger with Acme.",
        "Amortization covers intangible assets acquired in business combinations executed beginning in fiscal 2019.",
        "Growth includes business acquisitions occurring after fiscal 2025 and the acquisition of Acme.",
        "Lower integration costs in 2026 related to the acquisition of Acme.",
        "Acquired in-process research and development was $30 million in the fourth quarter of 2021.",
        "Stores acquired during 2026 & 2025 had sales of $9.0 billion.",
        # The date tells something other than the closing.
        "We acquired Acme for $40 billion and expect to complete the integration in 2026.",
        "We acquired Acme for $40 billion and completed its integration in January 2026.",
        "We completed the acquisition of Acme for $40 billion and expect it to be accretive to earnings in 2026.",
        "We financed the acquisition of Acme for $40 billion with cash and notes maturing in 2031.",
        "The acquisition of Acme, for which we paid $40 billion, is expected to add to earnings in 2026.",
        "In January 2026, we completed our $2.0 billion notes offering, which repaid the loan for the acquisition of Acme.",
        "On January 5, 2026, we sold the business we acquired from Acme.",
        "We acquired Acme for $40 billion, a company founded in 1998.",
        "We acquired Acme, which was founded in 1998, for $40 billion.",
        "In 1998, the founder of Acme, which we acquired for $40 billion, opened its first store.",
        "Net sales will grow because of the acquisition of Acme in 2026.",
        "We completed the acquisition of Acme for $40 billion on March 5, 2026.",  # later than the filing
    ],
)
def test_a_date_that_is_not_a_closing_does_not_put_a_deal_outside_the_years_compared(passage):
    assert growth(passage)["reason"].startswith(UNSIZED)
    later = "On January 2, 2026, we completed the acquisition of Acme for $10.0 billion."
    assert growth(
        f"{later} The pro forma results of Acme are presented as if it had been acquired on January 1, 2025."
    )["score"]


def test_a_quarterly_filing_does_not_size_a_years_acquired_sales():
    passage = "The Acme acquisition contributed $1.0 billion of net sales."
    assert growth((passage, "", {"form": "10-K/A"}))["score"] is not None
    assert growth((passage, "", {"form": "10-Q"}))["reason"].startswith(UNSIZED)


def test_a_banks_growth_gets_the_same_check_against_its_own_revenue_or_loans():
    fees = [fig("noninterest_income", YEARS[-1], 70e9)]
    loans = [fig("gross_loans", YEARS[-1], 1000e9, stock=True)]
    assert growth(company=BANK)["score"] is not None

    def bank(passage):
        return growth(passage, company=BANK, extra=[*fees, *loans])

    amount = ("First Republic, acquired in May 2025, contributed ${} billion of net interest income and $1.0 billion of "
              "noninterest revenue in 2025.")  # fmt: skip
    assert "are 2.0% of revenue" in " ".join(bank(amount.format("3.0"))["notes"])
    assert bank(amount.format("19.0"))["reason"].startswith("Acquired revenue came to 10.0% of")
    taken = "On May 1, 2023, the Firm acquired approximately ${} billion of loans in the First Republic acquisition."
    assert "are 2.0% of loans" in " ".join(bank(taken.format(20))["notes"])
    assert bank(taken.format(173))["reason"].startswith("Acquired loans came to 17.3% of")
    assert bank("On May 1, 2023, we acquired First Republic for $10.6 billion.")["reason"].startswith(UNSIZED)
    assert growth(taken.format(20))["reason"].startswith(UNSIZED)  # loans do not size an operating company's sales


@pytest.mark.parametrize(
    ("passage", "company", "warned"),
    [
        ("The Acme acquisition contributed $9.0 billion of net sales in 2025.", COMPANY, True),
        ("We acquired Acme for $2.0 billion in cash.", COMPANY, False),
        ("The acquisition of Acme contributed 9% of total net revenue in 2025.", BANK, False),
    ],
)
def test_the_report_gives_the_true_reason_and_warns_of_high_values_only_for_measured_sales(passage, company, warned):
    factor = growth(passage, company=company, extra=[fig("noninterest_income", YEARS[-1], 70e9)])
    card = {"business": {"status": "graded", "letter": "B", "reason": ""}, "factors": [factor]}
    said = report_presentation.business_note(card)
    assert "missing" not in said and "a rule withholds the growth grade" in said
    run = {"company": {"as_of": "2026-12-02"}, "valuation": {"schema_version": "m4", "scenarios": {"base": {}}},
           "scorecard": {**card, "market": {"valuation": {"status": "graded"}}}}  # fmt: skip
    assert (REPORT_LABELS["bought_growth"] in report._report_limits(run)) == warned


def test_a_long_passage_is_read_quickly():
    words = (
        "Acme, ",
        "results of the acquisitions of the ",
        "a $1 million, ",
        "The acquisition of Acme and Beta, the ",
    )
    began = time.monotonic()
    for text in words:
        assert growth("We acquired " + text * 100 + "companies.")["score"] is None
    for size in (250, 4000):
        assert growth("We acquired " + "A " * size + "companies.")["score"] is None
    assert time.monotonic() - began < 20


def test_the_small_acquisition_note_appears_once_and_only_beside_a_grade():
    again = "The effect of our 2025 acquisitions, individually and in aggregate, was not material to net sales."
    unsized = "In May 2022, we acquired Acme for $2.0 billion."

    def said(*passages):
        graded = growth(*passages)
        return graded["score"], [note for note in graded["notes"] if note.startswith("Growth uses reported revenue")]

    score, notes = said(*EVERY_YEAR, again)
    assert score is not None and len(notes) == 3
    assert said(*EVERY_YEAR, (unsized, "acme")) == (None, [])
