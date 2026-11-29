"""The filing and web source records loaded for evidence verification."""

from collections.abc import Mapping
from typing import Any, NotRequired

from .filing_types import FilingSource


class EvidenceSource(FilingSource):
    """Saved source metadata with the archived text and its byte digest."""

    content: str
    content_sha: str
    host: NotRequired[str]
    final_url: NotRequired[str]
    sha256: NotRequired[str]
    published: NotRequired[str | None]


# Readers also accept partial archived and fingerprinted records.
SourceIndex = Mapping[str, Mapping[str, Any]]
