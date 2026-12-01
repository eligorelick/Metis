"""An archived peer filing enters publication through the ordinary financial stage."""

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from metis_lite import binding, contexts, financial_history, pipeline, sec, verify


@pytest.mark.parametrize(("ticker", "cik"), [("SUB", 10), ("QCOM", 804328)])
def test_named_peer_uses_only_its_saved_annual_accession(tmp_path: Path, monkeypatch, ticker, cik):
    company = {"ticker": ticker, "cik": cik, "name": "Subject", "reporting_currency": "USD", "as_of": "2026-03-31"}
    report = {"ticker": "PEER", "cik": 20, "filed": "2026-02-01", "period": "2025-12-31"}
    accession = "0000000020-26-000001"
    url = f"https://www.sec.gov/Archives/edgar/data/20/{accession.replace('-', '')}/annual.htm"
    source = "sources/sec/rival-PEER_annual_main.txt"
    rival = {"ticker": "PEER", "name": "Peer", "claim": "peers.c1", "basis": "pay peer named in the proxy statement"}
    claim = {"id": "peers.c1", "type": "claim", "agent": "peers", "status": "kept", "text": "Peer", "passage": "Peer"}
    (tmp_path / source).parent.mkdir(parents=True)
    (tmp_path / source).write_text("Peer", encoding="utf8")
    filing = dict(
        id=source,
        kind="sec",
        form="20-F",
        filer="Peer",
        rival="PEER",
        accession=accession,
        url=url,
        filed=report["filed"],
        period=report["period"],
        title="Annual report",
    )
    verify.write_json(tmp_path / "sources/sec_index.json", [filing])
    rivals = [{**rival, "report": report}]  # older runs stored the accession only on the source
    verify.write_json(tmp_path / "rivals.json", rivals)
    cache = tmp_path / "cache/sec"
    cache.mkdir(parents=True)
    path = cache / hashlib.sha256(sec.COMPANY_FACTS.format(20).encode()).hexdigest()[:32]

    def annual(year, value, accn=accession):
        return dict(
            start=f"{year}-01-01", end=f"{year}-12-31", filed=report["filed"], accn=accn, val=value, form="20-F"
        )

    feed = {
        "cik": 20,
        "facts": {
            "ifrs-full": {
                "Revenue": {
                    "units": {"CAD": [annual(2023, 80), annual(2024, 100, "0000000020-25-000001"), annual(2025, 120)]}
                },
                "ProfitLossFromOperatingActivities": {"units": {"CAD": [annual(2025, 30)]}},
                "DilutedEarningsLossPerShare": {"units": {"CAD/shares": [annual(2025, 3)]}},
            }
        },
    }
    path.write_text(json.dumps(feed), encoding="utf8")
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    items = [claim, {"type": "figure", "company": "PEER", "id": "rivals.legacy"}]
    own, _, checks = pipeline.financial_figures(tmp_path, company, items, print, validate_authority=True)
    assert not own
    peers = pipeline.own_figures(items, rival=True)
    sources = verify.load_sources(tmp_path)
    authorities = binding.authorities(items, sources, company)
    assert set(authorities) == {row["id"] for row in peers}
    assert {a["accession"] for a in authorities.values()} == {accession}
    assert all(sources[a["source"]]["url"] == url and a["cik"] == "20" for a in authorities.values())
    assert {a["unit"] for a in authorities.values()} == {"CAD", "CAD/shares"}
    assert not any(a["end"].startswith("2024") for a in authorities.values())
    calcs = [asdict(k) for k in contexts.checked(financial_history.rival_calcs(peers), peers, checks["figure_checks"])]
    row = pipeline.rival_table(company, rivals, items, calcs, own)[1]
    assert row["basis"]["text"] == rival["basis"]
    assert row["revenue"]["text"] == "CAD 120 (not comparable with USD revenue: reported in CAD)"
    assert row["margin"]["text"] == "25.0%"
    assert not row["growth"]["text"] and row["pe"] == {"text": "—", "cites": []}
    assert set(binding.calc_authorities(calcs, authorities)) == set(row["revenue"]["cites"] + row["margin"]["cites"])
    fig = peers[0]
    assert not binding.authorities([{**fig, "company": "OTHER"}], sources, company)
    before = [r["id"] for r in items]
    pipeline.financial_figures(tmp_path, company, items, print)
    assert [r["id"] for r in items] == before

    for unavailable in ({**company, "as_of": "2026-01-01"}, {**company, "excluded_accessions": [accession]}):
        pipeline.financial_figures(tmp_path, unavailable, items, print)
        assert not pipeline.own_figures(items, rival=True)
    feed["cik"] = 30
    path.write_text(json.dumps(feed), encoding="utf8")
    pipeline.financial_figures(tmp_path, company, items, print)
    assert not pipeline.own_figures(items, rival=True)
