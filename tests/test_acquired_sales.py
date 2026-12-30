"""Growth is graded only when what the company paid for other businesses could not have changed its letter."""

import pytest

from metis_lite import report, report_presentation, scorecard
from metis_lite.reference_data import REPORT_LABELS
from metis_lite.scorecard import build
from metis_lite.scorecard_inputs import SCORECARD_TAGS
from metis_lite.xbrl_facts import statement_concepts
from tests.test_scorecard import COMPANY, YEARS, check_findings, factors, fig, source

BANK = {**COMPANY, "sic": "6021"}
FIRST, *_, LAST = YEARS
UNSIZED = "The filings mention an acquisition, but not what it cost"
EVERY_DEAL = "The effects of these acquisitions on our results of operations were not material."


def paid(metric, end, percent):
    """A filed purchase amount, as a percent of the 130 billion of sales in the last year."""
    return fig(metric, end, percent * 1.3e9, stock=metric == "goodwill")


def growth(*filed, passages=(), company=COMPANY, sales=(100, 109, 118, 130), report_year="2025", form="10-K"):
    """Grade the growth of a company from its yearly sales, filed purchase amounts and checked passages."""
    found, claims = {}, []
    for n, passage in enumerate(passages):
        sid = f"_item-{n}.txt"
        found[sid] = {**source(sid, passage), "period": f"{report_year}-12-31", "form": form}
        claims.append({"id": f"acquisition-{n}", "source": sid, "status": "kept", "passage": passage,
                       "text": "An acquisition affects revenue comparability.", "score_event": f"deal {n}",
                       "question": "scorecard.feature.acquisition"})  # fmt: skip
    check_findings(found, claims, company)
    metric = "net_interest_income" if company is BANK else "revenue"
    rows = [fig(metric, year, value * 1e9) for year, value in zip(YEARS, sales, strict=True)]
    return factors(build(company, [*rows, *filed], [], sources=found, claims=claims, fiscal_years=YEARS))["growth"]


@pytest.mark.parametrize(
    ("filed", "share"),
    [
        ([("acquisition_payments", LAST, 5)], 5),
        ([("acquisition_payments", LAST, 8)], 8),
        ([("acquisition_payments", LAST, 4), ("acquisition_shares", LAST, 4)], 8),  # cash and shares are one price
        ([("acquisition_payments", YEARS[1], 4), ("acquisition_payments", LAST, 4)], 8),  # the years add up
        ([("acquisition_payments", FIRST, 8)], 8),  # bought during the first year, so only partly in its sales
        ([("goodwill_acquired", LAST, 8)], 8),
        ([("goodwill", FIRST, 10), ("goodwill", YEARS[1], 18), ("goodwill", YEARS[2], 18), ("goodwill", LAST, 3)], 8),
        ([("acquisition_payments", LAST, 5), ("goodwill_acquired", LAST, 3)], 5),  # goodwill is part of the price
        ([("goodwill", YEARS[0], 18), ("goodwill", LAST, 28), ("goodwill_acquired", LAST, 3)], 3),  # exchange rates
        ([("acquisition_payments", LAST, -9), ("goodwill_acquired", LAST, 1)], 1),  # cash acquired with the business
    ],
)
def test_growth_keeps_its_letter_only_if_it_would_without_every_dollar_paid(filed, share):
    factor = growth(*(paid(*amount) for amount in filed))
    if share < 6:
        assert factor["score"] is not None
        assert f"{share}.0% of the latest year's revenue" in " ".join(factor["notes"])
    else:
        assert factor["score"] is None
        assert f"{share}.0% of the latest year's revenue" in factor["reason"]
        assert "would be C instead of B" in factor["reason"]


def test_the_report_prints_a_checked_passage_once_under_its_factor():
    factor = growth(paid("acquisition_payments", LAST, 1), passages=["In May 2025, we acquired Acme."])
    page = report_presentation.factor_block(factor, {}, {})
    assert page.count("An acquisition affects revenue comparability.") == 1


def test_an_f_stays_and_a_fast_grower_stays_when_purchases_cannot_change_the_letter():
    large = paid("acquisition_payments", LAST, 30)
    assert growth(large, sales=(130, 100, 90, 80))["grade"]["letter"] == "F"
    assert growth(paid("acquisition_payments", LAST, 8), sales=(100, 200, 400, 800))["grade"]["letter"] == "A"
    assert growth(large)["score"] is None


def test_a_company_that_files_no_purchase_is_graded_unless_a_finding_names_a_deal():
    assert growth()["score"] is not None
    assert growth(passages=["In May 2025, we acquired Acme."])["reason"].startswith(UNSIZED)
    assert growth(passages=["In May 2025, we acquired Acme for $2.0 billion."])["score"] is not None
    assert growth(passages=["In May 2025, we acquired Acme for $40.0 billion."])["score"] is None
    two = [f"In May 2025, we acquired {name} for $5.0 billion." for name in ("Acme", "Beta")]
    assert growth(passages=two[:1])["score"] is not None and growth(passages=two)["score"] is None


def test_a_deal_paid_in_shares_needs_their_filed_value_or_its_price():
    small, passage = paid("acquisition_payments", LAST, 1), "We acquired Acme in an all-stock transaction."
    assert growth(small, passages=["In May 2025, we acquired Acme."])["score"] is not None
    assert growth(small, passages=[passage])["reason"].startswith(UNSIZED)
    assert growth(small, passages=[passage + " We issued shares worth $23.0 billion."])["score"] is None
    assert growth(small, paid("acquisition_shares", LAST, 1), passages=[passage])["score"] is not None


@pytest.mark.parametrize(
    ("passage", "graded"),
    [
        (EVERY_DEAL, True),
        ("None of our acquisitions in 2025 had a material effect on earnings, individually or in the aggregate.", True),
        ("The impact of the 2025 business combinations on revenue was immaterial.", True),
        (
            "Pro forma results have not been presented because the effects of the 2025 transactions, individually and in "
            "the aggregate, were not material to our consolidated results of operations.",
            True,
        ),  # fmt: skip
        ("None of our acquisitions in 2024 and 2025 had a material effect on earnings.", True),
        ("None of our acquisitions in 2024 had a material effect on earnings.", False),  # speaks for another year
        ("In 2024, we acquired three companies. " + EVERY_DEAL, False),
        ("In 2025, we acquired Acme. Acquisitions in 2024 had no material effect on our results.", False),
        ("The acquisition of Acme was not material to our results of operations.", False),  # speaks for one deal
        ("The results of other acquisitions completed in 2025 were not material.", False),
        ("Excluding Acme, acquisitions did not have a material effect on our results.", False),
        ("Acquisitions had a material effect on our results of operations.", False),
        ("The costs of these acquisitions were not material.", False),
    ],
)
def test_only_a_plain_statement_on_every_deal_of_a_year_settles_what_the_numbers_cannot(passage, graded):
    large = paid("acquisition_payments", LAST, 20)
    assert (growth(large, passages=[passage])["score"] is not None) == graded
    if graded:
        assert growth(large, passages=[passage], report_year="2024")["score"] is None  # it speaks for its own year
        assert growth(large, passages=[passage], form="10-Q")["score"] is None


def test_the_cash_flow_line_settles_a_year_before_a_note_that_repeats_the_price():
    # Johnson & Johnson's 2023 note prints Abiomed's price again, and its cash flow statement shows none for that year.
    bought = paid("acquisition_payments", YEARS[1], 4)
    note = [paid("acquisition_price", year, 4) for year in (YEARS[1], YEARS[2])]
    assert "4.0% of" in " ".join(growth(bought, paid("acquisition_payments", YEARS[2], 0), *note)["notes"])
    assert growth(*note)["score"] is None  # without that line the note's two prices of 4 count


def test_goodwill_alone_gives_way_to_a_larger_price_in_a_checked_passage():
    goodwill, passage = paid("goodwill_acquired", LAST, 4), "In May 2025, we acquired Acme for $20.0 billion."
    assert "about 4.0% of" in " ".join(growth(goodwill, passages=["In May 2025, we acquired Acme."])["notes"])
    assert growth(goodwill, passages=[passage])["score"] is None
    twice = growth(goodwill, passages=[passage, passage + " Acme makes anvils."])
    assert twice["reason"] == growth(goodwill, passages=[passage])["reason"]  # one deal told twice is one price


@pytest.mark.parametrize(("sales", "told"), [((130, 120, 110, 100), True), ((100, 109, 118, 130), False)])
def test_shrinking_sales_say_that_sold_businesses_count(sales, told):
    # Target's and Moderna's sales fell without a sale of any business, so the note only says what one would do.
    assert any("If the company sold a business" in note for note in growth(sales=sales)["notes"]) == told
    assert not any("sold a business" in note for note in growth(sales=sales, company=BANK)["notes"])


def test_a_banks_purchases_are_compared_with_its_whole_revenue():
    fees = fig("noninterest_income", LAST, 130e9)
    assert growth(fees, company=BANK)["score"] is not None
    assert growth(fees, paid("acquisition_payments", LAST, 12), company=BANK)["score"] is not None
    assert growth(fees, paid("acquisition_payments", LAST, 40), company=BANK)["score"] is None


def test_the_filed_purchase_tags_are_read_from_the_structured_data():
    tags = {"PaymentsToAcquireBusinessesNetOfCashAcquired": "acquisition_payments",
            "StockIssuedDuringPeriodValueAcquisitions": "acquisition_shares",
            "PaymentsToAcquireBusinessesGross": "acquisition_price",
            "GoodwillAcquiredDuringPeriod": "goodwill_acquired", "Goodwill": "goodwill",
            "ifrs-full:Goodwill": "goodwill"}  # fmt: skip
    for tag, metric in tags.items():
        assert SCORECARD_TAGS[tag][0] == statement_concepts()[tag][0] == metric


@pytest.mark.parametrize("bought", [True, False])
def test_the_report_gives_the_true_reason_and_warns_of_high_values_only_for_filed_purchases(bought):
    factor = growth(paid("acquisition_payments", LAST, 20)) if bought else growth(passages=["We acquired Acme."])
    card = {"business": {"status": "graded", "letter": "B", "reason": ""}, "factors": [factor]}
    said = report_presentation.business_note(card)
    assert "missing" not in said and "a rule withholds the growth grade" in said
    letter = {"status": "graded", "bought_growth": bought}
    run = {"company": {"as_of": "2026-12-02"}, "scorecard": {**card, "market": {"valuation": letter}}}
    run["valuation"] = {"schema_version": "m6", "scenarios": {"base": {}}, "method": "discounted cash flow to the firm"}
    assert (REPORT_LABELS["bought_growth"] in report._report_limits(run)) == bought


@pytest.mark.parametrize(
    ("percent", "year", "company", "told"),
    [(20, LAST, COMPANY, True), (2, LAST, COMPANY, False), (40, LAST, BANK, False), (20, FIRST, COMPANY, False)],
    ids=["may-be-bought", "small", "bank-values-use-no-sales", "before-the-growth-the-forecast-uses"],
)
def test_the_valuation_letter_is_told_when_the_growth_may_have_been_bought(monkeypatch, percent, year, company, told):
    seen = []
    monkeypatch.setattr(scorecard, "_market_score", lambda *a, bought_growth, **k: seen.append(bought_growth) or {})
    extra = [fig("noninterest_income", LAST, 130e9)] if company is BANK else []
    growth(*extra, paid("acquisition_payments", year, percent), company=company)
    assert seen == [told]
