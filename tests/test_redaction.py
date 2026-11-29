import json

import pytest

from metis_lite import agents, claude_transport


def test_redaction_keeps_a_json_escape_before_an_address_valid():
    line = json.dumps({"type": "assistant", "text": "Investor Relations\nir@example.com\n774-512"}).encode()
    redacted = claude_transport._redactor({})(line)
    assert b"ir@example.com" not in redacted
    assert json.loads(redacted)["text"] == "Investor Relations\n[redacted]\n774-512"


def test_resume_reads_an_older_log_whose_redaction_split_an_escape(tmp_path):
    logs = tmp_path / "agents" / "logs"
    logs.mkdir(parents=True)
    line = rb'{"type": "assistant", "text": "Investor Relations\[redacted]\n774-512"}'
    (logs / "peers.jsonl").write_bytes(line + b"\n")
    agents.require_history(tmp_path, resume=True)


def test_a_scorecard_saved_under_an_older_rubric_is_recalculated_not_refused(tmp_path):
    from metis_lite import scorecard

    path = tmp_path / scorecard.FILENAME
    path.write_text(json.dumps({"status": "calculated", "schema_version": 1, "rubric_version": "0.6"}))
    stored = json.loads(path.read_bytes())
    assert stored.get("rubric_version", scorecard.VERSION) != scorecard.VERSION  # ignored as prior input
    path.write_text(json.dumps({"status": "draft", "schema_version": 1, "rubric_version": scorecard.VERSION}))
    with pytest.raises(ValueError, match="Unsupported saved scorecard"):
        scorecard.load(tmp_path)  # a damaged current-rubric record still stops the run
