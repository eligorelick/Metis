"""Packaged filing references, scorecard rubrics and valuation policy defaults."""

import json
from pathlib import Path

FILING_REFERENCE = json.loads(Path(__file__).with_name("filing_reference.json").read_bytes())
SCORECARD_RUBRIC = json.loads(Path(__file__).with_name("scorecard_rubric.json").read_bytes())
VALUATION_DEFAULTS = json.loads(Path(__file__).with_name("valuation_defaults.json").read_bytes())
SOURCE_REFERENCE = json.loads(Path(__file__).with_name("source_reference.json").read_bytes())
