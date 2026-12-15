"""Packaged filing references, scorecard rubrics and source references."""

import json
from pathlib import Path
from typing import Any

REPORT_LABELS = json.loads(Path(__file__).with_name("report_labels.json").read_bytes())
FILING_REFERENCE = json.loads(Path(__file__).with_name("filing_reference.json").read_bytes())
SCORECARD_RUBRIC = json.loads(Path(__file__).with_name("scorecard_rubric.json").read_bytes())
SOURCE_REFERENCE = json.loads(Path(__file__).with_name("source_reference.json").read_bytes())


def playbook_for(sic: str) -> str | None:
    """Select the research questions for the SEC industry code, or None for general coverage."""
    if sic in FILING_REFERENCE["bank_sics"]:
        return "banks"
    code = int(sic) if sic.isdecimal() else 0
    ranges = FILING_REFERENCE["playbook_ranges"]
    return next((name for name, (low, high) in ranges.items() if low <= code <= high), None)


def company_playbook(company: dict[str, Any]) -> str | None:
    """Use the saved playbook only for older reports without an SEC industry code."""
    sic = str(company.get("sic") or "")
    return playbook_for(sic) if sic else company.get("playbook")


def bank_method(company: dict[str, Any]) -> bool:
    """Identify filers whose income and balance sheet require bank metrics."""
    return company_playbook(company) == "banks"
