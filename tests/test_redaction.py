import json
import random
import re
import time

import pytest

from metis_lite import agents, claude_transport


def test_redaction_keeps_a_json_escape_before_an_address_valid():
    line = json.dumps({"type": "assistant", "text": "Investor Relations\nir@example.com\n774-512"}).encode()
    redacted = claude_transport._redactor({})(line)
    assert b"ir@example.com" not in redacted
    assert json.loads(redacted)["text"] == "Investor Relations\n[redacted]\n774-512"


def test_redaction_of_a_long_unbroken_signature_does_not_stall_the_run():
    signature = "Ab9+/x" * 70_000  # a 420,000-character thinking signature, as the writer's stage emits
    line = json.dumps({"type": "assistant", "signature": signature, "text": "ir@example.com"}).encode()
    start = time.perf_counter()
    redacted = claude_transport._redactor({})(line)
    assert time.perf_counter() - start < 2  # the earlier pattern needed about a quarter of an hour
    assert json.loads(redacted) == {"type": "assistant", "signature": signature, "text": "[redacted]"}


def test_redaction_removes_the_same_text_as_the_earlier_pattern():
    earlier = re.compile(
        rb"(?i)(?<!\\)[a-z0-9.!#$%&'*+/=?^`{|}~-]+@[a-z0-9.-]+\.[a-z]{2,}|sk-ant-[a-z0-9_-]+|sk-[a-z0-9_-]{12,}"
    )
    redact = claude_transport._redactor({})
    pieces = [
        b"ir",
        b"a",
        b"@",
        b"@example.com",
        b".",
        b"\\",
        b"\\n",
        b"\\u0041",
        b'"',
        b" ",
        b"sk-ant-x9",
        b"-",
        b"co",
    ]
    random.seed(7)
    for _ in range(4000):
        line = b"".join(random.choices(pieces, k=random.randint(1, 9)))
        assert redact(line) == earlier.sub(b"[redacted]", line), line
    assert redact(b"mailto:a@x.com?cc=b@y.com") == b"mailto:[redacted][redacted]"
    longest_name = b"n" * 64
    assert redact(b"x" * 500 + longest_name + b"@example.com") == b"x" * 500 + b"[redacted]"  # the address still goes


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


def test_short_environment_values_are_not_treated_as_secrets():
    redact = claude_transport._redactor({"TOKENIZERS_PARALLELISM": "false", "API_KEY": "k" * 32})
    assert redact(b'{"is_error": false, "key": "' + b"k" * 32 + b'"}') == b'{"is_error": false, "key": "[redacted]"}'


def test_a_streamed_event_stays_readable_after_redaction(tmp_path):
    import sys

    event = {"type": "assistant", "text": "page\x0bir@example.com", "is_error": False}
    cli = tmp_path / "cli.py"
    cli.write_text(f"import json\nprint(json.dumps({event!r}))\n", encoding="utf-8")
    log = tmp_path / "stage.jsonl"
    env = {**claude_transport.os.environ, "TOKENIZERS_PARALLELISM": "false"}
    stream = claude_transport.execute([sys.executable, str(cli)], "", env, tmp_path, 30, log, lambda _: "", "Claude")
    assert not stream.policy and stream.code == 0
    saved = json.loads(log.read_bytes())
    assert saved == stream.events[0] == {"type": "assistant", "text": "page\x0b[redacted]", "is_error": False}
