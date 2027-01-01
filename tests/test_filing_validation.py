import datetime as dt

import pytest

from tools.validate_filing import cutoff_at, new_output


def test_cutoff_requires_a_clock_and_offset():
    assert cutoff_at("2026-10-07T14:00:00-10:00") == dt.datetime(2026, 10, 8, tzinfo=dt.UTC)
    for value in ("2026-10-08", "2026-10-08T00:00:00"):
        with pytest.raises(ValueError, match="offset"):
            cutoff_at(value)


def test_output_requires_a_fresh_direct_child_of_the_validation_directory(tmp_path):
    base = tmp_path / "runs" / "filing-validation"
    existing = base / "existing"
    existing.mkdir(parents=True)
    (existing / "writer_review.json").write_text("{}")
    for target in (tmp_path / "runs" / "live", base, existing, base / "existing" / "nested"):
        with pytest.raises(ValueError):
            new_output(target, tmp_path)
    assert new_output(base / "fresh", tmp_path).is_dir()
    with pytest.raises(ValueError):
        new_output(base / "fresh", tmp_path)


def test_rate_capture_values_again_from_the_recorded_rates(tmp_path, monkeypatch):
    # UNP practice run: the valuation saw a transient beta failure, then the capture's retry succeeded.
    from tools import validate_filing as v

    betas = iter([{"error": "Yahoo Finance daily market data is unavailable (HTTP 500)."}, {"raw": 1.1}])
    recorded, written = {"beta": next(betas)}, {}
    monkeypatch.setattr(v.binding, "authorities", lambda *a: {"f": {}})
    monkeypatch.setattr(v.binding, "calc_authorities", lambda *a: set())
    monkeypatch.setattr(v.pipeline, "estimate", lambda *a: {"valuation_date": "2026-09-30", "calcs": [], **recorded})
    monkeypatch.setattr(v.market, "model_beta", lambda *a: recorded.update(beta=next(betas)))
    monkeypatch.setattr(v.treasury, "model_yield", lambda *a: None)
    monkeypatch.setattr(v.pipeline, "_assess_figures", lambda *a: [{"id": "f"}])
    monkeypatch.setattr(v.contexts, "trace", lambda *a: None)
    monkeypatch.setattr(v.market, "scorecard_price", lambda *a: {})
    monkeypatch.setattr(v.scorecard, "save", lambda *a: {})
    monkeypatch.setattr(v.verify, "write_json", lambda path, data: written.update({path.name: data}))
    monkeypatch.setattr(v.pipeline, "layout", lambda run: None)
    monkeypatch.setattr(v, "summarize", lambda *a: {})
    v.publish(tmp_path, {}, [{"id": "f"}], [{"id": "f"}], [], {}, capture_rates=True, sources={})
    assert written["valuation.json"]["beta"] == {"raw": 1.1}


def test_summary_checks_visible_cases_and_excludes_rejected_sales(tmp_path, monkeypatch):
    from tools import validate_filing as v

    html = tmp_path / "example.html"
    html.write_text("Valuation withheld")
    monkeypatch.setattr(v.pipeline, "publication", lambda run: ("partial", html))
    monkeypatch.setattr(v.pipeline, "_read", lambda _: {})
    monkeypatch.setattr(v.binding, "authorities", lambda *args: {})
    monkeypatch.setattr(v.pipeline.market_metrics, "market_authorities", lambda *args: {})
    monkeypatch.setattr(v.binding, "calc_authorities", lambda *args: {})
    day = "2026-01-31"
    # Macy's income statement reports $21,764m of net sales and $22,621m of total revenue.
    total = dict(id="all", metric="revenue", year=day, period_end=day, period_type="fiscal_year", value=22621)
    figures = [total, dict(total, id="part", value=21764, confidence_blocker="Excluded component")]
    grade = dict(status="unavailable", letter=None, score=None, reason="Withheld", price_date=None)
    score = dict(
        fiscal_year_end=day, route="ordinary", business={}, fundamentals={}, factors=[], market={"valuation": grade}
    )
    val = dict(scenarios={"base": {}}, calcs=[])
    company = dict(ticker="EXM", cik=1, cutoff=day, market_source="yahoo")

    def result():
        return v.summarize(tmp_path, company, figures, [], val, score, {})

    summary = result()
    assert summary["valuation"]["cases"] == {}
    assert [r["value"] for r in summary["financial"]] == [22621]
    grade["status"] = "graded"
    with pytest.raises(RuntimeError, match="Layout scenario evidence"):
        result()
    grade["status"] = "unavailable"
    html.write_text('<span data-c="calc:value_per_share_base">1</span>')
    with pytest.raises(RuntimeError, match="Layout scenario evidence"):
        result()


@pytest.mark.parametrize("freeze", [False, True])
def test_validator_uses_the_report_industry_and_the_current_frozen_plan(tmp_path, monkeypatch, freeze):
    from metis_lite import reader, run_settings
    from tools import validate_filing as v

    issuer = {"name": "Lender", "sic": "6021", "as_of": "2026-09-30", "excluded_accessions": []}
    captured = {}
    monkeypatch.setattr(v.sec, "SecClient", lambda *_: None)
    monkeypatch.setattr(v.sec, "lookup_cik", lambda *_: 1)
    monkeypatch.setattr(v.figures_run, "sources_at", lambda *_: issuer)
    monkeypatch.setattr(v.structured, "download", lambda *a, **kw: captured.update(kw))
    monkeypatch.setattr(v.pipeline, "financial_figures", lambda *a, **kw: ([], [], []))
    monkeypatch.setattr(v, "publish", lambda *a, **kw: {})
    (tmp_path / v.reader_inventory.DIRECTORY).mkdir()
    monkeypatch.setattr(reader, "_inputs", lambda *_: ({}, {}, []))
    v.validate("EXM", dt.datetime(2026, 10, 1, tzinfo=dt.UTC), tmp_path, tmp_path, freeze_inventory=freeze)
    assert captured["sic"] == "6021"
    assert (tmp_path / reader.QUESTIONS).exists() is freeze
    if freeze:
        assert run_settings.read(tmp_path / reader.POLICY) == run_settings.reader_default()
        assert {reader.POLICY, reader.QUESTIONS} <= {p.name for p in v.evidence_files(tmp_path)}
