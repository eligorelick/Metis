"""Presentation regressions using excerpts from three saved company reports."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from metis_lite import report
from metis_lite import report_presentation as view
from metis_lite.input_confidence import SCALE_CONFLICT

SAMPLES = json.loads(Path(__file__).with_name("fixtures").joinpath("analyst_presentation.json").read_bytes())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "FY2026 capital spending of $6,435 million was within the filed $6,000–$6,500 million plan.",
            "$6 billion–$6.5 billion",
        ),
        (
            "FY2026 capex plans of $6,000–6,500m set in the FY2025 annual report were narrowed to about $6,500m "
            "in the third-quarter report, and actual FY2026 capex was $6,435m.",
            "$6 billion–$6.5 billion",
        ),
        ("Cash investments were $1,200 to $1,500 million.", "$1.2 billion to $1.5 billion"),
        ("Capital spending was $1,200-$1,500 million.", "$1.2 billion-$1.5 billion"),
    ],
)
def test_prose_formats_both_ends_of_a_shared_currency_unit(text, expected):
    assert expected in view.readable_text(text)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("The model-date share basis is unavailable.", "The closing price could not be matched to the shares"),
        (
            "The listed security could not be reconciled to the filed USD common share count.",
            "The closing price could not be matched to the shares",
        ),
        ("Consolidated revenue is unavailable on one concept.", "Sales figures are missing or cover different parts"),
        (f"Conflicting or unsupported diluted_shares for 2025-12-31: {SCALE_CONFLICT}", "in different units"),
    ],
)
def test_withheld_grades_explain_the_missing_evidence(reason, expected):
    assert expected in view._plain_reason([reason])


@pytest.mark.parametrize(
    ("head", "text"),
    [
        ("Model and merchandise", "Costco sells a range of merchandise."),
        ("Segments and clients", "JPMorgan reports its business by segment."),
    ],
)
def test_repeated_paragraph_headings_show_once(head, text):
    sections = [
        {
            "key": "business",
            "paragraphs": [
                {"heading": head, "sentences": [{"text": text, "cites": ["source"]}]},
                {"heading": head, "sentences": [{"text": "The next paragraph stays.", "cites": ["source"]}]},
            ],
            "tables": [],
        }
    ]
    html = "".join(report._narrative({"company": {}, "calcs": [], "figures": []}, sections))
    assert html.count(f">{head}</h3>") == 1
    assert text in html and "The next paragraph stays." in html


@pytest.mark.parametrize(
    ("label", "unit"),
    [
        ("Operating margin (fiscal years ended 2024-12-31)", "Operating margin (fiscal years ended 2024-12-31)"),
        ("Three-year free cash flow margin (general anchors)", "Three-year free cash flow as a share of revenue"),
    ],
)
def test_margin_label_describes_the_measure_not_the_grade_thresholds(label, unit):
    assert view.measure_name({"label": label}) == unit


@pytest.mark.parametrize("form", ["10-K", "10-Q"])
def test_structured_filing_reference_shows_originating_form(form):
    accession = "0000909832-26-000093"
    sources = {"facts": {"form": "XBRL"}, "statement": {"accession": accession, "form": form}}
    html = view.filing({"source": "facts", "accession": accession, "filed": "2026-10-07", "cik": 909832}, sources)
    assert f"Form {form} filed 2026-10-07" in html and "-index.htm" in html


def test_the_filing_link_normalizes_an_unpunctuated_accession_and_rejects_an_incomplete_one():
    record = {"accession": "000090983226000093", "cik": "0000909832"}
    html = view.filing(record, {})
    assert "/909832/000090983226000093/0000909832-26-000093-index.htm" in html
    assert "href=" not in view.filing(dict(record, accession="1234"), {})


@pytest.mark.parametrize("metric", ["cash_taxes", "operating_lease_total"])
def test_empty_figure_cell_only_describes_what_the_table_shows(metric):
    figs = [
        {
            "id": "r",
            "period_type": "fiscal_year",
            "period_end": "2025-08-31",
            "metric": "revenue",
            "value": 10,
            "unit": "USD",
        },
        {
            "id": "later",
            "period_type": "fiscal_year",
            "period_end": "2026-08-30",
            "metric": metric,
            "value": 10,
            "unit": "USD",
        },
    ]
    assert "<td class='n note'>—</td>" in report.figures_table(figs, [])


def test_all_debt_due_within_a_year_is_shown_when_the_filing_gives_only_that_total():
    # Cboe, December 2026: $304.7 million due in 2023 was saved and used, and the table printed a dash.
    row = dict(
        id="r", metric="current_borrowings", period_type="balance_sheet_date", period_end="2025-12-31", unit="USD"
    )
    sales = dict(id="s", metric="revenue", period_type="fiscal_year", period_end="2025-12-31", unit="USD", value=9e9)
    table = report.figures_table([sales, {**row, "value": 304.7e6}], [])
    assert "Current borrowings" in table and "$304.7 million" in table


def test_a_bank_shows_one_revenue_for_a_year():
    # U.S. Bancorp, December 2026: the chart said $28.54 billion, the table the tax-equivalent $28.66 billion.
    row = dict(period_type="fiscal_year", period_end="2025-12-31", unit="USD")
    figs = [dict(row, id="te", metric="revenue", value=28.656e9), dict(row, id="ni", metric="net_income", value=7e9)]
    total = dict(id="total_revenue_2025-12-31", value=28.54e9, unit="usd", figure_inputs=["ni"])
    # Farmers National's nine months, before interest expense, stood above its full year.
    part = dict(row, period_type="year_to_date", period_end="2026-09-30")
    figs += [dict(part, id="ytd", metric="revenue", value=22.97e9), dict(part, id="nn", metric="net_income", value=6e9)]
    table = report.figures_table(figs, [total])
    assert "$28.54 billion" in table and "$6.00 billion" in table
    assert "$28.66 billion" not in table and "$22.97 billion" not in table
    assert "$28.66 billion" in report.figures_table(figs, [])


@pytest.mark.parametrize("digits, decimals, shown", [(1.6e9, "", False), (1.558e9, "", True), (4.8e8, "-6", True)])
def test_a_share_count_printed_in_two_digits_is_not_shown_as_exact(digits, decimals, shown):
    # U.S. Bancorp tags "1.6 billion" shares, which the table printed as 1,600.0 million. It had 1,555 million.
    # Archer-Daniels-Midland's 480 million is filed as exact to the million.
    day = "2025-12-31"
    authority = dict(unit="shares", scale="billions", accession="a", metric="common_shares_outstanding", value=digits)
    shares = dict(id="s", metric="common_shares_outstanding", period_type="balance_sheet_date", period_end=day,
                  value=digits, unit="shares", authority=authority, share_classes=[], decimals=decimals)  # fmt: skip
    sales = dict(id="r", metric="revenue", period_type="fiscal_year", period_end=day, unit="USD", value=9e9)
    assert (f"{digits / 1e6:,.1f} million" in report.figures_table([sales, shares], [])) == shown


@pytest.mark.parametrize("confidence, tagged", [("Standard", False), ("Estimated", True)])
def test_growth_from_two_filed_figures_is_not_called_estimated(confidence, tagged):
    """Eli Lilly's 2023 growth came from one filing's own two columns, one of which a later filing had replaced."""
    row = dict(metric="revenue", period_type="fiscal_year", unit="USD")
    old = dict(row, id="a", period_end="2022-12-31", value=28.5e9, confidence=confidence, confidence_blocker="replaced")
    new = dict(row, id="b", period_end="2023-12-31", value=34.1e9, confidence="Standard")
    growth = dict(id="revenue_growth_2023-12-31", value=19.6, unit="%", figure_inputs=["a", "b"])
    assert ("Estimated" in report.figures_table([old, new], [growth])) == tagged


@pytest.mark.parametrize("sic, noted", [("6200", True), ("6211", True), ("3711", False), ("6021", False)])
def test_a_fee_business_says_what_its_cash_flow_and_margins_can_include(sic, noted):
    # Cboe, December 2026: $2.27 billion of cash from operations held $1.42 billion of customers' deposits.
    figure = dict(id="s", metric="revenue", period_type="fiscal_year", period_end="2025-12-31", unit="USD", value=9e9)
    cell = {"text": "$9 billion", "cites": ["s"]}
    rivals = [{"name": name, "year": "", "revenue": cell, "basis": {"text": "named"}} for name in ("Company", "Rival")]
    run = {"company": {"sic": sic}, "calcs": [], "figures": [figure], "rival_table": rivals}
    page = "".join(report._narrative(run, []))
    assert page.count(report.esc(report.REPORT_LABELS["fee_business"])) == (2 if noted else 0)


def test_key_figures_cover_five_years_and_the_latest_interim_periods():
    def fig(fid, kind, end, metric="revenue", value=10e9, start=""):
        return {"id": fid, "period_type": kind, "period_end": end, "period_start": start, "metric": metric,
                "value": value, "unit": "USD"}  # fmt: skip

    years = [fig(f"fy{y}", "fiscal_year", f"{y}-12-31") for y in range(2019, 2026)]
    interim = [fig("q25", "quarter", "2025-09-30", start="2025-07-01"),
               fig("q26", "quarter", "2026-09-30", start="2026-07-01"),
               fig("ytd25", "year_to_date", "2025-09-30", start="2025-01-01"),
               fig("ytd26", "year_to_date", "2026-09-30", start="2026-01-01")]  # fmt: skip
    # AMZN: the 2026-09-30 balance sheet is filed, its 2025-09-30 comparative is not.
    cash = fig("cash26", "balance_sheet_date", "2026-09-30", "cash_and_equivalents", 55.78e9)
    table = report.figures_table(years + interim + [cash], [])
    assert "fy2019" not in table and "fy2020" not in table
    assert all(f'data-c="fy{y}"' in table for y in range(2021, 2026))
    annual, latest = table.split("Latest quarter and year to date")
    assert "cash26" not in annual
    heads = re.findall(r"<th class='n'>([^<]+)</th>", latest)
    assert heads == ["Quarter ended 2025-09-30", "Quarter ended 2026-09-30",
                     "Year to date ended 2025-09-30", "Year to date ended 2026-09-30"]  # fmt: skip
    assert all(f'data-c="{f["id"]}"' in latest for f in [*interim, cash])
    balance = re.search(r"<tr><th>Cash and cash equivalents.*?</tr>", latest)[0]
    assert "(as of date shown)" in balance and "$55.78 billion" in balance
    assert re.findall(r"<td class='n note'>([^<]+)</td>", balance) == ["—", "—", "—"]
    # A first-quarter 10-Q: the year to date is the quarter itself, so one pair of columns is shown.
    first = [fig(f"{k}{y}", kind, f"{y}-03-31", start=f"{y}-01-01") for k, kind in (("q", "quarter"), ("y", "year_to_date"))
             for y in (2025, 2026)]  # fmt: skip
    heads = re.findall(r"<th class='n'>([^<]+)</th>", report.figures_table(years + first, []).split("Latest")[1])
    assert heads == ["Quarter ended 2025-03-31", "Quarter ended 2026-03-31"]
    # COST: the latest 10-Q predates the latest 10-K, so no interim table is shown.
    assert "Latest quarter" not in report.figures_table(years + [fig("q", "quarter", "2025-06-30")], [])


def test_print_styles_fit_wide_tables_and_include_closed_source_list():
    assert re.search(r"\.wrap[^{}]*\{[^{}]*overflow:visible", report.CSS)
    assert "overflow-wrap:anywhere" in report.CSS.split("@media print")[-1]
    assert "details::details-content{content-visibility:visible}" in report.CSS


@pytest.mark.parametrize("cik", ["0000909832", "0000019617"])
def test_companyfacts_source_opens_the_issuer_filing_index(cik):
    original = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    assert view.source_url(original) == f"https://www.sec.gov/edgar/browse/?CIK={cik}"


@pytest.mark.parametrize(
    ("query", "public_query"),
    [
        (
            "q=%22Example%20Corp%22%20%22R%26D%22&forms=10-K%2C10-Q&startdt=2025-01-01&enddt=2026-01-01",
            "q=%22Example%20Corp%22%20%22R%26D%22&forms=10-K%2C10-Q&startdt=2025-01-01&enddt=2026-01-01"
            "&category=custom&dateRange=custom",
        ),
        ("keysTyped=Example+Corp", "entityName=Example%20Corp&dateRange=all"),
    ],
)
def test_edgar_full_text_search_link_preserves_query(query, public_query):
    original = f"https://efts.sec.gov/LATEST/search-index?{query}"
    expected = f"https://www.sec.gov/edgar/search/#/{public_query}"
    assert view.source_url(original) == expected
    assert view.link(original, "SEC search") == f'<a href="{view.esc(expected)}">SEC search</a>'


@pytest.mark.parametrize(
    ("form", "original"),
    [
        ("10-K", "Item 15. Exhibits"),
        ("10-Q", "Part II, Item 6. Exhibits"),
    ],
)
def test_bridge_title_points_to_financial_statements(form, original):
    src = {"form": form, "title": f"Form {form}: {original}", "bridge_table": True}
    shown = report._source_title(src, "")
    assert "Exhibits" not in shown and (("Item 8" in shown) == (form == "10-K"))


def test_structured_evidence_alias_uses_only_identical_bound_authority():
    authority = {"value": 2183000000.0, "accession": "0000909832-26-000093", "metric": "dividends_paid"}
    kept = [{"id": "filled_fact", "authority": authority}]
    score = {
        "status": "calculated",
        "factors": [
            {
                "inputs": [
                    {"id": "original_tag", "authority": authority.copy()},
                    {"id": "other_filing", "authority": {**authority, "accession": "0000909832-25-000101"}},
                ]
            }
        ],
    }
    ev = {"filled_fact": {"t": "claim"}}
    report._restore_evidence_aliases(score, kept, ev)
    assert ev["original_tag"] == ev["filled_fact"]
    assert "other_filing" not in ev


def test_audited_web_links_use_open_versions_with_original_archive_intact():
    article = "https://mynorthwest.com/local/costco-child-forced-labor-oregon/4282409"
    assert view.source_url(article) == article


def test_a_figure_as_filed_carries_no_tag():
    assert view.label("Standard") == "" and view.label("Verified") == '<span class="origin">Verified</span>'
    assert view.label("Standard · Located by AI") == '<span class="origin">Located by AI</span>'


@pytest.mark.parametrize("supplement", ["filing_reader", "code", "sec_data"])
def test_verification_counts_only_research_agent_claims(supplement):
    run = {
        "claims": [
            {"agent": "financials", "status": "kept", "checker": "fixture"},
            {"agent": "leadership", "status": "dropped", "reason": "not supported"},
            {"agent": supplement, "status": "kept", "checker": "independent"},
        ]
    }
    shown = report._verification_strip(run)
    assert "2 research claims checked, 1 dropped." in shown
    assert "Checker: fixture." in shown


@pytest.mark.parametrize("ticker", SAMPLES)
def test_cash_measure_tracks_the_saved_rubric_label(ticker):
    score = SAMPLES[ticker]["score"]
    factor = score["cash"]
    denominator = "revenue" if "free cash flow margin" in factor["label"] else "common earnings"
    assert denominator in view.plain_measure(factor)
    assert "common earnings" not in view.plain_measure({**factor, "label": "Three-year free cash flow margin"})
    assert "revenue" in view.plain_measure({**factor, "label": "Three-year free cash flow margin (general anchors)"})


@pytest.mark.parametrize("ticker", SAMPLES)
def test_body_rounds_for_readers_without_changing_the_saved_record(ticker):
    sample = SAMPLES[ticker]
    fig = next(row for row in sample["figures"] if row["metric"] == "revenue")
    calc = next(row for row in sample["calcs"] if row["id"].startswith("operating_margin_"))
    figure = {**fig, "authority": {"metric": "revenue", "value": fig["value"], "unit": "USD", "scale": "units"}}
    body = report.figures_table([figure], [calc])
    assert re.search(r"<td[^>]*>.*?\$[\d.]+ (million|billion)</button></td>", body)
    assert f"{calc['value']:.1f}%</button></td>" in body
    assert view.observation(sample["score"]["profit"]) == f"{sample['score']['profit']['value']:.1f}%"
    ev = report._panel_evidence([], {}, {}, [calc], {})
    assert str(calc["value"]) in ev["calc:" + calc["id"]]["exact"]
    assert body.count(calc["id"]) == 1


@pytest.mark.parametrize("ticker", SAMPLES)
def test_annual_base_forecast_and_dated_multiples(ticker):
    sample = SAMPLES[ticker]
    val, figs, calcs = (sample[key] for key in ("valuation", "figures", "calcs"))
    refs = {row["id"] for row in figs} | set(val["shares"]["inputs"]) | set(val["equity_bridge"]["inputs"])
    ev = {key: {} for key in refs} | {"calc:" + row["id"]: {} for row in calcs + val["calcs"]}
    html = view.analyst_tables(val, figs, calcs, ev)
    assert "Base-case forecast" in html and "Free cash flow to the firm" in html and ">Historical<" in html
    assert "For historical rows, revenue comes from filings." in html
    assert "after-tax interest" in html and "stock-based pay" in html
    assert "Operating margin and free cash flow to the firm are calculated." in html
    assert "Forecast rows show base-case estimates" in html
    projected = val["scenarios"]["base"]["rows"]
    assert projected[-2]["end"] in html and "Terminal year" not in html
    first = projected[0]
    assert ev[f"forecast:revenue:{first['end']}"]["value"] == first["revenue"]
    assert ev[f"forecast:fcff:{first['end']}"]["value"] == first["fcff"]
    assert ("Remainder of fiscal year (forecast)" in html) == (projected[0]["duration"] < 1)
    assert "Issuer trading multiples" in html and val["market_relative"]["date"] in html
    eps = next(row["value"] for row in figs if row["metric"] == "diluted_eps")
    assert ev["calc:issuer_pe"]["value"] == val["market_relative"]["close"] / eps
    assert ev["calc:issuer_pe"]["formula"] == "Closing share price ÷ diluted earnings per share"
    assert "calc:fiscal_close_price" in ev["calc:issuer_pe"]["inputs"]
    equity = val["market_relative"]["close"] * val["shares"]["value"]
    enterprise = equity - val["equity_bridge"]["value"]
    revenue = next(row["value"] for row in figs if row["metric"] == "revenue")
    assert ev["calc:issuer_ev_sales"]["value"] == enterprise / revenue
    assert ev["calc:issuer_enterprise"]["inputs"] == ["calc:issuer_equity", *val["equity_bridge"]["inputs"]]
    if fcf := next((row for row in calcs if row["id"].startswith("free_cash_flow_")), None):
        assert ev["calc:issuer_fcf_yield"]["value"] == 100 * fcf["value"] / equity
    else:
        assert "Free cash flow is unavailable" in html
    if ebitda := next((row for row in calcs if row["id"].startswith("ebitda_")), None):
        assert ev["calc:issuer_ev_ebitda"]["value"] == enterprise / ebitda["value"]
    else:
        assert "EBITDA is unavailable" in html
    withheld = view.analyst_tables(
        {**val, "equity_bridge": {}},
        [{**row, "value": 0} if row["metric"] == "diluted_eps" else row for row in figs],
        calcs,
        ev.copy(),
    )
    assert "Diluted earnings per share must be positive" in withheld
    assert "Enterprise value needs the debt, cash and other claims at this date, which were not established" in withheld
    unmatched = view.analyst_tables(
        {**val, "shares": {**val["shares"], "period_end": "2000-01-01"}}, figs, calcs, ev.copy()
    )
    assert "Dated common shares are unavailable" in unmatched and "calc:issuer_pe" in unmatched


@pytest.mark.parametrize("ticker", SAMPLES)
def test_multiples_use_the_saved_bridge_and_capital_quote_and_state_why_a_close_is_unused(ticker):
    sample = SAMPLES[ticker]
    val, figs, calcs = (sample[key] for key in ("valuation", "figures", "calcs"))
    refs = {row["id"] for row in figs} | set(val["shares"]["inputs"]) | set(val["equity_bridge"]["inputs"])
    ev = {key: {} for key in refs} | {"calc:" + row["id"]: {} for row in calcs + val["calcs"]}
    # Saved valuations never record a bridge currency; the bridge is built in the valuation's own currency.
    bridge = {k: v for k, v in val["equity_bridge"].items() if k != "currency"}
    view.analyst_tables({**val, "equity_bridge": bridge}, figs, calcs, ev)
    assert "calc:issuer_ev_sales" in ev
    # Without a base case (EXP), the derived capital record still holds the bound model-date quote.
    quote = val["market_relative"]["observation"]
    capital = {k: v for k, v in val.items() if k != "market_relative"} | {
        "market_rate": {"status": "derived", "quote": quote}
    }
    found = {key: {} for key in refs} | {"calc:fiscal_close_price": {}}
    assert "A comparable dated closing price is unavailable" not in view.analyst_tables(capital, figs, calcs, found)
    assert "calc:issuer_pe" in found
    # Without a derived rate (AMZN), the captured close is not carried into the model, and the report says why.
    unpriced = {**capital, "market_rate": {"status": "unavailable", "quote": quote}}
    html = view.analyst_tables(unpriced, figs, calcs, {key: {} for key in refs})
    assert "The discount rate could not be derived, so the dated close is not used." in html
    assert "A comparable dated closing price is unavailable" not in html


def test_cover_shows_case_values_only_beside_a_valuation_grade_and_the_case_page_names_shares_once():
    # AMZN and QCOM, 2026-11-30: case values beside "Grade withheld" read as a valuation the report cannot stand behind.
    close = {"id": "fiscal_close_price", "value": 201.97, "unit": "usd_per_share"}
    model = {"scenarios": {"base": {"per_share": 250.0}}, "schema_version": 3, "calcs": [close],
             "market_rate": {"status": "derived", "quote": {"date": "2026-09-25"}}}  # fmt: skip
    cover = report._cover_data({"status": "withheld"}, model)  # type: ignore[typeddict-item]
    assert "$250" not in cover and "$201.97" not in cover and cover.count("<dd>—</dd>") == 4
    # JPM, December 2026: with no valuation the cover showed no price at all, though the price trend had the close.
    trend = {"letter": "C", "inputs": [{"closing": 324.11, "end": "2026-12-01"}]}
    cover = report._cover_data({"status": "withheld", "market": {"technicals": trend}}, model)  # type: ignore[typeddict-item]
    assert "The close is" not in cover
    assert "$250" not in cover and "$324.11<small> on 2026-12-01</small>" in cover and cover.count("<dd>—</dd>") == 3
    quote = {"price": 201.97, "date": "2026-11-27"}
    graded = {
        "status": "withheld",
        "market": {"valuation": {"status": "graded", "value": 1.2, "inputs": [{"price": quote}]}},
    }
    cover = report._cover_data(graded, model)  # type: ignore[arg-type]
    assert "The close is $48.03 below the base value." in cover
    assert "$250" in cover and "$201.97<small> on 2026-11-27</small>" in cover
    case = {"per_share": 10, "rows": []}
    model = {"method": "discounted cash flow", "valuation_date": "2026-09-30", "knowledge_cutoff": "2026-11-30",
             "starting_state": {"value": 100, "inputs": [], "period": "2026-09-30"}, "assumptions": {},
             "shares": {"value": 10_813_100_000, "inputs": [], "period_end": "2026-10-21"},
             "scenarios": {key: case for key in ("lower", "base", "upper")}}  # fmt: skip
    cases = view.case_block(model, {})
    assert "10,813.1 million common shares outstanding at 2026-10-21." in cases and "shares common" not in cases


def test_set_aside_figures_are_named_in_the_figure_checks(tmp_path):
    from metis_lite import pipeline

    figure = {"id": "sec_data.finance_lease_current_2025", "type": "figure", "metric": "finance_lease_current",
              "period_end": "2025-12-31", "incompatible": "typed filing authority is missing or inconsistent"}  # fmt: skip
    checks: dict = {}
    pipeline._checked_history([], False, [figure], checks, lambda _: None)
    note = "Current finance lease liabilities, 2025-12-31, not comparable: typed filing authority is missing or inconsistent"
    assert checks["figure_checks"] == [note]
    assert note not in report._verification_strip({"claims": [], "data_checks": {"figure_checks": [note]}})


@pytest.mark.parametrize("day", ["2025-02-28", ""])
def test_web_citations_distinguish_publication_from_retrieval(day):
    src = dict(title="Industry sales", kind="web", published=day, fetched="2025-03-12T02:05:56+00:00")
    claim = {"id": "market", "source": "page", "passage": "Supported text"}
    evidence = report._panel_evidence([claim], {"page": src}, {}, [], {})
    title = report._source_title(src, "")
    assert title == evidence["market"]["title"]
    assert "Saved 2025-03-12 02:05:56 UTC" in title
    assert ("Published 2025-02-28" if day else "Publication date unavailable") in title
    assert "Published 2025-03-12" not in title
    assert "Saved" not in report._source_title(dict(src, fetched=None), "")


def test_untitled_web_source_is_listed_by_its_page_address():
    src = {"url": "https://www.aboutamazon.com/md/news/retail/prime-membership-cost-benefits?ref=1#top"}
    assert (
        report._source_title(src, "sources/web/4256a61bf7d9.txt")
        == "www.aboutamazon.com/md/news/retail/prime-membership-cost-benefits"
    )
    assert report._source_title({}, "sources/web/4256a61bf7d9.txt") == "sources/web/4256a61bf7d9.txt"


@pytest.mark.parametrize("counted", ["2026-09-30", "2026-11-05"])  # the cover of the filing dates its count later
def test_issuer_multiples_leave_out_enterprise_value_when_the_bridge_has_no_value(counted):
    quote = dict(price=50.0, date="2026-09-30", ticker="EXM", currency="USD", as_of="2026-09-30", source="s",
                 share_basis=f"EXM:economic-common:{counted}", basis="as_traded_close", security_type="common_share",
                 instrument="XNYS:EXM", equivalence_source="e")  # fmt: skip
    val = dict(ticker="EXM", currency="USD", valuation_date="2026-09-30", fiscal_anchor="2025-12-31", scenarios={},
               knowledge_cutoff="2026-11-17", share_basis=quote["share_basis"],
               shares=dict(value=1e8, period_end=counted, inputs=["shares"]),
               equity_bridge=dict(value=None, period_end="2026-09-30", inputs=["cash"], problems=["No filed debt."]),
               market_rate=dict(status="derived", quote=quote))  # fmt: skip
    ev: dict = {"calc:fiscal_close_price": {}, "shares": {}, "cash": {}}
    page = view._issuer_multiples(val, {}, {}, ev)
    assert "No filed debt." in page and "Dated common shares are unavailable" not in page
    assert "calc:issuer_equity" in ev and "calc:issuer_enterprise" not in ev


def test_a_company_without_a_valuation_model_gets_no_table_of_missing_multiples():
    html = view.analyst_tables({"research_only": "No model covers this company."}, [], [], {})
    assert "multiples" not in html and "closing price is unavailable" not in html


def test_limits_list_a_missing_valuation_range_because_a_partial_cover_points_there():
    run = {"company": {"as_of": "2026-12-02"}, "valuation": {}, "missing": ["the valuation range (no dated yield)"]}
    assert "Unavailable in this report: the valuation range (no dated yield)." in report._report_limits(run)


def test_a_bank_is_shown_against_its_book_value_and_its_forecast_is_of_equity():
    # JPM, December 2026: a bank's tables offered EV/EBITDA and an operating margin, each marked unavailable.
    quote = dict(price=330.83, date="2026-09-30", ticker="JPM", currency="USD", as_of="2026-09-30", source="s",
                 share_basis="JPM:economic-common:2026-09-30", basis="as_traded_close", security_type="common_share",
                 instrument="XNYS:JPM", equivalence_source="e")  # fmt: skip
    row = dict(end="2027-09-30", duration=1, common_equity=380e9, residual_income=24e9,
               effective_annual_return_on_opening_equity=17.3)  # fmt: skip
    val = dict(ticker="JPM", currency="USD", valuation_date="2026-09-30", fiscal_anchor="2025-12-31",
               method="residual income on opening common equity", knowledge_cutoff="2026-12-01",
               share_basis=quote["share_basis"], shares=dict(value=2_655_609_509, period_end="2026-09-30", inputs=["shares"]),
               starting_state=dict(value=351.328e9, inputs=["equity"], formula="parent equity less preferred", end="2026-09-30"),
               scenarios={"base": {"per_share": 188.0, "rows": [row]}}, market_rate=dict(status="derived", quote=quote))  # fmt: skip
    ev: dict = {"calc:fiscal_close_price": {}, "shares": {}, "equity": {}, "calc:value_per_share_base": {}}
    html = view.analyst_tables(val, [], [], ev)
    assert "Price to book" in html and "2.5×" in html and "EV/EBITDA" not in html and "Free cash flow" not in html
    assert "Return on opening equity" in html and "17.3%" in html and "Operating margin" not in html


@pytest.mark.parametrize("ticker", SAMPLES)
def test_forecast_caption_without_historical_rows(ticker):
    html = view._annual_forecast(SAMPLES[ticker]["valuation"], {}, {}, {"calc:value_per_share_base": {}})
    assert "Forecast rows show base-case estimates" in html
    assert "Historical" not in html and "Reported revenue" not in html


@pytest.mark.parametrize(("ticker", "directory"), [("EOG", "10-EOG"), ("KMT", "04-KMT"), ("UTMD", "03-UTMD")])
def test_layout_command_replays_saved_reports(ticker, directory, tmp_path):
    from shutil import copytree

    root = os.getenv("METIS_PRESENTATION_SAVED_REPORTS")
    if not root:
        pytest.skip("Set METIS_PRESENTATION_SAVED_REPORTS to the round-two saved reports directory.")
    original = Path(root) / directory / "report"
    copy = tmp_path / ticker
    copytree(original, copy)
    report_path = copy / f"{ticker}-report.html"
    before = report_path.read_bytes()
    result = subprocess.run([sys.executable, "-m", "metis_lite", "layout", str(copy)], capture_output=True)
    assert result.returncode in (0, 2), result.stdout.decode() + result.stderr.decode()
    rendered = report_path.read_text(encoding="utf8")
    assert report_path.read_bytes() != before
    assert "Issuer trading multiples" in rendered
    assert "Annual results and base-case forecast" in rendered
    assert (copy / "valuation.json").read_bytes() == (original / "valuation.json").read_bytes()
    assert (copy / "scorecard.json").read_bytes() == (original / "scorecard.json").read_bytes()
