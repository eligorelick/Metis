import contextlib
import gzip
import hashlib
import json
import zlib
from pathlib import Path
from typing import Any

import pytest

from metis_lite import research, sec, web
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
        ("8-K", "2026-03-12"), ("8-K/A", "2026-04-01"), ("10-Q", "2026-06-10"),
    ]  # fmt: skip


def test_no_annual_report_is_refused() -> None:
    with pytest.raises(RuntimeError, match="10-K"):
        select_filings([f("40-F", "2026-03-01")])


def test_a_company_that_moved_to_a_new_sec_number_stops_with_that_reason() -> None:
    # ExxonMobil Holdings Corp files under a new number since 2026-07-01 and has no annual report there yet.
    moved, quarter, annual = f("8-K12B", "2026-07-01"), f("10-Q", "2026-08-03"), f("10-K", "2027-02-20")
    with pytest.raises(RuntimeError, match="No supported annual report .* new SEC number on 2026-07-01"):
        select_filings([quarter, moved])
    assert select_filings([annual, quarter, moved])[0] == annual
    with pytest.raises(RuntimeError, match=r"was found\.$"):
        select_filings([quarter])


def test_acquisition_keeps_current_annual_proxy_beside_a_newer_special_proxy() -> None:
    annual = f("10-K", "2026-10-07")
    prior = f("DEF 14A", "2025-12-04")
    current = f("DEF 14A", "2026-11-02")
    special = f("DEF 14A", "2026-11-20")
    chosen = select_filings([special, annual, prior, current])
    assert {record.accession for record in chosen} == {record.accession for record in (annual, prior, current, special)}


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


def test_a_stray_item_heading_inside_a_later_item_does_not_take_over_that_item() -> None:
    # Realty Income's 10-K: contents rows run on one line, and the statements index inside Item 8 has a line
    # "Item 1: Financial Statements" longer than the real Item 1. The longest-stretch rule saved the statements
    # as Item 1 and the business section inside Item 9C.
    doc = (
        "Cover\nItem 1: | Business | 3\nItem 8: | Financial Statements | 40\n"
        "Item 9C: | Disclosure Regarding Foreign Jurisdictions | 97 PART III Item 10: | Directors | 98\n"
        "Item 1: Business\n"
        + "We own net lease properties.\n" * 20
        + "Item 8: Financial Statements and Supplementary Data\n"
        + "Index to statements, page F-1\n" * 20
        + "Item 1: Financial Statements\n"
        + "Balance sheet row\n" * 60
        + "Item 9C: Disclosure Regarding Foreign Jurisdictions that Prevent Inspections\nNot applicable.\n"
    )
    parts = {key: body for key, _, body in split_sections(doc, "10-K")}
    assert list(parts) == ["cover", "1", "8", "9C"]
    assert parts["1"].startswith("Item 1: Business\nWe own net lease")
    assert "Balance sheet row" in parts["8"] and "Balance sheet row" not in parts["1"]
    assert parts["9C"].startswith("Item 9C: Disclosure") and "net lease" not in parts["9C"]


def test_repeated_page_headers_start_the_item_at_its_first_heading() -> None:
    doc = "ITEM 7. MD&A\nFirst page of the discussion.\n" + "ITEM 7. MD&A (continued)\nMore discussion.\n" * 5
    doc += "ITEM 8. FINANCIAL STATEMENTS\nNumbers.\n"
    parts = {key: body for key, _, body in split_sections(doc, "10-K")}
    assert parts["7"].startswith("ITEM 7. MD&A\nFirst page")


def test_cross_reference_at_wrapped_line_start_does_not_replace_a_filing_heading() -> None:
    text = (
        "Item 1A. Risk Factors\nReal risk disclosures.\n"
        "Item 15. Exhibits, Financial Statement Schedules.\nManagement discusses its outlook. Refer to\n"
        "Part I, Item 1A: Risk Factors on pages 10-37 of this Form 10-K for a further discussion of risks.\n"
        "Management expects these investments to increase costs during the coming year.\n"
    )
    sections = {key: body for key, _, body in split_sections(text, "10-K")}
    assert sections["1A"].startswith("Item 1A. Risk Factors\nReal risk disclosures.")
    assert "expects these investments" in sections["15"]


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


@pytest.mark.parametrize(("refusals", "works"), [(3, True), (10_000, False)], ids=["being-deleted", "no-access"])
def test_a_lock_that_is_being_deleted_is_waited_for(tmp_path: Path, monkeypatch, refusals: int, works: bool) -> None:
    """Windows denies access to a lock another download is just releasing. That must not stop a report."""
    client, opened, left = sec.SecClient(tmp_path, contact="t"), sec.os.open, iter(range(refusals))

    def deny(path, *args):
        """Refuse the lock as Windows does, a set number of times."""
        if str(path).endswith("_gate.lock") and next(left, None) is not None:
            raise PermissionError(13, "Permission denied", str(path))
        return opened(path, *args)

    monkeypatch.setattr(sec.os, "open", deny)
    monkeypatch.setattr(sec.time, "sleep", lambda seconds: None)
    with contextlib.nullcontext() if works else pytest.raises(PermissionError):
        client._gate()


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
    a._refuse(600)
    a._gate()
    assert clock.now - t1 >= 600  # a refusal pauses every client
    t2 = clock.now
    a._with_gate(lambda g, now: g.update(refused_until=now + 2400))
    b._refuse(60)  # a shorter refusal later does not shorten the longer pause
    b._gate()
    assert clock.now - t2 >= 2400
    t3 = clock.now
    clock.hooks.append(lambda: a._with_gate(lambda g, now: g.update(refused_until=now + 1200)))
    b._gate()  # while b waits for its slot, another process is refused: b must wait out the new pause
    assert clock.now - t3 >= 1200


class Reply:
    headers: dict[str, str] = {}

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    length = 0  # bytes the server announced but has not sent

    def read(self, _limit: int) -> bytes:
        return b'{"hits": {"hits": []}}'


class CutOff(Reply):
    length = 990


class EncodedReply(Reply):
    def __init__(self, body: bytes, encoding: str = ""):
        self.body = body
        self.headers = {"Content-Encoding": encoding}

    def read(self, limit: int) -> bytes:
        return self.body[:limit]


def flaky_sec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: list[Any]) -> tuple[Any, Clock, list]:
    """A client whose server raises or returns each listed failure in turn, then answers."""
    clock, calls, logged = Clock(), [], []
    monkeypatch.setattr(sec.time, "time", clock.time)
    monkeypatch.setattr(sec.time, "sleep", clock.sleep)

    def urlopen(request: Any, timeout: int) -> Reply:
        calls.append(request.full_url)
        failure = failures[len(calls) - 1] if len(calls) <= len(failures) else Reply()
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(sec.urllib.request, "urlopen", urlopen)
    client = sec.SecClient(tmp_path, contact="Test test@example.com", log=logged.append)
    return client, clock, [calls, logged]


def server_error(code: int) -> sec.urllib.error.HTTPError:
    return sec.urllib.error.HTTPError("https://efts.sec.gov/x", code, "Internal Server Error", {}, None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "failure",
    [server_error(500), server_error(502), server_error(504), sec.urllib.error.URLError("reset"), TimeoutError()],
)
def test_one_brief_sec_server_failure_is_retried_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    client, clock, (calls, logged) = flaky_sec(tmp_path, monkeypatch, [failure])
    start = clock.now
    assert client.get_json("https://efts.sec.gov/LATEST/search-index?keysTyped=TERRAPOWER") == {"hits": {"hits": []}}
    assert len(calls) == 2
    assert clock.now - start < 60  # seconds, not the ten-minute pause kept for a refusal
    assert logged and "retry" in logged[0]


def test_lasting_sec_outage_ends_with_a_readable_error_naming_the_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, (calls, _) = flaky_sec(tmp_path, monkeypatch, [server_error(500)] * 99)
    with pytest.raises(
        OSError, match=r"efts\.sec\.gov/y.*HTTPError 500"
    ):  # callers that tolerate a network failure still do
        client.get("https://efts.sec.gov/y")
    assert len(calls) == len(sec.RETRY_WAITS) + 1
    assert not list(tmp_path.glob("*.url"))  # nothing was cached


def test_document_cut_off_part_way_is_asked_for_again_not_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, (calls, _) = flaky_sec(tmp_path, monkeypatch, [CutOff()])
    assert client.get("https://www.sec.gov/Archives/filing.htm") == Reply().read(0)
    assert len(calls) == 2  # the first answer ended before the announced length: a saved copy would never expire
    client, _, (calls, _) = flaky_sec(tmp_path / "lasting", monkeypatch, [CutOff()] * 9)
    with pytest.raises(OSError, match="IncompleteRead"):
        client.get("https://www.sec.gov/Archives/filing.htm")
    assert not list((tmp_path / "lasting").glob("*.url"))


@pytest.mark.parametrize(
    "damaged",
    [
        EncodedReply(b""),
        EncodedReply(b'{"hits":'),
        EncodedReply(b"unreadable", "unknown"),
        EncodedReply(gzip.compress(Reply().read(0))[:-6], "gzip"),
        EncodedReply(zlib.compress(Reply().read(0))[:-1], "deflate"),
    ],
)
def test_sec_retries_incomplete_responses_before_caching(tmp_path, monkeypatch, damaged):
    url = "https://data.sec.gov/fixture.json"
    client, _, (requests, _) = flaky_sec(tmp_path, monkeypatch, [damaged])
    assert client.get_json(url) == client.get_json(url) == {"hits": {"hits": []}}
    assert requests == [url, url]
    assert (tmp_path / hashlib.sha256(url.encode()).hexdigest()[:32]).read_bytes() == Reply().read(0)


def test_sec_cache_recovers_from_a_truncated_file_and_decodes_deflate(tmp_path, monkeypatch):
    url = "https://data.sec.gov/fixture.json"
    path = tmp_path / hashlib.sha256(url.encode()).hexdigest()[:32]
    path.write_bytes(b'{"saved":')
    client, _, (requests, _) = flaky_sec(tmp_path, monkeypatch, [EncodedReply(zlib.compress(b'{"ok":1}'), "deflate")])
    assert client.get_json(url) == {"ok": 1}
    assert requests == [url]
    assert path.read_bytes() == b'{"ok":1}'


def test_failed_refresh_preserves_a_complete_cached_filing(tmp_path, monkeypatch):
    url = "https://data.sec.gov/filing.htm"
    path = tmp_path / hashlib.sha256(url.encode()).hexdigest()[:32]
    path.write_bytes(b"original")
    bad = EncodedReply(gzip.compress(b"new filing")[:-4], "gzip")
    client, clock, _ = flaky_sec(tmp_path, monkeypatch, [bad] * 9)
    clock.now = path.stat().st_mtime + 1
    with pytest.raises(ConnectionError):
        client.get(url, max_age=0)
    assert path.read_bytes() == b"original"


@pytest.mark.parametrize(("body", "reason"), [(b'{"cik":22}', "another issuer"), (b"[]", "JSON object")])
def test_invalid_issuer_response_cannot_replace_a_valid_cache(tmp_path, monkeypatch, body, reason):
    url = sec.SUBMISSIONS + "CIK0000000011.json"
    path = tmp_path / hashlib.sha256(url.encode()).hexdigest()[:32]
    path.write_bytes(b'{"cik":11}')
    client, _, _ = flaky_sec(tmp_path, monkeypatch, [EncodedReply(body)])
    with pytest.raises(ValueError, match=reason):
        client.get_json(url, max_age=0)
    assert path.read_bytes() == b'{"cik":11}'


def test_interactive_refusal_keeps_the_shared_pause_without_blocking_the_interface(tmp_path, monkeypatch):
    client, clock, (calls, _) = flaky_sec(tmp_path, monkeypatch, [server_error(429)])
    interactive = sec.SecClient(tmp_path, contact=client.contact, waits=())
    start = clock.now
    with pytest.raises(sec.SecRefused):
        interactive.get("https://www.sec.gov/files/company_tickers.json")
    with pytest.raises((ConnectionError, sec.SecRefused)):
        interactive.get("https://www.sec.gov/files/company_tickers.json")
    assert clock.now == start and len(calls) == 1
    client.get("https://data.sec.gov/fixture.json")
    assert clock.now - start == sec.REFUSAL_WAITS[0] and len(calls) == 2


def test_a_refused_address_that_an_agent_chose_stops_no_other_request(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGAR_CONTACT", "Test test@example.com")
    monkeypatch.setattr(web, "public_host", lambda _: True)
    page = EncodedReply(b"<html><title>Exhibit 99.1</title><p>" + b"Net sales rose. " * 40 + b"</p></html>")
    client, clock, (calls, _) = flaky_sec(tmp_path / "sec", monkeypatch, [server_error(403), page, server_error(429)])
    start, base = clock.now, "https://www.sec.gov/Archives/edgar/data/1/"
    assert "403" in web.fetch_page(base + "000000000126000002.txt", tmp_path, tmp_path)["error"]
    assert web.fetch_page(base + "000000000126000003/ex99.htm", tmp_path, tmp_path)["title"] == "Exhibit 99.1"
    assert clock.now - start < 5 and "could not open: 1." in research.unopened_pages(tmp_path)
    # A limit on all requests still pauses every process, but the agent hears of it at once.
    for name in ("000000000126000004/a.htm", "000000000126000004/b.htm"):
        assert "error" in web.fetch_page(base + name, tmp_path, tmp_path)
    assert clock.now - start < 5 and len(calls) == 3
    client.get(base + "000000000126000005/c.htm")
    assert clock.now - start >= sec.REFUSAL_WAITS[0]


def test_an_html_block_page_with_http_success_is_never_cached_as_filing_data(tmp_path, monkeypatch):
    client, _, _ = flaky_sec(tmp_path, monkeypatch, [EncodedReply(b"  <html>Request limit</html>")])
    interactive = sec.SecClient(tmp_path, contact=client.contact, waits=())
    with pytest.raises(sec.SecRefused, match="HTML"):
        interactive.get_json("https://data.sec.gov/fixture.json")
    assert not list(tmp_path.glob("*.url"))


def test_ambiguous_ticker_cannot_select_the_first_issuer(tmp_path, monkeypatch):
    rows = {"1": {"ticker": "AAA-B", "cik_str": 2}, "2": {"ticker": "AAA-B", "cik_str": 1}}
    client = sec.SecClient(tmp_path, contact="Test fixture")
    monkeypatch.setattr(client, "get_json", lambda *_: rows)
    with pytest.raises(RuntimeError, match="ticker AAA.B"):
        sec.lookup_cik(client, "AAA.B")


def test_bounded_response_is_complete_before_and_after_decompression():
    from metis_lite.source_records import response_body

    assert response_body(EncodedReply(b"1234"), 4) == b"1234"
    assert response_body(EncodedReply(gzip.compress(b"1234"), "gzip"), 64, 4) == b"1234"
    with pytest.raises(OSError):
        response_body(EncodedReply(b"12345"), 4)
    with pytest.raises(OSError):
        response_body(EncodedReply(gzip.compress(b"12345"), "gzip"), 64, 4)


def test_refusal_from_the_server_waits_ten_minutes_and_then_longer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, clock, (calls, logged) = flaky_sec(tmp_path, monkeypatch, [server_error(429), server_error(503)])
    start = clock.now
    assert client.get("https://www.sec.gov/Archives/filing.htm") == Reply().read(0)
    assert len(calls) == 3 and clock.now - start >= 600 + 1200
    assert all("refused" in line for line in logged)
    client, clock, (calls, _) = flaky_sec(tmp_path / "blocked", monkeypatch, [server_error(403)] * 9)
    start = clock.now
    with pytest.raises(sec.SecRefused):
        client.get("https://www.sec.gov/Archives/filing.htm")
    assert len(calls) == 4 and clock.now - start >= 600 + 1200 + 2400
    pause = json.loads((tmp_path / "blocked" / "_gate.json").read_text(encoding="utf-8"))["refused_until"]
    assert pause - clock.now >= 2400  # other processes using this cache stay paused after this one gives up


def test_malformed_address_fails_at_once_and_a_damaged_body_is_asked_for_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, (calls, _) = flaky_sec(tmp_path, monkeypatch, [sec.http.client.InvalidURL("a space")] * 9)
    with pytest.raises(sec.http.client.InvalidURL):
        client.get("https://www.sec.gov/Archives/bad address.htm")
    assert len(calls) == 1  # asking again cannot help
    client, _, (calls, _) = flaky_sec(tmp_path, monkeypatch, [sec.zlib.error("invalid stored block lengths")])
    assert client.get("https://www.sec.gov/Archives/filing.htm") == Reply().read(0)
    assert len(calls) == 2


def test_client_for_a_waiting_person_does_not_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, clock, (calls, _) = flaky_sec(tmp_path, monkeypatch, [server_error(500)] * 9)
    patient, start = sec.SecClient(tmp_path, contact="Test test@example.com", log=lambda *_: None, waits=()), clock.now
    with pytest.raises(ConnectionError):
        patient.get("https://www.sec.gov/files/company_tickers.json")
    assert len(calls) == 1 and clock.now - start < 2


def test_rival_lookup_stops_on_a_refusal_and_skips_only_an_unknown_company(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EDGAR_CONTACT", "Test test@example.com")

    def refused(*_: Any) -> Any:
        raise sec.SecRefused("HTTP 403")

    monkeypatch.setattr(sec, "ticker_directory", lambda _: {"OTHR": (7, "Other Corp")})
    monkeypatch.setattr(sec, "lookup_cik_by_name", refused)
    with pytest.raises(sec.SecRefused):  # dropping the rival would hide the refusal and repeat it for the next one
        sec.find_rival("Private Rival", "", tmp_path, lambda *_: None)
    monkeypatch.setattr(sec, "lookup_cik_by_name", lambda *_: None)
    for ticker in ("NOPE", ""):
        found = sec.find_rival("Private Rival", ticker, tmp_path, lambda *_: None)
        assert (found["ticker"], found["report"], found["no_report"]) == (ticker, None, "filing")
    monkeypatch.setattr(sec, "ticker_directory", refused)
    with pytest.raises(sec.SecRefused):
        sec.find_rival("Listed Rival Inc.", "LSTD", tmp_path, lambda *_: None)


def test_missing_sec_document_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, (calls, _) = flaky_sec(tmp_path, monkeypatch, [server_error(404)])
    with pytest.raises(OSError, match=r"Archives/missing\.htm.*HTTPError 404"):
        client.get("https://www.sec.gov/Archives/missing.htm")
    assert len(calls) == 1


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


@pytest.mark.parametrize("newly_listed", [False, True])
def test_the_dates_of_the_companys_own_filings_of_three_years_are_saved(tmp_path, monkeypatch, newly_listed) -> None:
    """The SEC also lists holders' reports and activists' letters there, and some lists reach back ten years."""
    rows = [("PX14A6G", "0000000009-26-000002", "2026-02-20"), ("10-K", "0000000001-26-000001", "2026-02-01"),
            ("8-K/A", "0000000001-25-000005", "2025-01-14"), ("SC 13G", "0000000009-25-000001", "2025-01-10"),
            ("10-K", "0000000001-25-000001", "2025-01-05"), ("10-K", "0000000001-24-000001", "2024-02-01"),
            ("NT 10-Q", "0000000001-23-000009", "2023-12-01")]  # fmt: skip
    rows = [row for row in rows if not newly_listed or row[2] != "2024-02-01"]
    columns = dict(zip(("form", "accessionNumber", "filingDate"), map(list, zip(*rows, strict=True)), strict=True))
    recent = columns | {"reportDate": [""] * len(rows), "primaryDocument": ["a.htm"] * len(rows)}
    monkeypatch.setattr(sec, "edgar_contact", lambda: "test@example.com")
    monkeypatch.setattr(sec, "lookup_cik", lambda *_: 1)
    monkeypatch.setattr(sec.SecClient, "get_json", lambda *_: {"filings": {"recent": recent}})
    monkeypatch.setattr(sec, "_save_filing", lambda *_, **__: None)
    sec.current_filings("EXM", tmp_path, tmp_path, lambda _: None, as_of="2026-03-01")
    saved = json.loads((tmp_path / "sources/sec_dates.json").read_bytes())
    first = "2023-12-01" if newly_listed else "2024-02-01"  # with two annual reports, nothing is too old
    assert sorted(saved.values()) == [first, "2025-01-05", "2025-01-14", "2026-02-01"]


def test_tsm_style_foreign_annual_is_required_and_selects_only_its_filing_family() -> None:
    annual, release, missing = (
        Filing(form, f"0001046179-26-00000{i}", filed, filed, f"tsm-{form.lower()}.htm", "")
        for i, (form, filed) in enumerate((("20-F", "2026-04-17"), ("6-K", "2026-07-16"), ("8-K", "2026-08-01")), 1)
    )
    with pytest.raises(RuntimeError, match="No supported annual"):
        select_filings([release])
    assert select_filings([release, missing, annual]) == [annual, release]


def test_history_reads_archived_annuals_at_the_saved_run_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def columns(*dates: str) -> dict[str, Any]:
        return {
            "form": ["10-K"] * len(dates),
            "accessionNumber": list(dates),
            "filingDate": list(dates),
            "reportDate": list(dates),
            "primaryDocument": ["report.htm"] * len(dates),
        }

    submissions = {
        "filings": {
            "recent": columns("2027-02-01", "2026-02-01"),
            "files": [
                {"name": "old.json", "filingFrom": "2024-01-01", "filingTo": "2025-12-31"},
                {"name": "older.json", "filingFrom": "2020-01-01", "filingTo": "2023-12-31"},
            ],
        }
    }
    replies = {"CIK0000000001.json": submissions, "old.json": columns("2025-02-01", "2024-02-01")}
    monkeypatch.setattr(sec, "edgar_contact", lambda: "test@example.com")
    monkeypatch.setattr(sec.SecClient, "get_json", lambda self, url: replies[url.rsplit("/", 1)[-1]])
    saved = []
    monkeypatch.setattr(sec, "_save_filing", lambda client, f, *args, **kwargs: saved.append(f.accession))
    (tmp_path / "sources").mkdir()
    assert sec.add_history(1, tmp_path, tmp_path, as_of="2026-11-01") == 2
    assert saved == ["2025-02-01", "2024-02-01"]


def test_current_selection_includes_intervening_disclosures_and_amendments() -> None:
    annual = f("10-K", "2026-02-01")
    earlier = f("10-Q", "2026-05-01")
    revised = f("10-Q/A", "2026-05-15")
    later = f("10-Q", "2026-08-01")
    amended = f("10-K/A", "2026-02-18")
    result = select_filings([annual, earlier, amended, revised, later])
    assert len(result) == len(set(row.accession for row in result)) == 5


def test_filing_history_resume_keeps_current_checkpoint_and_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metis_lite import pipeline, sec

    def rows(*years: int) -> dict[str, list[str]]:
        return {
            "form": ["10-K"] * len(years),
            "accessionNumber": [f"0000000001-{year % 100}-000001" for year in years],
            "filingDate": [f"{year}-02-01" for year in years],
            "reportDate": [f"{year - 1}-12-31" for year in years],
            "primaryDocument": [f"annual{year}.htm" for year in years],
        }

    cutoff = "2026-11-01"
    subs = {
        "cik": 1,
        "name": "Example",
        "filings": {
            "recent": rows(2027, 2026),
            "files": [{"name": "old.json", "filingFrom": "2024-01-01", "filingTo": "2025-12-31"}],
        },
    }
    requests: list[str] = []
    interrupted = False

    def cached(self: sec.SecClient, url: str, *args: Any, **kwargs: Any) -> bytes:
        name = url.rsplit("/", 1)[-1]
        requests.append(name)
        if name == "annual2024.htm" and interrupted:
            raise FileNotFoundError("missing historical body")
        replies = {
            "company_tickers.json": {"0": {"cik_str": 1, "ticker": "EXM"}},
            "CIK0000000001.json": subs,
            "old.json": rows(2025, 2024),
        }
        if name in replies:
            return json.dumps(replies[name]).encode()
        assert name in {f"annual{year}.htm" for year in (2026, 2025, 2024)}
        return f"<p>Item 1. Business</p><p>{name}</p>".encode()

    monkeypatch.setattr(sec.SecClient, "get", cached)
    monkeypatch.setattr(sec, "edgar_contact", lambda: "fixture@example.com")
    monkeypatch.setattr(pipeline.structured, "download", lambda *a, **k: 0)
    baseline, resumed = tmp_path / "complete", tmp_path / "resumed"
    pipeline._prepare_filings("EXM", baseline, tmp_path, cutoff, lambda _: None)
    assert requests.count("old.json") == requests.count("CIK0000000001.json") == 1
    interrupted = True
    with pytest.raises(FileNotFoundError, match="missing historical body"):
        pipeline._prepare_filings("EXM", resumed, tmp_path, cutoff, lambda _: None)
    assert json.loads((resumed / "company.json").read_bytes())["as_of"] == cutoff
    assert [source["filed"] for source in sec._read_index(resumed)] == ["2026-02-01"]
    interrupted = False
    requests.clear()
    pipeline._prepare_filings("EXM", resumed, tmp_path, "2027-05-10", lambda _: None)
    assert "annual2027.htm" not in requests and "annual2026.htm" not in requests
    for source in baseline.rglob("*"):
        if source.is_file():
            assert source.read_bytes() == (resumed / source.relative_to(baseline)).read_bytes()


def test_a_joint_filings_exhibit_is_saved_under_the_issuers_own_address(tmp_path):
    # DUK, December 2026: the index of an 8-K filed with subsidiaries linked a subsidiary's copy of each exhibit, and
    # the report was refused for citing evidence from another issuer.
    f = Filing("8-K", "0001104659-26-128747", "2026-11-17", "2026-11-17", "main.htm", "8.01")
    index = '<tr><td>2</td><td>Release</td><td><a href="/Archives/edgar/data/17797/000110465926128747/ex99.htm">x</a></td><td>EX-99.1</td></tr>'

    class Client:
        urls: list[str] = []

        def get(self, url):
            self.urls.append(url)
            return index.encode() if url.endswith("-index.htm") else b"<p>Text</p>"

    (tmp_path / "sources" / "sec").mkdir(parents=True)
    saved: list[Any] = []
    sec._save_filing(Client(), f, 1326160, tmp_path, saved)  # type: ignore[arg-type]
    assert all("/data/1326160/" in s["url"] for s in saved) and len(saved) == 2


def test_a_filing_that_prints_items_out_of_form_order_keeps_every_item() -> None:
    # Cross-reference 10-Ks (GE, large banks) print Risk Factors after the financial statements.
    doc = (
        "Item 7. Management's Discussion and Analysis\n" + "Discussion of results.\n" * 40
        + "Item 8. Financial Statements\n" + "Statement row.\n" * 40
        + "Item 1A. Risk Factors\n" + "A real risk.\n" * 40
    )  # fmt: skip
    parts = {key: body for key, _, body in split_sections(doc, "10-K")}
    assert set(parts) == {"7", "8", "1A"} and parts["1A"].startswith("Item 1A. Risk Factors\nA real risk.")


def test_an_out_of_order_item_does_not_let_a_stray_heading_take_over_another_item() -> None:
    doc = (
        "Item 1: Business\n" + "We own net lease properties.\n" * 100
        + "Item 8: Financial Statements and Supplementary Data\n" + "Index to statements, page F-1\n" * 20
        + "Item 1: Financial Statements\n" + "Balance sheet row\n" * 60
        + "Item 1A: Risk Factors\n" + "A real risk.\n" * 40
    )  # fmt: skip
    parts = {key: body for key, _, body in split_sections(doc, "10-K")}
    assert parts["1"].startswith("Item 1: Business\nWe own net lease") and "Balance sheet row" in parts["8"]
    assert parts["1A"].startswith("Item 1A: Risk Factors")


def test_a_heading_followed_by_a_table_row_is_not_a_contents_entry() -> None:
    doc = "Item 2. Properties | Location | 123 Main St | Reno\n" + "We lease offices.\n" * 30
    doc += "Item 3. Legal Proceedings\nNone.\n"
    parts = {key: body for key, _, body in split_sections(doc, "10-K")}
    assert parts["2"].startswith("Item 2. Properties | Location | 123 Main St")
