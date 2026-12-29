"""Filed events that void the accounts or fix the share price: Items 4.02 and 1.03 and a cash merger."""

import pytest
from test_scorecard import COMPANY as SAVED_COMPANY
from test_scorecard import factors

from metis_lite import pipeline, sec
from metis_lite.filed_events import notices
from metis_lite.reference_data import REPORT_LABELS
from metis_lite.report_presentation import _plain_reason
from metis_lite.scorecard import GENERAL, build

COMPANY = SAVED_COMPANY | {"as_of": "2026-12-01"}
BALANCE = "Total assets | 9,000 | 8,000"
MERGER = "each share of {} outstanding before the Effective Time will be cancelled and converted into the right to receive {}"


def filed(day, form, content="", items="", **extra):
    """One saved filing of the test company."""
    name = f"{form.replace('/', '')}_{day}"
    title = f"{form} filed {day}" + (f" (items {items})" if items else "")
    accession = f"0000000001-{day[2:4]}-{day[5:7]}{day[8:]}{len(name):02d}"
    url = f"https://www.sec.gov/Archives/edgar/data/{COMPANY['cik']}/{accession.replace('-', '')}/{name}.htm"
    row = dict(id=name, kind="sec", form=form, filed=day, period="", accession=accession, url=url, title=title)
    return row | dict(content=content) | extra


def saved(*filings):
    """The run's source index."""
    return {f["id"]: f for f in filings}


ANNUAL = filed("2026-02-20", "10-K", BALANCE)
WITHDRAWN = filed(
    "2026-03-16", "8-K", "Item 4.02 The annual report on Form 10-K should not be relied upon.", "4.02,9.01"
)


@pytest.mark.parametrize(
    ("later", "expected"),
    [
        ([], True),
        ([filed("2026-04-30", "10-K/A", "Part III. Directors, executive officers and governance")], True),
        ([filed("2026-05-08", "10-Q", BALANCE)], True),
        ([filed("2026-05-08", "10-Q/A", BALANCE)], True),  # the notice withdraws the annual report
        ([filed("2026-06-30", "10-K/A", BALANCE)], False),
        ([filed("2026-07-13", "10-K", BALANCE)], False),  # Tupperware's next annual report
    ],
)
def test_withdrawn_accounts_are_refused_until_new_statements_replace_them(later, expected):
    reasons = notices(COMPANY, saved(ANNUAL, WITHDRAWN, *later))
    assert ("withdrawn" in reasons) is expected
    assert not expected or "2026-03-16" in reasons["withdrawn"]


def test_an_amended_quarterly_report_replaces_a_withdrawn_quarter():
    notice = filed("2026-06-16", "8-K", "Item 4.02 The Form 10-Q for March 31, 2026 should not be relied upon.", "4.02")
    assert "withdrawn" in notices(COMPANY, saved(ANNUAL, notice))
    assert not notices(COMPANY, saved(ANNUAL, notice, filed("2026-06-20", "10-Q/A", BALANCE)))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Vendors may hesitate to deal with a company that recently emerged from Chapter 11 protection.", True),
        ("We expect to emerge from Chapter 11 in the first quarter.", True),
        ("On June 1, 2026 the Company and its subsidiaries emerged from the Chapter 11 Cases.", False),
    ],
)
def test_a_bankruptcy_lasts_until_a_filing_says_the_company_emerged(text, expected):
    petition = filed("2025-11-18", "8-K", "Item 1.03 Voluntary petition", "1.01,1.03,2.04")
    annual = filed("2026-02-20", "10-K", "We filed voluntary petitions under Chapter 11.")
    reasons = notices(COMPANY, saved(petition, annual, filed("2026-06-02", "8-K", text, "8.01")))
    assert ("bankruptcy" in reasons) is expected


def test_a_bankruptcy_that_the_newest_report_no_longer_mentions_has_ended():
    """Amplify Energy's petition of 2016 says nothing about its values of 2026."""
    petition = filed("2016-01-17", "8-K", "Item 1.03 Voluntary petition", "1.03")
    current = filed("2026-05-08", "10-Q", BALANCE)
    assert not notices(COMPANY, saved(petition, ANNUAL))
    old = filed("2026-02-20", "10-K", "The Bankruptcy Court confirmed the plan of reorganization.")
    assert "bankruptcy" in notices(COMPANY, saved(petition, old))
    assert not notices(COMPANY, saved(petition, old, current))
    exhibit = old | {"id": "z-exhibit", "content": "Exhibit 31. Certification of the chief executive officer."}
    assert "bankruptcy" in notices(COMPANY, saved(petition, old, exhibit))  # one report, saved as two documents
    assert "bankruptcy" in notices(COMPANY, saved(petition, filed("2026-05-08", "10-Q")))  # nothing was read


def test_leaving_an_earlier_bankruptcy_does_not_end_a_second_one():
    """Spirit Airlines left its first bankruptcy in March 2025 and filed again in August."""
    first = filed("2025-05-08", "10-Q", "On March 12, 2025 we emerged from Chapter 11.")
    petition = filed("2025-08-29", "8-K", "Item 1.03 Voluntary petition", "1.03")
    after = filed("2025-11-10", "10-Q", "We emerged from the 2024 Bankruptcy. The Bankruptcy Court approved our loan.")
    assert "2025-08-29" in notices(COMPANY, saved(first, petition, after))["bankruptcy"]
    assert not notices(COMPANY, saved(petition, after))  # with one petition, the same words describe its end
    promised = "the Company shall have emerged from bankruptcy no later than fifteen months after the Petition Date"
    assert not notices(COMPANY, saved(filed("2020-10-13", "8-K", promised), petition, after))  # Mallinckrodt's first


@pytest.mark.parametrize(
    ("shares", "paid", "expected"),
    [
        ("the Company's common stock, par value $1.00 per share,", "$55.00 per share in cash, without interest", True),
        ("our common stock (subject to certain exceptions)", "$157.00 in cash, without interest", True),
        ("Company Common Stock (other than rollover shares)", "$24.25 per share of Company Common Stock in cash", True),
        ("common stock, par value $0.001 per share, of the Company", "an amount in cash equal to $30.00", True),
        (
            "our common stock (except dissenting shares)",
            'an amount in cash per share, without interest, equal to (such amount, the "Merger Consideration") (i) $33.50',
            True,
        ),
        ("Apellis common stock", "$41.00 per share in cash", False),  # the company is the buyer
        ("our common stock", "0.8 shares of Parent common stock", False),
        (
            "our common stock",
            "(i) $2.13 in cash, without interest and (ii) 1.9126 shares of Parent common stock",
            False,
        ),
        ("our common stock", "$197.00 in cash and 0.3450 of a share of Parent common stock", False),
        ("our common stock", "one share of Parent common stock and $28.22 in cash", False),
        (
            "our common stock",
            '(i) 0.3450 (the "Exchange Ratio") of a share of common stock, par value $0.01, of Parent and (ii) $197 in cash',
            False,
        ),
        ("our common stock", "$9.00 in cash and 0.25 validly issued, fully paid and nonassessable shares", False),
        ("our common stock", "for each share, par value $0.01 per share, an amount in cash", False),
        ("our common stock", "$30.00 in cash and a number of validly issued shares of Parent stock", False),
    ],
)
def test_only_a_cash_merger_for_this_company_fixes_the_price(shares, paid, expected):
    signing = filed("2026-09-21", "8-K", MERGER.format(shares, paid) + ".", "1.01,9.01")
    reasons = notices(COMPANY, saved(ANNUAL, signing))
    assert ("merger" in reasons) is expected
    ended = filed("2026-11-04", "8-K", "Item 1.02 The parties terminated the Merger Agreement.", "1.02")
    assert not notices(COMPANY, saved(ANNUAL, signing, ended))
    loan = filed("2026-11-04", "8-K", "Item 1.02 The Company repaid its credit agreement.", "1.02")
    assert ("merger" in notices(COMPANY, saved(ANNUAL, signing, loan))) is expected


def test_a_rival_filing_and_a_merger_of_an_earlier_year_say_nothing_about_this_company():
    text = MERGER.format("our common stock", "$33.50 in cash")
    old = filed("2025-02-20", "10-K", text)
    rival = filed("2026-09-21", "8-K", text, "1.01,1.03,4.02", rival="XYZ")
    assert notices(COMPANY, saved(old, ANNUAL, rival)) == {}


def test_withdrawn_accounts_withhold_every_financial_grade():
    card = build(COMPANY, [], [], sources=saved(ANNUAL, WITHDRAWN))
    assert all("Item 4.02" in factors(card)[key]["reason"] for key in GENERAL)
    assert card["business"]["letter"] is None


@pytest.mark.parametrize(("item", "notice"), [("4.02", WITHDRAWN), ("1.03", filed("2026-05-06", "8-K", "", "1.03"))])
def test_the_values_are_withheld_with_the_notice_first(tmp_path, item, notice):
    """Generation and layout both call this estimate, so layout repeats the decision from the saved filings."""
    values = [pipeline.estimate(tmp_path, COMPANY, [], [], [], saved(ANNUAL, notice), materialize=False) for _ in "12"]
    assert values[0] == values[1]
    assert f"Item {item}" in values[0]["problems"][0]
    assert not values[0]["scenarios"].get("base", {}).get("per_share")


def test_an_earlier_bankruptcy_notice_is_saved_with_the_current_filings():
    def listed(form, day, items=""):
        """One row of the SEC's filing list."""
        return sec.Filing(form, f"{form}-{day}", day, day, "main.htm", items)

    old = listed("8-K", "2025-11-18", "1.01,1.03")
    window = [listed("10-K", "2026-02-20"), old, listed("8-K", "2025-12-01", "1.01"), listed("10-Q", "2025-11-10")]
    chosen = sec.select_filings(window, "2026-12-01")
    assert old in chosen
    assert [f.filed for f in chosen] == ["2026-02-20", "2025-11-10", "2025-11-18"]


@pytest.mark.parametrize("event", ["withdrawn", "bankruptcy", "merger"])
def test_the_grade_card_prints_the_event_and_not_a_stock_sentence(event):
    reason = REPORT_LABELS["filed_events"][event].format(date="2024-09-10", price="24.25", form="8-K")
    missing = "Métis could not establish the operating margin. It needs a year of filed operating profit."
    assert _plain_reason([reason]) == reason
    assert _plain_reason([reason, missing]) == f"{reason} {missing} The grade is withheld."
