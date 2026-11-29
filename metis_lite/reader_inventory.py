"""Freeze the full SEC documents used by the private filing reader."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from . import reader_ixbrl, sec
from .text import FilingDocument as _Document

DIRECTORY = "reader-inventory"
MANIFEST = DIRECTORY + "/index.json"
_ANNUAL = {*sec.FORM_10K, "20-F", "40-F"}
_INTERIM = {*sec.FORM_10Q, "10-QT", "6-K"}
_FORMS = _ANNUAL | _INTERIM
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")
_SOURCE_ID = re.compile(r"reader-inventory/[a-zA-Z0-9_.-]+\.txt")


def _eligible(client: sec.SecClient, cik: int, cutoff: dt.datetime) -> list[tuple[sec.Filing, dt.datetime]]:
    subs = client.get_json(f"{sec.SUBMISSIONS}CIK{cik:010d}.json")
    if int(subs["cik"]) != cik:
        raise ValueError("SEC submissions issuer mismatch.")
    end = cutoff.date().isoformat()
    start = (cutoff.date() - dt.timedelta(days=6 * 366)).isoformat()
    archives = sec.archived_blocks(client, subs, end, lambda: start)
    found: dict[str, tuple[sec.Filing, dt.datetime]] = {}
    for rows in chain([subs["filings"]["recent"]], archives):
        for filing, stamp in zip(sec.recent_filings(rows), rows["acceptanceDateTime"], strict=True):
            if filing.form not in _FORMS or not start <= filing.filed <= end:
                continue
            accepted = dt.datetime.fromisoformat(stamp)
            if accepted.utcoffset() is None:
                raise ValueError("SEC acceptance timestamp has no offset.")
            if accepted > cutoff:
                continue
            entry = filing, accepted.astimezone(dt.UTC)
            if found.setdefault(filing.accession, entry) != entry:
                raise ValueError("Conflicting SEC submission metadata.")
    return sorted(found.values(), key=lambda row: row[0].accession)


def statement_vintages(metadata: Sequence[Mapping[str, Any]]) -> tuple[tuple[str, ...], list[str]]:
    """Pick filings for the latest three income columns, four fiscal years and the latest interim."""
    annual, interim = {}, {}
    for row in sorted(metadata, key=lambda item: (item["filed"], item["accession"])):
        if not row["period"]:
            continue
        if row["form"] in _ANNUAL:
            annual[row["period"]] = row["accession"]
        elif row["form"] in _INTERIM:
            interim[row["period"]] = row["accession"]
    years = sorted(annual, reverse=True)
    filings = [annual[years[0]]] if years else []
    if len(years) > 1:
        filings.append(annual[years[min(2, len(years) - 1)]])
    if interim:
        filings.append(interim[max(interim)])
    return tuple(filings), years


def _document_url(base: str, reference: str) -> str | None:
    url = urlsplit(urljoin(base, reference))
    directory = urlsplit(base).path.rsplit("/", 1)[0]
    path = unquote(url.path)
    name = path.removeprefix(directory + "/")
    if (
        url.scheme == "https"
        and url.netloc == "www.sec.gov"
        and path.startswith(directory + "/")
        and re.fullmatch(r"[a-zA-Z0-9_.-]+\.(?:html?|txt)", name, re.I)
    ):
        return f"https://www.sec.gov{path}"
    return None


def _save(path: Path, data: bytes) -> str:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stage = Path(stream.name)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(stage, path)
    except FileExistsError:
        if path.resolve() != path.absolute() or path.read_bytes() != data:
            raise ValueError(f"Existing reader evidence differs: {path}") from None
    finally:
        stage.unlink()
    return hashlib.sha256(data).hexdigest()


def archive_document(run_dir: Path, source_id: str, url: str, raw: bytes) -> tuple[dict[str, str], set[str]]:
    """Normalize and index the same acquired bytes, freezing both the text and any inline coordinates."""
    if not _SOURCE_ID.fullmatch(source_id):
        raise ValueError("Invalid reader inventory source ID.")
    decoded = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    has_inline = bool(re.search(rb"<ix:nonfraction[\s>]", raw, re.I))
    document = _Document()
    if url.lower().endswith(".txt") and not re.search(r"<(?:html|document|table)\b", decoded, re.I):
        if has_inline:
            raise ValueError("Inline facts require a filing markup document.")
        content = decoded
    else:
        document.feed(decoded)
        content = document.finish()
    data = content.encode()
    hashes = {"sha256": _save(run_dir / source_id, data)}
    if has_inline:
        cells = reader_ixbrl.resolve(raw, document.coordinates)
        hashes["raw_sha256"] = _save(run_dir / (source_id + ".html"), raw)
        hashes["cell_contexts_sha256"] = _save(
            run_dir / (source_id + ".cells.json"), (canonical(cells) + "\n").encode()
        )
    return hashes, document.links


def _collect(
    run_dir: Path,
    client: sec.SecClient,
    cik: int,
    cutoff: dt.datetime,
    excluded: frozenset[str] = frozenset(),
) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    included: set[str] = set()

    def add(url: str, filing: sec.Filing, accepted: dt.datetime) -> None:
        """Archive one document in the selected filing's source inventory."""
        source_id = f"{DIRECTORY}/{filing.accession}-{url.rsplit('/', 1)[-1]}.txt"
        hashes, _ = archive_document(run_dir, source_id, url, client.get(url))
        entries[source_id] = dict(
            cik=cik, accession=filing.accession, accepted=accepted.isoformat(), filed=filing.filed,
            url=url, form=filing.form, period=filing.report_date, **hashes
        )  # fmt: skip
        included.add(url)

    filings = [(f, at) for f, at in _eligible(client, cik, cutoff) if f.accession.replace("-", "") not in excluded]
    metadata = [dict(form=f.form, period=f.report_date, accession=f.accession, filed=f.filed) for f, _ in filings]
    accessions, _ = statement_vintages(metadata)
    for filing, accepted in filings:
        if filing.accession not in accessions:
            continue
        if not _ACCESSION.fullmatch(filing.accession):
            raise ValueError("Invalid SEC accession.")
        base = filing.directory(cik)
        primary = _document_url(base, filing.primary)
        if primary is None:
            raise ValueError("Invalid SEC primary document URL.")
        add(primary, filing, accepted)
        if filing.form not in {"6-K", "40-F"}:
            continue
        for kind, description, path in filing.exhibits(client, base):
            url = _document_url(base, path)
            kind = kind.upper()
            if url is None or url in included or not kind.startswith("EX-"):
                continue
            if kind.startswith("EX-99") or re.search(
                r"financial statements|financial information|annual report|quarterly report", description, re.I
            ):
                add(url, filing, accepted)
    return entries


def freeze(
    run_dir: Path,
    company: dict[str, Any],
    cache: Path,
    *,
    client: sec.SecClient | None = None,
) -> dict[str, dict[str, Any]]:
    """Acquire selected statement filings and publish a content-addressed reader inventory once."""
    cik = int(company["cik"])
    cutoff = dt.datetime.fromisoformat(company["cutoff"])
    if cutoff.utcoffset() is None or cutoff.date().isoformat() != company["as_of"]:
        raise ValueError("Invalid inventory cutoff.")
    (run_dir / DIRECTORY).mkdir()
    excluded = frozenset(a.replace("-", "") for a in company.get("excluded_accessions", ()))
    entries = _collect(run_dir, client or sec.SecClient(cache), cik, cutoff, excluded)
    if not entries:
        raise ValueError("No eligible SEC documents for the reader inventory.")
    _save(run_dir / MANIFEST, (json.dumps(entries, indent=2, sort_keys=True) + "\n").encode())
    return load(run_dir)


def load(run_dir: Path) -> dict[str, dict[str, Any]]:
    """Read frozen metadata and verify the exact LF-normalized content before returning it."""
    entries = json.loads((run_dir / MANIFEST).read_bytes())
    if not isinstance(entries, dict) or not entries:
        raise ValueError("Reader inventory is empty or invalid.")
    result = {}
    for source_id, meta in entries.items():
        if not _SOURCE_ID.fullmatch(source_id):
            raise ValueError("Invalid reader inventory source ID.")
        path = run_dir / source_id
        text = _verified_bytes(path, meta.get("sha256")).decode("utf-8")
        if "\r" in text:
            raise ValueError(f"Reader text must use LF line endings: {source_id}")
        source = {**meta, "content": text}
        if {"raw_sha256", "cell_contexts_sha256"}.intersection(meta):
            _verified_bytes(path.with_suffix(".txt.html"), meta.get("raw_sha256"), digest_only=True)
            cells = _verified_bytes(path.with_suffix(".txt.cells.json"), meta.get("cell_contexts_sha256"))
            source["cell_contexts"] = json.loads(cells)
        result[source_id] = source
    return result


def _verified_bytes(path: Path, expected: str | None, *, digest_only: bool = False) -> bytes:
    """Verify each original byte stream before parsing it. Large raw HTML needs only its digest."""
    if path.resolve() != path.absolute():
        raise ValueError(f"Reader evidence must be a local file: {path.name}")
    with path.open("rb") as stream:
        data = b"" if digest_only else stream.read()
        digest = hashlib.file_digest(stream, "sha256") if digest_only else hashlib.sha256(data)
    if digest.hexdigest() != expected:
        raise ValueError(f"Reader source digest mismatch: {path.name}")
    return data


def canonical(value: Any) -> str:
    """Serialize admission and provider records identically for content addressing."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def json_digest(value: Any) -> str:
    """Hash a canonical JSON record."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def corpus_digest(sources: Mapping[str, Mapping[str, Any]]) -> str:
    """Bind manifest metadata and the verified content digests for the selected filings."""
    return json_digest(
        {
            sid: {key: value for key, value in row.items() if key not in {"content", "cell_contexts"}}
            for sid, row in sources.items()
        }
    )
