"""Regressions for filing scope and presentation in the M7 holdouts."""

import hashlib
from collections import defaultdict
from pathlib import Path

import pytest

from metis_lite import filing_inputs, meaning, report, sec, xbrl_facts
from metis_lite.financial_history import figure_checks
from metis_lite.same_date_claims import classify, debt_parts


@pytest.mark.parametrize("earlier", [False, True], ids=["one-filing", "corrected-by-a-later-filing"])
def test_segment_totals_do_not_backfill_consolidated_operating_profit(tmp_path, earlier: Path) -> None:
    """A segment total is not the company's operating income, even where an earlier filing tagged it as that."""
    url = "https://www.sec.gov/Archives/annual.htm"
    cache = tmp_path / "cache"
    cache.mkdir()
    (tmp_path / "sources").mkdir()
    src = dict(url=url, accession="annual", filed="2025-12-18", form="10-K", period="2025-11-02")
    older = dict(src, url=url + "?2024", accession="older", filed="2024-12-12", period="2024-10-27")
    sec._write_index(tmp_path, [older, src] if earlier else [src])
    raw = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "OperatingIncomeLoss": {
                    "units": {
                        "USD": [
                            dict(start="2023-10-30", end="2024-10-27", val=9039, filed="2024-12-12"),
                            dict(start="2022-10-31", end="2023-10-29", val=12958, filed="2024-12-12"),
                            dict(start="2021-11-01", end="2022-10-30", val=7890, filed="2024-12-12"),
                        ]
                    }
                }
            }
        },
    }
    raw["facts"]["us-gaap"]["Revenues"] = {
        "units": {
            "USD": [dict(row, val=50000) for row in raw["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]["USD"]]
        }
    }
    periods = [("2023-10-30", "2024-10-27", 9039), ("2022-10-31", "2023-10-29", 12958)]
    axis = '<explicitMember dimension="srt:ConsolidationItemsAxis">us-gaap:OperatingSegmentsMember</explicitMember>'
    for page, segment in ((url, f"<segment>{axis}</segment>"), (older["url"], "")):
        inline = "".join(
            f'<context id="c{i}"><identifier>1</identifier>{segment}'
            f"<startDate>{start}</startDate><endDate>{end}</endDate></context>"
            f'<nonFraction name="us-gaap:OperatingIncomeLoss" contextRef="c{i}" unitRef="u">{value}</nonFraction>'
            for i, (start, end, value) in enumerate(periods)
        )
        (cache / hashlib.sha256(page.encode()).hexdigest()[:32]).write_text(
            f'<html><unit id="u"><measure>iso4217:USD</measure></unit>{inline}</html>', encoding="utf8"
        )
    filing_inputs.include_filed_statements(raw, tmp_path, cache, 1, "2026-11-25")
    assert not any(xbrl_facts.fact_units(raw, "OperatingIncomeLoss").values())


@pytest.mark.parametrize("confirmed_consolidated", [False, True])
def test_deere_style_segment_operating_scope(confirmed_consolidated):
    period = ("USD", "2024-11-01", "2025-10-31")
    candidates = [dict(start=period[1], end=period[2], val=amount) for amount in (300, 1100)]
    raw = {"cik": 315189, "facts": {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": candidates}}}}}
    consolidated = {(*period, 1100)} if confirmed_consolidated else set()
    filing_inputs._filter_operating_scope(raw, {(*period, 300)}, consolidated)
    assert xbrl_facts.fact_units(raw, "OperatingIncomeLoss")["USD"] == (
        [candidates[1]] if confirmed_consolidated else []
    )


def test_nearby_cover_preserves_its_dated_parent_scope() -> None:
    row = dict(
        definition="dei:EntityCommonStockSharesOutstanding",
        period_start="",
        period_end="2026-08-02",
        unit="shares",
        dimensions={},
        signed=269_625_412,
        row_text="",
    )
    assert filing_inputs._share_contexts([row], "", "2026-08-02")[0]["definition"] == row["definition"]
    assert filing_inputs._share_contexts([row], "", "2026-07-26")[0]["period_end"] == "2026-08-02"
    assert filing_inputs._share_contexts([{**row, "dimensions": {"axis": "class"}}], "", "2026-08-02") == []


def test_separately_filed_securitization_and_current_debt_are_disjoint() -> None:
    rows = [
        ("Short-term borrowings", "DebtCurrent", 17_115),
        ("Short-term securitization borrowings", "SecuredDebt", 6095),
        ("Long-term borrowings", "LongTermDebtAndFinanceLeasesNoncurrent", 40_626),
    ]
    assert classify("Secured long-term borrowings", "SecuredDebt") is None
    found = defaultdict(list)
    for label, tag, amount in rows:
        found[classify(label, tag, "noncurrent")].append(amount)
    assert sum(debt_parts(found)) == 63_836


def test_eps_reconciliation_binds_filed_parent_numerator() -> None:
    def fact(tag: str, value: str, unit: str, label: str, scale: int) -> str:
        return (
            f'<tr><td>{label}</td><td><nonFraction name="us-gaap:{tag}" contextRef="p" unitRef="{unit}" '
            f'scale="{scale}">{value}</nonFraction></td></tr>'
        )

    rows = "".join(
        [
            fact("NetIncomeLoss", "10166", "usd", "Net income attributable to Example Co", 6),
            fact("WeightedAverageNumberOfSharesOutstandingBasic", "292.2", "sh", "Average shares outstanding", 6),
            fact("EarningsPerShareBasic", "34.80", "eps", "Basic per share", 0),
            fact(
                "WeightedAverageNumberOfDilutedSharesOutstanding",
                "293.6",
                "sh",
                "Total potential shares outstanding",
                6,
            ),
            fact("EarningsPerShareDiluted", "34.63", "eps", "Diluted per share", 0),
        ]
    )
    raw = (
        '<html><context id="p"><identifier>1</identifier><startDate>2022-10-31</startDate>'
        '<endDate>2023-10-29</endDate></context><unit id="usd"><measure>USD</measure></unit>'
        '<unit id="sh"><measure>shares</measure></unit><unit id="eps"><divide>'
        "<unitNumerator><measure>USD</measure></unitNumerator><unitDenominator><measure>shares</measure>"
        f"</unitDenominator></divide></unit><table>{rows}</table></html>"
    )
    src = dict(accession="annual", filed="2025-12-18", form="10-K", period="2025-11-02", url="https://example.com")
    disclosures = filing_inputs.scorecard_disclosures(src, "", 1, facts=meaning.InlineFiling(raw.encode(), 1).facts)
    assert [(r["end"], r["val"]) for r in disclosures if r["scorecard_revision_metric"] == "common_income_eps"] == [
        ("2023-10-29", 10_166_000_000),
    ]


def test_diluted_eps_check_uses_filed_diluted_common_loss() -> None:
    figs = [
        dict(
            metric=metric,
            value=value,
            id=metric,
            period_type="fiscal_year",
            period_start="2025-01-01",
            period_end="2025-12-31",
            issuer="1",
            currency="USD",
        )
        for metric, value in (
            ("net_income", -2_698_051_000),
            ("diluted_common_income", -3_789_155_000),
            ("diluted_shares", 313_400_136),
            ("diluted_eps", -12.09),
        )
    ]
    assert figure_checks(figs, False) == []
    figs[-1]["value"] = -8.61
    assert "diluted" in figure_checks(figs, False)[0].lower()


@pytest.mark.parametrize(("duplicate", "count"), [(608_181_000, 2), (609_000_000, 3)])
def test_chart_collapses_equivalent_observations_only(duplicate: int, count: int) -> None:
    figs = [
        dict(
            metric="revenue",
            period_type="fiscal_year",
            period_end=end,
            value=value,
            id=str(i),
            issuer="1",
            currency="USD",
        )
        for i, (end, value) in enumerate(
            [
                ("2022-12-31", 608_181_000),
                ("2022-12-31", duplicate),
                ("2023-12-31", 595_271_000),
            ]
        )
    ]
    assert report.charts(figs, []).count('class="ax"') == count
    assert len(figs) == 3


@pytest.mark.parametrize(
    ("member", "axes", "assets", "segment", "flagged"),
    [
        ("FinancialServicesSegmentMember", 2, 107_607, 70_300, True),  # Deere
        ("HDFSSegmentMember", 1, 7_297, 3_484, True),  # Harley-Davidson Financial Services
        ("FordCreditMember", 2, 292_484, 160_807, True),
        ("GMFinancialSegmentMember", 2, 289_183, 139_296, True),
        ("FinancialServicesMember", 1, 34_818, 3_251, False),  # D.R. Horton's mortgage arm is a tenth of its assets
        ("GMNorthAmericaMember", 2, 289_183, 174_746, False),
    ],
)
def test_finance_segment_assets_flag_consolidated_leverage_scope(member, axes, assets, segment, flagged) -> None:
    src = dict(accession="quarter", filed="2026-08-27", form="10-Q", period="2026-08-02", url="https://example.com")
    total = dict(
        definition="us-gaap:Assets",
        issuer="1",
        period_start="",
        period_end="2026-08-02",
        unit="USD",
        signed=assets,
        dimensions={},
        column="consolidated",
    )
    dimensions = {"us-gaap:StatementBusinessSegmentsAxis": "ext:" + member}
    if axes == 2:
        dimensions["srt:ConsolidationItemsAxis"] = "us-gaap:OperatingSegmentsMember"
    finance = dict(total, signed=segment, column="finance", dimensions=dimensions)
    rows = filing_inputs.scorecard_disclosures(src, "", 1, facts=[total, finance])
    assert [(r["scorecard_revision_metric"], r["val"]) for r in rows] == [("captive_finance_scope", 1)] * flagged


def test_cover_facts_feed_without_a_verified_inline_context_is_ignored() -> None:
    facts = {
        "dei": {
            "EntityCommonStockSharesOutstanding": {
                "units": {
                    "shares": [
                        dict(end="2025-11-02", val=270_352_040, filed="2025-12-18", form="10-K"),
                    ]
                }
            }
        }
    }
    rows = list(
        xbrl_facts._tag_periods({"facts": facts}, "dei:EntityCommonStockSharesOutstanding", "2026-11-25", "shares")
    )
    assert rows == []
