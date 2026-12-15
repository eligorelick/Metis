from tools.accuracy import observations


def balance_fact(metric, value, *, tag=None, context="", end="2026-06-30", unit="USD"):
    basis = tag or metric
    return dict(
        id=metric,
        metric=metric,
        period_type="balance_sheet_date",
        period_start="",
        period_end=end,
        value=value,
        definition=basis,
        unit=unit,
        currency=unit,
        issuer="17",
        context=context,
        authority=dict(cik="17", currency=unit, accession="filing", basis=basis),
    )


def test_panel_cash_prefers_filed_subtotal_and_retains_broad_liquidity():
    rows = [
        balance_fact("cash_and_equivalents", 10),
        balance_fact("cash_investments_total", 12, tag="us-gaap:CashCashEquivalentsAndShortTermInvestments"),
        balance_fact("statement_cash", 15),
    ]
    by_name = observations(rows, [])
    exact = by_name["cashAndShortTermInvestments.latest"][0]
    assert (exact["value"], exact["inputs"]) == (12, ["cash_investments_total"])
    assert by_name["runway.liquidAssets"][0]["value"] == 15


def test_panel_uses_confirmed_statement_preferred_and_withholds_conflicting_claims():
    zero = balance_fact("statement_preferred", 0)
    positive = balance_fact("preferred_equity", 25)
    assert observations([zero], [])["fv.preferred"][0]["inputs"] == ["statement_preferred"]
    assert observations([positive], [])["fv.preferred"][0]["value"] == 25
    assert "fv.preferred" not in observations([zero, positive], [])
    assert "fv.preferred" not in observations([{**zero, "authority": None}], [])


def test_note_short_term_investments_are_added_once_to_normal_report_net_debt():
    from metis_lite.financial_history import history

    figs = [
        balance_fact("statement_cash", 10, context="c | CashAndCashEquivalentsAtCarryingValue | 10 USD | Cash"),
        balance_fact("cash_and_equivalents", 10),
        balance_fact("short_term_investments", 5, tag="us-gaap:ShortTermInvestments"),
        balance_fact("statement_debt", 40),
    ]
    report = {row.id: row for row in history(figs, bank=False)}
    assert report["cash_total"].value == 15
    assert "liquid investments" in report["cash_total"].label
    assert report["net_debt"].value == 25
    assert report["net_debt"].inputs == ["statement_debt", "statement_cash", "short_term_investments"]
    for invalid in (
        {**figs[2], "period_end": "2026-03-31"},
        {**figs[2], "authority": {**figs[2]["authority"], "accession": "other filing"}},
    ):
        assert {row.id: row.value for row in history([*figs[:2], invalid, figs[-1]], bank=False)}["net_debt"] == 30
    # AAPL, FY2026: $80.2 billion of noncurrent marketable securities turned a net debt of $24.84 billion into net cash.
    held = balance_fact("statement_marketable_debt", 30, tag="us-gaap:MarketableSecuritiesNoncurrent")
    report = {row.id: row for row in history([*figs, held], bank=False)}
    assert report["net_debt"].value == -5 and report["net_debt"].inputs[-1] == "statement_marketable_debt"


def test_panel_net_debt_adds_separate_finance_leases_once():
    from metis_lite.financial_history import history

    debt = balance_fact(
        "statement_debt",
        40,
        context="c | LongTermDebtNoncurrent | 30 USD | Long-term debt\nc | LongTermDebtCurrent | 10 USD | Current debt",
    )
    cash, lease = balance_fact("statement_cash", 10), balance_fact("finance_lease_total", 4)
    net = observations([cash, debt, lease], [])["fv.netDebt"][0]
    assert (net["value"], net["inputs"]) == (34, ["statement_debt", "finance_lease_total", "statement_cash"])
    assert {r.id: r.value for r in history([cash, debt, lease], bank=False)}["net_debt"] == 34


def test_panel_net_debt_keeps_leases_that_are_already_in_carrying_debt():
    from metis_lite.financial_history import history

    debt = balance_fact(
        "statement_debt",
        40,
        context="c | LongTermDebtAndCapitalLeaseObligations | 36 USD | Long-term debt\n"
        "c | DebtCurrent | 4 USD | Current debt",
    )
    rows = [
        debt,
        balance_fact("statement_cash", 10),
        balance_fact("finance_lease_total", 7),
        balance_fact("finance_lease_current", 4),
        balance_fact("operating_lease_total", 5),
    ]
    by_name = observations(rows, [])
    assert by_name["fv.netDebt"][0]["value"] == 30
    assert by_name["fv.netDebt"][0]["inputs"] == ["statement_debt", "finance_lease_current", "statement_cash"]
    assert by_name["totalDebtIncludingLeases.latest"][0]["value"] == 45
    calcs = {r.id: r.value for r in history(rows, bank=False)}
    assert (calcs["net_debt"], calcs["debt_including_leases"]) == (30, 45)


def test_mixed_finance_lease_placement_withholds_total_and_net_debt():
    from metis_lite.financial_history import history

    # FY25 filing layout: finance leases appear in long-term debt and in other
    # liability accounts, with the current balance split across accounts too.
    rows = [
        balance_fact(
            "statement_debt",
            43_537,
            context="c | LongTermDebtAndCapitalLeaseObligations | 34241 USD | Long-term debt\n"
            "c | DebtCurrent | 9296 USD | Notes and loans payable",
        ),
        balance_fact("statement_cash", 10_681),
        balance_fact("finance_lease_total", 2_659),
        balance_fact("finance_lease_current", 144),
        balance_fact("operating_lease_total", 6_834),
    ]
    assert {"net_debt", "debt_including_leases"}.isdisjoint(r.id for r in history(rows, bank=False))
    assert {"fv.netDebt", "totalDebtIncludingLeases.latest"}.isdisjoint(observations(rows, []))


def test_equity_method_component_does_not_establish_investment_total():
    partial = dict(
        id="component",
        metric="long_term_investments",
        period_type="balance_sheet_date",
        period_start="",
        period_end="2026-06-30",
        value=13,
        definition="EquityMethodInvestments",
        unit="USD",
        issuer="17",
    )
    total = dict(partial, id="total", value=19, definition="LongTermInvestments")
    assert "fv.nonOperatingInvestments" not in observations([partial], [])
    observed = observations([partial], [], [total])["fv.nonOperatingInvestments"]
    assert [(row["value"], row["inputs"]) for row in observed] == [(19, ["total"])]


def test_panel_excludes_rejected_sales_components_from_annual_and_trailing_revenue():
    total = dict(
        balance_fact("revenue", 105, tag="us-gaap:Revenues", end="2025-12-31"),
        period_start="2025-01-01",
        period_type="fiscal_year",
    )
    sales = dict(total, id="sales", value=100, confidence_blocker="The filing reports a larger revenue total.")
    prior = dict(total, id="prior", period_type="year_to_date", period_end="2025-06-30", value=50)
    current = dict(prior, id="current", period_start="2026-01-01", period_end="2026-06-30", value=60)
    by_name = observations([sales, total, prior, current], [])
    assert by_name["revenue.fy"][0]["value"] == 105
    trailing = next(r for r in by_name["fv.startRevenue"] if r["end"] == current["period_end"])
    assert (trailing["value"], trailing["inputs"]) == (115, ["revenue", "current", "prior"])
    assert "revenue.fy" not in observations([sales], [], [sales])


def test_trailing_observations_keep_each_fiscal_year_and_interim():
    def fact(id, kind, start, end, value):
        return dict(
            id=id,
            metric="operating_cash_flow",
            period_type=kind,
            period_start=start,
            period_end=end,
            value=value,
            definition="cash flow",
            unit="USD",
            issuer="17",
        )

    rows = [
        fact("f24", "fiscal_year", "2024-01-01", "2024-12-31", 50),
        fact("f25", "fiscal_year", "2025-01-01", "2025-12-31", 100),
        fact("p25", "year_to_date", "2025-01-01", "2025-06-30", 55),
        fact("p26", "year_to_date", "2026-01-01", "2026-06-30", 65),
    ]
    result = observations(rows, [])["operatingCashFlow.ttm"]
    assert {(r["start"], r["end"], r["value"]) for r in result} == {
        ("2024-01-01", "2024-12-31", 50),
        ("2025-01-01", "2025-12-31", 100),
        ("2025-07-01", "2026-06-30", 110),
    }
    assert result[-1]["issuer"] == "17"
    assert result[-1]["inputs"] == ["f25", "p26", "p25"]


def test_balance_observations_keep_historical_lease_totals():
    rows = [
        dict(
            id=end,
            metric="operating_lease_total",
            period_type="balance_sheet_date",
            period_start="",
            period_end=end,
            value=amount,
            definition="OperatingLeaseLiability",
            unit="USD",
            issuer="17",
        )
        for end, amount in (("2024-12-31", 2), ("2025-12-31", 3))
    ]
    assert [(r["end"], r["value"], r["inputs"]) for r in observations(rows, [])["operatingLeases.latest"]] == [
        ("2024-12-31", 2, ["2024-12-31"]),
        ("2025-12-31", 3, ["2025-12-31"]),
    ]


def test_managed_nii_uses_dated_columns_and_declared_table_scale():
    from metis_lite.filing_recovery import _annual_table

    table = [
        ["Year ended December 31, (in millions)", "2025", "2024"],
        ["Net interest income - reported", "52", "40"],
        ["Net interest income - managed basis", "55", "42"],
    ]
    source = {"period": "2025-12-31", "url": "filing", "accession": "accession", "filed": "2026-02-01"}
    rows = _annual_table(table, {}, source, "USD", 17)
    assert [(r["metric"], r["period_end"], r["value"]) for r in rows] == [
        ("managed_net_interest_income", "2025-12-31", 55_000_000),
        ("managed_net_interest_income", "2024-12-31", 42_000_000),
    ]
    assert rows[0]["lineage"][0]["column"] == "2025-12-31, column 1"


def test_annual_reconciliation_uses_the_filed_fiscal_ending():
    from metis_lite.filing_recovery import _annual_table

    table = [
        ["Years ended June 30, (in thousands)", "2025", "2024"],
        ["FFO available to common stockholders", "200", "180"],
    ]
    source = {"period": "2025-06-30", "url": "filing", "accession": "accession", "filed": "2025-08-01"}
    assert [(r["period_start"], r["period_end"], r["value"]) for r in _annual_table(table, {}, source, "USD", 17)] == [
        ("2024-07-01", "2025-06-30", 200_000),
        ("2023-07-01", "2024-06-30", 180_000),
    ]
    assert not _annual_table(table, {}, {**source, "period": "2025-06-29"}, "USD", 17)


def test_normal_report_uses_managed_nii_from_dated_filing_table(tmp_path, monkeypatch):
    import hashlib

    from metis_lite import binding, pipeline, report, sec, verify

    cache = tmp_path / "cache/sec"
    cache.mkdir(parents=True)
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    sources = tmp_path / "sources/sec"
    sources.mkdir(parents=True)
    accession = "0000000017-26-000001"
    url = "https://www.sec.gov/Archives/edgar/data/17/000000001726000001/annual.htm"
    sec._write_index(
        tmp_path,
        [
            dict(
                id="sources/sec/annual.txt",
                kind="sec",
                form="10-K/A",
                period="2025-12-31",
                accession=accession,
                filed="2026-02-01",
                url=url,
            ),
            dict(
                id="sources/sec/transition.txt",
                kind="sec",
                form="10-KT",
                period="2025-12-31",
                accession="0000000017-26-000002",
                filed="2026-03-01",
                url="https://www.sec.gov/Archives/edgar/data/17/000000001726000002/transition.htm",
            ),
        ],
    )
    body = """<html><table>
      <tr><td>Year ended December 31, (in millions)</td><td>2025</td><td>2024</td></tr>
      <tr><td>Net interest income - managed basis</td><td>55</td><td>42</td></tr>
    </table></html>"""
    (cache / hashlib.sha256(url.encode()).hexdigest()[:32]).write_text(body, encoding="utf8")
    company = dict(cik=17, name="Example Bank", as_of="2026-03-01", playbook="banks", reporting_currency="USD")
    items = []
    figs, _, _ = pipeline.financial_figures(tmp_path, company, items, print, validate_authority=True)
    item = next(f for f in figs if f["metric"] == "managed_net_interest_income" and f["period_end"] == "2025-12-31")
    saved = verify.load_sources(tmp_path)
    authority = binding.authorities(items, saved, company)[item["id"]]
    assert authority["accession"] == accession
    assert authority["column"] == "2025-12-31, column 1"
    assert (tmp_path / item["source"]).is_file()
    assert "Net interest income (managed)" in report.figures_table(figs, [])
    assert "$55 million" in report.figures_table(figs, [])
    for wrong in (
        {"metric": "net_interest_income"},
        {"basis": "us-gaap:InterestIncomeExpenseNet"},
        {"start": "2025-01-02"},
        {"currency": "EUR", "unit": "EUR"},
        {"column": "2024-12-31, column 2"},
    ):
        altered = {**item, **wrong, "authority": {**item["authority"], **wrong}}
        altered.update(
            period_start=altered["authority"]["start"],
            definition=altered["authority"]["basis"],
            number=altered["value"],
        )
        assert not binding.authorities([altered], saved)


def test_normal_report_keeps_ffo_and_normalized_ffo_distinct(tmp_path, monkeypatch):
    import hashlib

    from metis_lite import binding, pipeline, report, sec, verify

    cache = tmp_path / "cache/sec"
    cache.mkdir(parents=True)
    (tmp_path / "sources/sec").mkdir(parents=True)
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    accession = "0000000017-26-000001"
    url = "https://www.sec.gov/Archives/edgar/data/17/000000001726000001/annual.htm"
    sec._write_index(
        tmp_path,
        [
            dict(
                id="sources/sec/annual.txt",
                kind="sec",
                form="10-K",
                period="2025-12-31",
                accession=accession,
                filed="2026-02-01",
                url=url,
            )
        ],
    )
    (cache / hashlib.sha256(url.encode()).hexdigest()[:32]).write_text(
        "<html><table>"
        "<tr><td>Years ended December 31, (in thousands)</td><td>2025</td><td>2024</td></tr>"
        "<tr><td>FFO available to common stockholders</td><td>2,321</td><td>2,123</td></tr>"
        "<tr><td>Normalized FFO available to common stockholders</td><td>2,337</td><td>2,137</td></tr>"
        "</table></html>",
        encoding="utf8",
    )
    company = dict(cik=17, name="Example REIT", sic="6798", as_of="2026-02-01", reporting_currency="USD")
    items = []
    figs, _, _ = pipeline.financial_figures(tmp_path, company, items, print, validate_authority=True)
    sources = verify.load_sources(tmp_path)
    facts = binding.authorities(items, sources, company)
    assert len(figs) == len(facts) == 4
    table = report.figures_table(figs, [])
    assert "Funds from operations (FFO)" in table
    assert "Normalized FFO" in table
    for metric, amount, shown in (("ffo", 2_321_000, "$2.3 million"), ("normalized_ffo", 2_337_000, "$2.34 million")):
        row = next(f for f in figs if f["metric"] == metric and f["period_end"] == "2025-12-31")
        atom = facts[row["id"]]
        assert atom["column"] == "2025-12-31, column 1"
        assert atom["value"] == amount
        assert f'data-c="{row["id"]}">{report.presentation.label(row["confidence"])}{shown}</button></td>' in table
