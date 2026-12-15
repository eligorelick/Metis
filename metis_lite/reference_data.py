"""Packaged filing references, scorecard rubrics and source references."""

import json
from pathlib import Path

REPORT_LABELS = json.loads(Path(__file__).with_name("report_labels.json").read_bytes())
FILING_REFERENCE = json.loads(Path(__file__).with_name("filing_reference.json").read_bytes())
SCORECARD_RUBRIC = json.loads(Path(__file__).with_name("scorecard_rubric.json").read_bytes())
SOURCE_REFERENCE = json.loads(Path(__file__).with_name("source_reference.json").read_bytes())
