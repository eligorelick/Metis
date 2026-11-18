from pathlib import Path
from typing import Any

import pytest

from metis_lite import sec
from metis_lite.sec import Filing, parse_index, select_filings, split_sections


def f(form: str, filed: str) -> Filing:
    return Filing(form, f"0000-{filed}-{form}", filed, filed, "doc.htm", "")


def test_select_filings_picks_latest_and_8ks_since_annual() -> None:
    filings = [
        f("10-K", "2025-01-10"), f("10-K", "2026-01-15"), f("10-Q", "2026-06-10"), f("10-Q", "2026-09-20"),
        f("DEF 14A", "2026-02-27"), f("8-K", "2025-12-01"), f("8-K", "2026-03-12"), f("8-K/A", "2026-04-01"),
        f("4", "2026-05-01"),
    ]  # fmt: skip
    chosen = select_filings(filings)
    assert [(c.form, c.filed) for c in chosen] == [
        ("10-K", "2026-01-15"), ("10-Q", "2026-09-20"), ("DEF 14A", "2026-02-27"),
        ("8-K", "2026-03-12"), ("8-K/A", "2026-04-01"),
    ]  # fmt: skip


def test_no_annual_report_is_refused() -> None:
    with pytest.raises(RuntimeError, match="10-K"):
        select_filings([f("40-F", "2026-03-01")])


DOC_10K = """Cover text
Item 1. | Business | 3
Item 1A. | Risk Factors | 9
Item 7. | Management's Discussion | 30
PART I
ITEM 1. BUSINESS
We sell widgets to many customers around the world, and this is a long business section.
More business text that is long enough to beat the contents entry.
ITEM 1A. RISK FACTORS
Risks are described here at length, with plenty of words in the section.
PART II
ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS
Revenue grew. Margins rose. The discussion continues for a while here.
"""


def test_split_sections_skips_contents_entries() -> None:
    parts = split_sections(DOC_10K, "10-K")
    keys = [k for k, _, _ in parts]
    assert keys == ["cover", "1", "1A", "7"]
    body = dict((k, t) for k, _, t in parts)
    assert body["1"].startswith("ITEM 1. BUSINESS")
    assert "Item 1A. | Risk Factors" in body["cover"]
    assert "Revenue grew" in body["7"]


def test_split_10q_tracks_parts() -> None:
    doc = "PART I\nItem 1. Financial Statements\nnumbers\nItem 2. MD&A\ntext\nPART II\nItem 1. Legal\nnone\nItem 1A. Risks\nrisk"
    keys = [k for k, _, _ in split_sections(doc, "10-Q")]
    assert keys == ["cover", "I-1", "I-2", "II-1", "II-1A"]


def test_no_headings_keeps_whole_document() -> None:
    assert split_sections("just text\n", "10-K") == [("full", "Full document", "just text\n")]


def test_parse_index_rows() -> None:
    page = """<table><tr><th>Seq</th></tr>
    <tr><td>1</td><td>FORM 8-K</td><td><a href="/ix?doc=/Archives/edgar/data/1/000/a.htm">a.htm</a></td><td>8-K</td></tr>
    <tr><td>2</td><td>PRESS RELEASE</td><td><a href="/Archives/edgar/data/1/000/ex991.htm">ex991.htm</a></td>
    <td>EX-99.1</td></tr></table>"""
    assert parse_index(page) == [
        ("8-K", "FORM 8-K", "/Archives/edgar/data/1/000/a.htm"),
        ("EX-99.1", "PRESS RELEASE", "/Archives/edgar/data/1/000/ex991.htm"),
    ]


def test_client_uses_cache_and_treats_html_as_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = sec.SecClient(tmp_path, contact="Test test@example.com", log=lambda *_: None)
    calls: list[str] = []

    def fake_fetch(url: str, expect_json: bool) -> bytes:
        calls.append(url)
        if len(calls) == 1:
            raise sec.SecRefused("HTTP 429")
        return b'{"a": 1}'

    monkeypatch.setattr(client, "_fetch", fake_fetch)
    clock = Clock()
    monkeypatch.setattr(sec.time, "time", clock.time)
    monkeypatch.setattr(sec.time, "sleep", clock.sleep)
    assert client.get_json("https://data.sec.gov/x.json") == {"a": 1}
    assert client.get_json("https://data.sec.gov/x.json") == {"a": 1}
    assert len(calls) == 2  # one refusal, one success, then the cache


def test_split_10q_without_part_heading_in_body() -> None:
    doc = (
        "PART I - FINANCIAL INFORMATION\nItem 1. | Financial Statements | 1\nPART II - OTHER INFORMATION\n"
        "Item 1. | Legal Proceedings | 30\nITEM 1 - CONDENSED CONSOLIDATED FINANCIAL STATEMENTS\nlots of numbers here\n"
        "ITEM 2.Management's Discussion and Analysis\nrevenue grew for many reasons that are described here\n"
        "PART II - OTHER INFORMATION\nITEM 1.LEGAL PROCEEDINGS\nnone at all\nITEM 2.UNREGISTERED SALES OF EQUITY\nbuybacks\n"
    )
    parts = {k: t for k, _, t in split_sections(doc, "10-Q")}
    assert "lots of numbers" in parts["I-1"]
    assert "revenue grew" in parts["I-2"]
    assert "none at all" in parts["II-1"]
    assert "buybacks" in parts["II-2"]


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.hooks: list[Any] = []

    def time(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s
        for hook in self.hooks:
            hook()
        self.hooks.clear()


def test_gate_spaces_requests_across_clients(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    monkeypatch.setattr(sec.time, "time", clock.time)
    monkeypatch.setattr(sec.time, "sleep", clock.sleep)
    a = sec.SecClient(tmp_path, contact="Test test@example.com")
    b = sec.SecClient(tmp_path, contact="Test test@example.com")  # stands for another process: same cache folder
    t0 = clock.now
    a._gate()
    b._gate()
    assert clock.now - t0 >= 0.5  # the second request waits for the first one's slot
    t1 = clock.now
    a._gate(refused_for=600)
    assert clock.now - t1 >= 600  # a refusal pauses every client
    t2 = clock.now
    a._with_gate(lambda g, now: g.update(refused_until=now + 2400))
    b._gate(refused_for=60)  # a shorter refusal later does not shorten the longer pause
    assert clock.now - t2 >= 2400
    t3 = clock.now
    clock.hooks.append(lambda: a._with_gate(lambda g, now: g.update(refused_until=now + 1200)))
    b._gate()  # while b waits for its slot, another process is refused: b must wait out the new pause
    assert clock.now - t3 >= 1200


def test_history_filings_are_the_two_earlier_annuals_and_last_years_releases() -> None:
    fs = [f("10-K", "2026-01-15"), f("10-K", "2025-01-13"), f("10-K", "2024-01-16"), f("10-K", "2023-01-17"),
          Filing("8-K", "a1", "2025-03-12", "2025-03-12", "d.htm", "2.02,9.01"),
          Filing("8-K", "a2", "2025-06-12", "2025-06-12", "d.htm", "5.02"),
          Filing("8-K", "a3", "2024-06-12", "2024-06-12", "d.htm", "2.02")]  # fmt: skip
    got = [(x.form, x.filed) for x in sec.history_filings(fs)]
    assert got == [("10-K", "2025-01-13"), ("10-K", "2024-01-16"), ("8-K", "2025-03-12")]


def test_rival_without_ticker_is_found_by_its_exact_name() -> None:
    class FakeClient:
        def get_json(self, url: str) -> dict[str, Any]:
            hits = [{"_id": "11", "_source": {"entity": "EXAMPLE RAIL HOLDINGS EXTRA CO"}},
                    {"_id": "22", "_source": {"entity": "EXAMPLE RAIL, LLC"}}]  # fmt: skip
            return {"hits": {"hits": hits}}

    client: Any = FakeClient()
    assert sec.lookup_cik_by_name(client, "Example Rail LLC (ER)") == 22
    assert sec.lookup_cik_by_name(client, "Example") is None


def test_foreign_annual_and_subsequent_current_filings() -> None:
    filings = [f("20-F", "2026-03-01"), f("6-K", "2026-04-01"), f("6-K", "2026-02-01")]
    assert select_filings(filings) == filings[:2]
