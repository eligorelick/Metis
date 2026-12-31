"""Which named rivals reach the comparison table, whose figures stand beside each name, and what the table says."""

import json
from dataclasses import asdict

import pytest
import test_report_integrity

from metis_lite import (
    financial_history,
    market_metrics,
    pipeline,
    publication,
    report,
    report_inputs,
    research,
    sec,
    structured,
    verify,
    writer,
)

ANNUAL, ELSEWHERE, PAY = (
    "competitor named in the annual report",
    "named as a competitor elsewhere",
    "pay peer named in the proxy statement",
)
SUBJECT = dict(ticker="EXM", listed_tickers=["EXM"], cik=1, name="Example Co", as_of="2026-11-30", sic="7371")


def filer(cik, title, *tickers, former=(), form="10-K", filed="2026-02-20", text="", name=None, sic=""):
    return dict(
        cik=cik, title=title, tickers=tickers, former=former, form=form, filed=filed, text=text, name=name, sic=sic
    )


class FakeSec:
    """SEC answers built from a few made-up filers. An address nobody saved is a failed test, not a request."""

    filers: list = []
    requests = 0

    def __init__(self, cache_dir, contact=None, log=print, waits=()):
        self.log = log

    def get_json(self, url, max_age=None):
        if url.endswith("company_tickers.json"):
            rows = [dict(cik_str=f["cik"], ticker=t, title=f["title"]) for f in self.filers for t in f["tickers"]]
            return dict(enumerate(rows))
        if "search-index" in url:
            return {"hits": {"hits": [{"_id": str(f["cik"]), "_source": {"entity": f["title"]}} for f in self.filers]}}
        found = next(f for f in self.filers if f"CIK{f['cik']:010d}" in url)
        if "companyfacts" in url:
            return {"cik": found["cik"], "facts": {}}
        year = int(found["filed"][:4]) - 1
        recent = dict(form=[found["form"]], accessionNumber=[f"{found['cik']:010d}-26-000001"], items=[""],
                      filingDate=[found["filed"]], reportDate=[f"{year}-12-31"], primaryDocument=["annual.htm"])  # fmt: skip
        return {"cik": found["cik"], "sic": found["sic"], "name": found["name"] or found["title"], "formerNames": [{"name": n} for n in found["former"]],
                "filings": {"recent": recent, "files": []}}  # fmt: skip

    def get(self, url, max_age=None, expect_json=False):
        found = next(f for f in self.filers if f"/data/{f['cik']}/" in url)
        return "".join(f"<p>{line}</p>" for line in (found["text"] or "Annual report").split("\n")).encode()


@pytest.fixture
def choose(tmp_path, monkeypatch):
    """Run the real selection for the peers agent's rows and return the saved rivals."""

    def run(rows, filers=(), company=SUBJECT):
        monkeypatch.setattr(sec, "SecClient", FakeSec)
        monkeypatch.setattr(FakeSec, "filers", list(filers))
        (tmp_path / "agents").mkdir(exist_ok=True)
        (tmp_path / "rivals.json").unlink(missing_ok=True)
        named = [dict(name=n, ticker=t, basis=b, claim=c) for n, t, b, c in rows]
        (tmp_path / "agents/peers.json").write_text(json.dumps({"rivals": named}), encoding="utf-8")
        return pipeline.pick_rivals(tmp_path, company, tmp_path, lambda *_: None)

    return run


def listed(count, first=10):
    return [filer(i, f"Maker {chr(55 + i)} Inc", f"MK{chr(55 + i)}") for i in range(first, first + count)]


def test_competitors_come_before_pay_peers_and_eight_fit(choose, tmp_path):
    filers = listed(9)
    pay = [(f["title"], f["tickers"][0], PAY, f"P{i}") for i, f in enumerate(filers[:4])]
    news = [(f["title"], f["tickers"][0], ELSEWHERE, f"N{i}") for i, f in enumerate(filers[4:8])]
    own = [(filers[8]["title"], filers[8]["tickers"][0], ANNUAL, "A0")]
    chosen = choose([*pay, *news, *own], filers)
    assert [r["claim"] for r in chosen] == ["peers." + c for c in ("A0", "N0", "N1", "N2", "N3", "P0", "P1", "P2")]
    left = publication.left_out(tmp_path, SUBJECT, chosen, [])
    assert ("Maker D Inc", "limit") in left  # the ninth company is named, with the reason


def test_one_company_named_twice_keeps_both_claims_under_its_best_basis(choose):
    rows = [("Maker A Inc", "MKA", PAY, "P1"), ("Maker A", "MKA", ELSEWHERE, "N1"), ("Maker A Inc.", "", ANNUAL, "A1")]
    (only,) = choose(rows, listed(1))
    assert (only["basis"], only["claim"]) == (ANNUAL, "peers.A1")
    assert [n["claim"] for n in only["named"]] == ["peers.A1", "peers.N1", "peers.P1"]


def test_a_rival_stays_while_any_claim_naming_it_was_kept(choose):
    rows = [
        ("Maker A Inc", "MKA", ELSEWHERE, "N1"),
        ("Maker A Inc", "MKA", PAY, "P1"),
        ("Maker B Inc", "MKB", PAY, "P2"),
    ]
    chosen = choose(rows, listed(2))
    table = publication.rival_table(SUBJECT, chosen, [{"id": "peers.P1"}], [], [])
    assert [(r["name"], r["basis"]) for r in table[1:]] == [("Maker A Inc (MKA)", {"text": PAY, "cites": ["peers.P1"]})]
    assert len(publication.rival_table(SUBJECT, chosen, [{"id": "peers.N1"}], [], [])) == 2
    assert len(publication.rival_table(SUBJECT, chosen, [], [], [])) == 1


def test_saved_runs_with_one_claim_per_rival_still_read(tmp_path):
    old = [dict(name=n, ticker=t, basis=PAY, claim=f"peers.{t}", report={"ticker": t, "cik": c, "period": "2025-12-31"})
           for n, t, c in [("One", "ONE", 2), ("One B", "ONEB", 2), ("Two", "TWO", 3)]]  # fmt: skip
    (tmp_path / "rivals.json").write_text(json.dumps(old), encoding="utf-8")
    assert [r["ticker"] for r in pipeline.pick_rivals(tmp_path, SUBJECT, tmp_path, print)] == ["ONE", "TWO"]
    table = publication.rival_table(SUBJECT, old, [{"id": "peers.ONEB"}], [], [])
    assert [r["name"] for r in table[1:]] == ["One B (ONEB)"]


DIRECTORY = [
    filer(11, "TRACTOR SUPPLY CO /DE/", "TSCO"),
    filer(12, "Merck & Co., Inc.", "MRK"),
    filer(13, "PRUDENTIAL FINANCIAL INC", "PRU"),
    filer(14, "PRUDENTIAL PLC", "PUK", form="20-F"),
    filer(
        15, "Alphabet Inc.", "GOOGL", "GOOG", text="Google and Alphabet report together.\n" + "Google sells ads. " * 40
    ),
    filer(16, "Meta Platforms, Inc.", "META", former=["Facebook Inc"]),
    filer(
        17,
        "GENERAL ELECTRIC CO",
        "GE",
        text="General Electric Company operates as GE Aerospace (GE Aerospace or the Company). "
        + "GE Vernova left. " * 30,
    ),
    filer(18, "GE Vernova Inc.", "GEV"),
    filer(19, "MICROSOFT CORP", "MSFT", text="Microsoft Corp sells software. " * 50 + "LinkedIn is a network. " * 25),
    filer(
        20, "Maplebear Inc.", "CART", text="Maplebear Inc. (the \u201cCompany\u201d or \u201cInstacart\u201d) delivers."
    ),
    filer(21, "NOKIA CORP", "NOK", form="20-F"),
    filer(22, "JPMORGAN CHASE & CO", "JPM", sic="6021"),
    filer(23, "O REILLY AUTOMOTIVE INC", "ORLY"),
    filer(24, "ESTEE LAUDER COMPANIES INC", "EL"),
    filer(25, "Compass, Inc.", "COMP"),
    filer(26, "OLDFILER INC", filed="2019-02-20"),
    filer(27, "Banco Santander, S.A.", "SAN", form="20-F"),
    filer(28, "SANOFI", "SNY", form="20-F"),
    filer(29, "UNLISTED RAIL, LLC"),
    filer(30, "COCA COLA CO", "KO", text="Coca-Cola HBC is a bottler. " * 6 + "Coca-Cola sells drinks. " * 40),
    filer(31, "WIDE HOLDINGS INC", "WIDE", text="Acme Stores is a customer. " * 5),
    # The sentences below, and about how often each name is printed, come from the companies' own annual reports.
    filer(
        32, "PROCTER & GAMBLE Co", "PG", text='The terms "Company," "P&G," "we," "our" or "us" refer to the registrant.'
    ),
    filer(33, "JOHNSON & JOHNSON", "JNJ", text="Employees build skills on our learning platform, J&J Learn."),
    filer(34, "US BANCORP \\DE\\", "USB"),
    filer(
        35,
        "DEERE & CO",
        "DE",
        text="The terms \u201cJohn Deere,\u201d \u201cwe,\u201d or \u201cthe Company\u201d refer to Deere.",
    ),
    filer(
        36,
        "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD",
        "TSM",
        form="20-F",
        text="All references to \u201cwe,\u201d \u201cus,\u201d the \u201cCompany\u201d and\n\u201cTSMC\u201d are to Taiwan Semiconductor.",
    ),
    filer(
        37,
        "BERKSHIRE HATHAWAY INC",
        "BRK-B",
        text="Burlington Northern Santa Fe, LLC (\u201cBNSF\u201d) is a railroad. "
        + "Berkshire Hathaway reports. " * 79
        + "Berkshire invests. " * 200
        + "BNSF hauls. " * 86
        + "GEICO insures. " * 45,
    ),  # fmt: skip
    filer(
        38,
        "Walt Disney Co",
        "DIS",
        text="Walt Disney. " * 50 + "Disney. " * 200 + "Hulu streams. " * 62 + "ESPN. " * 49,
    ),
    filer(39, "Macy's, Inc.", "M", text="Macy\u2019s sells clothes. " * 227 + "Bloomingdale\u2019s does too. " * 40),
    filer(
        40,
        "General Motors Co",
        "GM",
        text="We provide financing through General Motors Financial Company, Inc. (GM Financial). "
        + "General Motors builds cars. " * 213
        + "GM sells cars. " * 112
        + "GM Financial lends. " * 247,
    ),  # fmt: skip
    filer(
        41,
        "AMAZON COM INC",
        "AMZN",
        text="We have three segments: North America, International, and Amazon Web Services (\u201cAWS\u201d). "
        + "Amazon.com sells. " * 56
        + "Amazon ships. " * 76
        + "AWS computes. " * 57,
    ),  # fmt: skip
    filer(
        42,
        "Lumen Technologies, Inc.",
        "LUMN",
        former=["CENTURYLINK, INC"],
        text='References in the Notes to "Level 3" refer to Level 3 Parent, LLC. '
        + "Lumen connects. " * 210
        + "Level 3 connects. " * 401,
    ),
    filer(43, "KOHLS Corp", "KSS", text="Kohl\u2019s sells clothes. " * 90 + "Sephora sells creams. " * 40),
    filer(
        44,
        "NEXTERA ENERGY INC",
        "NEE",
        former=["FPL GROUP INC"],
        text="Florida Power & Light Company (FPL) is a utility. "
        "Exhibits refer to \u201cFPL Group\u201d and \u201cFPL Group Capital,\u201d used before 2010. "
        + "NextEra Energy. "
        * 30,
    ),
    filer(45, "V F CORP", "VFC", text="VF sells shoes. " * 100 + "Vans sells shoes. " * 45),
    filer(46, "PULTEGROUP INC/MI/", "PHM"),
    filer(47, "FIRST BANCORP /NC/", "FBNC"),
    filer(48, "FIRST BANCORP /PR/", "FBP"),
    filer(
        49,
        "HORTON D R INC /DE/",
        "DHI",
        text="The terms \u201cD.R.\nHorton,\u201d the \u201cCompany,\u201d \u201cwe\u201d refer to it.",
    ),
]


@pytest.mark.parametrize(
    ("name", "ticker", "cik", "shown", "symbol"),
    [
        # A foreign company's home ticker is another company's US ticker.
        ("Tesco PLC", "TSCO", None, "Tesco PLC", ""),
        ("Merck KGaA", "MRK", None, "Merck KGaA", ""),
        ("Prudential plc", "PRU", 14, "Prudential plc", "PUK"),
        ("Sanofi", "SAN", 28, "Sanofi", "SNY"),
        ("Compass Group PLC", "COMP", None, "Compass Group PLC", ""),
        ("GE Vernova", "GE", 18, "GE Vernova", "GEV"),
        ("LinkedIn", "MSFT", None, "LinkedIn", ""),  # a business inside the filer is not the filer
        ("Coca-Cola HBC", "KO", None, "Coca-Cola HBC", ""),  # a separate company can carry the filer's name
        ("Acme Stores", "WIDE", None, "Acme Stores", ""),  # nor does a customer named a few times
        # Harmless differences keep the rival.
        ("Merck", "MRK", 12, "Merck", "MRK"),
        ("Prudential", "PRU", 13, "Prudential", "PRU"),
        ("Nokia Oyj", "NOK", 21, "Nokia Oyj", "NOK"),
        ("J.P. Morgan", "JPM", 22, "J.P. Morgan", "JPM"),
        ("O'Reilly", "ORLY", 23, "O'Reilly", "ORLY"),
        ("Est\u00e9e Lauder", "EL", 24, "Est\u00e9e Lauder", "EL"),
        ("Pulte", "PHM", 46, "Pulte", "PHM"),
        # A short name that the filer uses for itself.
        ("P&G", "PG", 32, "P&G", "PG"),
        ("J&J", "JNJ", 33, "J&J", "JNJ"),
        ("US Bank", "USB", 34, "US Bank", "USB"),
        ("U.S. Bank", "USB", 34, "U.S. Bank", "USB"),
        ("U.S. Bank", "", None, "U.S. Bank", ""),
        ("First Bank", "FBP", 48, "First Bank", "FBP"),
        ("GM", "GM", 40, "GM", "GM"),
        ("D.R. Horton", "DHI", 49, "D.R. Horton", "DHI"),
        ("TSMC", "TSM", 36, "TSMC", "TSM"),
        ("John Deere", "DE", 35, "John Deere", "DE"),
        ("GE Aerospace", "GE", 17, "GE Aerospace", "GE"),
        ("Instacart (Maplebear)", "CART", 20, "Instacart", "CART"),
        # The filer's own name stands before an earlier name or its main brand, so the reader sees whose figures these are.
        ("Google", "GOOGL", 15, "Alphabet Inc. (Google)", "GOOGL"),
        ("Facebook", "META", 16, "Meta Platforms, Inc. (Facebook)", "META"),
        ("CenturyLink", "LUMN", 42, "Lumen Technologies, Inc. (CenturyLink)", "LUMN"),
        # A business inside the filer gets no figures of the whole group, however often the filer names it.
        ("BNSF", "BRK.B", None, "BNSF", ""),
        ("GEICO", "BRK.B", None, "GEICO", ""),
        ("GEICO (Berkshire Hathaway)", "BRK.B", None, "GEICO", ""),
        ("Hulu", "DIS", None, "Hulu", ""),
        ("ESPN", "DIS", None, "ESPN", ""),
        ("Bloomingdale's", "M", None, "Bloomingdale's", ""),
        ("Sephora", "KSS", None, "Sephora", ""),
        ("GM Financial", "GM", None, "GM Financial", ""),
        ("AWS", "AMZN", None, "AWS", ""),
        ("Amazon Web Services", "AMZN", None, "Amazon Web Services", ""),
        ("Level 3", "LUMN", None, "Level 3", ""),
        ("Google Cloud", "GOOGL", None, "Google Cloud", ""),
        ("GE Appliances", "GE", None, "GE Appliances", ""),
        ("FPL", "NEE", None, "FPL", ""),
        ("Vans", "VFC", None, "Vans", ""),
        # A business in brackets after the company's name is left off the row that holds the company's figures.
        ("Berkshire Hathaway (GEICO)", "BRK.B", 37, "Berkshire Hathaway", "BRK.B"),
        ("Alphabet Inc. (Google Cloud)", "GOOGL", 15, "Alphabet Inc.", "GOOGL"),
        # Without a listed ticker the unique SEC name still finds the filer.
        ("Unlisted Rail LLC", "", 29, "Unlisted Rail LLC", "CIK29"),
        ("Prudential plc", "PRU.L", 14, "Prudential plc", "PUK"),
        ("Private Rival", "", None, "Private Rival", ""),
    ],
)
def test_a_ticker_counts_only_for_the_company_it_names(choose, name, ticker, cik, shown, symbol):
    (rival,) = choose([(name, ticker, ELSEWHERE, "N1")], DIRECTORY)
    assert ((rival["report"] or {}).get("cik"), rival["name"], rival["ticker"]) == (cik, shown, symbol)
    if cik is None:
        assert rival["no_report"] == ("ticker" if ticker else "filing")
    if cik is None and ticker:  # the note under the table can name the company the ticker belongs to
        title = next(f["title"] for f in DIRECTORY if ticker.replace(".", "-") in f["tickers"])
        assert rival["owner"] == sec.display_name(title)


def test_only_a_brand_row_says_its_figures_are_for_the_whole_company(choose):
    chosen = choose([("Google", "GOOGL", ELSEWHERE, "N1"), ("P&G", "PG", ELSEWHERE, "N2")], DIRECTORY)
    calcs = [dict(id=f"rival_{t}_revenue_2025-12-31", display="$1") for t in ("GOOGL", "PG")]
    table = publication.rival_table(SUBJECT, chosen, [{"id": "peers.N1"}, {"id": "peers.N2"}], calcs, [])
    page = report.rival_block(table)
    whole = report.REPORT_LABELS["rival_notes"]["whole group"]
    assert f"Read with care: Alphabet Inc. (Google) (GOOGL): {whole}. " in page and "P&amp;G (PG)" in page


def test_a_wrong_ticker_costs_no_company_its_place(choose):
    rows = [("Tesco PLC", "TSCO", ANNUAL, "A1"), ("Tractor Supply", "TSCO", ELSEWHERE, "N1"),
            ("Exmoor Foods plc", "EXM", ELSEWHERE, "N2"), ("Example Co", "XMPL", ELSEWHERE, "N3")]  # fmt: skip
    chosen = choose(rows, [*DIRECTORY, filer(1, "EXAMPLE CO", "EXM")])
    assert [(r["name"], r["ticker"]) for r in chosen] == [
        ("Tesco PLC", ""), ("Tractor Supply", "TSCO"), ("Exmoor Foods plc", "")]  # fmt: skip


def test_an_annual_report_older_than_fifteen_months_is_not_a_rivals_latest(choose):
    (old,) = choose([("Oldfiler Inc", "", ELSEWHERE, "N1")], DIRECTORY)
    assert old["report"] is None and old["no_report"] == "filing"


def test_an_sec_refusal_stops_the_selection(choose, monkeypatch):
    def refused(*_, **__):
        raise sec.SecRefused("HTTP 403")

    monkeypatch.setattr(FakeSec, "get_json", refused)
    with pytest.raises(sec.SecRefused):
        choose([("Maker A Inc", "MKA", ELSEWHERE, "N1")], listed(1))


def table_row(name, claim="peers.X", **cells):
    return {"name": name, "year": "2025-12-31", "basis": {"text": ELSEWHERE, "cites": [claim]},
            **{k: {"text": v, "cites": [k]} for k, v in cells.items()}}  # fmt: skip


def test_the_table_names_each_rival_left_out_with_the_reason(tmp_path):
    def rival(name, ticker, **extra):
        return dict(name=name, ticker=ticker, basis=ELSEWHERE, claim=f"peers.{name}", report=None, **extra)

    rivals = [
        rival("Shown", "SHN"),
        rival("Refused", "RFD"),
        rival("Crowded", "CRD"),
        rival("Mistaken", "", no_report="ticker", owner="Owner Inc"),
        rival("Private", "", no_report="filing"),
        rival("Offline", "OFF", no_report="download"),
        dict(rival("Blank", "BLK"), report={"cik": 9, "period": "2025-12-31"}),
    ]
    kept = [{"id": r["claim"]} for r in rivals if r["name"] not in ("Refused", "Crowded")]
    crowded = {"id": "peers.Crowded", "reason": verify.OVER_LIMIT}  # true, but its page had no quoted words left
    verify.write_json(tmp_path / "claims.json", [crowded, {"id": "peers.Refused", "reason": "checker: unsupported"}])
    calcs = [{"id": "rival_SHN_price_to_earnings", "display": "12.0x"}]
    table = publication.rival_table(SUBJECT, rivals, kept, calcs, [])
    left = publication.left_out(tmp_path, SUBJECT, rivals, table)
    assert left == [("Mistaken (Owner Inc)", "ticker"), ("Private", "filing"), ("Offline", "download"), ("Blank", "figures"),
                    ("Refused", "claim"), ("Crowded", "words")]  # fmt: skip
    page = report.rival_block(table, [*left, ("Tenth <b>", "limit")])
    note = page.partition("Named rivals left out: ")[2].partition(". ")[0]
    reasons = report.REPORT_LABELS["rival_left_out"]
    assert note.startswith(f"Mistaken (Owner Inc): {report.esc(reasons['ticker'])}; Private: {reasons['filing']}")
    assert f"Tenth &lt;b&gt;: {reasons['limit']}" in note
    assert "Named rivals left out" not in report.rival_block(table)
    assert "proxy statement" not in report.rival_block(table)  # a foreign company files none


def facts(year_ends, **amounts):
    """One filer's dollar figures as calculation inputs. Each year end carries its first day."""
    return [dict(id=f"PEER.{metric}_{end}", company="PEER", metric=metric, period_type="fiscal_year", period_start=start,
                 period_end=end, value=value, currency="USD", unit="USD", status="kept")
            for metric, values in amounts.items() for (start, end), value in zip(year_ends, values, strict=True)]  # fmt: skip


YEARS = [("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31")]
PEER = dict(name="Peer", ticker="PEER", basis=ELSEWHERE, claim="peers.X", report={"cik": 2, "period": "2025-12-31"})


def test_a_bank_table_marks_a_rival_whose_revenue_is_as_filed():
    figs = facts(YEARS, revenue=(80, 100), net_income=(20, 30))
    calcs = [asdict(k) for k in financial_history.rival_calcs(figs, True)]
    company = {**SUBJECT, "sic": "6021"}
    row = publication.rival_table(company, [PEER], [{"id": "peers.X"}], calcs, [])[1]
    assert (row["revenue"]["text"], row["growth"]["text"], row["margin"]["text"]) == ("$100", "25.0%", "30.0%")
    assert next(k for k in calcs if k["id"].startswith("rival_PEER_revenue_2"))["formula"] == "as reported"
    note = report.REPORT_LABELS["rival_notes"]["revenue as filed"]
    assert f"Peer (PEER): {note}" in report.rival_block([table_row("Bank", revenue="$1"), row])
    parts = facts(YEARS, net_interest_income=(40, 50), noninterest_income=(40, 50), net_income=(20, 30))
    calcs = [asdict(k) for k in financial_history.rival_calcs(parts, True)]
    row = publication.rival_table(company, [PEER], [{"id": "peers.X"}], calcs, [])[1]
    assert row["revenue"]["text"] == "$100" and "Read with care" not in report.rival_block([table_row("Bank"), row])


def test_a_bank_beside_a_company_that_is_no_bank_is_marked(choose):
    """JPMorgan stood beside PayPal with $182.45 billion of revenue and a blank margin, without a word."""
    rows = [("JPMorgan", "JPM", ELSEWHERE, "N1"), ("Coca-Cola", "KO", ELSEWHERE, "N2")]
    calcs = [dict(id=f"rival_{t}_revenue_2025-12-31", label="revenue", display="$1") for t in ("JPM", "KO")]
    kept = [{"id": "peers.N1"}, {"id": "peers.N2"}]
    note = report.REPORT_LABELS["rival_notes"]["bank rival"]
    table = publication.rival_table(SUBJECT, choose(rows, DIRECTORY), kept, calcs, [])
    assert f"Read with care: JPMorgan (JPM): {note}. " in report.rival_block(table)
    beside_a_bank = publication.rival_table({**SUBJECT, "sic": "6021"}, choose(rows, DIRECTORY), kept, calcs, [])
    assert note not in report.rival_block(beside_a_bank)


@pytest.mark.parametrize("interest", [False, True], ids=["card-network", "lender-without-fee-line"])
def test_a_bank_reads_filed_revenue_only_from_a_rival_without_interest_income(tmp_path, monkeypatch, interest):
    accession = "0000000002-26-000001"
    filing = dict(id="sources/sec/rival-PEER_10-K_2026-02-01_item-8.txt", kind="sec", form="10-K", filer="Peer", rival="PEER",
                  accession=accession, filed="2026-02-01", period="2025-12-31", title="Annual report",
                  url=f"https://www.sec.gov/Archives/edgar/data/2/{accession.replace('-', '')}/a.htm")  # fmt: skip
    (tmp_path / "sources/sec").mkdir(parents=True)
    (tmp_path / "sources/sec_index.json").write_text(json.dumps([filing]), encoding="utf-8")

    def tag(*values):
        return {"units": {"USD": [dict(start=s, end=e, filed="2026-02-01", accn=accession, val=v, form="10-K")
                                  for (s, e), v in zip(YEARS, values, strict=True)]}}  # fmt: skip

    gaap = {"Revenues": tag(80, 100), "NetIncomeLoss": tag(20, 30)}
    if interest:
        gaap["InterestIncomeExpenseNet"] = tag(40, 50)
    feed = {"cik": 2, "facts": {"us-gaap": gaap}}
    structured.cache_path(tmp_path, sec.COMPANY_FACTS.format(2)).write_text(json.dumps(feed), encoding="utf-8")
    rival = {**PEER, "report": dict(ticker="PEER", cik=2, filed="2026-02-01", period="2025-12-31", accession=accession)}
    rows = structured.peer_figures(tmp_path, tmp_path, {**SUBJECT, "sic": "6021"}, [rival])
    assert ("revenue" in {r["metric"] for r in rows}) is not interest
    assert "net_income" in {r["metric"] for r in rows}


def test_growth_across_a_53_week_year_is_marked_for_a_rival_and_the_company():
    weeks = [("2024-02-04", "2025-02-01"), ("2025-02-02", "2026-02-07")]
    figs = facts(weeks, revenue=(100, 104))
    calcs = [asdict(k) for k in financial_history.rival_calcs(figs)]
    own = [dict(f, company="", id="own" + f["id"]) for f in figs]
    calcs += [asdict(k) for k in financial_history.history(own, False)]
    labels = [k["label"] for k in calcs if "revenue_growth" in k["id"]]
    assert len(labels) == 2 and all("comparing a 53-week year with a 52-week year" in x for x in labels)
    peer = {**PEER, "report": {"cik": 2, "period": "2026-02-07"}}
    table = publication.rival_table(SUBJECT, [peer], [{"id": "peers.X"}], calcs, own)
    assert f"Example Co, Peer (PEER): {report.REPORT_LABELS['rival_notes']['53-week year']}" in report.rival_block(
        table
    )
    calcs = [asdict(k) for k in financial_history.rival_calcs(facts(YEARS, revenue=(100, 104)))]
    table = publication.rival_table(SUBJECT, [PEER], [{"id": "peers.X"}], calcs, [])
    assert report.REPORT_LABELS["rival_notes"]["53-week year"] not in report.rival_block(table)


def test_the_53_week_note_is_true_at_any_growth_rate():
    """At 3% growth the extra week moves growth by about 2 points, at Micron's 256% by about 7."""
    note = report.REPORT_LABELS["rival_notes"]["53-week year"]
    assert "point" not in note and "one of the two years has an extra week" in note


# Taiwan Semiconductor's cover, filed 2026-04-16: the table lists common shares, a note at the end the depositary shares.
FOOTNOTED = (
    """REGISTRATION STATEMENT PURSUANT TO SECTION 12(b) OR 12(g) OF THE SECURITIES EXCHANGE ACT OF 1934
Securities registered or to be registered pursuant to Section 12(b) of the Act:
Common Shares, par value NT$10.00 each* | TSM | The New York Stock Exchange, Inc.
Securities registered or to be registered pursuant to Section 12(g) of the Act:
None
"""
    + "Indicate by check mark whether the registrant has filed all reports. Yes No\n" * 45
    + """{}
TABLE OF CONTENTS
"""
    + "ITEM 4. | INFORMATION ON THE COMPANY | 14\n" * 12
    + "ITEM 12D. | AMERICAN DEPOSITARY SHARES | 73"
)
COVER = "Securities registered or to be registered pursuant to Section 12(b) of the Act:\n{}\nSecurities registered or to be " \
        "registered pursuant to Section 12(g) of the Act: None\nItem 12.D American Depositary Shares"  # fmt: skip


@pytest.mark.parametrize(
    ("form", "title", "depositary"),
    [
        ("10-K", "American Depositary Shares, each representing 13 ordinary shares", True),
        ("10-K", "ADSs, each representing 13 ordinary shares", True),
        ("10-K", "Ordinary shares, listed in connection with American\nDepositary Shares", True),
        ("20-F", "ADSs, each representing five ordinary shares", True),
        (
            "10-K",
            "Depositary Shares, each representing a 1/400th interest in a share of Series A Preferred Stock",
            False,
        ),
        ("10-K", "Common stock", False),
    ],
)
def test_a_cover_says_whether_the_quoted_share_is_a_depositary_share(form, title, depositary):
    assert sec._depositary(form, COVER.format(title)) is depositary


def test_a_note_at_the_end_of_the_cover_can_name_the_depositary_shares():
    note = """*Not for trading, but only in connection with the listing on the New York Stock Exchange, Inc. of American
Depositary Shares (\u201cADS\u201d) representing such Common Shares."""
    assert sec._depositary("20-F", FOOTNOTED.format(note)) is True
    assert sec._depositary("20-F", FOOTNOTED.format("")) is False  # the contents page alone proves nothing


@pytest.mark.parametrize("subject", [False, True])
@pytest.mark.parametrize("depositary", [False, True])
def test_no_pe_when_the_quoted_share_is_a_depositary_share(choose, depositary, subject):
    title = "American Depositary Shares, each representing two ordinary shares" if depositary else "Ordinary shares"
    text = COVER.format(title)
    foreign = filer(2, "PEER PLC", "PEER", form="20-F", text=text)
    (rival,) = choose([("Peer plc", "PEER", ELSEWHERE, "N1")], [foreign])
    assert rival["report"]["depositary"] is depositary  # every 20-F contents page mentions them, only a cover counts
    prices = [dict(date=day, price=30.0, source="Fixture closes") for day in ("2025-12-31", "2026-11-30")]
    eps = dict(
        id="e", metric="diluted_eps", period_type="fiscal_year", period_end="2025-12-31", unit="USD/shares", value=2.0
    )
    if subject:
        company = {**SUBJECT, "ticker": "PEER", "depositary": rival["report"]["depositary"]}
        found = market_metrics._price_to_earnings(company, prices, {"splits": []}, [dict(eps, company="")], company)
    else:
        closes = {"closes": {p["date"]: p["price"] for p in prices}, "splits": [], "source_url": "https://example.test"}
        snap = {"splits": [], "comparisons": {"PEER": closes}}
        found = market_metrics._price_to_earnings(rival, prices, snap, [dict(eps, company="PEER")], SUBJECT)
    assert (found is None) is depositary


ITEMS = "\n".join(f"Item {key}. {name}\n" + f"{name} text. " * 60 for key, name in
                  [("1", "Business"), ("1A", "Risk Factors"), ("7", "Management's Discussion"), ("8", "Financial Statements")])  # fmt: skip


def test_a_rivals_risk_factors_are_saved_and_come_last(choose, tmp_path):
    choose([("Maker A Inc", "MKA", ELSEWHERE, "N1")], [{**listed(1)[0], "text": ITEMS}])
    index = json.loads((tmp_path / "sources/sec_index.json").read_text(encoding="utf-8"))
    assert [s["id"].rpartition("_item-")[2] for s in index] == ["1.txt", "7.txt", "8.txt", "1A.txt"]


def test_risk_factors_take_only_the_room_the_other_rival_files_leave(tmp_path):
    sizes = {"A_item-1": 300_000, "A_item-1A": 400_000, "B_item-1": 300_000, "B_item-1A": 400_000}
    sources = []
    for name, size in sizes.items():
        (tmp_path / f"{name}.txt").write_text(name[0] * size, encoding="utf-8")
        sources.append(dict(id=f"{name}.txt", title=name, rival=name[0]))
    packet = research._filing_packet(tmp_path, research._selected_filings(research.RIVALS, sources))
    order = [packet.index(f"{name}.txt |") for name in ("A_item-1", "B_item-1", "A_item-1A", "B_item-1A")]
    assert order == sorted(order) and packet.count("[Excerpt ends.]") == 2  # both Item 1 files are whole
    assert packet.count("A") > 300_000 + 90_000


def test_the_rivals_agent_has_room_for_eight_companies():
    assert pipeline.MAX_RIVALS == 8
    assert research.RIVALS.budget >= 3.0 * 8 / 6 and research.RIVALS.tool_calls >= 55 * 8 / 6


def test_the_writer_and_reviewer_see_only_rivals_whose_naming_claim_was_kept(choose):
    rows = [
        ("Maker A Inc", "MKA", ELSEWHERE, "N1"),
        ("Maker A Inc", "MKA", PAY, "P1"),
        ("Maker B Inc", "MKB", ELSEWHERE, "N2"),
    ]
    chosen = choose(rows, listed(2))
    kept = [{"id": "peers.P1", "type": "claim", "text": "x", "passage": "x", "source": "s"}]
    seen = list(report_inputs.named_rivals(SUBJECT, chosen, kept))
    assert [(r["ticker"], r["basis"], r["claim"]) for r in seen] == [("MKA", PAY, "peers.P1")]
    prompt = writer.task(SUBJECT, kept, [], {}, {}, seen)
    assert f"- MKA | Maker A Inc | {PAY} | peers.P1" in prompt and "MKB" not in prompt


def test_layout_and_resume_accept_a_review_that_never_saw_a_refused_rival(tmp_path):
    test_report_integrity.test_reports_progress_from_partial_to_verified(tmp_path)
    source = tmp_path / "sources/sec/10-K_item-8.txt"
    source.write_text(source.read_text(encoding="utf8").removesuffix("\nAmended filing."), encoding="utf8")
    rivals = pipeline._read(tmp_path / "rivals.json")
    rivals.append({**rivals[0], "name": "Echo", "ticker": "Echo", "claim": "peers.refused", "report": None})
    named = [{**r, "named": [{key: r[key] for key in ("basis", "claim")}]} for r in rivals]
    pipeline._write(tmp_path / "rivals.json", named)
    draft, saved = (pipeline._read(tmp_path / name) for name in ("writer.json", "writer_review.json"))
    test_report_integrity.write_review(tmp_path, draft, saved["verdicts"])
    ticker = pipeline._read(tmp_path / "company.json")["ticker"]
    assert pipeline._resume_writer_review(ticker, tmp_path, print, None) is True
    page = pipeline.layout(tmp_path).read_text(encoding="utf8")
    assert pipeline.publication(tmp_path)[0] == "verified"
    assert f"Named rivals left out: Echo: {report.REPORT_LABELS['rival_left_out']['claim']}. " in page


def test_a_company_whose_filing_names_no_rival_still_gets_its_other_rivals(choose):
    rows = [("Maker A Inc", "MKA", PAY, "P1"), ("Maker B Inc", "MKB", ELSEWHERE, "N1")]
    assert [r["ticker"] for r in choose(rows, listed(2))] == ["MKB", "MKA"]
    assert choose([]) == []
    assert list(report_inputs.named_rivals(SUBJECT, [], [])) == []
