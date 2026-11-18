"""The SEC's structured data: reading it, working out operating income, and setting the agents' figures against it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from metis_lite import structured
from metis_lite.calc import figure_value
from metis_lite.text import passage_found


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


def figure(metric: str, period_type: str, end: str, value: str, scale: str = "millions", **more: Any) -> dict[str, Any]:
    return {"id": f"financials.{metric}_{period_type}_{end}", "agent": "financials", "type": "figure", "metric": metric,
            "period_type": period_type, "period_end": end, "value": value, "scale": scale, "company": "",
            "number": figure_value(value, scale), "status": "kept", **more}  # fmt: skip


def test_values_are_written_as_a_filing_writes_them() -> None:
    assert structured.value_text(24_510_000_000, "USD") == ("24,510", "millions")
    assert structured.value_text(-648_557_000, "USD") == ("(648,557)", "thousands")
    assert structured.value_text(1234, "USD") == ("1,234", "units")
    assert structured.value_text(11.98, "USD/shares") == ("11.98", "units")
    assert structured.value_text(595_900_000, "shares") == ("595,900", "thousands")
    assert structured.value_text(0, "USD") == ("0", "units")
    for val, unit in ((24_510_000_000, "USD"), (-648_557_000, "USD"), (11.98, "USD/shares")):
        text, scale = structured.value_text(val, unit)
        assert figure_value(text, scale) == pytest.approx(val)  # read back as the same number


def test_extract_keeps_each_period_once_from_the_latest_filing() -> None:
    data = structured.extract(COMPANY, "2026-11-17")
    assert data["fiscal_years"] == ["2024-12-31", "2025-12-31"]
    assert (data["interim_end"], data["prior_interim_end"]) == ("2026-09-30", "2025-09-30")
    revenue_2025 = [r for r in data["rows"] if r["tag"] == "Revenues" and r["end"] == "2025-12-31"]
    assert [r["val"] for r in revenue_2025] == [1200 * M]  # the later filing's value, not the earlier one
    assert revenue_2025[0]["line"] == ("Revenue | us-gaap:Revenues | fiscal year ended 2025-12-31 (2025-01-01 to "
                                       "2025-12-31) | 1,200 | US dollars, in millions | 10-K filed 2026-02-06")  # fmt: skip
    earlier = structured.extract(COMPANY, "2026-03-01")  # as the SEC's data stood on an earlier report date
    assert earlier["interim_end"] is None and not [r for r in earlier["rows"] if r["end"] == "2026-09-30"]


def test_saved_source_holds_every_row_code_may_cite(run: Path) -> None:
    text = (run / structured.SOURCE_ID).read_text(encoding="utf-8")
    index = json.loads((run / "sources" / "sec_index.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in index] == [structured.SOURCE_ID] and index[0]["structured"] and index[0]["kind"] == "sec"
    rows = json.loads((run / structured.ROWS_FILE).read_text(encoding="utf-8"))["rows"]
    assert rows and all(passage_found(r["line"], text) for r in rows)
    assert structured.HEADER in text and "Example Co" in text.splitlines()[0]


def test_agent_figures_are_confirmed_and_missing_ones_filled(run: Path) -> None:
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
    assert (out["checked"], out["confirmed"]) == (5, 2)
    assert by["financials.revenue_fiscal_year_2025-12-31"]["structured"] == {"status": "confirmed", "tag": "Revenues"}
    assert by["financials.income_tax_expense_fiscal_year_2025-12-31"]["structured"]["status"] == "opposite_sign"
    assert by["financials.gross_profit_fiscal_year_2025-12-31"]["structured"] == {"status": "not found"}
    assert len(out["differs"]) == 1 and "Net income" in out["differs"][0] and "(215)" in out["differs"][0]
    assert "structured" not in items[6]  # the rival's figure was not looked at
    text = (run / structured.SOURCE_ID).read_text(encoding="utf-8")
    added = {it["id"].split(".", 1)[1]: it for it in items if it.get("agent") == structured.AGENT}
    assert out["filled"] == len(added)
    for it in added.values():  # each rests on its line of the saved source, word for word
        assert it["status"] == "kept" and it["checker"] == structured.CHECKER and passage_found(it["passage"], text)
        assert figure_value(it["value"], it["scale"]) == pytest.approx(abs(it["number"]))
    assert added["operating_income_fiscal_year_2025-12-31"]["number"] == 300 * M  # the agent's own was dropped
    assert "revenue_fiscal_year_2025-12-31" not in added  # the agent's kept figure stands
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


def test_a_balance_sheet_line_is_added_only_beside_a_confirmed_one(run: Path) -> None:
    confirmed = [figure("current_debt", "balance_sheet_date", "2026-09-30", "25,500", "thousands")]
    structured.apply(run, confirmed, bank=False)
    assert "sec_data.long_term_debt_balance_sheet_date_2026-09-30" in {it["id"] for it in confirmed}
    total = [figure("long_term_debt", "balance_sheet_date", "2026-09-30", "325.5")]  # both lines in one figure
    structured.apply(run, total, bank=False)
    ids = {it["id"] for it in total}
    assert total[0]["structured"]["status"] == "differs"
    assert not [i for i in ids if "debt" in i and i.startswith("sec_data.")]  # nothing is added to a possible total
    assert "sec_data.cash_and_equivalents_balance_sheet_date_2026-09-30" in ids  # the other pair is untouched


def period(**tags: float) -> dict[str, dict[str, Any]]:
    return {tag: {"val": val} for tag, val in tags.items()}


def test_operating_income_is_worked_out_only_when_it_reconciles() -> None:
    def rows(sga: float, other: float) -> list[dict[str, Any]]:
        tags = {"GrossProfit": 19_911 * M, "SellingGeneralAndAdministrativeExpense": sga,
                "InterestIncomeExpenseNonoperatingNet": 50 * M, "InvestmentIncomeInterest": 278 * M,
                "OtherNonoperatingIncomeExpense": other,
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": 3_900 * M}  # fmt: skip
        return [{"tag": t, "start": "2025-06-01", "end": "2026-05-31", "days": 364, "kind": "fiscal_year", "val": v,
                 "unit": "USD"} for t, v in tags.items()]  # fmt: skip

    found = structured._operating_income(rows(16_114 * M, 53 * M))
    assert [r["val"] for r in found] == [3_797 * M] and found[0]["tag"] == structured.DERIVED
    assert "gross profit less selling, general and administrative expense" in found[0]["line"]
    assert "3,797 | US dollars, in millions" in found[0]["line"]
    assert structured._operating_income(rows(16_000 * M, 53 * M)) == []  # an operating line is missing: no guess
    filed = [*rows(16_114 * M, 53 * M), {"tag": "OperatingIncomeLoss", "start": "2025-06-01", "end": "2026-05-31",
                                         "days": 364, "kind": "fiscal_year", "val": 1.0, "unit": "USD"}]  # fmt: skip
    assert structured._operating_income(filed) == []  # the company files its own
    assert structured._below_operating(period(NonoperatingIncomeExpense=7.0))[:2] == [7.0, -7.0]
    assert structured._below_operating(period(InvestmentIncomeInterest=5.0, InterestExpense=8.0)) == [-3.0]
    assert structured._below_operating(period()) == [0.0]


def test_no_structured_data_changes_nothing(tmp_path: Path) -> None:
    items = [figure("revenue", "fiscal_year", "2025-12-31", "1,200")]
    assert structured.apply(tmp_path, items, bank=False) == {} and len(items) == 1 and "structured" not in items[0]
    assert structured.extract({"facts": {}}, "2026-11-17")["rows"] == []


def test_adobe_quarter_cannot_replace_nine_months_ending_on_same_day(run: Path) -> None:
    from metis_lite import calc, pipeline

    items = [figure("revenue", "year_to_date", "2026-09-30", "330", period_start="2026-01-01")]
    counts = structured.apply(run, items, False)
    assert counts["confirmed"] == 0 and items[0]["incompatible"]
    replacement = calc.trailing(pipeline.own_figures(items), "revenue")
    assert replacement and replacement["value"] == (1200 + 960 - 880) * M
