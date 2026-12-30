"""Rules that protect a report's evidence. Each test fails when the rule it names is removed."""

import http.server
import json
import threading

import pytest
from test_pipeline import make_run

from metis_lite import agents, filing_recovery, input_confidence, meaning, scorecard, sec, verify, web

SUPPORTED = {"verdict": "supported", "reason": "fixture"}


def check(run, monkeypatch, answer):
    """Verify the saved claims with a checker that answers each item, or skips it when the answer is None."""
    asked = []

    def stage(_run_dir, _stage, name, **options):
        ids = [line[1:-1] for line in options["prompt"].splitlines() if line.startswith("[") and line.endswith("]")]
        asked.append(ids)
        rows = [{"id": cid, **verdict} for cid in ids if (verdict := answer(cid, len(asked)))]
        return agents.RunResult(name, "m", True, 1.0, 0.1, output={"verdicts": rows}, tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    items, _ = verify.verify(run, "Example", lambda _: None)
    return {item["id"]: item for item in items}, asked


def test_an_unclear_verdict_drops_the_claim(tmp_path, monkeypatch):
    items, _ = check(make_run(tmp_path), monkeypatch, lambda *_: {"verdict": "unclear", "reason": "too short"})
    assert items["business.c1"]["status"] == "dropped" and "unclear" in items["business.c1"]["reason"]


@pytest.mark.parametrize("change", ["statement", "passage", "source", "nothing"])
def test_a_verdict_is_reused_only_for_the_same_claim_and_evidence(tmp_path, monkeypatch, change):
    run = make_run(tmp_path)
    check(run, monkeypatch, lambda *_: SUPPORTED)
    path = run / "agents" / "business.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    if change == "statement":
        saved["claims"][0]["text"] = "The company sells widgets to retailers and to wholesalers."
    elif change == "passage":
        saved["claims"][0]["passage"] = "The company sells widgets to retailers"
    elif change == "source":
        filing = run / "sources" / "sec" / "10-K_item-8.txt"
        filing.write_text(filing.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    path.write_text(json.dumps(saved), encoding="utf-8")
    _, asked = check(run, monkeypatch, lambda *_: SUPPORTED)
    assert asked == ([] if change == "nothing" else [["business.c1"]])


def test_an_item_the_checker_skipped_is_asked_again_once(tmp_path, monkeypatch):
    run = make_run(tmp_path / "answered")
    items, asked = check(run, monkeypatch, lambda cid, call: SUPPORTED if cid.endswith("c3") or call > 1 else None)
    assert asked == [["business.c1", "business.c3"], ["business.c1"]]
    assert items["business.c1"]["status"] == "kept"
    run = make_run(tmp_path / "silent")
    items, asked = check(run, monkeypatch, lambda *_: None)
    assert len(asked) == 2 and items["business.c1"]["status"] == "passage ok"  # the run pauses, so nothing is lost


def test_filings_after_the_cutoff_are_left_out():
    def block(*filed):
        size = len(filed)
        return dict(form=["10-K"] * size, accessionNumber=[f"0001-{day}" for day in filed], filingDate=list(filed),
                    reportDate=list(filed), primaryDocument=["x.htm"] * size)  # fmt: skip

    class Client:
        """Return the one archived submissions block."""

        def get_json(self, _url):
            """Hold one filing on each side of the cutoff."""
            return block("2025-02-01", "2026-06-02")

    archived = [dict(name="old.json", filingFrom="2025-02-01", filingTo="2026-06-02")]
    submissions = {"filings": {"recent": block("2026-06-01", "2026-06-03"), "files": archived}}
    window = sec.filing_window(Client(), submissions, "2026-06-01", 2)
    assert sorted(filing.filed for filing in window) == ["2025-02-01", "2026-06-01"]


@pytest.mark.parametrize(
    ("model_date", "quote_date", "letter"),
    [("2026-09-28", "2026-09-28", "B"), ("2026-09-28", "2026-09-30", None), ("2026-10-02", "2026-09-28", None)],
    ids=["both-before-the-cutoff", "quote-after-it", "model-date-after-it"],
)
def test_a_price_or_model_date_after_the_cutoff_gets_no_valuation_letter(model_date, quote_date, letter):
    company = {"ticker": "TEST", "cik": 1, "as_of": "2026-09-29"}
    valuation = {
        "ticker": "TEST",
        "currency": "USD",
        "scenarios": {case: {"per_share": v} for case, v in (("lower", 80), ("base", 100), ("upper", 130))},
        "valuation_date": model_date,
        "shares": {"confidence": "Standard"},
        "share_basis": "common",
        "market_rate": {"status": "derived", "confidence": "Verified"},
        "calcs": [{"id": "value_per_share_base", "inputs": ["filed"]}],
    }
    price = {
        "ticker": "TEST",
        "date": quote_date,
        "as_of": quote_date,
        "price": 90,
        "basis": "as_traded_close",
        "security_type": "common_share",
        "instrument": "XNYS:TEST",
        "equivalence_source": "matched SEC issuer and share class",
        "share_basis": "common",
        "source": "test quote",
        "currency": "USD",
    }
    grade = scorecard._market_score(company, valuation, price, [], "general", {"filed"})["valuation"]
    assert grade["letter"] == letter
    offer = scorecard._market_score(company, valuation, price, [], "general", {"filed"}, merger="A signed cash offer.")
    assert (offer["valuation"]["letter"], offer["valuation"]["reason"]) == (None, "A signed cash offer.")


@pytest.mark.parametrize("barred", [True, False], ids=["barred-site", "another-publisher"])
def test_a_redirect_is_judged_by_the_page_it_ends_on(tmp_path, monkeypatch, barred):
    """The link names one site and the page comes from another, so the rules follow the page."""

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            start = self.path == "/start"
            self.send_response(302 if start else 200)
            if start:
                self.send_header("Location", f"http://localhost:{self.server.server_port}/end")
            self.end_headers()
            self.wfile.write(b"" if start else b"<html><body>" + b"The regulator closed the matter. " * 20)

        def log_message(self, *_):
            """Keep the test output clean."""

    monkeypatch.setattr(web, "public_host", lambda _: True)
    monkeypatch.setattr(web, "SECOND_HAND", ["localhost"] if barred else [])
    with http.server.HTTPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        page = web.fetch_page(f"http://127.0.0.1:{server.server_port}/start", tmp_path, tmp_path / "cache")
        server.shutdown()
    assert ("not used as a source" in page["error"]) if barred else page["host"] == "localhost"


def excise_statement(net, *, tag="us-gaap:ExciseAndSalesTaxes", label="Less: excise taxes",
                     earnings="EarningsPerShareDiluted", form="10-K", start="2025-01-01"):  # fmt: skip
    """Sales figures that a filing gives before and after excise taxes, as the figure checks receive them."""
    lines = (("Sales", "us-gaap:Revenues", 1000), (label, tag, 100),
             ("Revenues net of excise taxes", "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", net),
             ("Diluted", f"us-gaap:{earnings}", 2))  # fmt: skip
    rows = "".join(
        f'<tr><td>{name}</td><td><nonFraction name="{basis}" contextRef="y" unitRef="usd" scale="6">{value}'
        "</nonFraction></td></tr>" for name, basis, value in lines)  # fmt: skip
    xml = ('<html><context id="y"><identifier>7</identifier><startDate>' + start + '</startDate><endDate>2025-12-31'
           f'</endDate></context><unit id="usd"><measure>USD</measure></unit><table>{rows}</table></html>')  # fmt: skip
    source = dict(cik=7, accession="0000000007-26-000001", form=form, filed="2026-02-01", period="2025-12-31",
                  url="https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a.htm", kind="sec")  # fmt: skip
    found = filing_recovery.primary_observations(meaning.InlineFiling(xml.encode(), 7), source, "", "USD")
    figures = [row for row in found if row["metric"] == "revenue"]
    return [{**row, "id": f"sec_data.primary_{n}", "authority": dict(
        cik="7", unit="USD", start=start, end="2025-12-31", filed="2026-02-01", basis=row["definition"],
        accession="0000000007-26-000001")} for n, row in enumerate(figures)]  # fmt: skip


@pytest.mark.parametrize(
    ("tag", "label"),
    [("us-gaap:ExciseAndSalesTaxes", "Less: excise taxes"), ("x:ExciseTaxesOnProducts", "Taxes on products"),
     ("x:Deduction", "Excise duties")],
    ids=["both", "tag-only", "label-only"],
)  # fmt: skip
def test_sales_before_excise_taxes_are_not_used_as_revenue(tag, label):
    rows = excise_statement(900, tag=tag, label=label)
    input_confidence._exclude_gross_sales(rows)
    usable = [row["value"] for row in rows if not row.get("confidence_blocker")]
    assert usable == [900e6] and len(rows) == 2
    (blocked,) = [row["confidence_blocker"] for row in rows if row.get("confidence_blocker")]
    assert "deducts excise taxes from these sales" in blocked


@pytest.mark.parametrize("earnings", ["IncomeLossFromContinuingOperationsPerDilutedShare",
                                      "NetIncomeLossPerOutstandingLimitedPartnershipUnitBasicNetOfTax"])  # fmt: skip
def test_an_income_statement_is_known_by_earnings_from_continuing_operations_or_per_unit(earnings):
    """Monster Beverage and Ares Management. Ares also tags part of its revenue as the total in a note."""
    assert len(excise_statement(900, earnings=earnings)) == 2
    quarter = excise_statement(900, earnings=earnings, form="10-Q", start="2025-10-01")
    assert [row["period_type"] for row in quarter] == ["quarter", "quarter"]


@pytest.mark.parametrize("tag", ["Revenues", "RevenuesNetOfInterestExpense"])
def test_fees_printed_above_a_larger_revenue_total_are_not_used_as_revenue(tag):
    rows = [{**row, "authority": {**row["authority"], "basis": row["authority"]["basis"].replace("Revenues", tag)}}
            for row in excise_statement(27, tag="x:Other", label="Net interest income")]  # fmt: skip
    input_confidence._exclude_gross_sales(rows)
    assert [row["value"] for row in rows if not row.get("confidence_blocker")] == [1000e6] and len(rows) == 2


def test_neither_sales_figure_is_used_when_the_excise_deduction_does_not_add_up():
    rows = excise_statement(850)
    input_confidence._exclude_gross_sales(rows)
    assert len(rows) == 2 and all("does not reconcile to net sales" in row["confidence_blocker"] for row in rows)


def test_a_deduction_that_is_not_an_excise_tax_leaves_both_figures_alone():
    rows = excise_statement(900, tag="x:SalesReturns", label="Less: returns")
    assert len(rows) == 2 and not any("gross_sales" in row or "unreconciled_excise" in row for row in rows)
