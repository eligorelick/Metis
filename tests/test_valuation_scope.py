"""A valuation uses one date for its cash flows and net cash, and says what its bridge to equity leaves out."""

import datetime as dt
import json
from pathlib import Path

import pytest

from metis_lite import (
    figures,
    input_confidence,
    report,
    report_presentation,
    scenario_drivers,
    scenario_model,
    scorecard,
    writer,
)

COMPANY = {"ticker": "EX", "cik": 1, "as_of": "2026-12-02", "sic": "3990", "reporting_currency": "USD",
           "annual_form": "10-K"}  # fmt: skip
TAGS = {"common_shares_outstanding": "dei:EntityCommonStockSharesOutstanding", "revenue": "us-gaap:Revenues",
        "long_term_investments": "us-gaap:LongTermInvestments", "captive_finance_scope": "filing:scope"}  # fmt: skip
QUARTER = "2026-09-30"


def fig(metric, end, value, kind="fiscal_year", start=""):
    """One filed figure with the authority that production code requires."""
    point = kind == "balance_sheet_date"
    unit = "shares" if "shares" in metric else "ratio" if metric == "captive_finance_scope" else "USD"
    start = "" if point else start or end[:4] + "-01-01"
    filed = (dt.date.fromisoformat(end) + dt.timedelta(days=40)).isoformat()
    basis = TAGS.get(metric, "us-gaap:" + metric)
    auth = figures.filed_authority(
        cik="1", metric=metric, basis=basis, start=start, end=end, filed=filed, unit=unit, scale="units",
        accession=f"0000000001-{filed[2:4]}-{filed[5:7]}{filed[8:]}01", value=value, source="sources/sec/x",
        passage=f"{metric} {value}")  # fmt: skip
    return {"id": f"{metric}.{end}.{kind}.{value}", "authority": auth, "value": value, "metric": metric,
            "period_end": end, "period_start": start, "currency": auth["currency"], "unit": unit, "period_type": kind,
            "issuer": "1", "definition": basis}  # fmt: skip


def balance(end, cash, debt=0):
    """Every balance the bridge from firm value to equity needs at one date."""
    held = dict(statement_cash=cash, statement_debt=debt, finance_lease_total=0, statement_preferred=0, minority_interest=0)  # fmt: skip
    return [fig(k, end, v, "balance_sheet_date") for k, v in held.items()]


def issuer(*extra, quarter=QUARTER, interim=True, debt=0):
    """Four calendar years growing 8% at a 15% margin, with $100 of cash at the last close and $240 at the quarter."""
    rows = [*extra, *balance("2025-12-31", 100, debt), *balance(quarter, 240, debt)]
    for year, sales in zip(range(2022, 2026), (1000, 1080, 1170, 1260), strict=True):
        parts = dict(revenue=1, operating_income=0.15, pretax_income=0.15, income_tax_expense=0.0315,
                     capital_expenditures=0.05, depreciation_amortization=0.04, working_capital_investment=0)  # fmt: skip
        rows += [fig(metric, f"{year}-12-31", sales * share) for metric, share in parts.items()]
    for end, scale in ((quarter.replace("2026", "2025"), 925), (quarter, 1010)) if interim else ():
        rows += [
            fig("revenue", end, scale, "year_to_date"),
            fig("operating_income", end, scale * 0.155, "year_to_date"),
        ]
    return [*rows, fig("common_shares_outstanding", quarter, 100, "balance_sheet_date")]


def value(rows, quarter=QUARTER, market=None):
    """Value the issuer at a 9% rate with the production valuation code."""
    rows = input_confidence.assess(rows, COMPANY, market=market)
    usable = scenario_drivers.eligible(rows, COMPANY, None, comparatives=True)
    rate = dict(name="discount_rate", base=9.0, derived=True, evidence=["calc:k"], reason="market",
                risk_free=dict(rate=4.5, date=quarter))  # fmt: skip
    return scenario_model.build(scenario_model.model_basis(usable, COMPANY, [], quarter, None), COMPANY, rate)


def base(result):
    """The published base value per share."""
    assert not result["problems"], result["problems"]
    return result["scenarios"]["base"]["per_share"]


def test_comparable_interims_are_valued_at_the_quarter():
    result = value(issuer())
    assert base(result) > 0 and result["discount_anchor"] == result["equity_bridge"]["period_end"] == QUARTER


def test_a_short_gap_values_everything_at_the_fiscal_close_and_says_so():
    result = value(issuer(quarter="2026-03-31", interim=False), "2026-03-31")
    assert base(result) > 0 and result["discount_anchor"] == result["equity_bridge"]["period_end"] == "2025-12-31"
    assert result["equity_bridge"]["value"] == 100  # not the $240 held a quarter later
    (note,) = [n for n in result["estimates"] if "full fiscal year" in n]
    assert "2025-12-31" in note and "2026-03-31" in note and "2.15%" in note


@pytest.mark.parametrize(
    ("extra", "close"),
    [((), "2025-12-31"), ((fig("revenue", "2025-12-31", 1200),), "2024-12-31")],
    ids=["nine-months-late", "latest-annual-sales-conflict"],
)
def test_a_long_gap_between_the_forecast_and_the_balance_sheet_withholds_the_value(extra, close):
    rows = issuer(*extra, *balance("2024-12-31", 90), interim=False)
    (problem,) = value(rows)["problems"]
    assert close in problem and QUARTER in problem


def test_a_changed_fiscal_year_does_not_mix_dates():
    # Annual filings to June 2025, a six-month transition report, then a March quarter under a December year-end.
    rows = [*balance("2025-06-30", 100), *balance("2026-03-31", 400)]
    for year, sales in zip(range(2022, 2026), (1000, 1080, 1170, 1260), strict=True):
        parts = dict(revenue=1, operating_income=0.15, pretax_income=0.15, income_tax_expense=0.0315,
                     capital_expenditures=0.05, depreciation_amortization=0.04, working_capital_investment=0)  # fmt: skip
        rows += [fig(m, f"{year}-06-30", sales * s, start=f"{year - 1}-07-01") for m, s in parts.items()]
    rows += [fig("revenue", "2026-03-31", 330, "year_to_date"), fig("operating_income", "2026-03-31", 50, "year_to_date"),
             fig("common_shares_outstanding", "2026-03-31", 100, "balance_sheet_date")]  # fmt: skip
    (problem,) = value(rows, "2026-03-31")["problems"]
    assert "2025-06-30" in problem and "2026-03-31" in problem


@pytest.mark.parametrize(("profit", "said"), [(156.55, False), (-100, True), (500, True), (-3000, True)])
def test_a_value_that_rests_on_an_unusual_latest_year_says_so(profit, said):
    """Boston Beer's year held a jury verdict of $194 million, and Valero's a rare peak in refining margins."""
    usual = [r for r in issuer() if (r["metric"], r["period_end"]) != ("operating_income", QUARTER)]
    result = value([*usual, fig("operating_income", QUARTER, profit, "year_to_date")])
    notes = [n for n in result.get("estimates", []) if "latest twelve months" in n]
    assert (base(result) > 0) == (profit > -3000) and len(notes) == said
    if said:
        settled = scenario_model.case_price(
            {**result, "starting_state": {**result["starting_state"], "margin": 0.15}}, "base"
        )
        margin = figures.fmt(result["starting_state"]["margin"] * 100, "percent")
        assert margin in notes[0] and "15.0%" in notes[0] and figures.fmt(settled, "usd_per_share") in notes[0]


def investments(amount, end=QUARTER):
    """A filed balance of long-term investments."""
    return fig("long_term_investments", end, amount, "balance_sheet_date")


def test_filed_investments_outside_the_bridge_are_stated_with_their_value_per_share():
    plain, held = value(issuer()), value(issuer(investments(700)))
    assert base(held) == base(plain)  # stated, never added
    (note,) = [n for n in held["estimates"] if "investments" in n]
    assert "$700" in note and "$7.00 a share" in note and "before tax" in note and QUARTER in note
    assert not [n for n in plain.get("estimates", []) if "investments" in n]


def test_investments_held_for_policyholders_are_left_out_without_an_amount():
    # GE's investment securities back its insurance liabilities, so they are not extra value for shareholders.
    result = value(issuer({**investments(700), "held_for_others": "Insurance liabilities and annuity benefits"}))
    (note,) = [n for n in result["estimates"] if "investments" in n]
    assert "could not be settled" in note and "$700" not in note
    assert card(result, result["scenarios"]["upper"]["per_share"] * 1.05)["letter"] == "D"


def test_investments_already_counted_as_securities_are_not_reported_as_left_out():
    securities = fig("statement_marketable_debt", QUARTER, 300, "balance_sheet_date")
    result = value(issuer(investments(300), securities))
    assert base(result) and result["equity_bridge"]["value"] == 540
    assert not [n for n in result.get("estimates", []) if "long-term investments" in n]
    partly = value(issuer(investments(450), securities))
    assert [n for n in partly["estimates"] if "$150" in n]


def card(result, close, quarter=QUARTER, **options):
    """Grade the valuation against a closing price with the production scorecard."""
    quote = dict(date=quarter, as_of=quarter, price=close, ticker="EX", currency="USD", basis="as_traded_close",
                 share_basis=result["share_basis"], security_type="common_share", instrument="XNAS:EX", source="s",
                 equivalence_source="s")  # fmt: skip
    ready = {**result, "market_rate": dict(status="derived", confidence="Standard")}
    facts = {i for c in result["calcs"] for i in c["inputs"]}
    company = {**COMPANY, "as_of": "2026-10-02"}
    return scorecard._market_score(company, ready, quote, [], "general", facts, **options)["valuation"]


@pytest.mark.parametrize(
    ("amount", "above_bull", "letter"),
    [(5, 1.05, "D"), (700, 1.7, "D"), (700, 1.05, None)],
    ids=["immaterial", "same-letter-either-way", "letter-would-change"],
)
def test_a_letter_that_an_omitted_balance_would_change_is_withheld(amount, above_bull, letter):
    result = value(issuer(investments(amount)))
    grade = card(result, result["scenarios"]["upper"]["per_share"] * above_bull)
    assert grade["letter"] == letter and grade["status"] == ("graded" if letter else "unavailable")
    if not letter:  # the reason shows both letters and the amount per share, in the card and under the limits
        assert "instead of D" in grade["reason"] and "$7.00 a share" in grade["reason"]
        assert grade["grade"]["status"] == "withheld"
        run = dict(company=dict(as_of="2026-10-02"), valuation=result, scorecard=dict(market=dict(valuation=grade)))
        assert grade["reason"] in report._report_limits(run)


@pytest.mark.parametrize(("times_bull", "letter"), [(0.95, None), (1.5, None), (2.1, "F")])
def test_values_that_rest_on_bought_growth_support_no_letter_but_an_f(times_bull, letter):
    result = value(issuer())
    close = result["scenarios"]["upper"]["per_share"] * times_bull
    assert card(result, close)["letter"]
    grade = card(result, close, bought_growth=True)
    assert grade["letter"] == letter
    if not letter:
        assert "acquired sales" in grade["reason"] and grade["grade"]["status"] == "withheld"
        assert report_presentation._plain_reason(grade["unavailable"]) == grade["reason"]
        run = dict(company=dict(as_of="2026-10-02"), valuation=result, scorecard=dict(market=dict(valuation=grade)))
        assert report_presentation.esc(grade["reason"]) in report._report_limits(run)


@pytest.mark.parametrize(
    ("debt", "letter"),
    [(4000, "B"), (4600, None), (9000, "F")],
    ids=["bear-below-zero", "base-below-zero", "worthless"],
)
def test_omitted_investments_are_added_before_a_negative_equity_counts_as_zero(debt, letter):
    result = value(issuer(investments(700), debt=debt))
    assert not result["problems"] and result["scenarios"]["lower"]["per_share"] == 0
    assert (result["scenarios"]["base"]["per_share"] == 0) == (debt > 4000)
    grade = card(result, 2.0)
    assert grade["letter"] == letter
    assert letter or "would be B instead of F" in grade["reason"]
    page, cover = report_presentation._modeled_cases(result, {}), report._cover_data(scored(grade), result)
    counted = [
        report_presentation.amount(v, "usd_per_share") for v in result["equity_bridge"]["omitted"]["cases"].values()
    ]
    assert f"the bear, base and bull values would be {counted[0]}, {counted[1]} and {counted[2]}." in page
    assert (f"with the investments that it leaves out, it would be {counted[0]}" in page) == (counted[0] != "$0.00")
    assert ("leave out long-term investments of at least $7.00 a share" in cover) == bool(letter)
    unnamed = {**result, "ticker": None, "report_date": None, "knowledge_cutoff": None}
    told = writer.judgment_context(Path(), {}, unnamed, score=scored(grade))
    assert ("$7.00 a share" in json.dumps(told)) == ("scenario:lower" in told) == bool(letter)


def scored(card):
    """The least that the report's cover needs of a scorecard."""
    return dict(status="unbound", market=dict(valuation=card))


def test_the_card_and_the_cases_give_the_date_the_values_are_discounted_to():
    result = value(issuer(quarter="2026-03-31", interim=False), "2026-03-31")
    grade = card(result, base(result), "2026-03-31")
    assert grade["inputs"][0]["model_date"] == "2025-12-31"
    shown = report_presentation._modeled_cases(result, {})
    assert "2025-12-31 measurement" in shown and "2026-03-31 measurement" not in shown


def test_the_card_gives_the_reason_for_each_withheld_value():
    late = value(issuer(quarter="2026-09-30", interim=False))
    arm = value(issuer(fig("captive_finance_scope", QUARTER, 1, "balance_sheet_date")))
    diluted = value(issuer(*share_years(100, 130)))
    held = value(issuer(investments(700)))
    omitted = card(held, held["scenarios"]["upper"]["per_share"] * 1.05)["unavailable"]
    for reasons in (late["problems"], arm["problems"], diluted["problems"], omitted):
        assert reasons and report_presentation._plain_reason(reasons) == reasons[0]


@pytest.mark.parametrize("scope", [1, 0], ids=["material-finance-arm", "immaterial"])
def test_a_finance_arms_debt_is_not_charged_whole_to_shareholders(scope):
    arm = fig("captive_finance_scope", QUARTER, scope, "balance_sheet_date")
    unfiled = value([r for r in issuer(arm) if r["metric"] != "operating_income"])  # such companies often file none
    assert ("large finance arm" in unfiled["problems"][0]) == bool(scope)
    result = value(issuer(arm, debt=800))
    if scope:
        (problem,) = result["problems"]
        assert "large finance arm" in problem and "mixed" not in problem and not result["scenarios"]
    else:
        assert base(result)


def share_years(basic, diluted, end="2025-12-31"):
    """Annual weighted-average share counts from one filing."""
    return fig("basic_shares", end, basic), fig("diluted_shares", end, diluted)


@pytest.mark.parametrize(
    ("basic", "diluted", "withheld"),
    [(100, 130, True), (1000, 1052, False), (100, 102, False), (130, 130, False), (110, 111, False)],
    ids=["30%-more-shares", "value-falls-4.9%", "ordinary-options", "loss-year-or-split", "buyback"],
)
def test_dilution_counts_even_when_the_cover_gives_a_share_count(basic, diluted, withheld):
    result = value(issuer(*share_years(basic, diluted)))
    if withheld:
        assert "dilut" in " ".join(result["problems"]).lower() and "up to 23.1%" in " ".join(result["problems"])
    else:
        assert base(result) == base(value(issuer()))


def test_share_counts_from_two_filings_are_not_compared():
    basic, diluted = share_years(100, 130)
    diluted["authority"]["accession"] = "0000000001-27-000009"
    assert input_confidence.dilution([basic, diluted]) is None  # a split between the two would look like dilution


def share_count(end, count):
    """A share count from the cover of a filing."""
    return fig("common_shares_outstanding", end, count, "balance_sheet_date")


@pytest.mark.parametrize(("before", "withheld"), [(50, True), (98, False)], ids=["doubled", "two-percent-more"])
def test_shares_issued_after_the_opening_date_are_not_set_against_its_net_cash(before, withheld):
    rows = issuer(share_count("2025-10-31", before), quarter="2026-03-31", interim=False)
    result = value(rows, "2026-03-31")
    (note,) = [n for n in result["problems" if withheld else "estimates"] if "2025-10-31" in n]
    assert "common shares" in note and "2026-03-31" in note and bool(result["scenarios"]) != withheld


def test_a_share_count_from_before_a_split_is_not_compared():
    rows = issuer(share_count("2025-10-31", 50), quarter="2026-03-31", interim=False)
    assert base(value(rows, "2026-03-31", {"splits": [{"date": "2026-01-15"}]})) > 0


@pytest.mark.parametrize(
    ("day", "blocked"), [("2022-12-31", False), ("2025-12-31", True), (QUARTER, True)], ids=["old", "last-year-end", "quarter"]
)  # fmt: skip
def test_a_finance_arm_counts_only_while_it_is_in_the_latest_annual_report(day, blocked):
    result = value(issuer(fig("captive_finance_scope", day, 1, "balance_sheet_date"), debt=100))
    assert any("finance arm" in p for p in result["problems"]) == blocked


@pytest.mark.parametrize(
    ("day", "stated"), [("2025-12-31", True), ("2024-12-31", False)], ids=["last-year-end", "older"]
)
def test_investments_filed_only_in_the_annual_report_are_stated_with_that_date(day, stated):
    notes = [n for n in value(issuer(investments(700, day)))["estimates"] if "investments" in n]
    assert [day in n for n in notes] == [True] * stated


def test_fewer_diluted_than_basic_shares_are_no_dilution():
    rows = [fig("basic_shares", "2025-12-31", 100), fig("diluted_shares", "2025-12-31", 95)]
    result = value(issuer(*rows))
    assert base(result) > 0 and not [n for n in result["estimates"] if "options" in n]


@pytest.mark.parametrize(("debt", "effect"), [(0, "4.4%"), (1000, "5.6%"), (2600, "11.8%")])
def test_debt_raises_the_stated_effect_of_a_date_gap(debt, effect):
    result = value(issuer(quarter="2026-06-30", interim=False, debt=debt), "2026-06-30")
    (note,) = [n for n in [*result["problems"], *result.get("estimates", [])] if "full fiscal year" in n]
    assert f"up to {effect}." in note
    assert bool(result["scenarios"]) == (debt == 0)  # above 5% the values are withheld


def test_a_date_gap_does_not_withhold_shares_that_stay_worthless():
    result = value(issuer(quarter="2026-03-31", interim=False, debt=9000), "2026-03-31")
    assert base(result) == 0


@pytest.mark.parametrize(("later", "withheld"), [(50, True), (98, False)], ids=["doubled-since", "two-percent-more"])
def test_the_first_share_count_after_the_opening_date_stands_in_for_a_missing_earlier_one(later, withheld):
    rows = issuer(share_count("2026-01-31", later), quarter="2026-03-31", interim=False)
    result = value(rows, "2026-03-31")
    assert any("2026-01-31" in p for p in result["problems"]) == withheld
    assert withheld or any("2026-01-31" in note for note in result["estimates"])


def test_a_report_says_when_no_earlier_share_count_could_be_compared():
    result = value(issuer(quarter="2026-03-31", interim=False), "2026-03-31")
    assert any("share count" in n and "after 2025-12-31 could not be fully checked" in n for n in result["estimates"])


def test_long_term_investments_with_two_filed_amounts_are_mentioned():
    result = value(issuer(investments(700), investments(900)))
    (note,) = [n for n in result["estimates"] if "long-term investments" in n]
    assert QUARTER in note and "could not be settled" in note
    assert card(result, base(result) * 0.9)["letter"]


@pytest.mark.parametrize(
    ("times_base", "said"),
    [(0.97, "A price 5% higher would leave the letter blank."), (1.2157, "A price 5% lower would leave the letter blank."),
     (1.6, "")],
    ids=["just-below", "just-above", "far-above"],
)  # fmt: skip
def test_the_price_note_knows_which_prices_leave_the_letter_blank(times_base, said):
    result = value(issuer(investments(700)))
    price = base(result) * times_base
    assert scorecard.letter_near(card(result, price)["inputs"][0]) == said
    if said:  # and the app does withhold the letter there
        assert card(result, price * (1.05 if "higher" in said else 0.95))["letter"] is None


def late_cover(*extra):
    """A March quarter valued from the December close, whose cover count is dated a few weeks later."""
    rows = issuer(*extra, quarter="2026-03-31", interim=False)
    old = [r for r in rows if r["metric"] == "common_shares_outstanding" and r["period_end"] == "2026-03-31"]
    return [*(r for r in rows if r not in old), share_count("2026-04-25", 100)]


def test_a_split_after_the_balance_date_is_not_read_as_new_shares():
    rows = late_cover(share_count("2025-10-31", 50))
    assert base(value(rows, "2026-03-31", {"splits": [{"date": "2026-04-10"}]})) > 0
    assert value(rows, "2026-03-31")["problems"]  # without the split the count really doubled


def test_last_years_diluted_average_is_not_taken_for_a_share_count():
    # The dilution check already covers options. Comparing the average with the cover would count them twice.
    result = value(issuer(*share_years(102, 106), quarter="2026-03-31", interim=False), "2026-03-31")
    assert base(result) > 0
    assert any("after 2025-12-31 could not be fully checked" in n for n in result["estimates"])


def securities(amount, end=QUARTER):
    """A filed balance of noncurrent marketable debt securities, which the bridge counts."""
    return fig("statement_marketable_debt", end, amount, "balance_sheet_date")


@pytest.mark.parametrize("now", [0, 600], ids=["sold-since", "bought-since"])
def test_investments_left_out_are_net_of_securities_held_on_the_same_day(now):
    result = value(issuer(investments(700, "2025-12-31"), securities(300, "2025-12-31"), securities(now)))
    (note,) = [n for n in result["estimates"] if "long-term investments" in n]
    assert "$400 at 2025-12-31" in note and "after $300 of securities" in note and "$4.00 a share" in note


def test_the_amount_left_out_is_not_guessed_when_that_days_securities_are_unknown():
    result = value(issuer(investments(700, "2025-12-31"), securities(600)))
    (note,) = [n for n in result["estimates"] if "long-term investments" in n]
    assert "could not be settled" in note and "$" not in note


def test_the_amount_left_out_opens_its_filed_figures():
    result = value(issuer(investments(700), securities(300)))
    held = [f"{metric}.{QUARTER}.balance_sheet_date.{n}" for metric, n in
            (("long_term_investments", 700), ("statement_marketable_debt", 300))]  # fmt: skip
    page = report_presentation._modeled_cases(result, {i: {} for i in held})
    note = page[page.index("These values leave out") - 200 :][:200]
    assert all(i in note for i in held)


def _context(result, grade):
    """What the writer is given for a report with this valuation and valuation letter."""
    company = {**COMPANY, "as_of": "2026-10-02", "name": "Example Co"}
    dated = {**result, "report_date": "2026-10-02", "knowledge_cutoff": "2026-10-02"}
    judgments = writer.judgment_context(None, company, dated, score=dict(market=dict(valuation=grade)))
    return company, dated, judgments


@pytest.mark.parametrize("withheld", [True, False])
def test_the_writer_never_receives_scenarios_that_the_report_withholds(withheld):
    rows = issuer(investments(700))
    result = value(rows)
    grade = card(result, result["scenarios"]["upper"]["per_share"] * (1.05 if withheld else 1.7))
    assert (grade["letter"] is None) == withheld
    company, dated, judgments = _context(result, grade)
    prompt = writer.task(company, [], dated["calcs"], dated, {}, judgments=judgments)
    shown = [figures.fmt(row["per_share"], "usd_per_share") for row in result["scenarios"].values()]
    assert [amount in prompt for amount in shown] == [not withheld] * 3
    assert ("describe no scenario and state no value per share" in prompt) == withheld
    assert ("scenario:base" in judgments) != withheld and ("assumption:revenue_growth" in prompt) != withheld
    facts = {row["id"]: {**row["authority"], "period_type": row["period_type"]} for row in rows}
    facts |= dict.fromkeys(("calc:k", "calc:risk_free_rate"), facts[rows[0]["id"]])  # the market inputs of each value
    ev = writer.evidence(
        [], dated["calcs"], {}, dated["assumptions"], company=company, judgments=judgments, facts=facts
    )
    assert ("assumption:revenue_growth" in ev) != withheld
    assert ("calc:value_per_share_base" in ev) != withheld
    text = f"In the base scenario a share is worth {shown[1]}."
    assert bool(writer.check_sentence({"text": text, "cites": ["scenario:base"]}, ev)) == withheld
    assert (shown[1] in str(report._judgment_panel(judgments))) != withheld


def test_a_report_without_values_describes_no_scenario():
    result = {**value(issuer(investments(700))), "scenarios": {}, "problems": ["Operating profit is unavailable."]}
    company, dated, judgments = _context(result, card(result, 2.0))
    assert dated["assumptions"] and "assumption:" not in writer.task(company, [], [], dated, {}, judgments=judgments)


@pytest.mark.parametrize("filings", [1, 2])
def test_one_earlier_share_count_is_given_as_a_reason_only_once(filings):
    counts = [share_count("2026-02-10", 90) for _ in range(filings)]
    for number, row in enumerate(counts):
        row["authority"]["accession"] = f"0000000001-26-00000{number}"
    result = value(late_cover(*counts), "2026-03-31")
    assert len([p for p in result["problems"] if "2026-02-10" in p]) == 1


def test_a_split_does_not_make_the_report_deny_a_count_that_it_compared():
    rows = late_cover(share_count("2025-10-31", 50), share_count("2026-02-10", 98))
    result = value(rows, "2026-03-31", {"splits": [{"date": "2026-01-20"}]})
    notes = " ".join(result["estimates"])
    assert "at 2026-02-10 in place of" in notes and "only one" not in notes
    assert "no two comparable share counts that cover all the time since then" in notes


def test_an_average_of_diluted_shares_never_stands_in_for_a_count_on_the_cover():
    rows = [row for row in issuer(quarter="2026-03-31", interim=False) if row["metric"] != "common_shares_outstanding"]
    averages = fig("diluted_shares", "2025-12-31", 108), fig("diluted_shares", "2026-03-31", 110, "year_to_date")
    result = value([*rows, *averages], "2026-03-31")
    assert "how many common shares to count" in " ".join(result["problems"]) and not result["scenarios"]


def test_two_counts_filed_for_one_date_are_both_compared():
    for counts in ((90, 99), (99, 90)):
        pair = [share_count("2026-02-10", count) for count in counts]
        for number, row in enumerate(pair):
            row["authority"]["accession"] = f"0000000001-26-00000{number}"
        result = value(late_cover(*pair), "2026-03-31")
        assert {c["value"] for c in result["shares"]["comparisons"]} == {90, 99}
        assert any("2026-02-10" in p and "up to 11.1%" in p for p in result["problems"])


def test_a_single_count_at_the_close_is_not_called_missing():
    rows = [row for row in issuer(quarter="2026-03-31", interim=False) if row["metric"] != "common_shares_outstanding"]
    (note,) = [
        n for n in value([*rows, share_count("2025-12-31", 100)], "2026-03-31")["estimates"] if "Shares issued" in n
    ]
    assert "no two comparable share counts" in note and "or earlier" not in note


def drivers_from(years, end, *others):
    """Forecast drivers from filed years, each a (start, end, metrics) triple, at a 9% rate and a 4.5% Treasury yield."""
    rows = [
        fig(metric, close, amount, start=start) for start, close, flows in years for metric, amount in flows.items()
    ]
    rows += others
    history = scenario_drivers.observations(scenario_drivers.eligible(rows, COMPANY), end, False, COMPANY)
    rate = dict(name="discount_rate", base=9.0, derived=True, evidence=["calc:k"], reason="market",
                risk_free=dict(rate=4.5, date=end))  # fmt: skip
    return scenario_drivers.scenario_assumptions(history, False, "2026-12-02", rate)


def filed_year(sales, capital, pretax=100, tax=21, profit=100):
    """One year whose capital spending less depreciation, plus working capital, is the given net new capital."""
    return dict(revenue=sales, operating_income=profit, pretax_income=pretax, income_tax_expense=tax,
                capital_expenditures=capital + 30, depreciation_amortization=40, working_capital_investment=10)  # fmt: skip


def test_new_capital_counts_every_growth_year_whatever_its_tax_or_profit():
    # Sales grew 100 a year on new capital of 20, 50 and 80. One year made a loss and one paid half its profit in tax,
    # and neither changes what was spent: 150 of capital for 300 of added sales is 50%.
    flows = [filed_year(1000, 10), filed_year(1100, 20, pretax=-15, tax=2, profit=-5), filed_year(1200, 50, tax=50),
             filed_year(1300, 80)]  # fmt: skip
    years = [(f"{y}-01-01", f"{y}-12-31", row) for y, row in zip(range(2022, 2026), flows, strict=True)]
    capital = drivers_from(years, "2025-12-31")["reinvestment_per_added_sales"]
    assert [capital[case] for case in ("lower", "base", "upper")] == pytest.approx([50, 50, 50])
    assert "ended 2023-12-31, 2024-12-31 and 2025-12-31" in capital["reason"]


@pytest.mark.parametrize("balance", [True, False])
def test_assets_bought_through_finance_leases_count_as_capital(balance):
    # Microsoft added $24.6 billion of assets this way in fiscal 2026. The forecast deducts the debt and the wear on
    # them. They count without a separate lease balance too, which can be part of the borrowings or paid off by then.
    years = [(f"{y}-01-01", f"{y}-12-31", filed_year(900 + 100 * i, 50) | dict(finance_lease_additions=10))
             for i, y in enumerate(range(2022, 2026), 1)]  # fmt: skip
    debt = [fig("finance_lease_total", "2025-12-31", 70, "balance_sheet_date")] * balance
    capital = drivers_from(years, "2025-12-31", *debt)["reinvestment_per_added_sales"]
    assert capital["base"] == pytest.approx(60)


def test_working_capital_beyond_the_added_sales_is_not_capital_those_sales_need():
    # Coca-Cola's 2024 working capital held a $6.0 billion tax deposit beside $1.3 billion of added sales. Here a year
    # that adds 50 of sales puts 600 into working capital, of which 50 count: 20 a year net spending, 10 usual build.
    flows = [filed_year(sales, 0) | dict(capital_expenditures=60) for sales in (1000, 1100, 1150, 1250)]
    flows[2]["working_capital_investment"] = 600
    years = [(f"{y}-01-01", f"{y}-12-31", row) for y, row in zip(range(2022, 2026), flows, strict=True)]
    capital = drivers_from(years, "2025-12-31")["reinvestment_per_added_sales"]
    assert capital["base"] == pytest.approx(100 * (30 + 70 + 30) / 250)
    assert "no more than the sales added" in capital["reason"]


def test_a_53_week_year_adds_sales_at_its_weekly_rate():
    # Sales of 100, 101 and 102 a week over 52, 53 and 52 weeks are filed as 5,200, 5,353 and 5,304. The last total is
    # smaller only because its year is a week shorter. Each year adds 1 a week, 52 over a normal year, on capital of 26.
    years = [("2022-08-29", "2023-08-27", filed_year(5200, 10)), ("2023-08-28", "2024-09-01", filed_year(5353, 26)),
             ("2024-09-02", "2025-08-31", filed_year(5304, 26))]  # fmt: skip
    capital = drivers_from(years, "2025-08-31")["reinvestment_per_added_sales"]
    assert capital["base"] == pytest.approx(100 * (26 + 26) / (52 + 52))
    assert "did not grow" not in capital["reason"]


def taxed_years(first, *flows):
    """Consecutive calendar years of $1,000 sales and $100 pretax income taxed at 20, with each year's own amounts."""
    usual = dict(revenue=1000, pretax_income=100, income_tax_expense=20)
    return [(f"{y}-01-01", f"{y}-12-31", {**usual, **flow}) for y, flow in enumerate(flows, first)]


def test_a_small_affiliate_result_keeps_the_cash_taxes_and_a_large_gap_says_why_not():
    # Pretax income of 100 less tax of 20 leaves 80. An affiliate's 0.5 below the tax line is no other business, so cash
    # taxes of 14, 15 and 16 give rates of 14% to 16%. A gap of 10 can be a discontinued business that paid some of them.
    def tax_with(profit):
        flows = [dict(cash_taxes=paid, consolidated_profit=profit) for paid in (14, 15, 16)]
        return drivers_from(taxed_years(2023, *flows), "2025-12-31")["tax_rate"]

    kept, dropped = tax_with(80.5), tax_with(70)
    assert [kept[case] for case in ("lower", "base", "upper")] == [16, 15, 14] and "cash" in kept["reason"]
    assert [dropped[case] for case in ("lower", "base", "upper")] == [20, 20, 20]
    assert "Cash taxes do not give a usable rate for each of the latest three years" in dropped["reason"]
    assert [round(row["value"]) for row in dropped["rejected_observations"]] == [14, 15, 16]
    assert all("more than 2% of pretax income" in row["rejection"] for row in dropped["rejected_observations"])


def test_the_tax_rate_comes_from_recent_years():
    # The company renames its cash-tax line in 2025, so neither line covers 2023 to 2025. The filed tax expense does.
    older = [dict(cash_taxes_paid=paid) for paid in (10, 11, 12, 13, 14)]
    tax = drivers_from(taxed_years(2020, *older, dict(cash_taxes=15)), "2025-12-31")["tax_rate"]
    assert tax["base"] == 20 and "2023-12-31, 2024-12-31 and 2025-12-31" in tax["reason"]
    # After three years of losses the last tax rate is too old to use, and the valuation says what is missing.
    lost = [dict(pretax_income=-50, income_tax_expense=1)] * 3
    assert "tax_rate" not in drivers_from(taxed_years(2021, {}, {}, *lost), "2025-12-31")


def interim(year, close="09-30", **flows):
    """Filed amounts from the fiscal opening to an interim close."""
    return [fig(metric, f"{year}-{close}", amount, "year_to_date") for metric, amount in flows.items()]


def test_growth_and_new_capital_both_count_the_months_since_the_fiscal_year():
    # Sales of 1,010 against 925 grew 9.19% in nine months. Those months spent 90 against depreciation of 30, and working
    # capital took 20 against 8 a year earlier and 0 in fiscal 2025: 12 over the trailing year, 12 x 273 / 365 = 8.98 of
    # it in these months. Fiscal 2024 and 2025 spent 1% of sales, 11.7 and 12.6, to add 90 each. So the record is
    # (11.7 + 12.6 + 60 + 8.98) / (90 + 90 + 85) = 35.2%.
    now = interim(2026, capital_expenditures=90, depreciation_amortization=30, working_capital_investment=20)
    before = interim(2025, working_capital_investment=8)
    result = value(issuer(*now, *before))["assumptions"]
    growth, capital = result["revenue_growth"], result["reinvestment_per_added_sales"]
    assert [growth[case] for case in ("lower", "base", "upper")] == pytest.approx(
        [100 * 90 / 1170, 100 / 12, 100 * 85 / 925]
    )
    assert capital["base"] == pytest.approx(100 * (11.7 + 12.6 + 60 + 12 * 273 / 365) / 265)
    for reason in (growth["reason"], capital["reason"]):
        assert "2024-12-31, 2025-12-31 and 2026-09-30 (year to date)" in reason
    assert "fiscal-year revenue" in growth["reason"]


@pytest.mark.parametrize("missing", ["capital_expenditures", "depreciation_amortization", "working_capital_investment"])
def test_without_the_capital_of_the_newest_months_their_growth_is_left_out_too(missing):
    flows = dict(capital_expenditures=90, depreciation_amortization=30, working_capital_investment=20)
    now = interim(2026, **{metric: amount for metric, amount in flows.items() if metric != missing})
    result = value(issuer(*now, *interim(2025, working_capital_investment=8)))["assumptions"]
    assert result["revenue_growth"]["upper"] == pytest.approx(100 * 90 / 1080)
    assert result["reinvestment_per_added_sales"]["base"] == pytest.approx(100 * (10.8 + 11.7 + 12.6) / (80 + 90 + 90))
    assert "2026-09-30 (trailing twelve months)" in result["operating_margin"]["reason"]  # the margin needs no capital


def test_one_quarter_is_too_short_to_measure_growth():
    rows = issuer(interim=False)
    for year, sales in ((2025, 300), (2026, 240)):
        rows += interim(year, "03-31", revenue=sales, operating_income=sales * 0.15, capital_expenditures=20,
                        depreciation_amortization=10, working_capital_investment=0)  # fmt: skip
    rows += [*balance("2026-03-31", 240), fig("common_shares_outstanding", "2026-03-31", 100, "balance_sheet_date")]
    rows = [r for r in rows if r["period_end"] != QUARTER]
    growth = value(rows, "2026-03-31")["assumptions"]["revenue_growth"]
    assert growth["lower"] > 0 and "year to date" not in growth["reason"]


def value_at(rate, **extra):
    """The issuer's valuation at another discount rate, with the 4.5% Treasury yield unchanged."""
    capital = dict(capital_expenditures=90, depreciation_amortization=30, working_capital_investment=20)
    rows = input_confidence.assess(
        issuer(*interim(2026, **capital), *interim(2025, working_capital_investment=8)), COMPANY
    )
    usable = scenario_drivers.eligible(rows, COMPANY, None, comparatives=True)
    rate = dict(name="discount_rate", base=rate, derived=True, evidence=["calc:k"], reason="market",
                risk_free=dict(rate=4.5, date=QUARTER), **extra)  # fmt: skip
    return scenario_model.build(scenario_model.model_basis(usable, COMPANY, [], QUARTER, None), COMPANY, rate)


def test_a_doubtful_borrowing_cost_is_tested_one_way_with_the_capital_it_implies():
    # The base record of new capital is held to what earns the cost of capital, so another rate moves that limit too.
    # The model's own value at the tested rate is the answer to compare with.
    middle, higher = base(value_at(9.0)), base(value_at(9.2))
    result = value_at(9.0, estimate="Doubtful.", uncertainty=0.2)
    (note,) = [n for n in result["estimates"] if "borrowing cost" in n]
    assert f"up to {100 * (1 - higher / middle):.1f}%" in note
    rates = dict(zip(result["sensitivity"]["rates"], result["sensitivity"]["per_share"], strict=True))
    assert rates[10.0][1] == pytest.approx(base(value_at(10.0)))


def test_a_test_without_a_value_is_reported_in_words():
    # At 5.2% the rate is within one point of the 4.5% long-run growth, so no stable value exists to compare with.
    (problem,) = value_at(9.0, estimate="Doubtful.", uncertainty=-3.8)["problems"]
    assert "cannot be measured" in problem and "inf" not in problem
