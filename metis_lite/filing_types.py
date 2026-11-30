"""Source records shared by filing writers and evidence readers."""

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypedDict, cast

from .figures import FigureAuthority, FiledFigure, filed_authority

FILING_CONCEPTS = json.loads(Path(__file__).with_name("filing_concepts.json").read_bytes())


def archive_cik(url: str) -> str:
    """Return the registrant from an SEC archive URL."""
    match = re.match(r"https?://(?:www\.)?sec\.gov/archives/edgar/data/0*(\d+)/", url, re.I)
    return match[1] if match else ""


class FilingDetails(TypedDict, total=False):
    """Available metadata for saved filing text or a structured extract."""

    kind: str
    chars: int
    form: str
    filed: str
    period: str
    accession: str
    url: str
    title: str
    filer: str
    cik: str
    rival: str
    history: bool
    structured: bool
    raw_sha256: str
    filing_table: bool
    bridge_table: bool


class FilingSource(FilingDetails):
    """Saved SEC source metadata keyed by its run-relative path."""

    id: str


def row_authority(row: Mapping[str, Any], metric: str, source: str, *, basis: str = "") -> FigureAuthority | None:
    """Bind one extracted statement row to its filed source, unit and measurement basis."""
    if not basis:
        basis = row["tag"] if ":" in row["tag"] else "us-gaap:" + row["tag"]
    authority = filed_authority(
        cik=row.get("issuer", ""),
        metric=metric,
        basis=basis,
        start=row["start"],
        end=row["end"],
        filed=row["filed"],
        accession=row.get("accession", ""),
        unit=row["unit"],
        scale=row["scale"],
        value=row["val"],
        source=source,
        passage=row["line"],
    )
    if authority:
        optional = ("column", "dimensions", "security_class")
        cast(dict[str, Any], authority).update({key: row[key] for key in optional if row.get(key)})
    return authority


def filed_figure(
    authority: FigureAuthority,
    figure_id: str,
    period_type: str,
    printed: str,
    context: str,
    checker: str,
    reason: str,
    text: str,
) -> FiledFigure:
    """Build a report observation from the exact same fields the source validator will rebind."""
    return FiledFigure(
        id=figure_id,
        type="figure",
        agent="sec_data",
        question="figures",
        company="",
        metric=authority["metric"],
        period_type=period_type,
        period_start=authority["start"],
        period_end=authority["end"],
        value=printed,
        number=authority["value"],
        scale=authority["scale"],
        definition=authority["basis"],
        issuer=authority["cik"],
        currency=authority["currency"],
        unit=authority["unit"],
        sign_convention="as filed",
        source=authority["source"],
        source_kind="sec",
        passage=authority["passage"],
        context=context,
        filing=authority["accession"],
        status="kept",
        checker=checker,
        check_reason=reason,
        text=text,
        authority=authority,
    )
