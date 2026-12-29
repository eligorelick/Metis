"""Check what filing passages about acquisitions establish and how that decides the growth grade."""

import time

import pytest

from metis_lite import report, report_presentation
from metis_lite.reference_data import REPORT_LABELS
from metis_lite.scorecard import build
from tests.test_scorecard import COMPANY, YEARS, check_findings, factors, fig, source

UNSIZED = "The filing passages cited do not say how much an acquired business added to sales"
BANK = {**COMPANY, "sic": "6021"}


def growth(*passages, company=COMPANY, scale=1e9, sources=None, extra=()):
    """Grade a company with sales of 130 units in 2025 from acquisition findings: a passage, or (passage, event)."""
    found, claims = {}, []
    for n, entry in enumerate(passages):
        passage, event, fields = (*entry, {})[:3] if isinstance(entry, tuple) else (entry, "", {})
        sid = f"_item-{n}.txt"
        found[sid] = {**source(sid, passage), **fields}
        claims.append({"id": f"acquisition-{n}", "source": sid, "status": "kept", "passage": passage,
                       "text": "An acquisition affects revenue comparability.", "score_event": event,
                       "question": "scorecard.feature.acquisition"})  # fmt: skip
    check_findings(found, claims, company)
    metric = "net_interest_income" if company is BANK else "revenue"
    rows = [fig(metric, y, v * scale) for y, v in zip(YEARS, (100, 109, 118, 130), strict=True)]
    return factors(build(company, [*rows, *extra], [], sources=found, claims=claims, fiscal_years=YEARS))["growth"]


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
def test_a_filed_statement_that_acquired_results_were_small_lets_growth_be_graded(passage):
    graded = growth(passage)
    assert graded["value"] == pytest.approx(100 * (1.3 ** (1 / 3) - 1)), graded["reason"]
    note = next(note for note in graded["notes"] if note.startswith("Growth uses reported revenue."))
    assert "filing of 2026-02-01" in note and ("in 2025" in note) == ("2025" in passage)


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


def test_a_statement_about_one_years_deals_does_not_clear_another_years():
    small = "The effects of the 2025 acquisitions, individually and in the aggregate, were not material to our results."
    assert (
        growth((small, "2025-deals"), ("In May 2025, we acquired Acme for $2.0 billion.", "acme"))["score"] is not None
    )
    for passage in ("In May 2023, we acquired Acme for $2.0 billion.", "We acquired Acme for $2.0 billion."):
        assert growth((small, "2025-deals"), (passage, "acme"))["reason"].startswith(UNSIZED)
    undated = "These acquisitions were not material to our results of operations."
    assert growth((undated, "acme"), ("In May 2023, we acquired Acme for $2.0 billion.", "acme"))["score"] is not None
    assert growth((undated, "beta"), ("In May 2023, we acquired Acme for $2.0 billion.", "acme"))["score"] is None
    one = "The effect of the acquisition of Beta in 2025 on our results of operations was not material."
    assert growth((one, "beta"), ("In May 2025, we acquired Acme for $2.0 billion.", "acme"))["score"] is None


@pytest.mark.parametrize(
    ("passage", "graded"),
    [
        ("In March 2026, we acquired Acme, which had revenue of $90.0 billion in 2025.", True),
        ("On October 15, 2026, we completed the acquisition of Acme for $10.0 billion.", True),
        ("In November 2025, we entered into a definitive agreement to acquire Acme for $40 billion.", True),
        ("In July 2021, we acquired Slack for $27.1 billion.", True),  # both ends of the comparison include it
        ("In fiscal 2022, we acquired Acme for $4 billion.", False),
        ("On December 31, 2025, we completed the acquisition of Acme for $10.0 billion.", False),
        ("In 2021 and 2022, we acquired two companies for $4 billion.", False),
        (
            "In January 2025, we acquired Acme for $1.0 billion. In March 2026, we acquired Beta for $9.0 billion.",
            False,
        ),
        ("In 2021, we acquired a 40% stake in Acme and in 2024 we bought the rest.", False),
        ("We agreed to acquire Acme in 2024 and closed the transaction in March 2025 for $4.0 billion.", False),
    ],
)
def test_only_deals_closed_within_the_years_compared_affect_growth(passage, graded):
    assert (growth(passage)["score"] is not None) == graded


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

    amount = ("First Republic, acquired in May 2023, contributed ${} billion of net interest income and $1.0 billion of "
              "noninterest revenue in 2023.")  # fmt: skip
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
    assert time.monotonic() - began < 20


def test_the_small_acquisition_note_appears_once_and_only_beside_a_grade():
    small = "Acquisitions completed in 2025 were not material to our results of operations."
    again = "The effect of our 2025 acquisitions, individually and in aggregate, was not material to net sales."
    unsized = "In May 2024, we acquired Acme for $2.0 billion."

    def said(*passages):
        graded = growth(*passages)
        return graded["score"], [note for note in graded["notes"] if note.startswith("Growth uses reported revenue")]

    score, notes = said((small, "one"), (again, "two"))
    assert score is not None and len(notes) == 1
    assert said((small, "one"), (unsized, "acme")) == (None, [])
