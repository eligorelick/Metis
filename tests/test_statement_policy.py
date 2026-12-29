"""Offline regressions for statement admission and reader scale checks."""

import hashlib
import json
from pathlib import Path

import pytest

from metis_lite import (
    binding,
    input_confidence,
    pipeline,
    same_date_claims,
    structured,
    xbrl_facts,
)


@pytest.fixture(autouse=True)
def sec_contact(monkeypatch):
    """The saved SEC files are read through the client, which asks for a contact even when it stays offline."""
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")


def test_annual_comparative_uses_frozen_primary_when_shared_cache_is_empty(tmp_path):
    from metis_lite import reader_inventory, sec

    accession = "0000043920-24-000056"
    filename = "gef-20241031.htm"
    url = f"https://www.sec.gov/Archives/edgar/data/43920/{accession.replace('-', '')}/{filename}"
    source = dict(form="10-K", filed="2024-12-23", period="2024-10-31", accession=accession, url=url)
    sid = f"reader-inventory/{accession}-{filename}.txt"
    raw = b"""<html><context id="c-8"><identifier>43920</identifier><startDate>2022-11-01</startDate>
        <endDate>2023-10-31</endDate></context><unit id="u"><measure>USD</measure></unit><table>
        <tr><td>Purchases of properties, plants and equipment</td><td><nonFraction
        name="us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment" contextRef="c-8" unitRef="u"
        scale="6">213.6</nonFraction></td></tr><tr><td>Net cash used in investing activities</td><td>
        <nonFraction name="us-gaap:NetCashProvidedByUsedInInvestingActivities" contextRef="c-8"
        unitRef="u" scale="6" sign="-">670.2</nonFraction></td></tr><tr><td>Net cash from operations</td>
        <td><nonFraction name="us-gaap:NetCashProvidedByUsedInOperatingActivities" contextRef="c-8"
        unitRef="u" scale="6">600</nonFraction></td></tr></table></html>"""
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / reader_inventory.DIRECTORY).mkdir()
    (tmp_path / (sid + ".html")).write_bytes(raw)
    sec._write_index(tmp_path, [dict(source, id="sources/sec/item-8.txt", kind="sec")])
    manifest = {sid: dict(source, cik=43920, raw_sha256=hashlib.sha256(raw).hexdigest())}
    (tmp_path / reader_inventory.MANIFEST).write_text(json.dumps(manifest), encoding="utf8")
    items = []
    same_date_claims.apply_report(
        tmp_path, tmp_path / "empty-cache", dict(cik=43920, as_of="2025-01-01", reporting_currency="USD"), items
    )
    assert [
        (i["number"], i["filing"], i["authority"]["column"]) for i in items if i["metric"] == "capital_expenditures"
    ] == [(213_600_000, accession, "c-8")]


def fact(year, value, form="10-K", accession="0000000001-26-000001", filed="2026-02-27"):
    return dict(start=f"{year}-01-01", end=f"{year}-12-31", val=value, form=form, accn=accession, filed=filed)


def test_chemed_and_proxy_controls():
    # SEC Company Facts, FY2025 NetIncomeLoss. Filing dates and accession numbers come from the saved feed.
    controls = [
        (
            19584,
            "0001562762-26-000020",
            "2026-02-27",
            265238000,
            "0001562762-26-000052",
            "2026-04-09",
            "DEFR14A",
            265238,
        ),
        (
            19617,
            "0001628280-26-008131",
            "2026-02-13",
            57048000000,
            "0000019617-26-000096",
            "2026-04-06",
            "DEF 14A",
            57000000000,
        ),
        (
            1324424,
            "0001324424-26-000008",
            "2026-02-13",
            1294000000,
            "0001324424-26-000022",
            "2026-04-29",
            "DEF 14A",
            1301000000,
        ),
    ]
    for cik, annual, filed, correct, proxy, later, form, wrong in controls:
        rows = [fact(2025, correct, "10-K", annual, filed), fact(2025, wrong, form, proxy, later)]
        if cik == 19584:
            rows += [fact(2024, 301999000, "10-K", annual, filed), fact(2024, 301999, form, proxy, later)]
        data = {"cik": cik, "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": rows}}}}}
        out = xbrl_facts.extract(data, "2026-11-25")
        assert [(r["val"], r["accession"]) for r in out["rows"]] == ([(301999000, annual)] if cik == 19584 else []) + [
            (correct, annual)
        ]
        assert not out["scorecard_revisions"]


def test_earnings_accession_binds_in_feed_and_publication(tmp_path):
    run, cache = tmp_path / "run", tmp_path / "cache"
    (run / "sources/sec").mkdir(parents=True)
    cache.mkdir()

    def source(n, items, form="8-K/A", cik=1):
        accn = f"0000000001-26-{n:06}"
        return dict(
            id=f"release{n}",
            cik=1,
            accession=accn,
            form=form,
            filed="2026-03-01",
            period="2025-12-31",
            url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/doc.htm",
            kind="sec",
            title=f"Amended current report (8-K/A) filed 2026-03-01 (items {items})",
        )

    good, other, lookalike, rival, future = (
        source(2, "2.02,9.01"),
        source(3, "5.02"),
        source(4, "12.02"),
        source(5, "2.02", cik=2),
        {**source(6, "2.02"), "filed": "2026-04-01"},
    )
    index = [good, other, lookalike, rival, future]
    annual = fact(2025, 1000)
    releases = [fact(2025, -i, s["form"], s["accession"], s["filed"]) for i, s in enumerate(index, 1)]
    releases += [dict(releases[0], filed="2026-03-02", val=7), dict(releases[0], form="8-K", val=8)]
    raw = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": [annual], "EUR": [dict(annual, form="DEF 14A")]}},
                "NetIncomeLoss": {"units": {"USD": releases}},
            }
        },
    }
    (run / "sources/sec_index.json").write_text(json.dumps(index))
    url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"
    (cache / hashlib.sha256(url.encode()).hexdigest()[:32]).write_text(json.dumps(raw))
    assert structured.download(1, "Example", "2026-03-15", run, cache) == 2
    data = json.loads((run / "structured.json").read_bytes())
    assert data["currency"] == "USD"
    assert [(r["form"], r["val"]) for r in data["rows"]] == [("10-K", 1000), ("8-K/A", -1)]
    items = []
    structured.apply(run, items, False)
    company = dict(cik=1, as_of="2026-03-15", reporting_currency="USD")
    row = next(
        r
        for r in input_confidence.assess(pipeline.own_figures(items), company, structured=data)
        if r["metric"] == "net_income"
    )
    source_id = row["source"]
    table = {source_id: dict(kind="sec", structured=True, cik="1", content=row["passage"])}
    assert row["id"] in binding.authorities(items, {**table, "earnings": good}, company)
    assert row["id"] not in binding.authorities(items, {**table, "unrelated": other}, company)
    assert not row.get("confidence_blocker")
    assert input_confidence.assess([row], company)[0].get("confidence_blocker")


def observation(metric, year, value, unit="USD", *, stock=False, **authority):
    base = fact(year, value)
    start = "" if stock else base["start"]
    currency = "" if unit in ("percent", "shares") else "USD"
    a = (
        dict(
            cik="1",
            basis=metric,
            start=start,
            end=base["end"],
            filed=base["filed"],
            accession=base["accn"],
            unit=unit,
            currency=currency,
            metric=metric,
            value=value,
            source="fixture-filing",
            passage="Annual financial statement",
            scale="units",
        )
        | authority
    )
    return dict(
        id=f"{metric}-{year}-{value}",
        metric=metric,
        value=value,
        period_type="balance_sheet_date" if stock else "fiscal_year",
        period_start=start,
        period_end=base["end"],
        currency=currency,
        unit=unit,
        authority=a,
    )


def test_scale_review_preserves_changed_balance_and_scoped_dimensionless_comparisons():
    company = dict(as_of="2026-06-30", cik=1, reporting_currency="USD")
    rows = [
        observation("revenue", 2025, 1e9),
        observation("diluted_eps", 2025, 2, "USD/shares"),
        observation("diluted_shares", 2025, 1e8, "shares"),
        observation("cet1_ratio", 2025, 12, "percent"),
        observation("long_term_debt", 2024, 1e8, stock=True),
        observation("long_term_debt", 2025, 2e9, stock=True),
        observation("cet1_ratio", 2024, 10, "percent"),
        observation("diluted_shares", 2024, 90, "shares", security_class="B"),
    ]
    assessed = input_confidence.assess(rows, company)
    result = {
        r["metric"]: {c["name"]: c for c in r["cross_checks"]} for r in assessed if r["period_end"] == "2025-12-31"
    }
    assert result["diluted_eps"]["scale vs revenue"]["detail"] == "Magnitude ratio 0.2."
    assert result["diluted_shares"]["scale vs revenue"]["detail"] == "Magnitude ratio 0.2."
    assert result["diluted_shares"]["scale vs prior year"]["status"] == "untested"
    assert result["cet1_ratio"]["scale vs revenue"]["status"] == "untested"
    assert result["cet1_ratio"]["scale vs prior year"]["status"] == "passed"
    debt = next(r for r in assessed if r["id"].startswith("long_term_debt-2025"))
    checks = result["long_term_debt"]
    assert checks["scale vs prior year"]["status"] == checks["filed scale"]["status"] == "review"
    assert checks["scale vs revenue"]["status"] == "passed"
    assert debt["value"] == 2e9 and not debt.get("confidence_blocker")
    inline = dict(
        issuer="1",
        tag="long_term_debt",
        start="",
        end=debt["period_end"],
        column="ctx",
        filed=debt["authority"]["filed"],
        unit="USD",
        val=2e9,
        accession=debt["authority"]["accession"],
        printed="2,000",
        exponent=6,
        row_id="filed-cell",
    )
    rebound = input_confidence.assess(rows, company, structured={"rows": [inline]})
    filed = next(c for r in rebound if r["id"] == debt["id"] for c in r["cross_checks"] if c["name"] == "filed scale")
    assert filed["status"] == "passed" and filed["inputs"] == ["filed-cell"] and "inline scale 6" in filed["detail"]


def test_foreign_research_and_us_series_are_exclusive():
    annual = fact(2025, 200, "20-F", filed="2026-03-01")
    domestic = fact(2024, 100, "10-K", filed="2025-03-01")
    foreign_q = dict(fact(2025, 90, "6-K", filed="2026-04-01"), start="2025-10-01")
    rogue = fact(2025, 300, "DEF 14A", filed="2026-04-02")
    units = {"CAD": [annual, foreign_q], "USD": [domestic, rogue]}
    raw = {"facts": {"us-gaap": {"Revenues": {"units": units}}}}
    before = xbrl_facts.extract(raw, "2025-12-01")
    assert not before["foreign_research"] and before["currency"] == "USD"
    after = xbrl_facts.extract(raw, "2026-04-03")
    assert after["foreign_research"] and after["currency"] == "CAD"
    assert {r["form"] for r in after["rows"]} == {"20-F", "6-K"}
    units["USD"].append(fact(2025, 400, "10-K/A", filed="2026-04-04"))
    after = xbrl_facts.extract(raw, "2026-04-05")
    assert not after["foreign_research"] and {r["form"] for r in after["rows"]} == {"10-K", "10-K/A"}


def test_proxy_cannot_reenter_through_archived_statement_evidence():
    r = observation("net_income", 2025, 265238)
    r["authority"].update(
        source=xbrl_facts.SOURCE_ID,
        passage=(
            "Net income | us-gaap:NetIncomeLoss | 2025 | 265,238 | US dollars | "
            "DEFR14A filed 2026-04-09 0001562762-26-000052"
        ),
    )
    assessed = input_confidence.assess([r], {"as_of": "2026-11-25", "cik": 1})
    assert "ineligible filing" in assessed[0]["confidence_blocker"]


@pytest.mark.parametrize(
    "header, expected, reviewed",
    [
        ("(in thousands, except per share data)", 20592000, True),
        ("(dollars in thousands)", 20592, False),
    ],
)
def test_later_comparative_rechecks_printed_share_units(tmp_path, header, expected, reviewed):
    from metis_lite import filing_inputs

    original, latest = "0000028917-22-000009", "0000028917-24-000011"

    def record(acc, filed, val):
        return dict(start="2021-01-31", end="2022-01-29", form="10-K", filed=filed, accn=acc, val=val)

    shares = [record(original, "2022-03-29", 20592000), record(latest, "2024-03-29", 20592)]
    raw = {
        "cik": 28917,
        "facts": {
            "us-gaap": {
                "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": shares}},
                "Revenues": {"units": {"USD": [record(latest, "2024-03-29", 6624267000)]}},
            }
        },
    }
    url = "https://www.sec.gov/Archives/edgar/data/28917/000002891724000011/dds-20240203x10k.htm"
    snippet = (Path(__file__).parent / "fixtures/dds-2024-diluted-shares.xhtml").read_bytes()
    (tmp_path / hashlib.sha256(url.encode()).hexdigest()[:32]).write_bytes(
        snippet.replace(b"(in thousands, except per share data)", header.encode())
    )
    s = dict(url=url, accession=latest, form="10-K", filed="2024-03-29")
    filing_inputs._recheck_vintages(raw, tmp_path, 28917, "2026-11-25", {url: s})
    row = next(r for r in xbrl_facts.extract(raw, "2026-11-25")["rows"] if r["unit"] == "shares")
    assert row["val"] == expected and row["accession"] == latest
    assert ("(printed scale:" in row["line"]) is reviewed
    assert bool(row.get("scale_vintage_review")) is not reviewed
    if reviewed:
        assert "inline scale 0" in row["line"] and row["printed"] == "20,592"
