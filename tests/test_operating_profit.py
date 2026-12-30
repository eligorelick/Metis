"""Operating profit of a company whose income statement prints no such line."""

import json

import pytest
from test_assumption_coverage import annual
from test_scorecard import COMPANY, YEARS, _years_of, build, factors

from metis_lite import binding, meaning, operating_profit, scenario_model, structured, verify, xbrl_facts
from metis_lite.figures import trailing_parts
from metis_lite.input_confidence import _reconcile_sources
from metis_lite.reader_statements import _requests
from metis_lite.text import html_to_text

PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
SALES = ("Total net sales", "Revenues", 1000, 900)
COSTS = [("Cost of sales", "CostOfRevenue", 600, 550), ("Selling and administrative", "x:Selling", 150, 140)]
BELOW = [
    ("Interest expense, net", "InterestIncomeExpenseNonoperatingNet", 30, 25),
    ("Equity in the income of investees", "IncomeLossFromEquityMethodInvestments", 15, 12),
]
COMPANY_1 = {"cik": 1, "as_of": "2026-03-01"}


def page(lines, years=(2025, 2024), *, tax=(50, 40), more=""):
    """Return an inline annual report with one income statement. Its last printed line before tax is `Income before`."""
    contexts = "".join(
        f'<context id="y{n}"><identifier>1</identifier><startDate>{n}-01-01</startDate><endDate>{n}-12-31</endDate>'
        "</context>"
        for n in years
    )

    def row(label, tag, *values):
        cells = "".join(
            f'<td><nonFraction name="{tag if ":" in tag else "us-gaap:" + tag}" contextRef="y{n}" unitRef="usd" '
            f'scale="6" decimals="-6"{" sign=" + chr(34) + "-" + chr(34) if v < 0 else ""}>{abs(v)}</nonFraction></td>'
            for n, v in zip(years, values, strict=False)
        )
        return f"<tr><td>{label}</td>{cells}</tr>"

    before = next(line for line in lines if line[1] == PRETAX)
    net = [value - t for value, t in zip(before[2:], tax, strict=False)]
    body = [*lines, ("Income taxes", "IncomeTaxExpenseBenefit", *tax), ("Net income", "NetIncomeLoss", *net)]
    unit = '<unit id="usd"><measure>iso4217:USD</measure></unit>'
    return f"<html>{contexts}{unit}<table>{''.join(row(*line) for line in body)}</table>{more}</html>"


def read(lines, *, lender=False, **options):
    return operating_profit.read(meaning.InlineFiling(page(lines, **options).encode(), 1), lender)


def before_tax(latest, prior):
    return ("Income before income taxes", PRETAX, latest, prior)


PLAIN = [SALES, *COSTS, *BELOW, before_tax(235, 197)]


def values(statement):
    return {row["end"][:4]: row["val"] / 1e6 for row in statement["rows"]}


def download(tmp_path, lines, *, segment_total=0, sic="", more=""):
    """Read a saved annual report through the whole extraction, as a report does."""
    source = dict(id="sources/sec/annual.txt", kind="sec", form="10-K", accession="0000000001-26-000001",
                  url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/annual.htm", period="2025-12-31",
                  filed="2026-02-12")  # fmt: skip
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text(json.dumps([source]), encoding="utf-8")
    xml = page(lines, more=more)
    (tmp_path / source["id"]).write_text(html_to_text(xml), encoding="utf-8")
    structured.cache_path(tmp_path, source["url"]).write_text(xml, encoding="utf-8")
    segments = [dict(start="2025-01-01", end="2025-12-31", val=segment_total * 1e6, filed="2026-02-12", form="10-K",
                     accn="0000000001-26-000001")]  # fmt: skip
    feed = {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": segments}}}} if segment_total else {}
    facts = structured.cache_path(tmp_path, structured.COMPANY_FACTS.format(1))
    facts.write_text(json.dumps({"cik": 1, "facts": feed}), encoding="utf-8")
    assert structured.download(1, "Example", "2026-03-01", tmp_path, tmp_path, **({"sic": sic} if sic else {}))
    items = []
    structured.apply(tmp_path, items, False)
    profits = [item for item in items if item["metric"] == "operating_income"]
    return {item["period_end"][:4]: item for item in profits}, verify.load_sources(tmp_path)


def test_a_segment_total_in_the_feed_never_stands_for_the_companys_operating_profit(tmp_path, monkeypatch):
    """Disney tags the total of its segments. Its own statement, which includes head-office costs, gives far less."""
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")
    profits, sources = download(tmp_path, PLAIN, segment_total=330)
    assert {end: item["number"] / 1e6 for end, item in profits.items()} == {"2025": 250, "2024": 210}
    latest = profits["2025"]
    assert "the income statement prints no operating income line" in latest["text"]
    formula = "income before income taxes plus Interest expense, net less Equity in the income of investees"
    assert latest["derivation"]["formula"] == formula
    assert binding.authorities([latest], sources, COMPANY_1)[latest["id"]]["value"] == 250e6


def test_a_changed_amount_line_or_sign_no_longer_proves_the_worked_out_profit(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")
    profits, sources = download(tmp_path, PLAIN)
    item, proof = profits["2025"], profits["2025"]["derivation"]
    swapped = proof["formula"].replace("plus Interest", "less Interest")
    first = proof["figures"][0]
    not_pretax = {**first, "authority": {**first["authority"], "basis": "us-gaap:NetIncomeLoss"}}
    for change in (
        {"number": 260e6},
        {"derivation": {**proof, "formula": swapped}},
        {"derivation": {**proof, "formula": proof["formula"] + " less Other"}},
        {"derivation": {**proof, "figures": [not_pretax, *proof["figures"][1:]]}},
        {"derivation": {**proof, "figures": proof["figures"][:-1], "inputs": proof["inputs"][:-1]}},
    ):
        assert not binding.authorities([{**item, **change}], sources, COMPANY_1)
    source = sources[structured.SOURCE_ID]
    for leaf in proof["figures"]:  # each line must still stand in the saved source
        without = {**source, "content": source["content"].replace(leaf["authority"]["passage"], "")}
        assert not binding.authorities([item], {**sources, structured.SOURCE_ID: without}, COMPANY_1)


def test_an_amount_filed_only_for_segments_is_refused_when_the_statement_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")
    segment = """<context id="s"><identifier>1</identifier><segment><explicitMember
        dimension="us-gaap:StatementBusinessSegmentsAxis">x:East</explicitMember></segment>
        <startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></context>
        <nonFraction name="us-gaap:OperatingIncomeLoss" contextRef="s" unitRef="usd" scale="6">330</nonFraction>"""
    unreadable = [SALES, *COSTS, *BELOW, before_tax(245, 197)]
    for note, expected in ((segment, {}), ("", {"2025": 330e6})):
        folder = tmp_path / str(len(note))
        folder.mkdir()
        profits, _ = download(folder, unreadable, segment_total=330, more=note)
        assert {end: item["number"] for end, item in profits.items()} == expected


def test_a_lender_gets_no_worked_out_operating_profit(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")
    assert download(tmp_path, PLAIN, segment_total=330, sic="6311")[0] == {}
    assert read(PLAIN, lender=True) == {"printed": False, "rows": []}


@pytest.mark.parametrize("label", ["Operating income", "Income (loss) from operations", "Total operating profit"])
def test_a_printed_operating_profit_is_used_as_filed(label):
    lines = [SALES, *COSTS, (label, "x:OwnTag", 250, 210), *BELOW, before_tax(235, 197)]
    assert read(lines) == {"printed": True, "rows": []}


def test_a_statement_that_does_not_add_up_or_has_one_column_gives_no_figure():
    assert values(read(PLAIN)) == {"2025": 250, "2024": 210}
    assert read([SALES, *COSTS, *BELOW, before_tax(245, 197)]) is None  # a line is missing in one year
    assert read(PLAIN, years=(2025,), tax=(50,)) is None  # one column can add up by chance
    assert read([SALES, *COSTS, *BELOW, before_tax(235, 197)[:1] + ("x:Own",) + (235, 197), before_tax(1, 1)]) is None


def test_subtotals_are_not_counted_twice():
    gross = ("Gross margin", "GrossProfit", 400, 350)
    total = ("Total costs and expenses", "CostsAndExpenses", 750, 690)
    lines = [SALES, COSTS[0], gross, COSTS[1], total, *BELOW, before_tax(235, 197)]
    assert values(read(lines)) == {"2025": 250, "2024": 210}


def test_interest_printed_twice_as_a_cost_marks_a_lending_business():
    funding = ("Interest expense of financial products", "x:Funding", 40, 35)
    assert read([SALES, *COSTS, funding, *BELOW, before_tax(195, 162)]) == {"printed": False, "rows": []}


@pytest.mark.parametrize(("label", "cost"), [("Finance and interest income", -80), ("Service revenue", 0)])
def test_interest_paid_can_be_an_operating_cost_when_interest_is_earned_as_sales(tmp_path, monkeypatch, label, cost):
    """CNH and America's Car-Mart lend to customers, so what they pay for the money is a cost of those sales."""
    lines = [("Net sales", "x:Sales", 800, 720), (label, "x:Finance", 200, 180),
             ("Total revenues", "Revenues", 1000, 900), *COSTS, ("Interest expense", "InterestExpense", 80, 70),
             before_tax(170, 140)]  # fmt: skip
    assert values(read(lines)) == {"2025": 250, "2024": 210}
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")
    profits, sources = download(tmp_path, lines)
    assert binding.authorities([profits["2025"]], sources, COMPANY_1)
    assert operating_profit.unexplained(profits["2025"]) == cost * 1e6


def test_other_income_printed_inside_total_revenue_is_taken_out():
    """Chevron adds the income of its affiliates and its other income to sales before it prints total revenues."""
    lines = [("Sales and other operating revenues", "x:Sales", 950, 860), ("Income from equity affiliates", "x:Equity", 40, 30),
             ("Other income", "x:Other", 10, 10), ("Total revenues and other income", "Revenues", 1000, 900), *COSTS,
             BELOW[0], before_tax(220, 185)]  # fmt: skip
    assert values(read(lines)) == {"2025": 200, "2024": 170}


@pytest.mark.parametrize(
    ("label", "expected"),
    [("Gain on sale of businesses", {"2024": 210}),  # large in 2025: it may or may not be operating
     ("Gain on deconsolidation of a business", {"2025": 250, "2024": 210})],  # known not to be operating
)  # fmt: skip
def test_a_large_gain_that_may_be_operating_leaves_that_year_unsettled(label, expected):
    gain = (label, "x:Gain", 200, 0)
    assert values(read([SALES, *COSTS, gain, *BELOW, before_tax(435, 197)])) == expected


@pytest.mark.parametrize(
    ("label", "non_operating", "catch_all"),
    [("Other (income) expense, net", True, True), ("Other income (deductions) - net", True, True),
     ("Net non-operating income", True, False), ("Loss on extinguishment of debt", True, False),
     ("Mark-to-market pension and OPB benefit (expense)", True, False),
     ("Equity in earnings of unconsolidated affiliates", True, False),
     ("Other operating expenses", False, False), ("Other restaurant expenses", False, False),
     ("Other operations and maintenance", False, False), ("Other", False, False),
     ("Selling, general and administrative", False, False), ("Restructuring and other charges", False, False),
     ("Research and development", False, False), ("Impairment of goodwill", False, False)],
)  # fmt: skip
def test_only_lines_with_a_non_operating_name_are_left_out(label, non_operating, catch_all):
    assert bool(operating_profit._NON_OPERATING.search(label)) == non_operating
    assert bool(operating_profit._CATCH_ALL.search(label)) == catch_all


@pytest.mark.parametrize("label", ["Working interest expense", "Royalty interest costs", "Net income attributable to noncontrolling interest in subsidiaries"])  # fmt: skip
def test_an_ownership_interest_is_not_a_finance_cost(label):
    assert not operating_profit._INTEREST.search(label)


def worked_out(row, other, label="Other (income) expense, net"):
    """Turn a filed operating profit into one worked out by leaving `other` out of profit before tax."""
    figures = [
        {"id": "pretax", "authority": {**row["authority"], "passage": "Income before taxes | x", "value": 0}},
        {"id": "other", "authority": {**row["authority"], "passage": label + " | x", "value": other}},
    ]
    formula = f"{operating_profit.BASE} less {label}"
    return {**row, "derivation": {"formula": formula, "inputs": ["pretax", "other"], "figures": figures}}


@pytest.mark.parametrize("other", [-200, 200, -3])
def test_a_profitability_letter_that_rests_on_a_line_called_only_other_is_withheld(other):
    """Pfizer files litigation and impairments as "other": with them the margin and the letter are lower."""
    sales, profits = _years_of("revenue", [1000] * 3), _years_of("operating_income", [250] * 3)
    plain = factors(build(COMPANY, [*sales, *profits], []))["profitability"]
    row = factors(build(COMPANY, [*sales, *(worked_out(p, other) for p in profits)], []))["profitability"]
    if other == -200:
        assert row["grade"]["letter"] is None and "5.0%" in row["reason"] and "withholds the grade" in row["reason"]
    else:
        assert row["grade"] == plain["grade"] and row["value"] == plain["value"]
        assert any('called only "other"' in note for note in row["notes"])


def test_the_values_are_withheld_when_the_opening_profit_rests_on_a_line_called_only_other():
    sales, profit = annual("revenue", 1000, 2025), annual("operating_income", 200, 2025)
    start = scenario_model._start_general([sales, worked_out(profit, 20)], "2025-12-31", "2025-12-31")
    assert start["margin"] == 0.2
    for amount in (21, -21):
        with pytest.raises(ValueError, match="can hold operating costs equal 1[01]% of the profit"):
            scenario_model._start_general([sales, worked_out(profit, amount)], "2025-12-31", "2025-12-31")


def test_a_worked_out_trailing_year_needs_comparable_sales_for_the_same_periods():
    def rows(metric, values):
        shape = [("2025-01-01", "2025-12-31", "fiscal_year"), ("2026-01-01", "2026-09-30", "year_to_date"),
                 ("2025-01-01", "2025-09-30", "year_to_date")]  # fmt: skip
        [base] = _years_of(metric, [0])
        return [{**base, "id": metric + end, "value": value, "period_type": kind, "period_start": start, "period_end": end,
                 "authority": {**base["authority"], "start": start, "end": end, "value": value}}
                for (start, end, kind), value in zip(shape, values, strict=True)]  # fmt: skip

    sales, profits = rows("revenue", (100, 80, 70)), rows("operating_income", (20, 16, 14))
    assert len(trailing_parts(profits, "operating_income")) == 3
    derived = [worked_out(p, 1) for p in profits]
    assert trailing_parts(derived, "operating_income") == []
    assert len(trailing_parts([*derived, *sales], "operating_income")) == 3


def test_a_worked_out_profit_has_the_scope_of_the_sales_in_its_statement():
    """GE's sales leave out discontinued operations. Profit worked out from the same statement does too."""
    [sales], [profit] = _years_of("revenue", [100]), _years_of("operating_income", [20])
    sales = {**sales, "id": "sec_data.primary_sales", "scope": "continuing operations"}
    for row, scope in ((profit, None), (worked_out(profit, 0), "continuing operations")):
        rows = [{**r, "period_start": YEARS[-1][:4] + "-01-01"} for r in (sales, row)]
        _reconcile_sources(rows)
        assert rows[1].get("scope") == scope


@pytest.mark.parametrize("printed", [True, False, None])
def test_the_filing_reader_is_not_asked_for_an_operating_profit_that_is_not_printed(printed):
    rows = [dict(kind="fiscal_year", start="2025-01-01", end="2025-12-31", tag="Revenues", unit="USD", accession="1")]
    source = {"form": "10-K", "period": "2025-12-31", "accession": "1", "filed": "2026-02-01"}
    snapshot = {"rows": rows, "operating_profit_printed": printed}
    asked = {request["metric"] for request in _requests(source, {"cik": 1}, snapshot, ["2025-12-31"], True)}
    assert "revenue" in asked and ("operating_income" in asked) == (printed is not False)


def test_the_words_of_a_worked_out_profit_are_read_back_exactly():
    figures = [{"passage": "Income before taxes | x", "value": 5}, {"passage": "Interest | x", "value": 2}]
    read_back = operating_profit.lines_left_out
    assert read_back("income before income taxes plus Interest", figures) == [("Interest", -2)]
    assert read_back("income before income taxes less Interest", figures) == [("Interest", 2)]
    assert read_back("income before income taxes less Interest and more", figures) is None
    assert read_back("income before income taxes", figures) is None
    assert read_back("gross profit less Interest", figures) is None
    assert xbrl_facts.DERIVED in xbrl_facts.statement_concepts()
