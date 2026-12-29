"""The filing and web source records loaded for evidence verification."""

import http.client
import zlib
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


def page_day(source: Mapping[str, Any]) -> str:
    """The day a web page gives as its own, with the day of a later update, or '' when it gives none."""
    return ", last updated ".join(filter(None, (source.get("published"), source.get("updated"))))


def response_body(response: Any, limit: int, expanded_limit: int | None = None) -> bytes:
    """Read a complete source, rejecting short transfers and oversized wire or decoded bodies."""
    try:
        data: bytes = response.read(limit + 1)
        if getattr(response, "length", 0):
            raise http.client.IncompleteRead(data, response.length)
        if not data or len(data) > limit:
            raise ConnectionError("Empty or oversized response.")
        encoding = getattr(response, "headers", {}).get("Content-Encoding", "").lower()
        if encoding in ("gzip", "deflate"):
            decoder = zlib.decompressobj(47)
            limit = expanded_limit or limit
            data = decoder.decompress(data, limit + 1)
            if not decoder.eof or decoder.unused_data or not data or len(data) > limit:
                raise ConnectionError("Incomplete or oversized compressed response.")
        elif encoding not in ("", "identity"):
            raise ConnectionError("Unsupported content encoding.")
        return data
    except (http.client.IncompleteRead, zlib.error) as exc:
        raise ConnectionError(f"Damaged response ({type(exc).__name__}).") from exc
