import pytest

from metis_lite import filing_recovery, input_confidence, meaning


@pytest.mark.parametrize(
    ("observed", "rounding", "level", "status"),
    [
        (100, 0.0, "Verified", "passed"),
        (100.4, 0.5, "Verified", "passed"),
        (101, 0.0, "Standard", "passed"),
        (105, 0.0, "Standard", "failed"),
    ],
)
def test_diagnostic_tolerance_is_distinct_from_reconciliation(observed, rounding, level, status):
    row = {"id": "filed", "confidence": "Standard", "cross_checks": []}
    input_confidence._accounting_identity([row], "balance identity", 100, observed, rounding)
    assert row["confidence"] == level
    assert row["cross_checks"][0]["status"] == status


@pytest.mark.parametrize(("printed", "restated"), [("10314", False), ("10320", True)])
def test_a_later_filing_that_rounds_more_is_not_a_restatement(tmp_path, printed, restated):
    """Arthur J. Gallagher lost its sales of the latest twelve months when it began to print whole millions."""
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text("[]", encoding="utf-8")
    rows: list[dict[str, object]] = []
    for year, amount, decimals in (("2025", "10313.8", -5), ("2026", printed, -6)):
        accession = f"0000000001-{year[2:]}-000001"
        source = dict(cik=1, accession=accession, form="10-Q", filed=f"{year}-11-05", period=f"{year}-09-30", kind="sec",
                      url=f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/quarter.htm")  # fmt: skip
        fact = 'contextRef="ytd" unitRef="usd"'
        xml = f"""<html><context id="ytd"><identifier>1</identifier><startDate>2025-01-01</startDate>
        <endDate>2025-09-30</endDate></context><unit id="usd"><measure>USD</measure></unit><table>
        <tr><td>Total revenues</td><td><nonFraction name="us-gaap:Revenues" scale="6" decimals="{decimals}" {fact}>{amount}</nonFraction></td></tr>
        <tr><td>Diluted</td><td><nonFraction name="us-gaap:EarningsPerShareDiluted" {fact}>5.10</nonFraction></td></tr>
        </table></html>"""
        document = meaning.InlineFiling(xml.encode(), 1)
        found = filing_recovery.primary_observations(document, source, "", "USD", fiscal_ends=["2024-12-31"])  # type: ignore[arg-type]
        filing_recovery.save_report_rows(found, source, tmp_path, rows, primary=True)  # type: ignore[arg-type]
    checked = input_confidence.assess(rows, {"cik": 1, "as_of": "2026-11-17"})
    sales = [row for row in checked if row["metric"] == "revenue"]
    assert len(sales) == 2
    assert any(row.get("confidence_blocker") for row in sales) is restated
