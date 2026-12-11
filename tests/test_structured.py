"""The SEC's structured data: reading it, working out operating income, and setting the agents' figures against it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import structured, xbrl_facts
from metis_lite.figures import SCALES
from metis_lite.text import parse_number, passage_found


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


def scaled_fixture_value(value: str, scale: str) -> float:
    amount = parse_number(value)
    assert amount is not None
    return amount * SCALES[scale]


def figure(metric: str, period_type: str, end: str, value: str, scale: str = "millions", **more: Any) -> dict[str, Any]:
    return {"id": f"financials.{metric}_{period_type}_{end}", "agent": "financials", "type": "figure", "metric": metric,
            "period_type": period_type, "period_end": end, "value": value, "scale": scale, "company": "",
            "number": scaled_fixture_value(value, scale), "status": "kept", **more}  # fmt: skip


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


def period(**tags: float) -> dict[str, dict[str, Any]]:
    return {tag: {"val": val} for tag, val in tags.items()}


def test_operating_income_is_worked_out_from_the_filed_operating_lines_without_an_expense_total() -> None:
    # Eagle Materials, fiscal 2026: no operating income line and no total of operating expenses.
    def rows(**changed: float) -> list[dict[str, Any]]:
        tags = {"GrossProfit": 652_543e3, "IncomeLossFromEquityMethodInvestments": 19_989e3,
                "GeneralAndAdministrativeExpense": 89_182e3, "OtherNonoperatingIncomeExpense": 5_108e3,
                "InterestExpense": 46_482e3, "InvestmentIncomeInterest": 6_156e3,  # the statement line is net
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": 541_976e3,
                **changed}  # fmt: skip
        return [{"tag": t, "start": "2025-04-01", "end": "2026-03-31", "days": 364, "kind": "fiscal_year", "val": v,
                 "unit": "USD"} for t, v in tags.items()]  # fmt: skip

    [found] = xbrl_facts._operating_income(rows())
    assert found["val"] == 583_350e3 and found["tag"] == xbrl_facts.DERIVED
    assert found["formula"] == "gross profit plus equity-method income less general and administrative expense"
    assert found["formula"] in found["line"] and "583,350 | US dollars, in thousands" in found["line"]
    # An operating line the method does not name breaks the reconciliation, so nothing is worked out.
    assert xbrl_facts._operating_income(rows(GeneralAndAdministrativeExpense=80_000e3)) == []
    # Equity income reported after income taxes is not part of pretax operating income.
    pretax_before_equity = 541_976e3 - 19_989e3
    assert xbrl_facts._operating_income(rows(
        IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=pretax_before_equity
    )) == []  # fmt: skip


def test_operating_income_is_worked_out_only_when_it_reconciles() -> None:
    def rows(sga: float, other: float) -> list[dict[str, Any]]:
        tags = {"GrossProfit": 19_911 * M, "OperatingExpenses": sga,
                "InterestIncomeExpenseNonoperatingNet": 50 * M, "InvestmentIncomeInterest": 278 * M,
                "OtherNonoperatingIncomeExpense": other,
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": 3_900 * M}  # fmt: skip
        return [{"tag": t, "start": "2025-06-01", "end": "2026-05-31", "days": 364, "kind": "fiscal_year", "val": v,
                 "unit": "USD"} for t, v in tags.items()]  # fmt: skip

    found = xbrl_facts._operating_income(rows(16_114 * M, 53 * M))
    assert [r["val"] for r in found] == [3_797 * M] and found[0]["tag"] == xbrl_facts.DERIVED
    assert "gross profit less operating expenses" in found[0]["line"]
    assert "3,797 | US dollars, in millions" in found[0]["line"]
    assert xbrl_facts._operating_income(rows(16_000 * M, 53 * M)) == []  # an operating line is missing: no guess
    filed = [*rows(16_114 * M, 53 * M), {"tag": "OperatingIncomeLoss", "start": "2025-06-01", "end": "2026-05-31",
                                         "days": 364, "kind": "fiscal_year", "val": 1.0, "unit": "USD"}]  # fmt: skip
    assert xbrl_facts._operating_income(filed) == []  # the company files its own
    assert xbrl_facts._below_operating(period(NonoperatingIncomeExpense=7.0))[:2] == [7.0, -7.0]
    assert xbrl_facts._below_operating(period(InvestmentIncomeInterest=5.0, InterestExpense=8.0)) == [-3.0, -8.0]
    assert xbrl_facts._below_operating(period()) == [0.0]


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
