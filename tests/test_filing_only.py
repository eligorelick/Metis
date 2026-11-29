from pathlib import Path

import pytest

from metis_lite import pipeline, structured, verify
from tools import figures_run


def test_code_only_run_never_reads_saved_ai_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = {"cik": 7, "ticker": "EXM", "cutoffAt": "2026-11-01T00:00:00Z"}
    run = tmp_path / "reports/EXM"
    (run / "agents").mkdir(parents=True)
    verify.write_json(run / "agents/financials.json", {"figures": [{"id": "stale"}]})
    company = {**case, "cutoff": case["cutoffAt"], "as_of": "2026-11-01", "name": "Example"}
    monkeypatch.setattr(figures_run, "sources_at", lambda *_: company)
    monkeypatch.setattr(structured, "download", lambda *args, **kwargs: 0)
    monkeypatch.setattr(figures_run, "reader_prompt", lambda *_: pytest.fail("entered the model path"))

    def financials(directory: Path, issuer: dict, items: list, log: object) -> tuple[list, list, dict]:
        assert issuer == company and directory == run and items == []
        return [], [], {"covered": False}

    monkeypatch.setattr(pipeline, "financial_figures", financials)
    figures_run.one(case, run.parent, tmp_path / "cache", filed_only=True)
    assert pipeline._read(run / "data_checks.json") == {"covered": False}
    assert pipeline._read(run / "figures.json") == []
    assert not (run / "usage.json").exists()
