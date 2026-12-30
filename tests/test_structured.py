"""The SEC's structured data: reading it, working out operating income, and setting the agents' figures against it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import binding, scenario_drivers, structured, verify, xbrl_facts
from metis_lite.figures import SCALES
from metis_lite.text import parse_number, passage_found


@pytest.fixture(autouse=True)
def sec_contact(monkeypatch):
    """The saved SEC files are read through the client, which asks for a contact even when it stays offline."""
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")


def fact(end: str, val: float, start: str = "", filed: str = "2026-02-06", form: str = "10-K") -> dict[str, Any]:
    return {"end": end, "val": val, "filed": filed, "form": form, **({"start": start} if start else {})}


def year(n: int, val: float, **more: Any) -> dict[str, Any]:
    return fact(f"{n}-12-31", val, f"{n}-01-01", **more)


def nine_months(n: int, val: float) -> dict[str, Any]:
    return fact(f"{n}-09-30", val, f"{n}-01-01", filed=f"{n}-10-22", form="10-Q")


def quarter(n: int, val: float) -> dict[str, Any]:
    return fact(f"{n}-09-30", val, f"{n}-07-01", filed=f"{n}-10-22", form="10-Q")


def facts(tags: dict[str, list[dict[str, Any]]], unit: str = "USD") -> dict[str, Any]:
    return {tag: {"units": {unit: rows}} for tag, rows in tags.items()}


M = 1_000_000


def cash_statement(tmp_path, lines, *, notes="", changes="", investing="", year=2025):
    """Run a saved inline annual statement through extraction, filing validation and citation binding."""
    end = f"{year}-12-31"
    accession = "0000000001-26-000001"
    source = dict(
        id="sources/sec/annual.txt",
        kind="sec",
        form="10-K",
        accession=accession,
        url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/annual.htm",
        period=end,
        filed="2026-02-12",
    )
    contexts = "".join(
        f'<context id="y{n}"><identifier>1</identifier><startDate>{n}-01-01</startDate>'
        f"<endDate>{n}-12-31</endDate></context>"
        for n in (year, year - 1)
    )
    xml = f"""<html>{contexts}<unit id="usd"><measure>USD</measure></unit>
    {cash_cell("Sales", "Revenues", 15629)}
    <table>{lines}
    <tr><td>Changes in assets and liabilities:</td></tr>{changes}
    {cash_cell("Net cash provided by operating activities", "NetCashProvidedByUsedInOperatingActivities", 2695)}
    {investing}
    {cash_cell("Net cash used in investing activities", "NetCashProvidedByUsedInInvestingActivities", 1243)}
    </table><table>{notes}</table></html>"""
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text(json.dumps([source]), encoding="utf-8")
    from metis_lite.text import html_to_text

    (tmp_path / source["id"]).write_text(html_to_text(xml), encoding="utf-8")
    structured.cache_path(tmp_path, source["url"]).write_text(xml, encoding="utf-8")
    structured.cache_path(tmp_path, structured.COMPANY_FACTS.format(1)).write_text('{"cik": 1, "facts": {}}')
    assert structured.download(1, "Example", "2026-03-01", tmp_path, tmp_path)
    items = []
    structured.apply(tmp_path, items, False)
    return items, verify.load_sources(tmp_path)


def cash_cell(label, tag, value, year=2025, *, outflow=False):
    tag = tag if ":" in tag else f"us-gaap:{tag}"
    sign = 'sign="-"' if value < 0 else ""
    fact = f'<nonFraction name="{tag}" contextRef="y{year}" unitRef="usd" scale="6" decimals="-6" {sign}>{abs(value)}</nonFraction>'
    return f"<tr><td>{label}</td><td>{'(' + fact + ')' if outflow else fact}</td></tr>"


@pytest.mark.parametrize("case", ["split", "reported", "other-year", "note-only", "ambiguous", "zero-conflict", "zero"])
def test_depreciation_and_amortization_require_one_cash_flow_column(tmp_path, case):
    depreciation = cash_cell("Depreciation", "Depreciation", 1237)
    amortization = cash_cell(
        "Amortization",
        "AmortizationOfIntangibleAssets",
        0 if case == "zero" else 110,
        2024 if case == "other-year" else 2025,
    )
    lines = depreciation + ("" if case == "note-only" else amortization)
    if case == "reported":
        lines += cash_cell("Depreciation and amortization", "DepreciationAndAmortization", 1350)
    if case in ("ambiguous", "zero-conflict"):
        lines += cash_cell("Other amortization", "AmortizationOfIntangibleAssets", 30 if case == "ambiguous" else 0)
    items, sources = cash_statement(tmp_path, lines, notes=amortization if case == "note-only" else "")
    company = {"cik": 1, "as_of": "2026-03-01"}
    amounts = [f for f in items if f["metric"] == "depreciation_amortization"]
    valid = binding.authorities(amounts, sources, company)
    expected = {"split": [1347e6], "reported": [1350e6], "other-year": [1237e6], "zero": [1237e6]}
    assert [a["value"] for a in valid.values()] == expected.get(case, [])
    if case == "split":
        [total] = amounts
        leaves = total["derivation"]["figures"]
        assert [leaf["authority"]["value"] for leaf in leaves] == [1237e6, 110e6]
        assert not binding.authorities([{**total, "number": 1350e6}], sources, company)
        for leaf in leaves:
            leaf["authority"]["column"] = "other"
        assert not binding.authorities(amounts, sources, company)
        for leaf in leaves:
            leaf["authority"]["column"] = "y2025"
        leaves[1]["authority"]["accession"] = "0000000001-25-000002"
        assert not binding.authorities(amounts, sources, company)


@pytest.mark.parametrize(
    "caption,amount,expected",
    [
        ("Total capital expenditures", 220, [220e6]),
        ("Segment capital expenditures", 220, [198e6]),
        ("Total capital expenditures", 110, []),  # Smaller than the equipment line.
    ],
)
def test_explicit_total_in_a_separate_filed_table_takes_precedence_once(tmp_path, caption, amount, expected):
    from metis_lite import pipeline, same_date_claims, scorecard_inputs

    purchases = cash_cell("Equipment", "PaymentsToAcquirePropertyPlantAndEquipment", 198)
    licenses = cash_cell("Investments in licenses", "PaymentsToAcquireIntangibleAssets", 22)
    total = cash_cell(caption, "PaymentsToAcquireProductiveAssets", amount)
    items, _ = cash_statement(tmp_path, "", investing=purchases + licenses, notes=purchases + licenses + total)
    company = dict(cik=1, reporting_currency="USD", as_of="2026-03-01")
    same_date_claims.apply_report(tmp_path, tmp_path, company, items)
    sources = verify.load_sources(tmp_path)
    rows = [r for r in pipeline.own_figures(items) if r["metric"] == "capital_expenditures"]
    bound = binding.authorities(items, sources, company)
    assert rows and all(r["id"] in bound for r in rows)
    assert [r["value"] for r in scorecard_inputs.with_spending_totals(rows)] == expected


@pytest.mark.parametrize(
    "case,expected",
    [
        ("separate", [4121e6]),
        ("already-included", [3514e6]),
        ("unverified", []),
        ("different-period", []),
        ("incomplete", []),
    ],
)
def test_amortization_requires_a_filed_exclusion_to_add_it_to_a_combined_line(tmp_path, case, expected):
    caption = "Depreciation and amortization"
    if case != "already-included":
        caption += ", excluding amortization of intangible assets"
    expense = cash_cell(caption, "DepreciationDepletionAndAmortization", 3514)
    amortization = cash_cell(
        "Intangible asset amortization",
        "AmortizationOfIntangibleAssets",
        607,
        2024 if case == "different-period" else 2025,
    )
    note = cash_cell("Expense in operating costs", "DepreciationAndAmortization", 3273)
    if case == "unverified":
        note += amortization
    elif case != "incomplete":
        expense += amortization
    items, sources = cash_statement(tmp_path, expense, notes=note)
    amounts = [f for f in items if f["metric"] == "depreciation_amortization"]
    valid = binding.authorities(amounts, sources, {"cik": 1, "as_of": "2026-03-01"})
    assert [r["value"] for r in valid.values()] == expected
    if case == "separate":
        leaf = amounts[0]["derivation"]["figures"][0]["authority"]
        assert caption.lower() in leaf["passage"].lower()
        leaf["passage"] = leaf["passage"].replace(", excluding amortization of intangible assets", "")
        assert not binding.authorities(amounts, sources, {"cik": 1, "as_of": "2026-03-01"})


def test_old_depreciation_alone_cannot_supersede_a_newer_two_line_total():
    new = dict(year(2024, 90), accn="0000000001-26-000001", cash_flow=1, column="c")
    old = dict(year(2024, 85, filed="2025-02-06"), accn="0000000001-25-000001")
    data = {
        "cik": 1,
        "facts": {
            "us-gaap": facts(
                {
                    "Revenues": [dict(new, val=900)],
                    "Depreciation": [old, new],
                    "AmortizationOfIntangibleAssets": [dict(new, val=20)],
                }
            )
        },
    }
    rows = structured._Rows(xbrl_facts.extract(data, "2026-03-01"))
    tags = [*xbrl_facts.TAGS["depreciation_amortization"], xbrl_facts.DA_SUM]
    total = rows.one(tags, "fiscal_year", "2024-12-31")
    assert total["val"] == 110
    assert total["row_id"] not in {r["row_id"] for r in total["derivation_rows"]}


def test_custom_working_capital_tags_require_identified_cash_flow_rows():
    common = dict(kind="fiscal_year", start="2025-01-01", end="2025-12-31", days=364, accession="a", unit="USD")
    custom = dict(common, tag="example:IncreaseDecreaseInAdvances", val=3)
    assert not structured._Rows({"rows": [custom]}).changes("operating_capital_change", common)
    printed = [("advances", [5]), ("other", [5]), ("cash from operating activities", [20])]
    assert not structured._changes(printed, 20, [("advances", 5), ("advances", 5)])


@pytest.mark.parametrize("ending", ["operations", "operating activities"])
def test_working_capital_stops_before_continuing_and_discontinued_cash_subtotals(ending):
    statement = [
        ("receivables", [-153, 67]),
        ("accounts payable", [-4, -8]),
        (f"net cash provided by continuing {ending}", [2009, 2414]),
        (f"net cash used in discontinued {ending}", [-50, 0]),
        ("net cash provided by operating activities", [1959, 2414]),
    ]
    changes = structured._changes(statement, 1959 * M, [("receivables", -153 * M)])
    assert changes == [-153 * M, -4 * M]
    assert structured._changes(statement, 2414 * M) == [-8 * M, 67 * M]
    statement.insert(2, ("unidentified change", [37, 26]))
    assert 37 * M in structured._changes(statement, 1959 * M)


@pytest.mark.parametrize("where", ["above", "other-label"])
def test_a_residual_must_be_the_printed_other_row_in_the_changes_section(tmp_path, where):
    residual = "OtherOperatingActivitiesCashFlowStatement"
    prior = cash_cell("Other", residual, 4) if where == "above" else ""
    lines = cash_cell("Receivables", "IncreaseDecreaseInAccountsReceivable", 749, outflow=True)
    lines += cash_cell("Other" if prior else "Lease recovery", "example:Unknown" if prior else residual, 4)
    items, _ = cash_statement(tmp_path, prior, changes=lines)
    assert not any(r["metric"] == "operating_capital_change" for r in items)


@pytest.mark.parametrize(
    "basis", ["example:IncreaseDecreaseInRefundLiability", "other:IncreaseDecreaseInDepositsAndIncentives"]
)
@pytest.mark.parametrize("sign", [1, -1])
def test_statement_changes_match_the_printed_effect_and_exclude_note_disclosures(tmp_path, basis, sign):
    changes = (
        cash_cell("Receivables", "IncreaseDecreaseInAccountsReceivable", 749, outflow=True)
        + cash_cell("Customer liabilities", basis, 268 * sign, outflow=sign < 0)
        + cash_cell("Accounts payable", "IncreaseDecreaseInAccountsPayable", 584)
    )
    note = cash_cell("Contract liability", "IncreaseDecreaseInContractWithCustomerLiability", 142)
    items, sources = cash_statement(tmp_path, "", changes=changes, notes=note)
    rows = [r for r in items if r["metric"] == "operating_capital_change"]
    bound = binding.authorities(rows, sources, {"cik": 1, "as_of": "2026-03-01"})
    assert len(rows) == len(bound) == 3
    assert {r["components"] for r in rows} == {3}
    assert basis in {a["basis"] for a in bound.values()}
    assert sum(scenario_drivers._capital_effect({"authority": a, "value": a["value"]}) for a in bound.values()) == (
        103e6 if sign > 0 else -433e6
    )


def test_a_companys_own_line_takes_the_direction_its_statement_prints(tmp_path):
    # Kroger's own prepaid tag files an increase of 166 that the statement prints as (166), a use of cash, while its
    # own liability line of 20 is printed as 20, a source. Net capital used is 166 - 20 + 30 = 176.
    changes = (
        cash_cell("Prepaid and other current assets", "example:IncreaseDecreaseInPrepaidAssets", 166, outflow=True)
        + cash_cell("Accrued incentives", "example:IncreaseDecreaseInAccruedIncentives", 20)
        + cash_cell("Inventories", "IncreaseDecreaseInInventories", 30, outflow=True)
    )
    items, sources = cash_statement(tmp_path, "", changes=changes)
    rows = [r for r in items if r["metric"] == "operating_capital_change"]
    bound = binding.authorities(rows, sources, {"cik": 1, "as_of": "2026-03-01"})
    assert len(bound) == 3
    effects = [scenario_drivers._capital_effect({**r, "value": bound[r["id"]]["value"]}) for r in rows]
    assert -sum(effects) == 176e6


@pytest.mark.parametrize(
    "tag", ["OperatingLeaseRightOfUseAssetAmortizationExpense", "CapitalizedContractCostAmortization"]
)
def test_a_payment_already_charged_to_profit_is_no_new_capital(tmp_path, tag):
    """Operating profit already bears the year's lease or commission cost, so only a payment above it is new capital."""
    changes = (cash_cell("Lease and contract payments", "IncreaseDecreaseInOtherOperatingAssets", 500, outflow=True)
               + cash_cell("Inventories", "IncreaseDecreaseInInventories", 30, outflow=True))  # fmt: skip
    cost = cash_cell("Cost already charged", tag, 480)
    for folder, lines, notes, expected in (("statement", cost, "", 50e6), ("note", "", cost, 530e6)):
        (tmp_path / folder).mkdir()
        items, sources = cash_statement(tmp_path / folder, lines, changes=changes, notes=notes)
        rows = [r for r in items if r["metric"] == "operating_capital_change"]
        bound = binding.authorities(rows, sources, {"cik": 1, "as_of": "2026-03-01"})
        assert len(bound) == len(rows) == rows[0]["components"]
        effects = [scenario_drivers._capital_effect({**r, "value": bound[r["id"]]["value"]}) for r in rows]
        assert -sum(effects) == expected


@pytest.mark.parametrize(
    ("beside", "tag", "note", "offset"),
    [
        ("Lease payments", "OperatingLeaseCost", "", 0),
        ("Lease payments", "CapitalizedContractCostAmortization", "", 480e6),  # a commission is paid elsewhere
        ("Impairment of leases", "OperatingLeaseCost", "", 480e6),
        ("Impairment of leases", "OperatingLeaseCost", "(1) Lease payments that follow a change in an index.", 480e6),
        ("Impairment of leases", "OperatingLeaseCost", "Item 9. Changes in and disagreements with accountants", 480e6),
    ],
)
def test_a_lease_payment_printed_beside_its_cost_leaves_nothing_to_offset(tmp_path, beside, tag, note, offset):
    """Yellow and Goodyear print the payment above the changes, so no change holds it. A note says nothing of that."""
    lines = (cash_cell("Cost already charged", tag, 480)
             + cash_cell(beside, "x:OperatingAndFinanceLeasePayments", 495, outflow=True))  # fmt: skip
    changes = cash_cell("Inventories", "IncreaseDecreaseInInventories", 530, outflow=True)
    notes = cash_cell("Total lease payments", "LesseeOperatingLeaseLiabilityPaymentsDue", 900)
    items, sources = cash_statement(tmp_path, lines, changes=changes, notes=notes + f"<tr><td>{note}</td></tr>")
    rows = [r for r in items if r["metric"] == "operating_capital_change"]
    bound = binding.authorities(rows, sources, {"cik": 1, "as_of": "2026-03-01"})
    effects = [scenario_drivers._capital_effect({**r, "value": bound[r["id"]]["value"]}) for r in rows]
    assert -sum(effects) == 530e6 - offset
    label = "Cash flow line used to work out the change in operating capital"  # true of a change and of a cost
    assert {r["text"].partition(" for the fiscal year")[0] for r in rows} == {label}
    told = [binding.figure_phrase({**bound[r["id"]], "period_type": r["period_type"]}, "Example") for r in rows]
    assert {text.partition(" for fiscal year")[0] for text in told} == {f"Example {label}"}


@pytest.mark.parametrize("case", ["standard-wrong-sign", "unknown", "note-only", "missing-tag"])
def test_an_extension_cannot_fill_an_unverified_cash_flow_line(tmp_path, case):
    first = cash_cell("Receivables", "IncreaseDecreaseInAccountsReceivable", 749, outflow=True)
    tags = {"unknown": "example:DisposalProceeds", "standard-wrong-sign": "IncreaseDecreaseInAccountsPayable"}
    tag = tags.get(case, "example:IncreaseDecreaseInAdvances")
    extra = cash_cell("Advances", tag, 268, outflow=case == "standard-wrong-sign")
    changes = first + ("<tr><td>Advances</td><td>268</td></tr>" if case in {"note-only", "missing-tag"} else extra)
    items, _ = cash_statement(tmp_path, "", changes=changes, notes=extra if case == "note-only" else "")
    assert not any(r["metric"] == "operating_capital_change" for r in items)


@pytest.mark.parametrize("statement,proxy", [("10-K", "DEFR14A"), ("10-Q/A", "DEF 14A")])
def test_financial_statements_control_signed_earnings(statement: str, proxy: str) -> None:
    from metis_lite.xbrl_facts import extract

    annual = year(2025, -82 * M, form=statement)
    compensation = year(2025, -82_000, form=proxy, filed="2026-04-15")
    data = {"facts": {"us-gaap": facts({"NetIncomeLoss": [annual, compensation]})}}
    data["facts"]["us-gaap"].update(facts({"Revenues": [year(2025, 500 * M)]}))
    extracted = extract(data, "2026-05-01", "USD")
    assert [(r["form"], r["val"]) for r in extracted["rows"] if r["tag"] == "NetIncomeLoss"] == [(statement, -82 * M)]
    assert not extracted["scorecard_revisions"]


COMPANY = {"entityName": "Example Co", "facts": {"us-gaap": {
    **facts({
        "Revenues": [year(2024, 1000 * M), year(2025, 1200 * M), year(2025, 1100 * M, filed="2025-06-01"),
                     nine_months(2025, 880 * M), nine_months(2026, 960 * M), quarter(2026, 330 * M)],
        "OperatingIncomeLoss": [year(2025, 300 * M), nine_months(2025, 210 * M), nine_months(2026, 250 * M)],
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": [year(2025, 280 * M)],
        "IncomeTaxExpenseBenefit": [year(2025, 70 * M)],
        "NetIncomeLoss": [year(2024, 180 * M), year(2025, 210 * M), nine_months(2025, 150 * M),
                          nine_months(2026, 170 * M)],
        "PaymentsToAcquirePropertyPlantAndEquipment": [year(2025, 90 * M)],
        "DepreciationDepletionAndAmortization": [year(2025, 60 * M)],
        "InterestExpense": [year(2025, 20 * M)],
        "StockholdersEquity": [fact("2025-12-31", 900 * M), fact("2026-09-30", 950 * M, filed="2026-10-22", form="10-Q")],
        "CashAndCashEquivalentsAtCarryingValue": [fact("2026-09-30", 400 * M, filed="2026-10-22", form="10-Q")],
        "ShortTermInvestments": [fact("2026-09-30", 50 * M, filed="2026-10-22", form="10-Q")],
        "LongTermDebtNoncurrent": [fact("2026-09-30", 300 * M, filed="2026-10-22", form="10-Q")],
        "LongTermDebtCurrent": [fact("2026-09-30", 25_500_000, filed="2026-10-22", form="10-Q")],
    }),
    **facts({"EarningsPerShareDiluted": [year(2025, 2.1)]}, "USD/shares"),
    **facts({"WeightedAverageNumberOfDilutedSharesOutstanding": [year(2025, 100_250_000), quarter(2026, 99 * M)]}, "shares"),
}}}  # fmt: skip


class FakeSec:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def get_json(self, url: str) -> dict[str, Any]:
        return COMPANY


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(structured, "SecClient", FakeSec)
    (tmp_path / "sources" / "sec").mkdir(parents=True)
    (tmp_path / "sources" / "sec_index.json").write_text("[]", encoding="utf-8")
    assert structured.download(1, "Example Co", "2026-11-17", tmp_path, tmp_path / "cache", log=lambda m: None) > 0
    return tmp_path


def test_compact_exclusion_filters_company_facts_before_selection(run, monkeypatch):
    from metis_lite import pipeline

    entry = dict(year(2025, 80 * M), accn="0000000001-26-000007")
    feed = {"cik": 1, "facts": {"us-gaap": facts({"Revenues": [entry]})}}
    monkeypatch.setattr(FakeSec, "get_json", lambda *_: feed)
    company = dict(cik=1, name="Example Co", as_of="2026-11-17", ticker="EXM", history=True)
    assert structured.download(1, company["name"], company["as_of"], run, run / "cache") > 0
    pipeline._write(run / "company.json", dict(company, excluded_accessions=["000000000126000007"]))
    resumed = pipeline._prepare_filings("EXM", run, run / "cache", "2026-11-18", lambda _: None)
    assert not resumed["structured"]
    assert not (run / xbrl_facts.ROWS_FILE).exists()


def test_an_unfinished_report_of_an_earlier_version_keeps_no_answers_about_the_earlier_figures(run, monkeypatch):
    """The readers' questions rest on the filed rows. Rows read again need the questions asked again."""
    from metis_lite import pipeline, reader, reader_provider, run_settings

    policy = run_settings.reader_default()
    packets = [dict(source_id="annual", sections=["Text"], requests=[dict(id=name)]) for name in ("same", "changed")]
    keys = [reader_provider._Batch(packet, policy).key for packet in packets]
    company = dict(
        cik=1, name="Example Co", as_of="2026-11-17", ticker="EXM", sic="3711", history=True, structured=True
    )

    def freeze(asked):
        """Plan the reading, as a report does before the readers start, and seal an answer for each question."""
        monkeypatch.setattr(reader, "_inputs", lambda *_: ({}, {}, asked))
        (run / reader.reader_inventory.DIRECTORY).mkdir(exist_ok=True)
        reader.prepare(run, company, [], run / "cache", policy)

    freeze(packets)
    for key in keys:
        run_settings.write(run / ".paired-reader" / key / "reader.json", {}, immutable=True)
    run_settings.write(run / reader.DECISIONS, {}, immutable=True)
    pipeline._write(run / "company.json", company)
    prepared = pipeline._prepare_filings("EXM", run, run / "cache", "2026-11-18", lambda _: None)
    assert prepared["structured"] and prepared["statement_method"] == structured.METHOD
    assert not (run / reader.QUESTIONS).exists() and not (run / reader.DECISIONS).exists()
    freeze(packets[:1])
    assert [path.name for path in (run / ".paired-reader").iterdir()] == keys[:1]  # paid for, and still an answer
    pipeline._prepare_filings("EXM", run, run / "cache", "2026-11-18", lambda _: None)
    assert (run / reader.QUESTIONS).exists()  # a report of this version keeps its plan

    industries = []

    def refused(*args, sic, **kwargs):
        industries.append(sic)
        raise OSError("The SEC did not answer.")

    monkeypatch.setattr(structured, "download", refused)
    pipeline._write(run / "company.json", company)
    with pytest.raises(RuntimeError, match="Run the report again to resume"):  # it had the figures before
        pipeline._prepare_filings("EXM", run, run / "cache", "2026-11-18", lambda _: None)
    assert industries == ["3711"]  # a lender is known by its industry
    assert not (run / xbrl_facts.ROWS_FILE).exists()  # rows read by the earlier version are not graded by this one
    assert [path.name for path in (run / ".paired-reader").iterdir()] == keys[:1]
    assert "statement_method" not in json.loads((run / "company.json").read_bytes())  # so the next try reads them
    pipeline._write(run / "company.json", {**company, "structured": False})
    pipeline._prepare_filings("EXM", run, run / "cache", "2026-11-18", lambda _: None)  # it never had them


def test_a_plan_file_held_by_another_program_does_not_strand_the_report(run, monkeypatch):
    """A plan without the rows it rests on can never be resumed, so the rows go last."""
    from metis_lite import reader

    plan, unlink = run / reader.QUESTIONS, Path.unlink
    plan.write_text("{}", encoding="utf-8")

    def held(path, *args, **kwargs):
        if path == plan:
            raise PermissionError("The file is open in another program.")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    with pytest.raises(PermissionError):
        reader.start_over(run)
    assert plan.exists() and (run / xbrl_facts.ROWS_FILE).exists()


def test_empty_structured_refresh_removes_the_stale_source_reference(run, monkeypatch):
    monkeypatch.setattr(FakeSec, "get_json", lambda *_: {"cik": 1, "facts": {}})
    index = run / "sources/sec_index.json"
    retained = {"id": "sources/sec/annual.txt", "kind": "sec"}
    index.write_text(json.dumps([retained, *json.loads(index.read_bytes())]), encoding="utf8")
    assert structured.download(1, "Example Co", "2026-11-17", run, run / "cache") == 0
    assert json.loads(index.read_bytes()) == [retained]
    assert not (run / xbrl_facts.SOURCE_ID).exists()
    assert not (run / xbrl_facts.ROWS_FILE).exists()


@pytest.mark.parametrize("error", [OSError, PermissionError])
def test_interrupted_refresh_leaves_the_existing_statement_intact(run, monkeypatch, error):
    source = run / xbrl_facts.SOURCE_ID
    original = source.read_bytes()
    replace = Path.replace

    def interrupted(path, target):
        if target == source:
            raise error("File unavailable")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", interrupted)
    before = set(source.parent.iterdir())
    with pytest.raises(error, match="File unavailable"):
        structured.download(1, "Updated name", "2026-11-17", run, run / "cache")
    assert source.read_bytes() == original
    assert set(source.parent.iterdir()) == before


@pytest.mark.parametrize("newline", [b"\r\n", b"\n"])
def test_unchanged_excerpts_keep_the_original_review_fingerprint(tmp_path, newline):
    from metis_lite import filing_inputs

    source = {"id": "sources/sec/reconciled.txt", "kind": "sec"}
    path = tmp_path / source["id"]
    path.parent.mkdir(parents=True)
    original = newline.join([b"Sales | 50", b"Expenses | 20", b""])
    path.write_bytes(original)
    filing_inputs.save_excerpt(tmp_path, source, "Sales | 50\nExpenses | 20\n")
    assert path.read_bytes() == original
    filing_inputs.save_excerpt(tmp_path, source, "Sales | 51\nExpenses | 20\n")
    assert path.read_bytes() == original.replace(b"50", b"51")


def scaled_fixture_value(value: str, scale: str) -> float:
    amount = parse_number(value)
    assert amount is not None
    return amount * SCALES[scale]


def figure(metric: str, period_type: str, end: str, value: str, scale: str = "millions", **more: Any) -> dict[str, Any]:
    return {"id": f"financials.{metric}_{period_type}_{end}", "agent": "financials", "type": "figure", "metric": metric,
            "period_type": period_type, "period_end": end, "value": value, "scale": scale, "company": "",
            "number": scaled_fixture_value(value, scale), "status": "kept", **more}  # fmt: skip


def test_direct_lease_components_bind_as_filed_facts_and_cannot_be_swapped():
    company = dict(cik=1, as_of="2026-02-12")
    data = {
        "cik": 1,
        "facts": {
            "us-gaap": facts(
                {
                    "Revenues": [year(2025, 9000 * M)],
                    "FinanceLeaseLiabilityCurrent": [dict(fact("2025-12-31", 84 * M), accn="0000000001-26-000001")],
                    "FinanceLeaseLiabilityNoncurrent": [
                        dict(fact("2025-12-31", 1148 * M), accn="0000000001-26-000001")
                    ],
                }
            )
        },
    }
    saved = xbrl_facts.extract(data, company["as_of"])
    text = structured.render("Example", saved, company["as_of"])
    sources = {structured.SOURCE_ID: dict(kind="sec", structured=True, content=text, cik="1")}
    claims = [
        structured._filled_figure(metric, "balance_sheet_date", row, "USD", set(text.splitlines()))
        for metric, row in zip(("finance_lease_current", "finance_lease_noncurrent"), saved["rows"][1:], strict=True)
    ]
    bound = binding.authorities(claims, sources, company)
    assert [a["value"] for a in bound.values()] == [84e6, 1148e6]
    current = claims[0]
    current["metric"] = current["authority"]["metric"] = "finance_lease_noncurrent"
    assert not binding.authorities([current], sources, company)


def test_values_are_written_as_a_filing_writes_them() -> None:
    assert xbrl_facts.value_text(24_510_000_000, "USD") == ("24,510", "millions")
    assert xbrl_facts.value_text(-648_557_000, "USD") == ("(648,557)", "thousands")
    assert xbrl_facts.value_text(1234, "USD") == ("1,234", "units")
    assert xbrl_facts.value_text(11.98, "USD/shares") == ("11.98", "units")
    assert xbrl_facts.value_text(595_900_000, "shares") == ("595,900", "thousands")
    assert xbrl_facts.value_text(0, "USD") == ("0", "units")
    for val, unit in ((24_510_000_000, "USD"), (-648_557_000, "USD"), (11.98, "USD/shares")):
        text, scale = xbrl_facts.value_text(val, unit)
        assert scaled_fixture_value(text, scale) == pytest.approx(val)  # read back as the same number


def test_extract_keeps_each_period_once_from_the_latest_filing() -> None:
    data = xbrl_facts.extract(COMPANY, "2026-11-17")
    assert data["fiscal_years"] == ["2024-12-31", "2025-12-31"]
    assert (data["interim_end"], data["prior_interim_end"]) == ("2026-09-30", "2025-09-30")
    revenue_2025 = [r for r in data["rows"] if r["tag"] == "Revenues" and r["end"] == "2025-12-31"]
    assert [r["val"] for r in revenue_2025] == [1200 * M]  # the later filing's value, not the earlier one
    assert revenue_2025[0]["line"] == ("Revenue | us-gaap:Revenues | fiscal year ended 2025-12-31 (2025-01-01 to "
                                       "2025-12-31) | 1,200 | US dollars, in millions | 10-K filed 2026-02-06")  # fmt: skip
    earlier = xbrl_facts.extract(COMPANY, "2026-03-01")  # as the SEC's data stood on an earlier report date
    assert earlier["interim_end"] is None and not [r for r in earlier["rows"] if r["end"] == "2026-09-30"]


def test_a_transition_report_supplies_its_stub_period_balance_sheet() -> None:
    # A 10-KT after a fiscal year change is the annual report Métis reads, so its statements must count too.
    kt = {"filed": "2024-09-10", "form": "10-KT"}
    tags = {
        "Revenues": [year(2023, 1000, filed="2024-02-20"), fact("2024-06-30", 520, "2024-01-01", **kt)],
        "CashAndCashEquivalentsAtCarryingValue": [
            fact("2023-12-31", 50, filed="2024-02-20"),
            fact("2024-06-30", 80, **kt),
        ],
    }
    data = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": facts(tags)}}, "2024-10-01")
    assert data["interim_end"] == "2024-06-30"
    assert {(r["tag"], r["end"]) for r in data["rows"] if r["form"] == "10-KT"} == {
        ("Revenues", "2024-06-30"),
        ("CashAndCashEquivalentsAtCarryingValue", "2024-06-30"),
    }


def test_extract_keeps_the_statement_figure_when_a_note_repeats_it_rounded() -> None:
    def cell(n: int, millions: float, decimals: str, accn: str = "0000000001-26-000001", **more: Any) -> dict[str, Any]:
        return dict(year(n, millions * M, **more), accn=accn, decimals=decimals)

    # A note's "$19.1 billion" carries the same tag and period as the statement's 19,087 million.
    earlier = {"accn": "0000000001-25-000001", "filed": "2025-02-07"}
    taxes = [cell(2024, 9265, "-6", **earlier), cell(2024, 9300, "-8", **earlier), cell(2024, 9265, "-6"),
             cell(2024, 9300, "-8"), cell(2025, 19_087, "-6"), cell(2025, 19_100, "-8")]  # fmt: skip
    paid = [cell(2025, 8295, "-6"), cell(2025, 8195, "-8")]  # further apart than rounding allows: still a conflict
    data = {"facts": {"us-gaap": facts({"IncomeTaxExpenseBenefit": taxes, "IncomeTaxesPaidNet": paid,
                                        "Revenues": [year(2024, 500 * M), year(2025, 600 * M)]})}}  # fmt: skip
    extracted = xbrl_facts.extract(data, "2026-11-17", "USD")
    kept = {tag: sorted(r["val"] for r in extracted["rows"] if r["tag"] == tag) for tag in data["facts"]["us-gaap"]}
    assert kept["IncomeTaxExpenseBenefit"] == [9265 * M, 19_087 * M]
    assert kept["IncomeTaxesPaidNet"] == [8195 * M, 8295 * M]
    assert not extracted["scorecard_revisions"]  # a rounded copy is not a restatement


def test_filed_history_supplies_new_revenue_to_calculations_and_valuation(tmp_path):
    from metis_lite import financial_history, pipeline, report, scenario_drivers

    old = dict(year(2025, 100), accn="0000000001-26-000001")
    new = dict(old, filed="2026-03-01", val=102, accn="0000000001-26-000002")
    issuer = {"cik": 1, "as_of": new["filed"]}
    snapshot = xbrl_facts.extract(
        {
            "cik": 1,
            "facts": {
                "us-gaap": facts(
                    {
                        "Revenues": [new, old],
                        "OperatingIncomeLoss": [dict(old, val=51)],
                    }
                )
            },
        },
        issuer["as_of"],
    )
    source = tmp_path / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render("Example", snapshot, issuer["as_of"]), encoding="utf-8")
    (tmp_path / "structured.json").write_text(json.dumps(snapshot), encoding="utf-8")
    items = []
    structured.apply(tmp_path, items, bank=False)
    assessed = pipeline._assess_figures(tmp_path, issuer, items)
    current = [r for r in scenario_drivers.eligible(assessed, issuer) if r["metric"] == "revenue"]
    assert [(r["value"], r["confidence"]) for r in current] == [(102, "Standard")]
    assert old["accn"] in current[0]["confidence_reason"] and new["accn"] in current[0]["confidence_reason"]
    calcs = financial_history.history(list(reversed(assessed)), False)
    assert any(c.value == 50 and current[0]["id"] in c.inputs for c in calcs)
    table = report.figures_table(assessed, [])
    assert "<summary>Restated history</summary>" in table and old["accn"] in table and new["accn"] in table


@pytest.mark.parametrize("restated", [True, False])
def test_trailing_revenue_is_withheld_when_a_later_quarter_recasts_last_years_interim(tmp_path, restated):
    from metis_lite import financial_history, pipeline

    def q1(n: int, val: float, filed: str, accn: str) -> dict[str, Any]:
        return dict(fact(f"{n}-03-31", val, f"{n}-01-01", filed=filed, form="10-Q"), accn=accn)

    annual = dict(year(2024, 1000, filed="2025-02-20"), accn="0000000001-25-000010")
    rows = [
        dict(year(2023, 900, filed="2025-02-20"), accn=annual["accn"]),
        annual,
        q1(2024, 250 if restated else 180, "2024-05-01", "0000000001-24-000020"),
        q1(2024, 180, "2025-05-01", "0000000001-25-000020"),
    ]
    rows.append(q1(2025, 200, "2025-05-01", "0000000001-25-000020"))
    issuer = {"cik": 1, "as_of": "2025-06-01"}
    snapshot = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": facts({"Revenues": rows})}}, issuer["as_of"])
    source = tmp_path / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render("Example", snapshot, issuer["as_of"]), encoding="utf-8")
    (tmp_path / "structured.json").write_text(json.dumps(snapshot), encoding="utf-8")
    items: list[dict[str, Any]] = []
    structured.apply(tmp_path, items, bank=False)
    assessed = pipeline._assess_figures(tmp_path, issuer, items)
    # The 10-K's year holds the old Q1 of 250, the comparative now 180: adding them would mix two bases.
    trailing = [c.value for c in financial_history.history(assessed, False) if c.id == "ttm_revenue"]
    assert trailing == ([] if restated else [1020.0])


def test_saved_source_holds_every_row_code_may_cite(run: Path) -> None:
    text = (run / xbrl_facts.SOURCE_ID).read_text(encoding="utf-8")
    index = json.loads((run / "sources" / "sec_index.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in index] == [xbrl_facts.SOURCE_ID] and index[0]["structured"] and index[0]["kind"] == "sec"
    rows = json.loads((run / xbrl_facts.ROWS_FILE).read_text(encoding="utf-8"))["rows"]
    assert rows and all(passage_found(r["line"], text) for r in rows)
    assert xbrl_facts.HEADER in text and "Example Co" in text.splitlines()[0]


@pytest.mark.parametrize("pure", [True, False])
def test_noncurrent_debt_can_use_the_combined_line_when_no_separate_amount_is_filed(tmp_path, pure):
    end = "2025-12-31"
    source = dict(accn="0000000001-26-000001")
    debt = "LongTermDebtAndCapitalLeaseObligations"
    tags = {
        "Revenues": [dict(year(2025, 10_000 * M), **source)],
        debt: [dict(fact(end, 7630 * M), **source)],
        debt + "Current": [dict(fact(end, 795 * M), **source)],
    }
    if pure:
        tags["LongTermDebtNoncurrent"] = [dict(fact(end, 6482 * M), **source)]
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text("[]", encoding="utf8")
    data = {"cik": 1, "facts": {"us-gaap": facts(tags)}}
    structured.cache_path(tmp_path, structured.COMPANY_FACTS.format(1)).write_text(json.dumps(data))
    structured.download(1, "Example", "2026-03-01", tmp_path, tmp_path)
    items = []
    structured.apply(tmp_path, items, False)
    valid = binding.authorities(items, verify.load_sources(tmp_path), {"cik": 1, "as_of": "2026-03-01"})
    [row] = [a for a in valid.values() if a["metric"] == "long_term_debt"]
    assert (row["value"], row["basis"]) == (
        (6482e6, "us-gaap:LongTermDebtNoncurrent") if pure else (7630e6, "us-gaap:" + debt)
    )


def test_primary_figures_come_from_filed_rows(run: Path) -> None:
    items = [
        figure("revenue", "fiscal_year", "2025-12-31", "1,200"),
        figure("revenue", "fiscal_year", "2024-12-31", "1,000"),
        figure("net_income", "fiscal_year", "2025-12-31", "(215)"),  # not what the company filed
        figure("income_tax_expense", "fiscal_year", "2025-12-31", "(70)"),  # printed in brackets: the same amount
        figure("gross_profit", "fiscal_year", "2025-12-31", "500"),  # the company files no such line
        figure("operating_income", "fiscal_year", "2025-12-31", "300", status="dropped"),
        figure("revenue", "fiscal_year", "2025-12-31", "9", company="RVL", id="rivals.f1"),  # not this company's
        {"id": "business.c1", "agent": "business", "type": "claim", "status": "kept", "text": "x"},
    ]  # fmt: skip
    out = structured.apply(run, items, bank=False)
    by = {it["id"]: it for it in items}
    assert all(it.get("incompatible") for it in items[:6])
    assert "structured" not in items[6]  # the rival's figure was not looked at
    text = (run / xbrl_facts.SOURCE_ID).read_text(encoding="utf-8")
    added = {it["id"].split(".", 1)[1]: it for it in items if it.get("agent") == xbrl_facts.AGENT}
    assert out["filled"] == len(added)
    for it in added.values():  # each rests on its line of the saved source, word for word
        assert it["status"] == "kept" and it["checker"] == xbrl_facts.CHECKER and passage_found(it["passage"], text)
        assert scaled_fixture_value(it["value"], it["scale"]) == pytest.approx(abs(it["number"]))
    assert added["operating_income_fiscal_year_2025-12-31"]["number"] == 300 * M  # the agent's own was dropped
    assert "authority" not in by["financials.revenue_fiscal_year_2025-12-31"]
    assert added["revenue_fiscal_year_2025-12-31"]["number"] == 1200 * M
    assert added["capital_expenditures_fiscal_year_2025-12-31"]["number"] == 90 * M
    assert added["revenue_year_to_date_2026-09-30"]["number"] == 960 * M  # the nine months, not the quarter
    assert added["revenue_year_to_date_2025-09-30"]["number"] == 880 * M
    assert added["operating_income_year_to_date_2026-09-30"]["number"] == 250 * M  # the line its fiscal year came from
    assert added["net_income_year_to_date_2026-09-30"]["number"] == 170 * M  # from the verified filed series
    assert added["diluted_shares_quarter_2026-09-30"]["number"] == 99 * M
    assert added["diluted_eps_fiscal_year_2025-12-31"]["text"] == (
        "Diluted earnings per share for the fiscal year ended 2025-12-31 was 2.1 per share.")  # fmt: skip
    assert added["revenue_year_to_date_2026-09-30"]["text"] == (
        "Revenue for the period from 2026-01-01 to 2026-09-30 was 960 million US dollars.")  # fmt: skip
    assert {"total_equity_balance_sheet_date_2026-09-30", "cash_and_equivalents_balance_sheet_date_2026-09-30",
            "short_term_investments_balance_sheet_date_2026-09-30", "long_term_debt_balance_sheet_date_2026-09-30",
            "current_debt_balance_sheet_date_2026-09-30", "interest_expense_fiscal_year_2025-12-31"} <= set(added)  # fmt: skip
    again = structured.apply(run, items, bank=False)  # a second pass over the same list adds nothing twice
    assert again["filled"] == 0 and len(items) == 8 + out["filled"]


@pytest.mark.parametrize("bank", [False, True])
def test_filed_equity_is_read_at_every_fiscal_year_end(tmp_path, bank):
    # December 2026: the filed equity of earlier years was used for banks only. Elsewhere those years had the filing
    # readers' figure, whose name differs from the tag, so growth in equity was refused as a changed definition.
    source = {"accn": "0001-26-001", "filed": "2026-02-01"}
    equity = [dict(fact(f"{n}-12-31", 100 * n * M), **source) for n in (2023, 2024, 2025)]
    revenue = [dict(year(n, 10_000 * M), **source) for n in (2023, 2024, 2025)]
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text("[]", encoding="utf8")
    data = {"cik": 1, "facts": {"us-gaap": facts({"StockholdersEquity": equity, "Revenues": revenue})}}
    structured.cache_path(tmp_path, structured.COMPANY_FACTS.format(1)).write_text(json.dumps(data))
    structured.download(1, "Example", "2026-03-01", tmp_path, tmp_path)
    items: list[dict[str, Any]] = []
    structured.apply(tmp_path, items, bank)
    found = {it["period_end"]: it["definition"] for it in items if it["metric"] == "total_equity"}
    assert found == {f"{n}-12-31": "StockholdersEquity" for n in (2023, 2024, 2025)}


def test_untrusted_debt_quote_cannot_override_filed_borrowings(run: Path) -> None:
    confirmed = [figure("current_debt", "balance_sheet_date", "2026-09-30", "25,500", "thousands")]
    structured.apply(run, confirmed, bank=False)
    assert "sec_data.long_term_debt_balance_sheet_date_2026-09-30" in {it["id"] for it in confirmed}
    total = [figure("long_term_debt", "balance_sheet_date", "2026-09-30", "325.5")]  # both lines in one figure
    structured.apply(run, total, bank=False)
    ids = {it["id"] for it in total}
    assert total[0]["incompatible"]
    assert "sec_data.long_term_debt_balance_sheet_date_2026-09-30" in ids
    assert "sec_data.cash_and_equivalents_balance_sheet_date_2026-09-30" in ids  # the other pair is untouched


def test_no_structured_data_changes_nothing(tmp_path: Path) -> None:
    items = [figure("revenue", "fiscal_year", "2025-12-31", "1,200")]
    assert structured.apply(tmp_path, items, bank=False) == {} and len(items) == 1 and "structured" not in items[0]
    assert xbrl_facts.extract({"facts": {}}, "2026-11-17")["rows"] == []


def test_adobe_quarter_cannot_replace_nine_months_ending_on_same_day(run: Path) -> None:
    from metis_lite import figures as filing_figures
    from metis_lite import pipeline

    items = [figure("revenue", "year_to_date", "2026-09-30", "330", period_start="2026-01-01")]
    structured.apply(run, items, False)
    assert items[0]["incompatible"]
    replacement = filing_figures.trailing(pipeline.own_figures(items), "revenue")
    assert replacement and replacement["value"] == (1200 + 960 - 880) * M
