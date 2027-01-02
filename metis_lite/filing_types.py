"""Source records shared by filing writers and evidence readers."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict, cast

from .figures import MAGNITUDES, FigureAuthority, FiledFigure, cik, filed_authority

FILING_CONCEPTS = json.loads(Path(__file__).with_name("filing_concepts.json").read_bytes())


def archive_cik(url: str) -> str:
    """Return the registrant from an SEC archive URL."""
    match = re.match(r"https?://(?:www\.)?sec\.gov/archives/edgar/data/0*(\d+)/", url, re.I)
    return match[1] if match else ""


def archive_accession(url: str) -> str:
    """Return the accession number in an SEC archive URL, without its separators."""
    match = re.search(r"/Archives/edgar/data/\d+/(\d{10})-?(\d\d)-?(\d{6})", url)
    return "".join(match.groups()) if match else ""


def filing_index(record: Mapping[str, Any]) -> str:
    """Link an SEC filing by registrant and full accession, with or without its two separators."""
    issuer = cik(record.get("cik"))
    match = re.fullmatch(r"([0-9]{10})-?([0-9]{2})-?([0-9]{6})", str(record.get("accession")))
    if not issuer or not match:
        return ""
    accession = "-".join(match.groups())
    return f"https://www.sec.gov/Archives/edgar/data/{issuer}/{''.join(match.groups())}/{accession}-index.htm"


@dataclass(frozen=True)
class DatedFact:
    """One amount and its visible statement row, at the filing's reporting scale."""

    value: float
    tag: str
    date: str
    column: str
    row: str
    dimensions: tuple[tuple[str, str], ...] = ()
    start: str = ""
    rounding: float = 0
    us_gaap: bool = False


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
    basis = basis or (row["tag"] if ":" in row["tag"] else "us-gaap:" + row["tag"])
    authority = filed_authority(
        cik=row.get("issuer", ""), metric=metric, basis=basis, start=row["start"], end=row["end"],
        filed=row["filed"], accession=row.get("accession", ""), unit=row["unit"], scale=row["scale"],
        value=row["val"], source=source, passage=row["line"],
    )  # fmt: skip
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
    """Match the structured calculation basis while preserving the signed filing evidence."""
    magnitude = authority["metric"] in MAGNITUDES
    return FiledFigure(
        id=figure_id, type="figure", agent="sec_data", question="figures", company="",
        metric=authority["metric"], definition=authority["basis"], issuer=authority["cik"],
        period_type=period_type, period_start=authority["start"], period_end=authority["end"],
        value=printed, number=abs(authority["value"]) if magnitude else authority["value"],
        scale=authority["scale"], sign_convention="magnitude" if magnitude else "as filed",
        currency=authority["currency"], unit=authority["unit"], filing=authority["accession"],
        source=authority["source"], source_kind="sec", passage=authority["passage"], context=context,
        status="kept", checker=checker, check_reason=reason, text=text, authority=authority,
    )  # fmt: skip
