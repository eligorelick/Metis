import json

import pytest

from metis_lite import filing_inputs, report, report_inputs, scorecard, scorecard_inputs


def test_filed_split_uses_distribution_date_and_filed_ratio():
    text = (
        "In May 2024, we announced a ten-for-one stock split, or the Stock Split, of our issued common stock. "
        "Shareholders of record at the close of market on June 6, 2024 received nine additional shares of common "
        "stock, distributed after the close of market on June 7, 2024."
    )
    result = filing_inputs.split_disclosure(text)
    assert result and result[:2] == ("2024-06-07", 10)
    assert filing_inputs.split_disclosure(text.split("distributed")[0]) is None
    for ratio, extra, factor in (("four", "three", 4), ("3", "2", 3)):
        another = text.replace("ten", ratio).replace("nine", extra)
        assert filing_inputs.split_disclosure(another)[:2] == ("2024-06-07", factor)
    assert filing_inputs.split_disclosure(text.replace("nine", "three")) is None


def test_apple_style_split_disclosure_matches_ratio_to_distribution():
    text = (
        "The Board approved a four-for-one stock split of the Company's common stock. "
        "Shareholders received three additional shares, which were distributed on August 28, 2020."
    )
    assert filing_inputs.split_disclosure(text)[:2] == ("2020-08-28", 4)


def test_bank_buffer_follows_the_binding_approach_and_buffered_requirement():
    text = """As of December 31, 2025, the Advanced risk-based ratios became more binding on the Firm than the Standardized risk-based ratios.
The following tables present the Firm’s risk-based capital metrics under both the Standardized and Advanced approaches and leverage-based capital metrics.
Standardized | Advanced
(in millions, except ratios) | December 31, 2025 | December 31, 2024 | Capital ratio requirements(d) | December 31, 2025 | December 31, 2024 | Capital ratio requirements(d)
CET1 capital ratio | 14.6% | (c) | 15.7% | 11.5% | 14.1% | (c) | 15.8% | 11.5%
(d)Represents minimum requirements and regulatory buffers applicable to the Firm for the year ended December 31, 2025."""
    assert filing_inputs.binding_cet1(text, "2025-12-31")[:3] == ("advanced", 14.1, 11.5)
    assert not filing_inputs.binding_cet1(text, "2024-12-31")


QUARTERLY_CAPITAL = """However, as of September 30, 2026, the Standardized ratios are more binding than the Advanced ratios with respect to the CET1 and Tier 1 risk-based ratios.
Selected capital and RWA data
The following tables present the Firm’s risk-based capital metrics under both the Standardized and Advanced approaches and leverage-based capital metrics. Refer to Note 21 for the bank subsidiary’s risk-based and leverage-based capital metrics.
Standardized | Advanced
(in millions, except ratios) | September 30, 2026 | December 31, 2025 | Capital ratio requirements(a) | September 30, 2026 | December 31, 2025 | Capital ratio requirements(a)
Risk-based capital metrics:
CET1 capital | $ 304,146 | $ 288,469 | $ 304,146 | $ 288,469
CET1 capital ratio | 14.0% | 14.6% | 11.5% | 14.0% | 14.1% | 11.5%
Tier 1 capital ratio | 14.9 | 15.5 | 13.0 | 14.9 | 15.0 | 13.0
(a)Represents minimum requirements and regulatory buffers applicable to the Firm."""


def test_grade_only_passages_follow_the_exact_file_issuer_and_bound_measure(tmp_path):
    source = {
        "form": "10-Q",
        "period": "2026-09-30",
        "filed": "2026-11-03",
        "url": "https://www.sec.gov/Archives/edgar/data/19617/000162828026069523/jpm-20260930.htm",
        "accession": "0001628280-26-069523",
    }
    rows = filing_inputs.scorecard_disclosures(source, QUARTERLY_CAPITAL, 19617, facts=[])
    lines = {row["line"] for row in rows}
    (tmp_path / "structured.json").write_text(json.dumps({"rows": rows, "fiscal_years": []}))
    archive = {"kind": "sec", "title": "Filed data", "content": "\n".join(lines)}
    company = {"cik": "0000019617", "name": "Bank"}
    sources = {scorecard_inputs.SOURCE: archive}
    run = report_inputs.Inputs(tmp_path, company, [], [], [], sources)
    ratio, minimum = scorecard_inputs.typed_rows(rows, lines)
    score = {"status": "calculated", "factors": [{"inputs": [ratio]}]}
    refs = run.grade_sources(score)
    assert set(refs) == {ratio["id"]}
    panel = report._panel_evidence([], sources, company, [], {}, refs)[ratio["id"]]
    assert panel["passage"] == ratio["authority"]["passage"]
    assert (
        panel["url"]
        == "https://www.sec.gov/Archives/edgar/data/19617/000162828026069523/0001628280-26-069523-index.htm"
    )
    assert panel["origin"] == "Filed" and source["accession"] in panel["context"]
    assert source["period"] in panel["text"] and "14" in panel["text"]
    assert "Code" in panel["checker"]
    assert not run.grade_sources({**score, "status": "unbound"})
    company["cik"] = "77"
    assert not run.grade_sources(score)
    company["cik"] = "19617"
    ratio["authority"]["accession"] = "0001628280-26-000001"
    assert not run.grade_sources(score)
    ratio["authority"]["accession"] = source["accession"]
    archive["content"] = minimum["authority"]["passage"]
    assert not run.grade_sources(score)


def test_quarterly_bank_buffer_binds_dated_parent_disclosures():
    source = {
        "form": "10-Q",
        "period": "2026-09-30",
        "filed": "2026-11-03",
        "url": "https://www.sec.gov/Archives/edgar/data/19617/000162828026069523/jpm-20260930.htm",
        "accession": "0001628280-26-069523",
    }
    rows = filing_inputs.scorecard_disclosures(source, QUARTERLY_CAPITAL, 19617, facts=[])
    bound = scorecard_inputs.typed_rows(rows, {row["line"] for row in rows})
    assert [(r["metric"], r["value"], r["unit"], r["regulatory_approach"]) for r in bound] == [
        ("cet1_ratio", 14.0, "percent", "standardized"),
        ("cet1_minimum", 11.5, "percent", "standardized"),
    ]
    assert all(r["authority"]["accession"] == source["accession"] for r in bound)
    assert all(r["period_end"] == source["period"] for r in bound)
    assert scorecard_inputs.typed_rows(rows, set()) == []
    for invalid in (
        QUARTERLY_CAPITAL.replace("as of September 30", "as of June 30"),
        QUARTERLY_CAPITAL.replace("present the Firm’s", "present the subsidiary’s"),
        QUARTERLY_CAPITAL.replace("applicable to the Firm", "applicable to the subsidiary"),
        QUARTERLY_CAPITAL.replace("and regulatory buffers", ""),
        QUARTERLY_CAPITAL.replace("14.0%", "0.14"),
        QUARTERLY_CAPITAL.replace("with respect to the CET1 and Tier 1", "with respect to the Total Capital"),
        QUARTERLY_CAPITAL + "\n" + QUARTERLY_CAPITAL.replace("11.5%", "10.5%"),
        QUARTERLY_CAPITAL
        + "\n"
        + QUARTERLY_CAPITAL.splitlines()[0]
        .replace("Standardized", "Advanced")
        .replace("than the Advanced", "than the Standardized"),
    ):
        assert not filing_inputs.scorecard_disclosures(source, invalid, 19617, facts=[])


def test_financing_segment_prose_does_not_create_a_second_consolidated_balance():
    text = """September 30, 2026 | December 31, 2025
(Millions of dollars) | Carrying Amount | Fair Value | Carrying Amount | Fair Value | Fair Value Levels | Reference
Long-term debt (including amounts due within one year)
Machinery, Power & Energy | $ 10,650 | $ 9,441 | $ 10,713 | $ 10,363 | 2
Financial Products | 29,696 | 29,536 | 27,103 | 27,204 | 2
September 30, 2026 | December 31, 2025
Assets
Cash and cash equivalents | $ 7,929 | $ 9,980
Short-term borrowings:
Financial Products | $ 4,855 | $ 5,514
In addition, MP&E invests in available-for-sale debt securities and bank time deposits that are considered highly liquid and are available for current operations. These MP&E securities were $1.572 billion as of September 30, 2026 and are included in Prepaid expenses and other current assets and Other assets in the Consolidated Statement of Financial Position."""
    source = {"form": "10-Q", "period": "2026-09-30", "filed": "2026-10-27", "accession": "q3", "url": "filed"}
    rows = filing_inputs.scorecard_disclosures(source, text, 42, facts=[])
    assert not {r["scorecard_revision_metric"] for r in rows} & {"available_liquidity", "carrying_financial_debt"}


def test_bank_board_allocation_uses_declared_basis_for_every_year():
    def row(tag, metric, amount, year):
        return {
            "tag": tag,
            "scorecard_revision_metric": metric,
            "issuer": "19617",
            "start": f"{year}-01-01",
            "end": f"{year}-12-31",
            "filed": "2026-02-13",
            "accession": "0001628280-26-008131",
            "unit": "USD",
            "scale": "millions",
            "val": amount * 1_000_000,
            "kind": "fiscal_year",
            "line": tag,
            "row_id": f"{tag}-{year}",
        }

    company = {"cik": 19617, "as_of": "2026-03-01", "playbook": "banks"}
    years = (2023, 2024, 2025)
    dates = [f"{year}-12-31" for year in years]
    present = [
        row(tag, metric, amount, year)
        for year in years
        for tag, metric, amount in (
            ("PaymentsOfDividends", "dividends_paid", 16),
            ("DividendsPreferredStockCash", "preferred_dividends_declared", 2),
            ("PaymentsOfDividendsCommonStock", "dividends_paid", 14),
            ("PaymentsForRepurchaseOfCommonStock", "share_repurchases", 31),
            ("NetIncomeLossAvailableToCommonStockholdersBasic", "common_income", 60),
        )
    ]
    declared = [row("DividendsCommonStockCash", "common_cash_dividends_declared", 15, year) for year in years]

    def allocation(rows):
        result = scorecard.build(
            company, scorecard_inputs.typed_rows(rows, {r["line"] for r in rows}), [], fiscal_years=dates
        )
        return next(f for f in result["factors"] if f["id"] == "capital_allocation")

    factor = allocation([*present, *declared])
    assert factor["value"] == pytest.approx(100 * 46 / 60)
    shared = {"share_repurchases", "common_income"}
    assert {r["metric"] for r in factor["inputs"]} == {"common_cash_dividends_declared", *shared}

    only_common = [r for r in present if r["tag"] != "PaymentsOfDividends"]
    paid = allocation([*only_common, *declared[:-1]])  # one basis for all three years, never a mix
    assert paid["value"] == pytest.approx(100 * 45 / 60) and "dividends paid" in " ".join(paid["notes"])
    assert {r["metric"] for r in paid["inputs"]} == {"dividends_paid", *shared}

    only_declared = [r for r in present if r["tag"] != "PaymentsOfDividendsCommonStock"]
    assert allocation([*only_declared, *declared])["value"] == factor["value"]
    for rows in (only_declared, present):  # the total of all dividends holds the preferred ones too
        assert allocation([*rows, *declared[:-1]])["value"] is None


def test_declared_dividends_use_annual_consolidated_common_cash_tag():
    source = {"form": "10-K", "period": "2025-12-31", "filed": "2026-02-13", "url": "filing", "accession": "annual"}
    fact = {
        "definition": "us-gaap:DividendsCommonStockCash",
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "unit": "USD",
        "signed": 16_060_000_000,
        "printed": "16,060",
        "exponent": 6,
        "decimals": "-6",
        "column": "c-100",
        "dimensions": {"us-gaap:StatementEquityComponentsAxis": "us-gaap:RetainedEarningsMember"},
    }
    rows = filing_inputs.scorecard_disclosures(
        source,
        "",
        19617,
        facts=[
            fact,
            {**fact, "definition": "us-gaap:DividendsPreferredStockCash"},
            {**fact, "definition": "us-gaap:PaymentsOfDividendsCommonStock"},
            {**fact, "dimensions": {"dei:LegalEntityAxis": "jpm:SubsidiaryMember"}},
            {**fact, "period_start": "2025-10-01"},
        ],
    )
    assert [(r["scorecard_revision_metric"], r["val"], r["column"]) for r in rows] == [
        ("common_cash_dividends_declared", 16_060_000_000, "c-100")
    ]


CAPTIVE_FINANCE = """Supplemental Consolidating Data
We are providing supplemental consolidating data for the purpose of additional analysis. The data has been grouped as follows:
Consolidated – Example Inc. and its subsidiaries.
Industrial Operations – The company defines Industrial Operations as Example Inc. and its subsidiaries, excluding Customer Finance. Industrial Operations’ information relates to manufacturing.
Customer Finance – The company defines Customer Finance as our finance and insurance subsidiaries. Customer Finance’s information relates to the financing to customers and dealers for the purchase and lease of equipment.
Consolidating Adjustments – Elimination of transactions between Industrial Operations and Customer Finance.
Supplemental Data for Financial Position
At September 30, 2026
(Unaudited)
(Millions of dollars)
Supplemental Consolidating Data
Consolidated | Industrial Operations | Customer Finance | Consolidating Adjustments
Assets
Cash and cash equivalents | $ 7,929 | $ 7,102 | $ 827 | $ —
Total assets | $ 106,843 | $ 65,324 | $ 45,029 | $ (3,510)
Liabilities
Short-term borrowings | $ 4,855 | $ — | $ 4,855 | $ —
Short-term borrowings with consolidated companies | — | — | 500 | (500) | 9
Long-term debt due within one year | 8,180 | 36 | 8,144
Long-term debt due after one year | 32,166 | 10,913 | 22,552 | (1,299) | 9
Total liabilities | 85,361 | 48,330 | 39,598 | (2,567)
9 Elimination of debt between Industrial Operations and Customer Finance.
Consolidated Statement of Financial Position
(Unaudited)
(Dollars in millions)
September 30, 2026 | December 31, 2025
Assets
Cash and cash equivalents | $ 7,929 | $ 9,980
Total assets | $ 106,843 | $ 98,585
Liabilities
Short-term borrowings:
Customer Finance | $ 4,855 | $ 5,514
Accounts payable | 10,573 | 8,968
Long-term debt due within one year:
Industrial Operations | 36 | 35
Customer Finance | 8,144 | 7,085
Total current liabilities | 40,666 | 36,558
Long-term debt due after one year:
Industrial Operations | 10,614 | 10,678
Customer Finance | 21,552 | 20,018
Total liabilities | 85,361 | 77,267
Industrial Operations invests in available-for-sale debt securities and bank time deposits that are considered highly liquid and are available for current operations. These Industrial Operations securities were $1.572 billion as of September 30, 2026
"""


@pytest.mark.parametrize(
    "change",
    [
        None,
        ("7,102", "7,103"),
        ("(3,510)", "(3,511)"),
        ("10,614", "10,615"),
        ("These Industrial Operations securities", "These Customer Finance securities"),
        ("At September 30, 2026", "At June 30, 2026"),
    ],
)
def test_material_captive_finance_uses_a_single_reconciled_industrial_scope(change):
    source = {"form": "10-Q", "period": "2026-09-30", "filed": "2026-11-04", "url": "filing", "accession": "q3"}
    text = CAPTIVE_FINANCE if change is None else CAPTIVE_FINANCE.replace(*change)
    rows = filing_inputs.scorecard_disclosures(source, text, 42, facts=[])
    consolidated = [
        {
            "tag": tag,
            "issuer": "42",
            "start": "",
            "end": source["period"],
            "filed": source["filed"],
            "accession": source["accession"],
            "unit": "USD",
            "scale": "units",
            "val": value,
            "kind": "instant",
            "line": tag,
            "row_id": tag,
        }
        for tag, value in (
            ("Assets", 106843e6),
            ("CashAndCashEquivalentsAtCarryingValue", 7929e6),
            ("ShortTermInvestments", 1572e6),
            ("LongTermDebt", 40346e6),
            ("ShortTermBorrowings", 4855e6),
        )
    ]
    next(r for r in consolidated if r["tag"] == "ShortTermInvestments")["scorecard_revision_metric"] = (
        "short_term_investments"
    )
    rows += consolidated
    typed = scorecard_inputs.typed_rows(rows, {r["line"] for r in rows})
    result = scorecard.build({"cik": 42, "as_of": "2026-11-15"}, typed, [])
    balance = next(f for f in result["factors"] if f["id"] == "balance_sheet")
    if change:
        assert balance["value"] is None
        assert "captive finance" in balance["reason"]
    else:
        assert balance["value"] == pytest.approx(100 * (10650 - 7102 - 1572) / 61814)
        assert "Industrial operations" in balance["label"]
        values = {r["metric"]: r["value"] for r in balance["inputs"]}
        assert values["industrial_external_debt"] == 10650e6
        assert values["industrial_available_liquidity"] == 8674e6
        assert values["industrial_assets_after_eliminations"] == 61814e6


def test_equal_buffered_requirements_make_the_lower_parent_cet1_ratio_binding():
    # Bank of America 2026 Q3, Regulatory Capital and Minimum Capital Requirements.
    text = (
        "The buffers and surcharge are components of CET1 capital requirements. "
        "At September 30, 2026 and December 31, 2025, the Corporation’s minimum CET1 requirement was "
        "10.0 percent under both the Standardized approach and the Advanced approaches. "
        "At September 30, 2026, the Corporation’s CET1 capital ratio was 10.9 percent under the "
        "Standardized approach and 12.0 percent under the Advanced approaches."
    )

    def read(passage):
        return filing_inputs.binding_cet1(passage, "2026-09-30", quarterly=True)

    assert read(text)[:3] == ("standardized", 10.9, 10)
    assert read(text.replace("12.0", "10.3").replace("Corporation", "Company"))[:3] == ("advanced", 10.3, 10)
    assert not read(text.replace("12.0", "10.9"))
    assert not read(text.replace("Corporation", "Bank", 1))
    assert not read(text.replace("2026", "2025", 1))
    assert not read(text.replace("both the", "only the"))
    assert not read(text.partition(". ")[2])
    assert not read(text + " " + text.replace("10.9", "11.0"))
