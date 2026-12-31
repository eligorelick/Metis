from pathlib import Path
from typing import Any

import pytest

from metis_lite import binding, pipeline, report, sec, structured, xbrl_facts
from metis_lite.figures import cash_total, debt_total
from metis_lite.input_confidence import standard_balance

END = "2025-12-31"
FILED = "2026-02-06"
ACCESSION = "0000000001-26-000001"


def financials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, money="USD", tags=None, html=""):
    fact = dict(end=END, filed=FILED, accn=ACCESSION, form="10-K")
    facts: dict[str, Any] = {
        "us-gaap": {
            "Revenues": {"units": {money: [dict(fact, start="2025-01-01", val=1e9)]}},
            **{tag: {"units": {money: [dict(fact, val=val)]}} for tag, val in (tags or {}).items()},
        },
    }
    cache = tmp_path
    if html:
        import hashlib

        url = f"https://www.sec.gov/Archives/edgar/data/1/{ACCESSION.replace('-', '')}/annual.htm"
        cache = tmp_path / "cache/sec"
        cache.mkdir(parents=True)
        (cache / hashlib.sha256(url.encode()).hexdigest()[:32]).write_text(html, encoding="utf8")
        (tmp_path / "sources/sec").mkdir(parents=True)
        monkeypatch.setattr(pipeline, "ROOT", tmp_path)
        sec._write_index(
            tmp_path,
            [
                dict(
                    id="sources/sec/annual.txt",
                    url=url,
                    kind="sec",
                    form="10-K",
                    filed=FILED,
                    accession=ACCESSION,
                    period=END,
                )
            ],
        )
    raw = {"cik": 1, "facts": facts}
    monkeypatch.setattr(
        structured, "SecClient", lambda *a, **kw: type("Client", (), {"get_json": lambda self, url: raw})()
    )
    structured.download(1, "Example", FILED, tmp_path, cache)
    return pipeline.financial_figures(tmp_path, dict(cik=1, as_of=FILED), [], lambda _: None)


def test_defect_5_carrying_debt_and_marketable_cash_reconcile(tmp_path, monkeypatch):
    figs, _, _ = financials(
        tmp_path,
        monkeypatch,
        tags={
            "CashAndCashEquivalentsAtCarryingValue": 14_000_000,
            "ShortTermInvestments": 31_000_000,
            "LongTermInvestments": 8_000_000,
            "LongTermDebtNoncurrent": 9_000_000,
            "LongTermDebtCurrent": 0,
            "ShortTermBorrowings": 2_000_000,
        },
    )
    assert cash_total(figs)["value"] == 45_000_000
    assert debt_total(figs)["value"] == 11_000_000
    assert len(debt_total(figs)["ids"]) == 3


def test_defect_6_values_both_common_share_classes(tmp_path, monkeypatch):
    html = """<html xmlns:ix="urn:ix" xmlns:x="urn:x">
      <x:unit id="s"><x:measure>x:shares</x:measure></x:unit>
      <x:unit id="eps"><x:divide><x:unitNumerator><x:measure>x:USD</x:measure></x:unitNumerator>
        <x:unitDenominator><x:measure>x:shares</x:measure></x:unitDenominator></x:divide></x:unit>
      <x:context id="a"><x:entity><x:identifier>1</x:identifier><x:segment>
        <x:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonStockMember</x:explicitMember>
        </x:segment></x:entity><x:period><x:instant>2025-12-31</x:instant></x:period></x:context>
      <x:context id="b"><x:entity><x:identifier>1</x:identifier><x:segment>
        <x:explicitMember dimension="us-gaap:StatementClassOfStockAxis">ex:ClassBCommonStockMember</x:explicitMember>
        </x:segment></x:entity><x:period><x:instant>2025-12-31</x:instant></x:period></x:context>
      <ix:nonFraction contextRef="a" unitRef="s" name="us-gaap:CommonStockSharesOutstanding">100000000</ix:nonFraction>
      <ix:nonFraction contextRef="b" unitRef="s" name="us-gaap:CommonStockSharesOutstanding">5500000</ix:nonFraction>
      <x:context id="eps-a"><x:entity><x:identifier>1</x:identifier><x:segment>
        <x:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonStockMember</x:explicitMember>
        </x:segment></x:entity><x:period><x:startDate>2025-01-01</x:startDate><x:endDate>2025-12-31</x:endDate></x:period></x:context>
      <x:context id="eps-b"><x:entity><x:identifier>1</x:identifier><x:segment>
        <x:explicitMember dimension="us-gaap:StatementClassOfStockAxis">ex:ClassBCommonStockMember</x:explicitMember>
        </x:segment></x:entity><x:period><x:startDate>2025-01-01</x:startDate><x:endDate>2025-12-31</x:endDate></x:period></x:context>
      <ix:nonFraction contextRef="eps-a" unitRef="eps" name="us-gaap:EarningsPerShareDiluted">2.11</ix:nonFraction>
      <ix:nonFraction contextRef="eps-b" unitRef="eps" name="us-gaap:EarningsPerShareDiluted">2.11</ix:nonFraction>
    </html>"""
    figs, hist, _ = financials(
        tmp_path,
        monkeypatch,
        html=html,
        tags={
            "CashCashEquivalentsAndShortTermInvestments": 20_000_000,
            "LongTermDebt": 0,
            "PreferredStockValue": 0,
        },
    )
    shares = standard_balance(figs, "shares", END)
    assert shares["value"] == 105_500_000
    assert len(shares["ids"]) == 4
    table = report.figures_table(figs, [])
    assert "105.5 million shares" in table
    for fid in shares["ids"]:
        assert fid in table
    b_share = next(
        f
        for f in figs
        if f["metric"] == "common_shares_outstanding" and f.get("authority", {}).get("security_class") == "B"
    )
    atom = {**b_share["authority"], "period_type": b_share["period_type"]}
    phrase = binding.figure_phrase(atom, "Example")
    assert phrase == "Example Common shares outstanding (class B) for as of 2025-12-31 was 5.5 million shares"


def test_defect_7_foreign_reporting_currency_reaches_normal_inputs(tmp_path, monkeypatch):
    figs, hist, _ = financials(
        tmp_path,
        monkeypatch,
        money="TWD",
        tags={
            "CashCashEquivalentsAndShortTermInvestments": 20_000_000,
            "LongTermDebt": 0,
        },
    )
    revenue = next(f for f in figs if f["metric"] == "revenue")
    assert revenue["authority"] == {
        "cik": "1",
        "metric": "revenue",
        "basis": "us-gaap:Revenues",
        "start": "2025-01-01",
        "end": END,
        "filed": FILED,
        "accession": ACCESSION,
        "currency": "TWD",
        "unit": "TWD",
        "scale": "millions",
        "value": 1e9,
        "source": revenue["source"],
        "passage": revenue["passage"],
    }
    assert {k.unit for k in hist if k.id in ("cash_total", "debt_total")} == {"TWD"}
    assert pipeline.offered_method_limit({"reporting_currency": "TWD"})


def test_missing_and_conflicting_cash_components_withhold_the_bridge(tmp_path, monkeypatch):
    figs, hist, _ = financials(
        tmp_path,
        monkeypatch,
        tags={
            "CashAndCashEquivalentsAtCarryingValue": 20_000_000,
            "ShortTermInvestments": 0,
            "DebtSecuritiesCurrent": 7_000_000,
            "LongTermDebt": 0,
            "PreferredStockValue": 0,
        },
    )
    assert cash_total(figs) is None
    assert not any(c.id == "net_debt" for c in hist)
    assert standard_balance(figs, "cash", END) is None

    without_alternate = [f for f in figs if f["definition"] != "DebtSecuritiesCurrent"]
    assert cash_total(without_alternate)["value"] == 20_000_000
    assert cash_total([f for f in without_alternate if f["metric"] != "short_term_investments"]) is None


def test_structured_cutoff_and_expected_unit(tmp_path, monkeypatch):
    raw = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            dict(
                                start="2025-01-01",
                                end=END,
                                form="10-K",
                                filed=FILED,
                                accn=ACCESSION,
                                val=1e9,
                            )
                        ]
                    }
                },
                "ShortTermInvestments": {
                    "units": {
                        "shares": [dict(end=END, form="10-K", filed=FILED, accn=ACCESSION, val=10)],
                        "USD": [dict(end=END, form="10-Q", filed="2026-02-07", accn=ACCESSION, val=20)],
                    }
                },
                "LongTermDebt": {"units": {"USD": [dict(end=END, form="10-K", val=20, accn=ACCESSION)]}},
            }
        },
    }
    tags = {r["tag"] for r in xbrl_facts.extract(raw, FILED)["rows"]}
    assert tags == {"Revenues"}
    monkeypatch.setattr(
        structured, "SecClient", lambda *a, **kw: type("Client", (), {"get_json": lambda self, url: raw})()
    )
    with pytest.raises(ValueError, match="issuer"):
        structured.download(2, "Different issuer", FILED, tmp_path, tmp_path)


def test_reported_totals_reconcile_without_counting_parts_twice(tmp_path, monkeypatch):
    figs, _, _ = financials(
        tmp_path,
        monkeypatch,
        tags={
            "CashCashEquivalentsAndShortTermInvestments": 30_000_000,
            "CashAndCashEquivalentsAtCarryingValue": 20_000_000,
            "DebtSecuritiesCurrent": 10_000_000,
            "LongTermDebt": 6_000_000,
            "LongTermDebtNoncurrent": 5_000_000,
            "LongTermDebtCurrent": 1_000_000,
        },
    )
    assert cash_total(figs)["value"] == 30_000_000
    assert len(cash_total(figs)["ids"]) == 1
    assert debt_total(figs)["value"] == 6_000_000
    maturity = next(f for f in figs if f["metric"] == "current_debt")
    assert debt_total([*figs, {**maturity, "metric": "current_borrowings"}]) is None  # it can overlap the maturities


def test_explicit_zero_preferred_shares_carries_its_filing_input(tmp_path, monkeypatch):
    html = """<html xmlns:ix="urn:ix" xmlns:x="urn:x">
      <x:unit id="shares"><x:measure>x:shares</x:measure></x:unit>
      <x:context id="p"><x:entity><x:identifier>1</x:identifier></x:entity>
        <x:period><x:instant>2025-12-31</x:instant></x:period>
      </x:context>
      <ix:nonFraction contextRef="p" unitRef="shares" name="us-gaap:PreferredStockSharesOutstanding">0</ix:nonFraction>
    </html>"""
    figs, _, _ = financials(tmp_path, monkeypatch, html=html)
    preferred = next(f for f in figs if f["metric"] == "preferred_equity")
    derivation = preferred["derivation"]
    assert preferred["value"] == 0 and "authority" not in preferred
    (leaf,) = derivation["figures"]
    assert derivation["inputs"] == [leaf["id"]]
    assert leaf["authority"]["unit"] == "shares" and leaf["authority"]["value"] == 0
