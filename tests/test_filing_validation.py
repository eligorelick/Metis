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
