from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from metis_lite import reader_inventory, verify
from tools import validate_filing


class Archive:
    def __init__(self, bodies):
        self.bodies = bodies
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        return self.bodies[url]

    def get_json(self, url):
        return json.loads(self.get(url))


@pytest.mark.parametrize("form", ["10-K", "40-F"])
def test_freeze_statement_filing_and_financial_exhibits_with_cutoff(tmp_path, form):
    cik = 7
    accession = "0000000007-26-000001"
    later = "0000000007-26-000002"
    base = f"https://www.sec.gov/Archives/edgar/data/7/{accession.replace('-', '')}/"
    submissions = {
        "cik": str(cik),
        "filings": {
            "recent": {
                "form": [form, form],
                "accessionNumber": [accession, later],
                "filingDate": ["2026-11-25", "2026-11-25"],
                "reportDate": ["2026-09-30", "2026-09-30"],
                "primaryDocument": ["report.htm", "later.htm"],
                "acceptanceDateTime": ["2026-11-25T20:30:00Z", "2026-11-25T21:00:01Z"],
            }
        },
    }
    page = """
        <h1>The issuer</h1><p>Consolidated balance sheets (USD millions)</p>
        <table><tr><th rowspan=2>Line</th><th colspan=2>2026</th><th>2025</th></tr>
        <tr><td>Amount</td><td>Footnote</td><td>Amount</td></tr>
        <tr><td>Cash</td><td>12</td><td></td><td>8</td></tr></table>
        <h2>Notes to the financial statements</h2><p>Complete note text here.</p>
        <a href="annual.htm">Annual report incorporated by reference</a><a href="charter.htm">Charter</a>
        <a href="https://example.org/">Ignore</a>
    """
    index = "".join(
        f'<tr><td>2</td><td>{caption}</td><td><a href="{path}">{path}</a></td><td>{kind}</td></tr>'
        for path, kind, caption in (
            ("annual.htm", "EX-13", "Annual report"),
            ("charter.htm", "EX-3", "Charter"),
            ("rights.htm", "EX-4", "Security rights"),
            ("results.txt", "EX-99.1", "Supplemental results"),
        )
    )
    archive = Archive(
        {
            f"https://data.sec.gov/submissions/CIK{cik:010d}.json": json.dumps(submissions).encode(),
            base + "report.htm": page.encode(),
            base + "annual.htm": b"<p>Complete exhibit notes.</p>\r\n",
            base + "results.txt": b"First line\r\nSecond  line\rThird line\n",
            base + accession + "-index.htm": index.encode(),
        }
    )
    company = {"cik": cik, "as_of": "2026-11-25", "cutoff": "2026-11-25T21:00:00+00:00"}
    frozen = reader_inventory.freeze(tmp_path, company, tmp_path, client=archive)
    assert frozen == reader_inventory.load(tmp_path)
    if form == "40-F":
        assert len(frozen) == 3
        results = next(row for row in frozen.values() if row["url"].endswith("results.txt"))
        assert results["content"] == "First line\nSecond  line\nThird line\n"
        assert sorted(archive.urls) == sorted(archive.bodies)
    else:
        assert len(frozen) == 1
        assert archive.urls[-1] == base + "report.htm"
    main = next(row for row in frozen.values() if row["url"].endswith("report.htm"))
    assert main["cik"] == cik
    assert main["accepted"] == "2026-11-25T20:30:00+00:00"
    assert "The issuer" in main["content"]
    assert "Complete note text here." in main["content"]
    assert "Line | 2026 |  | 2025\n | Amount | Footnote | Amount\nCash | 12 |  | 8" in main["content"]
    assert {row["accession"] for row in frozen.values()} == {accession}
    with pytest.raises(FileExistsError):
        reader_inventory.freeze(tmp_path, company, tmp_path, client=archive)
    (tmp_path / next(iter(frozen))).write_text("changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        reader_inventory.load(tmp_path)


def _inline_html(cik: int, other: int) -> bytes:
    def context(ref, number, dates, segment=""):
        return (
            f'<xbrli:context id="{ref}"><xbrli:entity>'
            f'<xbrli:identifier scheme="http://www.sec.gov/CIK">{number}</xbrli:identifier>{segment}'
            f"</xbrli:entity><xbrli:period>{dates}</xbrli:period></xbrli:context>"
        )

    annual = "<xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate>"
    instant = "<xbrli:instant>2025-12-31</xbrli:instant>"
    segment = (
        '<xbrli:segment><xbrldi:explicitMember dimension="gaap:TaxAxis">'
        "gaap:TaxableMember</xbrldi:explicitMember></xbrli:segment>"
    )
    return f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:xbrli="http://www.xbrl.org/2003/instance"
        xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso="http://www.xbrl.org/2003/iso4217" xmlns:gaap="urn:gaap">
      <body><ix:header><ix:resources>
        {context("parent", cik, annual)}{context("other", other, annual)}
        {context("taxable", cik, annual, segment)}{context("cover", cik, instant)}
        <xbrli:unit id="base"><xbrli:measure>iso:USD</xbrli:measure></xbrli:unit>
        <xbrli:unit id="otherUnit"><xbrli:measure>iso:EUR</xbrli:measure></xbrli:unit>
        <xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
      </ix:resources><ix:hidden>
        <ix:nonFraction contextRef="taxable" unitRef="otherUnit" name="gaap:Income">12</ix:nonFraction>
      </ix:hidden></ix:header>
      <p>Class A shares  <ix:nonFraction contextRef="cover" unitRef="shares" name="gaap:Shares">43</ix:nonFraction> outstanding.</p>
      <table><tr><td>Income</td><td><ix:nonFraction contextRef="parent" unitRef="base" name="gaap:Income"
      sign="-" scale="6">12</ix:nonFraction></td>
      <td><ix:nonFraction contextRef="other" unitRef="otherUnit" name="gaap:Income" scale="3">12</ix:nonFraction></td></tr>
      <tr><td>Taxable income</td><td><ix:nonFraction contextRef="taxable" unitRef="otherUnit" name="gaap:Income">
      12</ix:nonFraction></td></tr></table></body></html>""".encode()


def test_table_span_keeps_inline_amount_in_its_physical_column():
    document = reader_inventory._Document()
    document.feed(
        '<table><tr><th rowspan="2" colspan="2">Total assets</th><th>2025</th></tr>'
        '<tr><td><ix:nonfraction name="gaap:Assets">12</ix:nonfraction></td></tr></table>'
    )
    assert document.finish() == "[table]\nTotal assets |  | 2025\n |  | 12\n[/table]\n"
    assert set(document.coordinates) == {"2:2"}


@pytest.mark.parametrize(("cik", "other"), [(7, 19), (23, 41)])
def test_ixbrl_preserves_normalized_bytes_and_binds_physical_coordinates(tmp_path, cik, other):
    raw = _inline_html(cik, other)
    document = reader_inventory._Document()
    document.feed(raw.decode())
    content = document.finish()
    assert content == "Class A shares 43 outstanding.\n[table]\nIncome | 12 | 12\nTaxable income | 12\n[/table]\n"
    (tmp_path / reader_inventory.DIRECTORY).mkdir()
    source_id = "reader-inventory/source.txt"
    (tmp_path / source_id).write_bytes(content.encode())
    sidecar = reader_inventory.archive_document(tmp_path, source_id, "report.htm", raw)[0]
    assert reader_inventory.archive_document(tmp_path, source_id, "report.htm", raw)[0] == sidecar
    verify.write_json(
        tmp_path / reader_inventory.MANIFEST,
        {
            source_id: {
                **sidecar,
                "sha256": hashlib.sha256(content.encode()).hexdigest(),
            }
        },
    )
    loaded = reader_inventory.load(tmp_path)[source_id]
    assert loaded["content"] == content
    cells = loaded["cell_contexts"]
    assert set(cells) == {"0:15:17", "2:1", "2:2", "3:1"}
    assert cells["0:15:17"][0] == {
        "cik": cik,
        "start": "",
        "end": "2025-12-31",
        "dimensions": {},
        "scale": 0,
        "tag": "gaap:Shares",
        "unit": "shares",
        "value": "43",
        "text": "43",
        "format": "",
    }
    consolidated, rival, taxable = (cells[key][0] for key in ("2:1", "2:2", "3:1"))
    assert (consolidated["cik"], consolidated["unit"], consolidated["value"]) == (cik, "USD", "-12000000")
    assert consolidated["start"] == "2025-01-01"
    assert (rival["cik"], rival["unit"], rival["value"]) == (other, "EUR", "12000")
    assert taxable["dimensions"] == {"gaap:TaxAxis": "gaap:TaxableMember"}
    for suffix in (".html", ".cells.json"):
        artifact = tmp_path / (source_id + suffix)
        original = artifact.read_bytes()
        artifact.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="digest mismatch"):
            reader_inventory.load(tmp_path)
        artifact.write_bytes(original)


def test_unresolved_tag_remains_distinct_from_an_untagged_amount():
    from metis_lite import reader_ixbrl

    raw = _inline_html(7, 19).replace(b'scale="6"', b'scale="unsupported"')
    document = reader_inventory._Document()
    document.feed(raw.decode())
    document.finish()
    cells = reader_ixbrl.resolve(raw, document.coordinates)
    assert cells["2:1"] == []
    assert cells["2:2"][0]["scale"] == 3


def test_deere_style_units_and_unresolved_dimensions():
    from metis_lite import reader_ixbrl

    raw = (
        _inline_html(315189, 19)
        .replace(
            b'<xbrli:unit id="base"><xbrli:measure>iso:USD</xbrli:measure></xbrli:unit>',
            b'<xbrli:unit id="base"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso:USD</xbrli:measure>'
            b"</xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure>"
            b"</xbrli:unitDenominator></xbrli:divide></xbrli:unit>",
        )
        .replace(b"xbrldi:explicitMember", b"xbrldi:typedMember")
    )
    document = reader_inventory._Document()
    document.feed(raw.decode())
    document.finish()
    cells = reader_ixbrl.resolve(raw, document.coordinates)
    assert cells["2:1"][0]["unit"] == "USD/shares"
    assert cells["3:1"] == []


def test_effective_treasury_failure_is_frozen(tmp_path, monkeypatch):
    attempts = []

    def failed(run, day):
        attempts.append(day)
        return {"error": "Treasury is unavailable."}

    monkeypatch.setattr(validate_filing.treasury, "model_yield", failed)
    with validate_filing.frozen_treasury():
        result = validate_filing.treasury.model_yield(tmp_path, "2026-09-30")
        assert result == validate_filing.treasury.model_yield(tmp_path, "2026-09-30")
    assert attempts == ["2026-09-30"]
    assert json.loads((tmp_path / "treasury-ten-year-2026-09-30.json").read_bytes()) == result


def test_cached_jpm_filing_maps_bank_cells_without_rewriting_source(tmp_path):
    archive = os.environ.get("METIS_DEV_ARCHIVE")
    if not archive:
        pytest.skip("Set METIS_DEV_ARCHIVE to the private development archive to inspect JPMorgan offline.")
    url = "https://www.sec.gov/Archives/edgar/data/19617/000162828026008131/jpm-20251231.htm"
    raw = (Path(archive) / "cache/sec" / hashlib.sha256(url.encode()).hexdigest()[:32]).read_bytes()
    document = reader_inventory._Document()
    document.feed(raw.decode("utf-8-sig", errors="replace"))
    content = document.finish()
    directory = tmp_path / reader_inventory.DIRECTORY
    directory.mkdir()
    sid = "reader-inventory/jpm.txt"
    (tmp_path / sid).write_bytes(content.encode())
    sidecar = reader_inventory.archive_document(tmp_path, sid, url, raw)[0]
    digest = hashlib.sha256(content.encode()).hexdigest()
    verify.write_json(tmp_path / reader_inventory.MANIFEST, {sid: {**sidecar, "sha256": digest}})
    source = reader_inventory.load(tmp_path)[sid]
    assert source["content"] == content
    assert len(source["cell_contexts"]) > 7_000
    assert {fact["cik"] for facts in source["cell_contexts"].values() for fact in facts} == {19617}


@pytest.mark.parametrize(
    ("label", "printed", "value"),
    [
        ("num-dot-decimal", "1,234.56", "-123456"),
        ("num-comma-decimal", "1.234,56", "-123456"),
        ("unsupported", "1234.56", None),
    ],
)
def test_ixbrl_number_formats_agree_in_both_paths(label, printed, value):
    from metis_lite import meaning, reader_ixbrl

    raw = (
        _inline_html(7, 19)
        .replace(b"<html ", b'<html xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12" ', 1)
        .replace(
            b'sign="-" scale="6">12',
            f'sign="-" scale="2" format="ixt:{label}">{printed}'.encode(),
            1,
        )
    )
    document = reader_inventory._Document()
    document.feed(raw.decode())
    document.finish()
    cells = reader_ixbrl.resolve(raw, document.coordinates)["2:1"]
    facts = [fact for fact in meaning.InlineFiling(raw, 7).facts if fact["printed"] == printed]
    if value is None:
        assert not cells and not facts
    else:
        assert [(cell["value"], cell["scale"]) for cell in cells] == [(value, 2)]
        assert [(f["signed"], f["exponent"]) for f in facts] == [(float(value), 2)]
