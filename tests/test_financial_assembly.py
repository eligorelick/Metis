"""Regression tests for selecting and reconciling comparable filed observations."""

from copy import deepcopy

import pytest

from metis_lite import binding, figures, filing_inputs, input_confidence, structured, xbrl_facts


def test_scaled_filing_amount_binds_in_its_printed_units_without_a_dollar_tolerance():
    # Multiplying the float 16,781.1 by a million lands just below the exact filed amount.
    period = "fiscal year ended 2024-02-03 (2023-01-29 to 2024-02-03)"
    filing = "10-K filed 2026-03-16 0000935703-26-000025"
    authority = dict(
        source="sources/sec/primary-table-0000935703-26-000025.txt",
        basis="us-gaap:Revenues",
        scale="millions",
        unit="USD",
        filed="2026-03-16",
        accession="0000935703-26-000025",
        start="2023-01-29",
        end="2024-02-03",
        column="c-5",
        passage=f"Revenue | us-gaap:Revenues | {period} | 16,781.1 | US dollars, in millions | {filing} | Column c-5",
    )
    src = {"structured": True, "filing_table": True}
    assert binding._printed_value_matches(authority, src, "revenue", "fiscal_year", 16_781_100_000)
    for wrong in (16_781_100_001, 16_781_099_999, 16_781_100, -16_781_100_000):
        assert not binding._printed_value_matches(authority, src, "revenue", "fiscal_year", wrong)


def test_deere_style_operating_subtotal_reopens_its_exact_expense_leaves():
    cik, start, end, filed, accession = "315189", "2024-10-28", "2025-11-02", "2025-12-18", "0000315189-25-000037"
    leaves = [
        dict(
            id=tag,
            authority=dict(
                cik=cik,
                metric=metric,
                basis=f"us-gaap:{tag}",
                start=start,
                end=end,
                filed=filed,
                accession=accession,
                currency="USD",
                unit="USD",
                scale="millions",
                value=value,
                source="sources/sec/structured-data.txt",
                passage=(
                    f"{metric} | us-gaap:{tag} | {start} to {end} | {value / 1e6:g}"
                    f" | US dollars, in millions | 10-K filed {filed} {accession}"
                ),
            ),
        )
        for metric, tag, value in [
            ("gross_profit", "GrossProfit", 16e9),
            ("OperatingExpenses", "OperatingExpenses", 11e9),
        ]
    ]
    row = dict(
        id="operating-subtotal",
        issuer=cik,
        metric="operating_income",
        definition="derived by code",
        period_type="fiscal_year",
        period_start=start,
        period_end=end,
        filing=accession,
        source="sources/sec/structured-data.txt",
        number=5e9,
        unit="USD",
        currency="USD",
        scale="millions",
        derivation=dict(
            formula="gross profit less operating expenses", inputs=[leaf["id"] for leaf in leaves], figures=leaves
        ),
    )
    company = {"cik": cik, "as_of": filed}
    assert binding.derived_authority(row, company)["value"] == 5e9
    assert binding.derived_authority({**row, "number": 6e9}, company) is None
    equity = {"id": "equity", "authority": {**leaves[1]["authority"], "metric": "IncomeLossFromEquityMethodInvestments",
                                             "basis": "us-gaap:IncomeLossFromEquityMethodInvestments", "value": 2e9}}  # fmt: skip
    equity["authority"]["passage"] = equity["authority"]["passage"].replace("OperatingExpenses", "IncomeLossFromEquityMethodInvestments").replace(" 11000 ", " 2000 ")  # fmt: skip
    admin = {"id": "admin", "authority": {**leaves[1]["authority"], "metric": "GeneralAndAdministrativeExpense",
                                           "basis": "us-gaap:GeneralAndAdministrativeExpense"}}  # fmt: skip
    admin["authority"]["passage"] = admin["authority"]["passage"].replace("OperatingExpenses", "GeneralAndAdministrativeExpense")  # fmt: skip
    method = "gross profit plus equity-method income less general and administrative expense"
    added = {**row, "number": 7e9, "derivation": dict(formula=method, inputs=["GrossProfit", "equity", "admin"],
                                                       figures=[leaves[0], equity, admin])}  # fmt: skip
    assert binding.derived_authority(added, company)["value"] == 16e9 + 2e9 - 11e9
    assert binding.derived_authority({**added, "number": 3e9}, company) is None
    leaves[1]["authority"]["dimensions"] = {"srt:ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember"}
    assert binding.derived_authority(row, company) is None


def test_parent_eps_requires_tagged_crossfoot_and_same_column():
    amounts = [
        ("NetIncomeLoss", "USD", 1_294_000_000, -6, "Net income attributable to parent"),
        ("WeightedAverageNumberOfSharesOutstandingBasic", "shares", 125_363_000, -3, "Basic shares"),
        ("EarningsPerShareBasic", "USD/shares", 10.32, 2, "Basic EPS"),
    ]
    facts = [
        dict(
            definition="us-gaap:" + tag,
            unit=unit,
            signed=value,
            decimals=str(decimals),
            row_text=label,
            dimensions={},
            period_start="2025-01-01",
            period_end="2025-12-31",
            column="fy",
            issuer="1",
            eps_table=1,
        )
        for tag, unit, value, decimals, label in amounts
    ]
    reconcile = filing_inputs._filed_basic_eps_numerators
    assert [r["signed"] for r in reconcile(facts, "2025-12-31")] == [1_294_000_000]
    assert not reconcile([*facts[:2], {**facts[2], "signed": 8.39}], "2025-12-31")
    assert not reconcile([*facts[:2], {**facts[2], "column": "prior"}], "2025-12-31")
    assert not reconcile([*facts[:2], {**facts[2], "dimensions": {"ClassAxis": "B"}}], "2025-12-31")


def _class_row(name, count, classes=("A", "B"), day="2026-10-03"):
    cik, accession, metric = "123", "0000000123-26-000001", "common_shares_outstanding"
    return dict(
        id=f"shares-{day}-{name}",
        metric=metric,
        value=count,
        unit="shares",
        currency="",
        period_end=day,
        period_start="",
        period_type="balance_sheet_date",
        share_classes=list(classes),
        decimals="INF",
        common_listings=[dict(symbol="S-A", security_class="A", title="Class A Common Stock")],
        authority=dict(
            cik=cik,
            accession=accession,
            filed="2026-10-15",
            start="",
            end=day,
            unit="shares",
            currency="",
            security_class=name,
            dimensions={"class": name} if name else {},
            metric=metric,
            basis="us-gaap:CommonStockSharesOutstanding",
            source="filing",
            passage=f"Common stock, class {name}: {count} shares outstanding on {day}",
            scale="units",
            value=count,
        ),
    )


def _filed_eps(*shares):
    rows = []
    for r in shares:
        a = r["authority"]
        start = r["period_end"][:4] + "-01-01"
        rows.append(
            dict(
                id="eps-" + r["id"],
                metric="diluted_eps",
                period_type="fiscal_year",
                period_start=start,
                period_end=r["period_end"],
                unit="USD/shares",
                currency="USD",
                value=2,
                authority=dict(
                    a,
                    start=start,
                    metric="diluted_eps",
                    basis="us-gaap:EarningsPerShareDiluted",
                    unit="USD/shares",
                    currency="USD",
                    value=2,
                ),
            )
        )
    return rows


def test_complete_disjoint_classes_and_filed_eps():
    day = "2026-10-03"
    a, b, c = (_class_row(n, v, ("A", "B", "C")) for n, v in zip("ABC", (90, 25, 10), strict=True))
    total = _class_row("", 125, ("A", "B", "C"))
    eps = _filed_eps(a, b, c)
    assert figures.common_shares([a, b, c, total, *eps], day)["value"] == 125
    assert not figures.common_shares([a, b, *eps], day)
    assert not figures.common_shares([a, b, c, {**total, "value": 124}, *eps], day)
    assert not figures.common_shares([a, b, _class_row("Preferred", 10), *eps], day)
    a, b = _class_row("A", 90), _class_row("B", 35)
    company = dict(cik="123", as_of="2026-11-01", ticker="S-A")
    assessed = input_confidence.assess([a, b, *_filed_eps(a, b)], company)
    shares = input_confidence.standard_balance(assessed, "shares", day)
    assert shares["confidence"] == "Standard" and shares["class_counts"] == {"A": 90, "B": 35}
    assert input_confidence.standard_balance(input_confidence.assess([a, b], company), "shares", day) is None


def _one_eps(share, average, **eps_by_class):
    """One diluted EPS and one average for the whole company, with any figures filed for a single class."""
    whole = {**share, "id": "eps", "authority": {**share["authority"], "security_class": "", "dimensions": {}}}
    eps = _filed_eps(whole)[0]
    count = {**eps, "id": "average", "metric": "diluted_shares", "value": average, "unit": "shares", "currency": ""}
    count["authority"] = {**eps["authority"], "metric": "diluted_shares", "value": average, "unit": "shares"}
    named = [{**eps, "id": f"eps-{name}", "value": value, "authority": {**eps["authority"], "security_class": name}}
             for name, value in eps_by_class.items()]  # fmt: skip
    return [eps, count, *named]


@pytest.mark.parametrize(
    ("average", "by_class", "counted"),
    [
        (126, {}, True),  # Meta, Nike: one diluted EPS for both classes, over an average of all their shares
        (126, {"A": 2.01, "B": 2.0}, True),  # Alphabet: figures for each class that differ by a rounded cent
        (126, {"A": 2.0, "B": 1.8}, False),  # one class earns a tenth less
        (90, {}, False),  # the average leaves one class out, so that class may have votes only
        (425, {}, False),  # one class counts for several shares
    ],
)
def test_one_diluted_eps_over_all_shares_proves_that_classes_are_equal(average, by_class, counted):
    day = "2026-10-03"
    a, b = _class_row("A", 90), _class_row("B", 35)
    shares = figures.common_shares([a, b, *_one_eps(a, average, **by_class)], day)
    assert bool(shares) is counted
    if counted:
        assert shares["value"] == 125 and set(shares["ids"]) == {a["id"], b["id"], "eps-eps", "average"}


def test_a_share_count_the_readers_confirmed_keeps_the_listing_on_its_filing_cover():
    # JPM, December 2026: once both readers confirmed a bank's share count, their row came first, had no listing, and
    # the price could no longer be matched to the shares, so the report lost its valuation.
    day = "2026-09-30"
    tagged = _class_row("", 100, classes=(), day=day)
    tagged["common_listings"] = [dict(symbol="JPM", security_class="common", title="Common stock")]
    read = {**tagged, "id": "reader:1", "authority": {**tagged["authority"], "basis": "common_shares_outstanding"}}
    del read["common_listings"]
    shares = input_confidence.valuation_share_counts([tagged, read], day, bank=True, ticker="JPM")
    assert shares["id"] == "reader:1" and shares["common_listings"][0]["symbol"] == "JPM"
    assert shares["comparisons"][0]["value"] == 100 and "confidence" not in shares


@pytest.mark.parametrize("ticker", ["LEN", "UHAL", "HEI"])
def test_a_complete_multiclass_count_requires_filed_eps(ticker):
    day = "2026-10-03"
    company = dict(cik="123", as_of="2026-11-01", ticker=ticker)
    a, b = _class_row("A", 98), _class_row("B", 2)
    for row in (a, b):
        row["authority"]["basis"] = "dei:EntityCommonStockSharesOutstanding"
    rows = input_confidence.assess([a, b, *_filed_eps(a, b)], company)
    assert input_confidence.valuation_share_counts(rows, day)["value"] == 100
    shares = input_confidence.valuation_share_counts(input_confidence.assess([a, b], company), day)
    assert shares is None


def test_valuation_prefers_filed_cover_classes_and_falls_back_to_diluted_shares():
    day = "2026-10-03"
    a, b = _class_row("A", 98), _class_row("B", 2)
    for row in (a, b):
        row["authority"]["basis"] = "dei:EntityCommonStockSharesOutstanding"
    diluted = {
        **a,
        "metric": "diluted_shares",
        "period_type": "fiscal_year",
        "value": 111,
        "authority": {
            **a["authority"],
            "metric": "diluted_shares",
            "dimensions": {},
            "security_class": "",
            "basis": "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
        },
    }
    b["authority"]["dimensions"] = {"us-gaap:StatementClassOfStockAxis": "us-gaap:NonvotingCommonStockMember"}
    b["common_listings"] = a["common_listings"] = [
        *a["common_listings"],
        dict(
            symbol="S-B",
            security_class="B",
            title="Class B Common Stock",
            class_member="us-gaap:NonvotingCommonStockMember",
        ),
    ]
    assert input_confidence.valuation_share_counts([a, b, diluted, *_filed_eps(a, b)], day)["value"] == 100
    assert input_confidence.valuation_share_counts([a, diluted], day) is None
    fallback = input_confidence.valuation_share_counts([diluted], day)
    assert fallback["value"] == 111 and fallback["confidence"] == "Estimated"


def _berkshire(day="2025-12-31", a=515_835, b=1_383_582_639, equivalent=1_438_223, accession="0001193125-26-083899"):
    rows = [_class_row(name, count, ("A", "B", "brka:EquivalentClassAMember"), day)
            for name, count in (("A", a), ("B", b), ("brka:EquivalentClassAMember", equivalent)) if count]  # fmt: skip
    listings = [dict(symbol=f"BRK-{c}", security_class=c, title=f"Class {c} Common Stock") for c in "AB"]
    for row in rows:
        row["authority"]["accession"], row["common_listings"] = accession, listings
    return rows


def test_a_filed_class_equivalent_total_fixes_the_conversion_ratio():
    # Berkshire, December 2026: one Class A share equals 1,500 Class B shares, and the 10-K files the total in Class A
    # equivalents. Requiring equal EPS per class withheld the share count, per-share values and P/E.
    filed = _berkshire()
    shares = figures.common_shares(filed, "2025-12-31")
    assert shares["value"] == 515_835 * 1_500 + 1_383_582_639
    assert shares["class_ratios"] == {"A": 1_500, "B": 1} and shares["ratio_unit_class"] == "B"
    assert shares["classes"] == ["A", "B"] and "1,500" in shares["formula"]
    # a later cover count without the total uses the ratio the company filed
    cover = _berkshire("2026-10-28", 480_476, 1_403_805_594, 0, "0001193125-26-452412")
    assert figures.common_shares(filed + cover, "2026-10-28")["value"] == 480_476 * 1_500 + 1_403_805_594
    assert not figures.common_shares(cover, "2026-10-28")
    # a total that does not reconcile to one whole-number ratio is refused
    assert not figures.common_shares(_berkshire(equivalent=1_438_100), "2025-12-31")
    # Class A plus the Class A equivalents total, without the Class B count, would count Class A alone
    lone = [
        {**r, "share_classes": ["A", "brka:EquivalentClassAMember"]}
        for r in _berkshire()
        if r["authority"].get("security_class") != "B"
    ]
    assert not figures.common_shares(lone, "2025-12-31")
    earlier = _berkshire("2024-12-31", 546_189, 1_338_051_639, 1_438_223, "0000950170-25-025210")  # also 1,500
    assert figures.common_shares(filed + earlier, "2025-12-31")["value"] == shares["value"]
    changed = _berkshire("2024-12-31", 546_189, 892_234_000, 1_438_223, "0000950170-25-025210")  # 1,000
    assert not figures.common_shares(filed + changed, "2025-12-31")


@pytest.mark.parametrize("ticker, value", [("BRK-B", 2_157_335_139), ("BRK-A", 2_157_335_139 / 1_500)])
def test_the_share_count_is_in_the_listed_class(ticker, value):
    company = dict(cik="123", as_of="2026-11-01", ticker=ticker)
    shares = input_confidence.valuation_share_counts(input_confidence.assess(_berkshire(), company), "2025-12-31",
                                                     ticker=ticker)  # fmt: skip
    assert shares["value"] == pytest.approx(value)
    assert shares["count_class"] == ticker[-1] and shares["ratio_unit_class"] == "B"  # ratios keep their own unit


def test_latest_cover_uses_filed_conversion_and_keeps_the_proof():
    filed = _berkshire()
    cover = _berkshire("2026-10-28", 480_476, 1_403_805_594, 0, "0001193125-26-452412")
    for row in cover:
        row["share_classes"] = ["A", "B"]
        row["authority"].update(basis="dei:EntityCommonStockSharesOutstanding", filed="2026-11-01")
    rows = input_confidence.assess([*filed, *cover], dict(cik="123", ticker="BRK-B", as_of="2026-11-10"))
    shares = input_confidence.valuation_share_counts(rows, "2026-09-30", ticker="BRK-B")
    assert (shares["value"], shares["period_end"]) == (2_124_519_594, "2026-10-28")
    assert set(shares["inputs"]) == {r["id"] for r in rows}


def test_conflicting_class_rights_withhold_the_valuation_count():
    filed = _berkshire()
    changed = _berkshire("2024-12-31", 546_189, 892_234_000, 1_438_223, "0000950170-25-025210")
    assert not input_confidence.valuation_share_counts(filed + changed, "2025-12-31", ticker="BRK-B")
    assert not figures.common_shares(filed + _filed_eps(*filed[:2]), "2025-12-31")
    duplicate = {**changed[-1], "id": "conflict", "value": 2_000_000}
    assert not figures.common_shares([*filed, *changed, duplicate], "2025-12-31")


def test_per_class_eps_in_a_fixed_whole_ratio_in_every_period():
    day = "2026-10-03"
    a, b = _class_row("A", 10), _class_row("B", 3_000)

    def eps(row, value, year):
        out = _filed_eps({**row, "period_end": f"{year}-{day[5:]}"})[0]
        out["authority"] = {**out["authority"], "end": f"{year}-{day[5:]}", "start": f"{year}-01-01"}
        return {**out, "id": f"{out['id']}-{year}", "value": value, "authority": {**out["authority"], "value": value}}

    two_years = [eps(a, 3_000.0, 2026), eps(b, 2.0, 2026), eps(a, 1_500.0, 2025), eps(b, 1.0, 2025)]
    shares = figures.common_shares([a, b, *two_years], day)
    assert shares["value"] == 10 * 1_500 + 3_000 and shares["class_ratios"] == {"A": 1_500, "B": 1}
    assert set(shares["ids"]) == {r["id"] for r in [a, b, *two_years]}
    old = [eps(a, 1_500.0, 2024), eps(b, 1.0, 2024)]
    assert not figures.common_shares([a, b, *old, *two_years[2:]], day)
    assert not figures.common_shares([a, b, *two_years[:2]], day)  # one period cannot show the ratio is fixed
    assert not figures.common_shares([a, b, *two_years[:3], eps(b, 1.5, 2025)], day)  # the ratio changed
    assert not figures.common_shares([a, b, *two_years[:2], eps(a, 1_501.0, 2025), eps(b, 1.0, 2025)], day)
    assert not figures.common_shares([a, b, *_filed_eps(a, b), *two_years[2:]], day)
    assert not figures.common_shares([a, b, *two_years[:2], eps(a, 2.1, 2025), eps(b, 2.0, 2025)], day)
    cents = [eps(a, 0.05, 2026), eps(b, 0.02, 2026), eps(a, 0.05, 2025), eps(b, 0.02, 2025)]
    assert not figures.common_shares([a, b, *cents], day)  # 2.5 times rounds to 2 only inside the cent rounding


def _segment_fact(definition, value, member=None, axis="srt:ProductOrServiceAxis"):
    return dict(definition="us-gaap:" + definition, period_start="", period_end="2026-09-30", unit="USD", signed=value,
                dimensions={axis: "brka:" + member} if member else {}, column="c", decimals="-6", printed="1",
                exponent=6)  # fmt: skip


@pytest.mark.parametrize("precision", ["--6", "-5000", "²", "INF", ""])
def test_unusable_filed_precision_cannot_reconcile_different_segment_totals(precision):
    rows = [{"signed": amount, "decimals": precision} for amount in (10, 12, 23)]
    assert not xbrl_facts.assets_reconcile(rows)
    rows[-1]["signed"] = 22
    assert xbrl_facts.assets_reconcile(rows)


def test_explicit_positive_decimals_set_rounding_in_segment_comparisons():
    rows = [{"signed": amount, "decimals": "+2"} for amount in (1.01, 1.01, 2.03)]
    assert xbrl_facts.assets_reconcile(rows)
    rows[-1]["signed"] = 2.04
    assert not xbrl_facts.assets_reconcile(rows)


def test_a_balance_filed_only_by_segment_is_summed_when_the_segments_make_up_the_company():
    # Berkshire files cash only for "Insurance and Other" and for "Railroad, Utilities and Energy". Its segments'
    # total assets add up to consolidated total assets, so their cash adds up to the company's cash.
    concepts = {"us-gaap:CashAndCashEquivalentsAtCarryingValue"}
    facts = [_segment_fact("Assets", 1_303_907e6), _segment_fact("Assets", 1_049_436e6, "InsuranceAndOtherMember"),
             _segment_fact("Assets", 254_471e6, "RailroadUtilitiesAndEnergyMember"),
             _segment_fact("CashAndCashEquivalentsAtCarryingValue", 36_034e6, "InsuranceAndOtherMember"),
             _segment_fact("CashAndCashEquivalentsAtCarryingValue", 4_666e6, "RailroadUtilitiesAndEnergyMember")]  # fmt: skip
    [total] = filing_inputs.segment_totals(facts, concepts)
    assert total["signed"] == 40_700e6 and total["dimensions"] == {} and len(total["segment_components"]) == 2
    assert not filing_inputs.segment_totals(
        [{**facts[0], "signed": 1_400_000e6}, *facts[1:]], concepts
    )  # not the whole
    assert not filing_inputs.segment_totals([*facts[:4]], concepts)  # one segment's cash is missing
    consolidated = _segment_fact("CashAndCashEquivalentsAtCarryingValue", 40_700e6)
    assert not filing_inputs.segment_totals([*facts, consolidated], concepts)  # the company total is filed
    other = [_segment_fact(f["definition"][8:], f["signed"] + (1e9 if "Cash" in f["definition"] else 0),
                           next(iter(f["dimensions"].values()))[5:], "us-gaap:StatementBusinessSegmentsAxis")
             for f in facts[1:]]  # fmt: skip
    assert not filing_inputs.segment_totals([*facts, *other], concepts)  # two breakdowns disagree on the total
    agree = [{**o, "signed": f["signed"]} for o, f in zip(other, facts[1:], strict=True)]
    assert len(filing_inputs.segment_totals([*facts, *agree], concepts)) == 1  # they agree: one total
    assert not filing_inputs.segment_totals([{**facts[0], "signed": 1_400_000e6}, *facts], concepts)


def test_segment_cash_reopens_all_balances_and_reconciles_assets():
    tag = "CashCashEquivalentsAndShortTermInvestments"
    facts = [_segment_fact("Assets", 110e6)]
    for name, assets, cash in (("EastMember", 50, 13), ("WestMember", 60, 18)):
        facts.extend([_segment_fact("Assets", assets * 1e6, name), _segment_fact(tag, cash * 1e6, name)])
    [total] = filing_inputs.segment_totals(facts, {"us-gaap:" + tag})
    company = dict(cik=123, as_of="2026-11-01", reporting_currency="USD")
    r = dict(
        total,
        tag=tag,
        end="2026-09-30",
        start="",
        val=total["signed"],
        kind="instant",
        form="10-Q",
        filed="2026-10-30",
        accession="0000000123-26-000123",
    )
    xbrl_facts._identify_rows(company, [r])
    text = structured.render("Example", {"rows": [r]}, company["as_of"])
    sources = {structured.SOURCE_ID: dict(kind="sec", structured=True, content=text, cik="123")}
    claim = structured._filled_figure("cash_investments_total", "balance_sheet_date", r, "USD", set(text.splitlines()))
    checked = binding.authorities([claim], sources, company)[claim["id"]]
    assert checked["value"] == 31e6 and not checked.get("dimensions") and not checked.get("column")
    assert len(checked["derivation"]["figures"]) == 5
    rows = input_confidence.assess([claim], company, sources=sources)
    assert input_confidence.standard_balance(rows, "cash", r["end"])["value"] == 31e6
    for index, edits in [
        (0, {"value": 1}),
        (1, {"dimensions": facts[1]["dimensions"]}),
        (2, {"column": "x"}),
        (3, {"basis": "us-gaap:Liabilities"}),
        (4, {"value": 400e6}),
        (4, {"decimals": "-10"}),
    ]:
        fake = deepcopy(claim)
        fake["derivation"]["figures"][index]["authority"].update(edits)
        assert not binding.authorities([fake], sources, company)
    proof = claim["derivation"]["figures"][-1]["authority"]["passage"]
    sources[structured.SOURCE_ID]["content"] = text.replace(proof, "")
    assert not binding.authorities([claim], sources, company)
