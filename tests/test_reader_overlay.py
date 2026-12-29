"""Exercise primary reader evidence at the report publication boundary."""

import hashlib
import json
from decimal import Decimal

import pytest
from test_report_integrity import saved_run

from metis_lite import binding, pipeline, reader, reader_provider, run_settings, verify

pytestmark = pytest.mark.usefixtures("claude_reader_pair")


def test_disabled_overlay_does_not_require_reader_dependencies(tmp_path):
    company = {"cik": 123, "as_of": "2025-02-01"}
    figures = [{"id": "frozen"}]
    assert reader.read_inputs(tmp_path, company, figures, {}) == ([], {})
    assert not list(tmp_path.iterdir())


def test_footed_balance_sheet_zero_binds_as_standard_confidence(tmp_path):
    end = "2025-12-31"
    q = dict(
        id="preferred",
        cik="123",
        metric="preferred_equity",
        start="",
        end=end,
        period_type="balance_sheet_date",
        unit="USD",
    )
    sheet = "\n".join(
        (
            "Balance Sheets (in millions)",
            "[table]",
            " | December 31, 2025",
            "Cash | 100",
            "Total assets | 100",
            "Payables | 20",
            "Common stock | 80",
            "Total liabilities and stockholders' equity | 100",
            "[/table]",
        )
    )
    sid = "reader-inventory/0000000123-26-000001-annual.htm.txt"
    source = dict(
        accession="0000000123-26-000001",
        filed="2026-02-01",
        cik=123,
        form="10-K",
        content=sheet,
        sha256=hashlib.sha256(sheet.encode()).hexdigest(),
    )
    missing = dict(status="missing", start="", end="", quote="", scale="", value="")
    answers = [
        (missing, dict(role=role, model=model))
        for role, model in zip(reader_provider.ROLES, ("first", "second"), strict=True)
    ]
    packet = dict(source_id=sid, sections=[sheet], requests=[q])
    decisions, claims = reader._review(packet, source, {q["id"]: answers}, {})
    claim = claims[q["id"]]
    sources = reader._sources({}, {sid: source}, [claim], decisions)
    assert decisions[0]["rule"] == "A zero" and claim["number"] == 0
    assert reader.replay_authority(claim, sources) is not None
    company = dict(ticker="TST", name="Test Company", cik=123, as_of="2026-02-01", reporting_currency="USD")
    assert pipeline._assess_figures(tmp_path, company, [claim])[0]["confidence"] == "Standard"


@pytest.mark.parametrize(
    "metric,end,statuses,tag,blocks_baseline",
    [
        pytest.param(
            "minority_interest", "2026-08-30", ["missing", "missing"], None, False, id="COST-balance-sheet-zero"
        ),
        pytest.param("minority_interest", "2023-09-03", ["missing", "missing"], 0, False, id="COST-filed-zero"),
        pytest.param("finance_lease_total", "2026-08-31", ["missing", "missing"], None, False, id="NKE-leases"),
        pytest.param("minority_interest", "2026-08-31", [], None, False, id="NKE-omitted-minority"),
        pytest.param("finance_lease_total", "2026-10-03", ["missing", "missing"], 187_000_000, False, id="DIS-leases"),
        pytest.param(
            "finance_lease_total", "2026-10-03", ["located"], 187_000_000, True, id="one-value-conflicts-with-tag"
        ),
    ],
)
def test_primary_binding_only_blocks_a_contradicted_baseline(monkeypatch, metric, end, statuses, tag, blocks_baseline):
    sid = "reader-inventory/statement.txt"
    kind = "balance_sheet_date"
    q = dict(id=metric, metric=metric, start="", end=end, period_type=kind, unit="USD")
    packet = dict(source_id=sid, requests=[q], sections=[])
    answers = [
        (
            dict(
                status=status,
                start="",
                end=end,
                value="188" if status == "located" else "",
                scale="millions" if status == "located" else "",
                quote="Finance leases" if status == "located" else "",
            ),
            {},
        )
        for status in statuses
    ]
    monkeypatch.setattr(
        reader.xbrl_facts, "paired_votes", lambda *_: [(Decimal(tag), Decimal(1))] if tag is not None else []
    )
    decisions, claims = reader._review(packet, {"accession": "filing"}, {metric: answers}, {})
    assert not claims
    sources = reader.ReaderSources({}, [], decisions)
    baseline = dict(metric=metric, period_type=kind, period_end=end)
    assert reader.primary_rows([baseline], sources) == ([] if blocks_baseline else [baseline])


def _filing(run, cik, filed, period, content, sequence):
    accession = f"{cik:010}-26-{sequence:06}"
    sid = f"reader-inventory/{accession}-annual.htm.txt"
    (run / sid).write_bytes(content.encode())
    return sid, dict(
        cik=cik,
        accession=accession,
        filed=filed,
        accepted=filed + "T12:00:00+00:00",
        period=period,
        form="10-K",
        url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/annual.htm",
        sha256=hashlib.sha256(content.encode()).hexdigest(),
    )


def _first_claims(run, company, meta, end):
    source = "sources/sec/base.txt"
    inputs = [
        ("cash_investments_total", 300),
        ("long_term_debt_total", 400),
    ]
    claims = []
    for metric, amount in inputs:
        passage = f"{metric} | {amount}"
        authority = {
            "cik": str(company["cik"]),
            "metric": metric,
            "basis": metric,
            "start": "",
            "end": end,
            "filed": meta["filed"],
            "accession": meta["accession"],
            "currency": "USD",
            "unit": "USD",
            "scale": "millions",
            "value": amount * 1_000_000,
            "source": source,
            "passage": passage,
        }
        claims.append(
            dict(
                id=f"first.{metric}",
                type="figure",
                status="kept",
                issuer=str(company["cik"]),
                source_kind="sec",
                agent="sec_data",
                checker="code",
                definition=metric,
                metric=metric,
                number=authority["value"],
                text=passage,
                value=str(amount),
                unit="USD",
                currency="USD",
                period_type="balance_sheet_date",
                period_start="",
                period_end=end,
                source=source,
                passage=passage,
                authority=authority,
            )
        )
    (run / source).write_bytes("\n".join(c["passage"] for c in claims).encode())
    verify.write_json(
        run / "sources/sec_index.json",
        [{k: v for k, v in meta.items() if k not in ("accepted", "sha256")} | {"id": source, "kind": "sec"}],
    )
    return claims


@pytest.mark.parametrize("case", ["both", "claude", "codex", "codex-claude"])
def test_primary_binding_withholds_disagreement_and_reopens_archived_answers(tmp_path, monkeypatch, case):
    company = {"cik": 123, "as_of": "2026-03-01", "reporting_currency": "USD"}
    end = "2025-12-31"
    (tmp_path / "reader-inventory").mkdir()
    (tmp_path / "sources/sec").mkdir(parents=True)
    text = (
        "Consolidated Balance Sheets\nDollars in millions\n[table]\n"
        "Total assets | 1,000\nTotal liabilities | 700 | 800\n[/table]\n"
    )
    sid, meta = _filing(tmp_path, company["cik"], "2026-02-01", end, text, 1)
    verify.write_json(tmp_path / "reader-inventory/index.json", {sid: meta})
    original = _first_claims(tmp_path, company, meta, end)
    original.extend(
        {**original[0], "metric": metric, "id": f"baseline.{metric}"}
        for metric in ("total_assets", "total_liabilities")
    )
    calls = []

    def run(provider, stage, role, *, model, prompt, pin, effort, **_):
        assert effort == "low"
        pin("a" * 64 if provider == "claude" else "fixture-codex")
        calls.append((provider, model, prompt))
        rows = []
        for q in json.loads(prompt)["requests"]:
            value, quote = {
                "total_assets": ("1000", "Total assets"),
                "total_liabilities": ("700" if role == "reader" else "800", "Total liabilities"),
            }.get(q["metric"], ("", ""))
            rows.append(
                {
                    "request_id": q["id"],
                    "status": "located" if value else "missing",
                    "start": q["start"],
                    "end": q["end"],
                    "value": value,
                    "scale": "millions" if value else "",
                    "quote": quote,
                }
            )
        return reader_provider.agents.RunResult(role, model, True, 0, None, output={"answers": rows}, tokens=None)

    monkeypatch.setattr(reader_provider.agents, "run_provider", run)
    if case.startswith("codex"):
        catalog = {"codex-one": ["low"], "codex-two": ["low", "high"]}
        choice = {"provider": "codex", "model": "codex-one", "effort": "high"}
        policy = run_settings.initial({"report": dict.fromkeys(run_settings.STAGES, choice)}, catalog)["filing_reader"]
        if case == "codex-claude":
            policy.update(checker_provider="claude", checker={"model": run_settings.OPUS, "effort": "low"})
    else:
        policy = run_settings.reader_default()
        if case == "both":
            policy.update(checker_provider="codex", checker={"model": "gpt-6.2-astra", "effort": "low"})
    monkeypatch.setattr(run_settings, "snapshot", lambda _: {"filing_reader": policy})
    first = pipeline.own_figures(original)
    _, _, sources = pipeline._reader_figures(tmp_path, company, original, first, [], {}, {}, lambda _: None)
    assert [(provider, model) for provider, model, _ in calls] == [
        (reader_provider.role_provider(policy, role), policy[role]["model"]) for role in ("reader", "checker")
    ]
    assert calls[0][2] == calls[1][2]
    assert {row["id"] for row in original if row["id"].startswith("baseline.")} == {"baseline.total_assets"}
    [accepted] = [row for row in original if row.get("reader_verification")]
    assert accepted["number"] == 1_000_000_000
    assert binding.authorities([accepted], sources, company)[accepted["id"]]["value"] == 1_000_000_000
    assert not binding.authorities([{**accepted, "number": 900}], sources, company)
    archive = reader.publication_sources(tmp_path, company, original, {})
    assert archive == sources
    legacy = {**accepted, "reader_verification": dict(accepted["reader_verification"])}
    legacy["reader_verification"].pop("located_by")
    assert reader.replay_authority(legacy, archive) == reader.replay_authority(accepted, archive)
    legacy["reader_verification"]["located_by"] = ["unverified"]
    assert not reader.replay_authority(legacy, archive)
    legacy["reader_verification"].pop("located_by")
    legacy["reader_verification"]["checker"] = "unverified"
    assert not reader.replay_authority(legacy, archive)
    decisions = json.loads((tmp_path / reader.DECISIONS).read_bytes())["questions"]
    assert next(d for d in decisions if d["metric"] == "total_liabilities")["status"] == "withheld"
    assert len(calls) == 2
    assert not (tmp_path / "paired-statement-evidence.json").exists()
    plan = tmp_path / reader.QUESTIONS
    original_plan = plan.read_bytes()
    changed_plan = json.loads(original_plan)
    changed_plan[0]["label"] += " changed"
    plan.write_text(json.dumps(changed_plan), encoding="utf-8")
    with pytest.raises(
        ValueError, match="The saved issuer, filing text, tagged facts, periods or reader policy changed"
    ):
        reader.publication_sources(tmp_path, company, original, {})
    assert len(calls) == 2
    plan.write_bytes(original_plan)
    response = next((tmp_path / ".paired-reader").glob("*/checker.json"))
    response.write_bytes(response.read_bytes().replace(b"1000", b"1001"))
    with pytest.raises(ValueError, match="sealed batch"):
        reader.publication_sources(tmp_path, company, original, {})


def test_judgment_evidence_cannot_restore_a_pruned_calculation(tmp_path, monkeypatch):
    run = saved_run(tmp_path)
    draft = {"input_sha": "synthetic", "sections": [], "judgment_version": pipeline.writer.JUDGMENT_VERSION}
    verify.write_json(run / "writer.json", draft)
    claim = {"id": "tampered"}
    verify.write_json(run / "valuation.json", {"calcs": [claim]})
    captured = {}

    def evidence(_claims, calcs, *_args, judgments=None, **_kwargs):
        return {**{"calc:" + k["id"]: k for k in calcs}, **(judgments or {})}

    def bind(_company, _calcs, _valuation, _facts, _historical, _limitation):
        return [], {"calcs": []}

    def publish(_run, _report, _items, ev, *_args):
        captured.update(ev)
        return run

    monkeypatch.setattr(pipeline.writer, "evidence", evidence)
    monkeypatch.setattr(pipeline.writer, "draft_judgments", lambda *a, **k: {"grade:business": {"label": "Business"}})
    monkeypatch.setattr(pipeline, "_bind_layout_evidence", bind)
    monkeypatch.setattr(pipeline, "_publish_report", publish)
    assert pipeline.layout(run) == run
    assert list(captured) == ["grade:business"]


def test_a_passing_file_error_at_start_does_not_stop_the_reader_for_good(tmp_path, monkeypatch):
    for name in ("company.json", reader.QUESTIONS, reader.DECISIONS):
        run_settings.write(tmp_path / name, {})
    replays = []

    def replay(run, company):
        replays.append(run)
        if len(replays) == 1:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return [], [], {}

    monkeypatch.setattr(reader, "_replay", replay)
    with pytest.raises(reader.ReaderOverlayError):
        reader.check_stop(tmp_path, verify_existing=True)
    assert not (tmp_path / ".reader-stop.json").exists()
    reader.check_stop(tmp_path, verify_existing=True)  # the next start reads the archive again

    # A subscription stop is still kept for every later start.
    def stop(run, company, *, generate):
        raise reader_provider.SubscriptionStop("The included usage limit was reached.")

    monkeypatch.setattr(reader, "_replay", stop)
    with pytest.raises(reader.ReaderOverlayError, match="limit was reached"):
        reader.read_inputs(tmp_path, {}, [], {})
    with pytest.raises(reader.ReaderOverlayError, match="previously stopped"):
        reader.check_stop(tmp_path, verify_existing=True)


def test_a_passing_file_error_while_reopening_answers_does_not_stop_the_reader_for_good(tmp_path, monkeypatch):
    run_settings.write(tmp_path / reader.QUESTIONS, {})
    faults = [PermissionError(13, "The file is being used by another process"), None, ValueError("Answers changed.")]

    def replay(run, company, *, generate):
        if fault := faults.pop(0):
            raise fault
        return [], [], {}

    monkeypatch.setattr(reader, "_replay", replay)
    with pytest.raises(reader.ReaderOverlayError):
        reader.read_inputs(tmp_path, {}, [], {})
    assert not (tmp_path / ".reader-stop.json").exists() and not (tmp_path / reader.DECISIONS).exists()
    assert reader.read_inputs(tmp_path, {}, [], {})[0] == []  # the next attempt reopens the answers
    with pytest.raises(reader.ReaderOverlayError):  # changed evidence still stops the reader for good
        reader.read_inputs(tmp_path, {}, [], {})
    assert (tmp_path / ".reader-stop.json").exists()


def test_resumable_reader_error_does_not_brick_run_and_legacy_limit_recovers(tmp_path, monkeypatch):
    run_settings.write(tmp_path / reader.QUESTIONS, {})
    faults = [reader_provider.ResumableReaderError("claude-fable-5-2 reached its Claude usage limit."), None]

    def replay(run, company, *, generate):
        if fault := faults.pop(0):
            raise fault
        return [], [], {}

    monkeypatch.setattr(reader, "_replay", replay)
    with pytest.raises(reader.ReaderOverlayError, match="claude-fable-5-2 reached its Claude usage limit"):
        reader.read_inputs(tmp_path, {}, [], {})
    assert not (tmp_path / ".reader-stop.json").exists() and not (tmp_path / reader.DECISIONS).exists()
    assert reader.read_inputs(tmp_path, {}, [], {})[0] == []

    # An existing run bricked by the legacy included-limit stop recovers automatically on resume.
    legacy = {
        "fatal": "Claude reported an included usage limit.",
        "provider_stop": True,
        "subscription_stop": True,
    }
    run_settings.write(tmp_path / ".reader-stop.json", legacy)
    run_settings.write(tmp_path / reader.DECISIONS, legacy)
    assert reader.legacy_limit_stop(tmp_path)
    reader.check_stop(tmp_path)
    assert not (tmp_path / ".reader-stop.json").exists() and not (tmp_path / reader.DECISIONS).exists()


def test_a_figure_one_reader_located_and_the_filing_tag_seconded_is_attributed_that_way():
    from decimal import Decimal

    from metis_lite import input_confidence, reader_acceptance, report

    q = {"id": "capital_expenditures:fiscal_year:2025-12-31", "metric": "capital_expenditures", "cik": 909832,
         "start": "2025-01-01", "end": "2025-12-31", "unit": "USD", "period_type": "fiscal_year"}  # fmt: skip
    blank = {"request_id": q["id"], "quote": "", "value": "", "scale": "", "start": "", "end": ""}
    missing = {**blank, "status": "missing"}
    located = {**blank, "status": "located", "quote": "Purchases of property", "value": "19.5", "scale": "millions",
               "start": q["start"], "end": q["end"]}  # fmt: skip
    answers = [(missing, {"role": "reader", "model": "model-A"}), (located, {"role": "checker", "model": "model-B"})]
    text = "In millions\nPurchases of property | 19.5"
    read = reader_acceptance.evaluate(q, [missing, located], [text], tags=[(Decimal("19.5e6"), Decimal(1))])
    src = {"filed": "2026-02-01", "accession": "0000909832-26-000001", "content": text}
    claim = reader._record(q, "reader-inventory/x.txt", src, read, answers)
    assert claim["reader_verification"]["located_by"] == ["model-B"]
    assert report.reader_attribution(claim["reader_verification"]) == (
        "Located by model-B, and the filing's own XBRL tag gives the same value."
    )
    both = {**claim["reader_verification"], "located_by": ["model-A", "model-B"]}
    assert report.reader_attribution(both) == "Located by model-A and independently checked by model-B."
    assert input_confidence.reader_agreement(claim) == "One reader located the cited cells and the filing's tag agreed."
