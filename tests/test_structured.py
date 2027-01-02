"""The SEC's structured data: reading it, working out operating income, and setting the agents' figures against it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import binding, contexts, financial_history, pipeline, report, structured, verify, xbrl_facts
from metis_lite.figures import SCALES
from metis_lite.text import parse_number, passage_found
from tests.test_cash_flow import cash_cell, cash_statement


@pytest.fixture(autouse=True)
def sec_contact(monkeypatch):
    """The saved SEC files are read through the client, which asks for a contact even when it stays offline."""
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")


def fact(
    end: str, val: float, start: str = "", filed: str = "2026-02-06", form: str = "10-K", accn: str = ""
) -> dict[str, Any]:
    return {
        "end": end,
        "val": val,
        "filed": filed,
        "form": form,
        **({"start": start} if start else {}),
        **({"accn": accn} if accn else {}),
    }


def year(n: int, val: float, **more: Any) -> dict[str, Any]:
    return fact(f"{n}-12-31", val, f"{n}-01-01", **more)


def nine_months(n: int, val: float) -> dict[str, Any]:
    return fact(f"{n}-09-30", val, f"{n}-01-01", filed=f"{n}-10-22", form="10-Q")


def quarter(n: int, val: float) -> dict[str, Any]:
    return fact(f"{n}-09-30", val, f"{n}-07-01", filed=f"{n}-10-22", form="10-Q")


def facts(tags: dict[str, list[dict[str, Any]]], unit: str = "USD") -> dict[str, Any]:
    return {tag: {"units": {unit: rows}} for tag, rows in tags.items()}


M = 1_000_000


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
    items, _ = cash_statement(tmp_path, [], investing=purchases + licenses, notes=purchases + licenses + total)
    company = dict(cik=1, reporting_currency="USD", as_of="2026-03-01")
    same_date_claims.apply_report(tmp_path, tmp_path, company, items)
    sources = verify.load_sources(tmp_path)
    rows = [r for r in pipeline.own_figures(items) if r["metric"] == "capital_expenditures"]
    bound = binding.authorities(items, sources, company)
    assert rows and all(r["id"] in bound for r in rows)
    assert [r["value"] for r in scorecard_inputs.with_spending_totals(rows)] == expected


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


@pytest.mark.parametrize("form,restated,kept", [("10-Q", False, 34), ("10-Q", True, -1), ("10-K/A", False, -1)])
def test_a_full_year_in_a_quarterly_report_replaces_the_annual_reports_only_as_a_restatement(form, restated, kept):
    """McEwen's holds an affiliate's loss. Macy's corrects its own past years, with their earnings per share."""
    later = dict(filed="2026-05-06", form=form)
    profit = [year(2025, 34 * M, filed="2026-03-17"), year(2025, -1 * M, **later)]
    tags = facts({"NetIncomeLoss": profit, "Revenues": [year(2025, 200 * M, filed="2026-03-17")]})
    if restated:
        tags |= facts({"EarningsPerShareDiluted": [year(2025, -0.01, **later)]}, "USD/shares")
    data = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": tags}}, "2026-12-30")
    assert [r["val"] for r in data["rows"] if r["tag"] == "NetIncomeLoss"] == [kept * M]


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


def apply_facts(folder: Path, tags: dict[str, float], bank: bool = False) -> list[dict[str, Any]]:
    """The figures code takes from one filed year of these tags."""
    issuer_facts = {tag: [dict(year(2025, val), accn="0000000001-26-000001")] for tag, val in tags.items()}
    snapshot = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": facts(issuer_facts)}}, "2026-03-01")
    source = folder / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render("Example", snapshot, "2026-03-01"), encoding="utf-8")
    (folder / "structured.json").write_text(json.dumps(snapshot), encoding="utf-8")
    items: list[dict[str, Any]] = []
    structured.apply(folder, items, bank=bank)
    return items


@pytest.mark.parametrize("contract", [{}, {"RevenueFromContractWithCustomerExcludingAssessedTax": 41_304 * M}])
def test_a_lenders_revenue_is_its_total_net_of_interest_expense(tmp_path, contract):
    """American Express, SoFi and Interactive Brokers file fees from customers beside a larger total."""
    items = apply_facts(tmp_path, {"RevenuesNetOfInterestExpense": 72_229 * M, "NetIncomeLoss": 10 * M, **contract})
    assert [r["number"] for r in items if r["metric"] == "revenue"] == [72_229 * M]


DIVIDENDS = ("dividends_paid", "PaymentsOfDividendsCommonStock", "PaymentsOfDividends")
BUYBACKS = ("share_repurchases", "PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity")


@pytest.mark.parametrize("total_printed", [True, False])
@pytest.mark.parametrize("metric,common,total", [DIVIDENDS, BUYBACKS])
def test_payouts_are_the_amount_that_the_cash_flow_statement_prints(tmp_path, metric, common, total, total_printed):
    """TransDigm prints its total. Primerica's other tag holds what its subsidiaries paid to it, and is in a note."""
    from metis_lite import financial_factors, financial_history, pipeline, same_date_claims

    printed, noted = (total, common) if total_printed else (common, total)
    items, _ = cash_statement(tmp_path, [], investing=cash_cell("Paid to shareholders", printed, 136))
    aside = apply_facts(tmp_path / "facts", {"Revenues": 900 * M, noted: 272 * M, printed: 136 * M})
    items += [r for r in aside if r["metric"] == metric]
    company = dict(cik=1, reporting_currency="USD", as_of="2026-03-01")
    same_date_claims.apply_report(tmp_path, tmp_path, company, items)
    rows = pipeline.own_figures(items)
    assert financial_history._annual_series(rows)[metric]["2025-12-31"]["value"] == 136 * M
    facts = financial_factors.Facts(company, rows, ["2025-12-31"], {})
    assert facts.paid_out(metric, ["2025-12-31"]) == 136 * M


def test_a_banks_dividends_come_from_the_tag_for_common_shares(tmp_path):
    """Farmers National Banc files a second amount under the general tag. Its payout is measured on common profit."""
    filed = {"PaymentsOfDividends": 40 * M, "PaymentsOfDividendsCommonStock": 25 * M, "NetIncomeLoss": 60 * M}
    items = apply_facts(tmp_path, filed, bank=True)
    assert [r["number"] for r in items if r["metric"] == "dividends_paid"] == [25 * M]


def test_buybacks_are_read_under_the_tag_for_all_equity(tmp_path):
    """Sherwin-Williams files no other tag."""
    items = apply_facts(tmp_path, {"Revenues": 23_000 * M, "PaymentsForRepurchaseOfEquity": 1_656 * M})
    assert [r["number"] for r in items if r["metric"] == "share_repurchases"] == [1_656 * M]


@pytest.mark.parametrize(
    "caption,tag,own_line,expected",
    [
        ("Capital expenditures (including capitalized software)", "PaymentsToAcquireOtherProductiveAssets", False, 170),
        ("Property and equipment purchases", "PaymentsToAcquireMachineryAndEquipment", False, 170),
        ("Purchases of restaurant businesses", "PaymentsToAcquireOtherProductiveAssets", True, 900),  # McDonald's
        ("Capital spending", "PaymentsToAcquireOtherProductiveAssets", False, 170),
        ("Packaging machinery spending", "PaymentsToAcquireMachineryAndEquipment", False, None),  # one part of it
        ("Packaging machinery spending", "PaymentsToAcquireMachineryAndEquipment", True, 900 + 170),
        ("Capital maintenance expenditures", "PaymentsForCapitalImprovements", True, 900 + 170),  # Churchill Downs
        ("Total capital expenditures", "PaymentsToAcquireMachineryAndEquipment", True, 900),  # not added to its parts
        ("Capital expenditures (1)", "PaymentsForCapitalImprovements", False, 170),
        ("Payments for internal use software", "PaymentsForSoftware", True, 900 + 170),
        (
            "Additions to buildings, equipment and software",
            "xrx:PaymentsToAcquirePropertyPlantAndEquipmentAndSoftware",
            False,
            170,
        ),
        ("Capital expenditures (excluding vessels)", "PaymentsToAcquireOtherProductiveAssets", False, None),
    ],
)
def test_capital_spending_under_another_tag_is_known_by_its_printed_line(tmp_path, caption, tag, own_line, expected):
    """Verizon and Knight-Swift file no usual tag. The same tag holds an acquisition at McDonald's."""
    from metis_lite import pipeline, same_date_claims, scorecard_inputs

    usual = cash_cell("Capital expenditures", "PaymentsToAcquirePropertyPlantAndEquipment", 900) if own_line else ""
    items, _ = cash_statement(tmp_path, [], investing=usual + cash_cell(caption, tag, 170))
    company = dict(cik=1, reporting_currency="USD", as_of="2026-03-01")
    same_date_claims.apply_report(tmp_path, tmp_path, company, items)
    rows = [r for r in pipeline.own_figures(items) if r["metric"] == "capital_expenditures"]
    assert all(r["id"] in binding.authorities(items, verify.load_sources(tmp_path), company) for r in rows)
    totals = [r["value"] for r in scorecard_inputs.with_spending_totals(rows)]
    assert totals == ([expected * 1e6] if expected else [])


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
    filed = {"StockholdersEquity": equity, "Assets": equity, "Deposits": equity, "Revenues": revenue}
    data = {"cik": 1, "facts": {"us-gaap": facts(filed)}}
    structured.cache_path(tmp_path, structured.COMPANY_FACTS.format(1)).write_text(json.dumps(data))
    structured.download(1, "Example", "2026-03-01", tmp_path, tmp_path)
    items: list[dict[str, Any]] = []
    structured.apply(tmp_path, items, bank)
    # U.S. Bancorp's table left deposits and assets blank for every year before the last one.
    balances = {"total_assets": "Assets", "total_deposits": "Deposits"} if bank else {}
    for metric, tag in {"total_equity": "StockholdersEquity", **balances}.items():
        found = {it["period_end"]: it["definition"] for it in items if it["metric"] == metric}
        assert found == {f"{n}-12-31": tag for n in (2023, 2024, 2025)}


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


FOREIGN = {"cik": 1, "as_of": "2026-06-01", "annual_form": "20-F"}


def foreign_figures(run: Path, tags: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    snapshot = xbrl_facts.extract({"cik": 1, "facts": {"ifrs-full": facts(tags, "TWD")}}, FOREIGN["as_of"], "TWD")
    source = run / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render("Example", snapshot, FOREIGN["as_of"]), encoding="utf-8")
    (run / "structured.json").write_text(json.dumps(snapshot), encoding="utf-8")
    items: list[dict[str, Any]] = []
    structured.apply(run, items, bank=False)
    return items


def test_growth_is_measured_when_a_foreign_company_drops_one_of_its_two_revenue_tags(tmp_path):
    # TSMC tagged its revenue twice until its report for 2024 and once in the next, so its growth for 2025 stayed blank.
    def filed(n: int, val: float, last: int) -> dict[str, Any]:
        more = dict(filed=f"{last + 1}-04-16", form="20-F")
        return dict(year(n, val, **more), accn=f"0000000001-{last - 1999}-000001")

    both = [filed(2023, 80, 2024), filed(2024, 100, 2024)]
    tags = {
        "Revenue": both,
        "RevenueFromContractsWithCustomers": [*both, filed(2024, 100, 2025), filed(2025, 130, 2025)],
    }
    items = pipeline._assess_figures(tmp_path, FOREIGN, foreign_figures(tmp_path, tags))
    calcs = contexts.checked(financial_history.history(items, False), items, [])
    growth = {c.id: c.value for c in calcs if c.id.startswith("revenue_growth")}
    assert growth == {"revenue_growth_2024-12-31": 25.0, "revenue_growth_2025-12-31": pytest.approx(30)}


def test_a_foreign_companys_dividends_buybacks_and_share_based_pay_are_read(tmp_path):
    def filed(n: int, val: float) -> dict[str, Any]:
        return dict(year(n, val, filed="2026-04-16", form="20-F"), accn="0000000001-26-000001")

    owners = "DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities"
    tags = {
        "Revenue": [filed(2024, 900), filed(2025, 1000)],
        "DividendsPaidClassifiedAsFinancingActivities": [filed(2024, 30), filed(2025, 42)],
        owners: [filed(2025, 40)],  # the part of all dividends that went to the company's own shareholders
        "PaymentsToAcquireOrRedeemEntitysShares": [filed(2025, 15)],
        "AdjustmentsForSharebasedPayments": [filed(2025, 7)],
    }
    items = foreign_figures(tmp_path, tags)
    read = {(i["metric"], i["period_end"][:4]): i["value"] for i in items if i["metric"] != "revenue"}
    assert read == {
        ("dividends_paid", "2024"): "30",
        ("dividends_paid", "2025"): "40",
        ("share_repurchases", "2025"): "15",
        ("stock_based_compensation", "2025"): "7",
    }
    said = {i["period_end"][:4]: i["text"] for i in items if i["metric"] == "dividends_paid"}
    assert said["2024"].startswith(
        "Dividends paid (including any to minority owners of subsidiaries) for the fiscal year"
    )
    assert said["2025"].startswith("Dividends paid for the fiscal year")
    page = report.figures_table(pipeline.own_figures(items), [])
    assert "<th>Dividends paid (including any to minority owners of subsidiaries)" in page


def test_free_cash_flow_after_stock_pay_leaves_out_pay_settled_in_cash(tmp_path):
    # SAP's cash flow statement adds back all share-based pay and then takes off what it paid out in cash.
    def filed(val: float) -> dict[str, Any]:
        return dict(year(2025, val, filed="2026-02-26", form="20-F"), accn="0000000001-26-000001")

    settled = "ExpenseFrom{}settledSharebasedPaymentTransactionsInWhichGoodsOrServicesReceivedDidNotQualifyForRecognitionAsAssets"
    tags = {
        "Revenue": [filed(1000)],
        "CashFlowsFromUsedInOperatingActivities": [filed(300)],
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": [filed(50)],
        "AdjustmentsForSharebasedPayments": [filed(70)],
        settled.format("Equity"): [filed(40)],
        settled.format("Cash"): [filed(30)],
    }
    items = pipeline._assess_figures(tmp_path, FOREIGN, foreign_figures(tmp_path, tags))
    pay = next(i for i in items if i["metric"] == "stock_based_compensation")
    assert pay["text"].startswith("Stock-based compensation settled in shares for the fiscal year")
    calcs = {c.id: c.value for c in financial_history.history(items, False)}
    assert calcs["fcf_after_stock_pay_2025-12-31"] == 300 - 50 - 40
    for name in ("Equity", "Cash"):
        del tags[settled.format(name)]
    tags["AdjustmentsForSharebasedPayments"] = [filed(-5)]  # SK Telecom took back more of this cost than it added
    items = pipeline._assess_figures(tmp_path / "back", FOREIGN, foreign_figures(tmp_path / "back", tags))
    calcs = {c.id: c.value for c in financial_history.history(items, False)}
    assert calcs["fcf_after_stock_pay_2025-12-31"] == 300 - 50 + 5


def test_every_year_shown_has_its_balance_sheet_amounts(tmp_path):
    # Eli Lilly's and Amazon's oldest year stayed blank although the SEC feed holds the amounts.
    ends = [f"{n}-12-31" for n in range(2022, 2026)]
    filed = {"accn": "0000000001-26-000001"}
    tags = {"Revenues": [year(n, 1000 * M, **filed) for n in range(2022, 2026)]}
    for n, tag in enumerate(("Assets", "CashAndCashEquivalentsAtCarryingValue", "LongTermDebtNoncurrent"), 1):
        tags[tag] = [fact(end, n * 100 * M, **filed) for end in ends]
    # Alphabet's older debt includes finance leases, so it can't stand in one row with today's.
    tags["LongTermDebtNoncurrent"] = tags["LongTermDebtNoncurrent"][1:]
    tags["LongTermDebtAndCapitalLeaseObligations"] = [fact(ends[0], 900 * M, **filed)]
    snapshot = xbrl_facts.extract({"cik": 1, "facts": {"us-gaap": facts(tags)}}, "2026-03-01")
    source = tmp_path / xbrl_facts.SOURCE_ID
    source.parent.mkdir(parents=True)
    source.write_text(structured.render("Example", snapshot, "2026-03-01"), encoding="utf-8")
    (tmp_path / "structured.json").write_text(json.dumps(snapshot), encoding="utf-8")
    items: list[dict[str, Any]] = []
    structured.apply(tmp_path, items, bank=False)
    for metric, shown in (("total_assets", ends), ("cash_and_equivalents", ends), ("long_term_debt", ends[1:])):
        assert sorted(i["period_end"] for i in items if i["metric"] == metric) == shown


def test_bank_valuation_can_use_declared_common_dividends_without_mixing_preferred(tmp_path):
    # BAC 2025 statement of changes in equity, 0000070858-26-000157.
    filed = {
        "NetIncomeLoss": 30_509 * M,
        "PaymentsOfOrdinaryDividends": 9_563 * M,
        "DividendsCommonStockCash": 8_083 * M,
        "DividendsPreferredStockCash": 1_445 * M,
    }
    claims = apply_facts(tmp_path, filed, bank=True)
    declared = [r for r in claims if r["metric"] == "common_cash_dividends_declared"]
    assert [r["number"] for r in declared] == [8083 * M]
    assert declared[0]["authority"]["basis"] == "us-gaap:DividendsCommonStockCash"
