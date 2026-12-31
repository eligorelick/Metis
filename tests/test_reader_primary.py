"""Acceptance examples for independent statement transcriptions."""

from decimal import Decimal

import pytest

from metis_lite import reader_acceptance, reader_statements, run_settings, xbrl_facts

END = "2025-12-31"
START = "2025-01-01"


def request(metric, *, start=START):
    return {"metric": metric, "start": start, "end": END, "unit": "USD"}


def answer(quote, value, scale="millions", *, start=START, end=END, status="located"):
    return {"quote": quote, "value": value, "scale": scale, "start": start, "end": end, "status": status}


@pytest.mark.parametrize(
    "metric,label,printed,first,second,total",
    [
        ("revenue", "Total net sales", "254,453", "254453", "254453", "254453000000"),
        ("net_income", "Net income", "(140.1)", "-140.1", "-140.1", "-140100000"),
        ("operating_cash_flow", "Net cash provided by operations", "6,317.1", "6317.1", "6317.10", "6317100000"),
    ],
    ids=["Costco", "Rivian", "Manhattan"],
)
def test_two_answers_agree_with_printed_number(metric, label, printed, first, second, total):
    text = f"Dollars in millions\n{label} | {printed}"
    result = reader_acceptance.evaluate(request(metric), [answer(label, first), answer(label, second)], [text])
    assert result.value == Decimal(total)
    assert result.passage == f"{label} | {printed}"


@pytest.mark.parametrize(
    "metric,label,printed,scale,wrong,amount",
    [
        ("net_income", "Net income", "103,750", "thousands", "units", "103750000"),
        ("revenue", "Total revenue", "20,592", "millions", "thousands", "20592000000"),
        ("total_assets", "Total assets", "1.25", "billions", "millions", "1250000000"),
    ],
    ids=["Chemed", "Dillards", "JPMorgan"],
)
def test_normalizes_scale_and_rejects_shared_wrong_scale(metric, label, printed, scale, wrong, amount):
    text = [f"Dollars in {scale}\n{label} | {printed}"]
    good = answer(label, printed.replace(",", ""), scale)
    same_amount = answer(label, amount, "units")
    bad = {**good, "scale": wrong}
    assert reader_acceptance.evaluate(request(metric), [good, good], text).value == Decimal(amount)
    assert "scale" in reader_acceptance.evaluate(request(metric), [good, same_amount], text).reason
    result = reader_acceptance.evaluate(request(metric), [bad, bad], text)
    assert result.value is None and "scale" in result.reason


@pytest.mark.parametrize(
    "metric,label,end,start",
    [
        ("revenue", "Net sales", "2024-12-31", "2024-01-01"),
        ("operating_cash_flow", "Net cash from operations", END, "2025-10-01"),
        ("total_assets", "Total assets", "2024-12-31", START),
    ],
    ids=["Costco-comparative", "Nike-quarter-vs-YTD", "JPMorgan-balance-date"],
)
def test_two_matching_amounts_can_use_different_period_names(metric, label, end, start):
    q = request(metric, start="" if metric == "total_assets" else START)
    good = answer(label, "100", start=q["start"])
    bad = {**good, "start": start if q["start"] else "", "end": end}
    result = reader_acceptance.evaluate(q, [good, bad], [f"In millions\n{label} | 100"])
    assert result.value == 100_000_000


@pytest.mark.parametrize(
    "metric,label,printed,tagged,step,accepted",
    [
        ("operating_lease_total", "Operating lease liabilities", "61.1", "61063000", "1000", True),
        ("revenue", "Total net sales", "20.592", "20592", "1", False),
        ("revenue", "Net sales", "1251.993", "1252000000", "1000000", True),
    ],
    ids=["Manhattan-lease-rounding", "Dillards-tag-conflict", "BGS-revenue-rounding"],
)
def test_comparable_tag_casts_a_third_vote(metric, label, printed, tagged, step, accepted):
    q = request(metric)
    voting = [answer(label, printed)] * 2
    tag = (Decimal(tagged), Decimal(step))
    result = reader_acceptance.evaluate(q, voting, [f"In millions\n{label} | {printed}"], tags=[tag])
    assert (result.value is not None) is accepted
    if not accepted:
        assert "tagged" in result.reason


@pytest.mark.parametrize(
    "metric,label,printed",
    [
        ("operating_lease_total", "Operating lease liabilities", "61.1"),
        ("capital_expenditures", "Purchases of property", "19.5"),
        ("minority_interest", "Noncontrolling interests", "3.125"),
    ],
    ids=["Manhattan-lease", "Costco-capex", "Amkor-noncontrolling"],
)
def test_the_filing_tag_can_second_a_transcription_when_the_other_reader_abstains(metric, label, printed):
    q = request(metric)
    located = answer(label, printed)
    abstention = answer("", "", "", status="missing")
    text = [f"In millions\n{label} | {printed}"]
    amount = Decimal(printed).scaleb(6)
    tags = [(amount, Decimal(1))]
    tagged = reader_acceptance.evaluate(q, [located, abstention], text, tags=tags)
    assert tagged.value == amount
    assert reader_acceptance.evaluate(q, [located, abstention], text).value is None
    assert reader_acceptance.evaluate(q, [abstention, abstention], text, tags=tags).value is None


@pytest.mark.parametrize(
    "metric,label,first,second,printed,reason",
    [
        ("capital_expenditures", "Capital expenditures", "6.337", "6.362", "6.337 | 6.362", "disagree"),
        ("share_repurchases", "Repurchases of common stock", "61", "61", "610 | 6100", "does not appear"),
        ("pretax_income", "Income before taxes", "82", "92", "82 | 92", "disagree"),
    ],
    ids=["NetScout", "Nike", "Expedia"],
)
def test_disagreement_or_absent_number_withholds(metric, label, first, second, printed, reason):
    result = reader_acceptance.evaluate(
        request(metric), [answer(label, first), answer(label, second)], [f"In millions\n{label} | {printed}"]
    )
    assert result.value is None and reason in result.reason


def test_matching_number_on_an_unquoted_row_is_withheld():
    q = request("revenue")
    rows = [answer("Sales before discounts", "100"), answer("Net turnover", "100")]
    reading = reader_acceptance.evaluate(q, rows, ["In millions\nReported revenue | 100"])
    assert reading.value is None and "quoted" in reading.reason


def test_a_bracketed_tax_provision_agrees_with_its_tag_and_a_benefit_stays_negative():
    from metis_lite import figures, financial_history

    # AMZN FY2025 prints the provision as (19,087); FY2022 prints a benefit of 3,217. Each tag is expense-positive.
    printed = [("2025-12-31", "Provision for income taxes", "(19,087)", "-19087", "19087", 90_000),
               ("2022-12-31", "Benefit (provision) for income taxes", "3,217", "3217", "-3217", 10_000)]  # fmt: skip
    figs = []
    for end, label, cell, vote, tagged, pretax in printed:
        q = {**request("income_tax_expense", start=end[:4] + "-01-01"), "end": end}
        tag = (Decimal(tagged).scaleb(6), Decimal(1).scaleb(6))
        votes = [answer(label, vote, start=q["start"], end=end)] * 2
        read = reader_acceptance.evaluate(q, votes, [f"In millions\n{label} | {cell}"], tags=[tag])
        assert read.value == tag[0]
        untagged = reader_acceptance.evaluate(q, votes, [f"In millions\n{label} | {cell}"])
        assert untagged.value is None and "sign" in untagged.reason  # the bracket alone does not say which
        tax = float(read.value)
        figs += [dict(id=f"{m}-{end}", metric=m, period_type="fiscal_year", period_end=end, value=v)
                 for m, v in (("income_tax_expense", tax), ("pretax_income", pretax * 1e6),
                              ("net_income", pretax * 1e6 - tax), ("revenue", 500e9))]  # fmt: skip
    rates = {c.id: c.value for c in financial_history.history(figs, bank=False)}  # type: ignore[arg-type]
    assert rates["tax_rate_2025-12-31"] > 0 > rates["tax_rate_2022-12-31"]
    assert figures.tax_signs(figs) == {}  # type: ignore[arg-type]


def test_each_reader_can_quote_a_different_supported_row():
    # NEOG 0001193125-26-416954, balance-sheet and debt-note presentations of $774.2m.
    rows = [answer("Non-current debt (note 7)", "774.2"), answer("Total non-current debt, net", "774.2")]
    text = "In millions\nNon-current debt (note 7) | 774.2\nTotal non-current debt, net | 774.2"
    assert reader_acceptance.evaluate(request("long_term_debt"), rows, [text]).value == 774_200_000
    assert (
        reader_acceptance.evaluate(request("long_term_debt"), rows, [text.replace("net | 774.2", "net | 793.7")]).value
        is None
    )


def test_neog_exact_share_disclosure_preserves_more_precision_than_rounded_tag():
    from metis_lite import reader

    # NEOG 0001193125-26-416954 prints both presentations for August 31, 2026.
    quote = "As of August 31, 2026 there were 218,306,034 shares of Common Stock outstanding."
    field = "Common stock | 218.3"
    q = reader_statements._request(
        {"cik": 711377}, "common_shares_outstanding", "USD", "balance_sheet_date", "", "2026-08-31"
    )
    vote = answer(quote, "218306034", "units", start="", end=q["end"])
    rows = [(vote, dict(role=role, model=role)) for role in ("reader", "checker")]
    tag = dict(
        tag="us-gaap:CommonStockSharesOutstanding",
        cik=711377,
        dimensions={},
        value="218300000",
        text="218.3",
        scale=6,
        unit="shares",
        start="",
        end=q["end"],
    )
    src = dict(
        content=f"{quote}\nIn millions\n{field}",
        cik=711377,
        filed="2026-10-07",
        accession="0001193125-26-416954",
        cell_contexts={"2:1": [tag]},
    )
    packet = dict(source_id="filing", sections=[], requests=[q])
    _, claims = reader._review(packet, src, {q["id"]: rows}, {})
    assert claims[q["id"]]["number"] == 218_306_034
    assert claims[q["id"]]["passage"] == quote


@pytest.mark.parametrize(
    "metric,amount,filing_tag,precise,printed",
    [
        ("net_income", "1.2", "NetIncomeLoss", 1_220_048_000, "1,220,048"),
        (
            "pretax_income",
            "1.6",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            1_603_142_000,
            "1,603,142",
        ),
    ],
)
def test_calm_uses_the_precise_tag_and_excludes_fragmented_reader_quotes(metric, amount, filing_tag, precise, printed):
    from metis_lite import reader

    # CALM FY2026 10-K, 0001562762-26-000080, FY2025 comparative on L17156 and L17184.
    q = reader_statements._request({"cik": 16160}, metric, "USD", "fiscal_year", "2024-06-02", "2025-05-31")
    quote = f"compared to ${amount} billion for fiscal 2025."
    rows = [
        (
            dict(answer(quote, amount, "billions", start=q["start"], end=q["end"]), request_id=q["id"]),
            dict(role=role, model=role),
        )
        for role in ("reader", "checker")
    ]
    statement = "Net income attributable to Cal-Maine Foods" if metric == "net_income" else "Income before income taxes"
    cited = f"{statement} | {printed}"
    tag = dict(
        tag=f"us-gaap:{filing_tag}",
        cik=16160,
        dimensions={},
        value=str(precise),
        text=printed,
        scale=3,
        unit="USD",
        start=q["start"],
        end=q["end"],
    )
    packet = dict(source_id="filing", sections=[], requests=[q])
    content = f"In thousands\n{cited}\n{quote}"
    src = dict(
        content=content, cik=16160, filed="2026-07-21", accession="0001562762-26-000080", cell_contexts={"1:1": [tag]}
    )
    _, claims = reader._review(packet, src, {q["id"]: rows}, {})
    assert claims[q["id"]]["number"] == precise
    assert claims[q["id"]]["passage"] == cited
    assert claims[q["id"]]["reader_evidence"]["reader"]["locators"][0]["row_line"] == 1
    broken = f"In thousands\n{cited}\ncompared\nto ${amount} billion\nfor fiscal 2025."
    decisions, claims = reader._review(packet, {**src, "content": broken}, {q["id"]: rows}, {})
    assert not claims and "quoted" in decisions[0]["reason"]


def test_amounts_reprinted_in_a_larger_unit_still_agree():
    from metis_lite import figures, reader

    # Eli Lilly printed thousands until its FY2025 10-K, 0000059478-26-000014, and millions since.
    q = reader_statements._request(
        {"cik": 59478}, "income_tax_expense", "USD", "fiscal_year", "2023-01-01", "2023-12-31"
    )
    row = dict(answer("Income taxes", "1,314", "millions", start=q["start"], end=q["end"]), request_id=q["id"])
    tag = dict(tag="us-gaap:IncomeTaxExpenseBenefit", cik=59478, dimensions={}, value="1314000000", text="1,314",
               scale=6, unit="USD", start=q["start"], end=q["end"])  # fmt: skip
    src = dict(content="In millions\nIncome taxes | 1,314", cik=59478, filed="2026-02-12", cell_contexts={"1:1": [tag]},
               accession="0000059478-26-000014")  # fmt: skip
    packet = dict(source_id="filing", sections=[], requests=[q])
    votes = [(row, dict(role=role, model=role)) for role in ("reader", "checker")]
    _, claims = reader._review(packet, src, {q["id"]: votes}, {})
    read = dict(claims[q["id"]], value=claims[q["id"]]["number"])
    older = dict(id="sec_data.older", value=1_314_200_000.0, decimals="-5")
    newer = dict(id="sec_data.newer", value=1_314_000_000.0, decimals="-6")
    assert figures.same_value([newer, read, older]) == older
    assert not figures.same_value([read, dict(older, value=1_315_200_000.0)])


@pytest.mark.parametrize(
    "label,printed,scale",
    [
        ("Capital expenditures", "180.8", "millions"),
        ("Purchases of property, plant and equipment", "137,931", "thousands"),
    ],
    ids=["KALU-as-adjusted", "ROAD-purchases"],
)
def test_saved_cash_flow_amount_remains_admitted_on_its_quoted_row(label, printed, scale):
    # KALU 0001193125-26-059575 L1021 and ROAD 0001628280-26-075744 L928.
    vote = answer(label.upper(), printed.replace(",", ""), scale)
    passage = f"{label} | ({printed})"
    result = reader_acceptance.evaluate(request("capital_expenditures"), [vote, vote], [f"In {scale}\n{passage}"])
    assert result.passage == passage


def test_a_zero_must_come_from_a_dated_amount_at_the_reported_scale():
    q = request("preferred_equity", start="")
    vote = answer("Preferred stock", "0", start="", scale="thousands")
    balance = ["In millions\n[table]\n | December 31, 2025\nPreferred stock | -\n[/table]"]
    assert reader_acceptance.evaluate(q, [vote, vote], balance).value is None
    text = [
        balance[0].replace("millions", "thousands").replace("Preferred stock | -", "Preferred stock | 4"),
        "In thousands\nExhibit listing version 0",
    ]
    assert reader_acceptance.evaluate(q, [vote, vote], text).value is None
    literal = balance[0].replace("Preferred stock | -", "Preferred stock | 0")
    renamed = {**vote, "quote": "Preference shares", "scale": "millions"}
    assert reader_acceptance.evaluate(q, [renamed, renamed], [literal]).value is None


def test_period_name_relaxation_withholds_amounts_in_two_distinct_periods():
    from metis_lite.reader import _resolve_period_names

    first = dict(
        request_id="first",
        metric="revenue",
        status="accepted",
        amount="100.0",
        period_start="2025-01-01",
        period_end=END,
        rule="B period-name",
    )
    second = dict(
        request_id="second",
        metric="revenue",
        status="accepted",
        amount="100",
        period_start="2025-10-01",
        period_end=END,
    )
    alias = {**first, "request_id": "alias", "period_type": "fiscal_year"}
    requests = [first, alias]
    claims = {r["request_id"]: {} for r in [*requests, second]}
    _resolve_period_names(requests, claims)
    assert first["status"] == "accepted"
    _resolve_period_names([*requests, second], claims)
    assert first["status"] == alias["status"] == "withheld"
    assert second["status"] == "accepted"
    assert set(claims) == {"second"}


def test_pair_defaults():
    fallback = run_settings.reader_default()
    assert [fallback[role]["model"] for role in ("reader", "checker")] == [run_settings.OPUS, run_settings.FABLE]


def test_printed_share_exception_preserves_actual_share_counts():
    votes = [answer("Diluted shares", "162525000", "units")] * 2
    q = {**request("diluted_shares"), "unit": "shares"}
    text = ["In millions, except share and per share data\nDiluted shares | 162,525,000"]
    assert reader_acceptance.evaluate(q, votes, text).value == Decimal("162525000")


@pytest.mark.parametrize(
    "outside",
    [
        {"cik": 456},
        {"start": "2024-01-01", "end": "2024-12-31"},
        {"dimensions": {"SegmentAxis": "SubscriptionMember"}},
    ],
    ids=["other-registrant", "other-year", "segment"],
)
def test_tag_vote_is_the_same_measure_period_and_issuer(outside):
    q = {**request("revenue"), "cik": "123"}
    tagged = {
        "tag": "us-gaap:Revenues",
        "cik": 123,
        "dimensions": {},
        "value": "100000000",
        "text": "100",
        "scale": 6,
        "unit": "USD",
        "start": START,
        "end": END,
    }
    facts = [tagged, {**tagged, **outside, "value": "250000000"}]
    assert xbrl_facts.paired_votes(q, facts) == [(Decimal(100_000_000), Decimal(1_000_000))]


def test_three_filings_supply_four_annual_years_with_a_bank_group():
    text = "\n".join(
        [
            "Shares of common stock outstanding",
            "Table of Contents",
            "[table]",
            "Contents | Page",
            "[/table]",
            "Consolidated Balance Sheets",
            "[table]",
            "Assets | 100",
            "[/table]",
            "Consolidated Statements of Income",
            "[table]",
            "Revenue | 100",
            "[/table]",
            "Consolidated Statements of Cash Flows",
            "[table]",
            "Net cash from operations | 100",
            "[/table]",
            "Note 1. Basis of Presentation",
            "Do not include this unrelated note.",
            "Note 7. Debt",
            "Here is a debt line.",
            "(8) Leases",
            "Here is a lease line.",
            "Note 9. Regulatory Capital",
            "Here is a regulatory capital line.",
        ]
    )
    years = [f"{year}-12-31" for year in range(2025, 2020, -1)]
    reports = {
        f"a{index}": {
            "accession": f"a{index}",
            "cik": 123,
            "filed": f"{int(day[:4]) + 1}-03-01",
            "form": "10-K",
            "period": day,
            "content": text,
        }
        for index, day in enumerate(years)
    }
    reports["q"] = {**reports["a0"], "accession": "q", "period": "2026-03-31", "filed": "2026-05-01", "form": "10-Q"}
    issuer = {"cik": 123, "playbook": "banks", "as_of": "2026-06-01"}
    packets = list(reader_statements.packets(issuer, {"fiscal_years": years}, reports))
    assert {p["source_id"] for p in packets} == {"a0", "a2", "q"}
    for p in packets:
        joined = "\n".join(p["sections"])
        assert "Shares of common stock outstanding" in joined
        assert all(
            phrase in joined for phrase in ("Net cash from operations", "Here is a debt line.", "Here is a lease line.")
        )
        assert "Do not include this unrelated note." not in joined
    fields = {(r["metric"], r["end"], r["period_type"]) for p in packets for r in p["requests"]}
    assert {end for metric, end, kind in fields if metric == "revenue" and kind == "fiscal_year"} == set(years[:4])
    assert ("net_chargeoffs", "2026-03-31", "quarter") in fields
    assert ("cet1_minimum", "2026-03-31", "balance_sheet_date") in fields


@pytest.mark.parametrize(
    "title",
    [
        "Macy's, Inc. Consolidated Statements of Income (millions, except per share data)",
        "Johnson & Johnson and subsidiaries consolidated statements of earnings",
        "Snap-on Incorporated \u2013 Consolidated Statements of Cash Flows",
        "Taiwan Semiconductor Manufacturing Company Limited and Subsidiaries CONSOLIDATED STATEMENTS OF PROFIT OR LOSS AND "
        "OTHER COMPREHENSIVE INCOME (In Millions of New Taiwan Dollars or U.S. Dollars)",
        "/ Consolidated Statements of Financial Position of SAP Group as at December 31",
        "Statements of Consolidated Earnings",
        "Consolidated Statements of Financial Condition",
        "Consolidated Statements of (Loss) Income",
        "Consolidated Statements of Net Income",
        "Consolidated cash flow statement",
        "INCOME STATEMENTS",
    ],
)
def test_the_readers_get_a_statement_whatever_the_common_form_of_its_title(title):
    table = "[table]\nTotal of the statement | 301,999 | 285,309\n[/table]\n"
    filing = f"Report of the auditor\n[table]\nFees | 1\n[/table]\n{title}\n{table}Notes to Consolidated Statements\n"
    assert any(s.startswith(title) and "301,999" in s for s in reader_statements.sections(filing, False))


@pytest.mark.parametrize(
    "title",
    [
        "Income Statement Analysis",
        "Statement of financial condition Overview",
        "statement of profit or loss in the Consolidated financial",
        "Our income statement and the products of each segment",
    ],
)
def test_a_discussion_of_a_statement_is_not_sent_to_the_readers(title):
    filing = f"Item 7. Management's discussion\n{title}\n[table]\nSales by region | 5 | 4\n[/table]\n"
    assert not any("Sales by region" in s for s in reader_statements.sections(filing, False) if s.startswith(title))


def test_a_long_footnote_does_not_end_a_debt_note():
    note = (
        "(1) Amounts include unamortized discounts, premiums and issuance costs that are recognised over the life of "
    )
    note += "each issue and are shown here for the two latest years only"
    filing = f"19. Debt\n[table]\nSenior notes | 2,400\n[/table]\n{note}\nTerm loan | 750\n"
    assert 145 < len(note) <= 200
    assert any("Senior notes" in s and "Term loan" in s for s in reader_statements.sections(filing, False))


def test_chemed_style_title_inside_the_statement_table_keeps_the_full_table():
    filing = (
        "Table of Contents\n"
        "[table]\nChemed Corporation |\nCONSOLIDATED STATEMENTS OF INCOME | |\n"
        "(in thousands) | |\n | 2025 | 2024\nNet income | 301,999 | 285,309\n[/table]\n"
        "Notes to Consolidated Financial Statements\n"
    )
    sections = reader_statements.sections(filing, False)
    assert any(s.startswith("[table]\nChemed Corporation") and "301,999" in s for s in sections)
