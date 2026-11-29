"""Resolve the inline facts physically present at normalized filing coordinates."""

from __future__ import annotations

import datetime as dt
import io
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, cast

Mark = tuple[int, str, dict[str, str | None]]
_XBRL = "http://www.xbrl.org/2003/instance"
_NS = {"x": _XBRL, "d": "http://xbrl.org/2006/xbrldi"}
_IX = "http://www.xbrl.org/2013/inlineXBRL"
_CURRENCY = "http://www.xbrl.org/2003/iso4217"
_TRANSFORMS = {
    f"http://www.xbrl.org/inlineXBRL/transformation/{date}"
    for date in (
        "2010-04-20",
        "2011-07-31",
        "2015-02-26",
        "2020-02-12",
        "2022-02-16",
    )
}
_DOT_NUMBER = re.compile(r"(?:[0-9, \u00a0]+(?:\.[0-9 \u00a0]+)?|\.[0-9 \u00a0]+)")
_COMMA_NUMBER = re.compile(r"(?:[0-9. \u00a0]+(?:,[0-9 \u00a0]+)?|,[0-9 \u00a0]+)")
_PLAIN_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")
_DECIMAL_FORMATS: dict[str | None, tuple[re.Pattern[str], Mapping[int, int | None]]] = {
    None: (_PLAIN_NUMBER, str.maketrans("", "")),
    **{name: (_DOT_NUMBER, str.maketrans("", "", ", \u00a0")) for name in ("num-dot-decimal", "numdotdecimal")},
    **{name: (_COMMA_NUMBER, str.maketrans(",", ".", ". \u00a0")) for name in ("num-comma-decimal", "numcommadecimal")},
}
_CIK_SCHEME = {"http://www.sec.gov/cik", "https://www.sec.gov/cik"}


def _qname(value: str, namespaces: dict[str, str]) -> tuple[str, str]:
    prefix, colon, label = value.strip().partition(":")
    return (namespaces.get(prefix, ""), label) if colon else (namespaces.get("", ""), prefix)


def _context(row: ET.Element, namespaces: dict[str, str]) -> dict[str, Any] | None:
    try:
        (issuer,) = row.findall("x:entity/x:identifier", _NS)
        (period,) = row.findall("x:period", _NS)
        instant, start, end = (
            period.findtext(f"x:{name}", "", _NS).strip() for name in ("instant", "startDate", "endDate")
        )
        if len(period) == 1 and instant and not (start or end):
            end = instant
        elif len(period) != 2 or instant or not start or not end:
            return None
        if start >= end or any(dt.date.fromisoformat(day).isoformat() != day for day in (start, end) if day):
            return None
    except ValueError:
        return None
    cik = (issuer.text or "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", cik) or issuer.get("scheme", "").lower() not in _CIK_SCHEME:
        return None
    members = f"{{{_NS['d']}}}explicitMember"
    dimensions: dict[str, str] = {}
    for scope in [*row.findall("x:entity/x:segment", _NS), *row.findall("x:scenario", _NS)]:
        for member in scope:
            axis, value = member.get("dimension", ""), (member.text or "").strip()
            # Unknown or ambiguous dimensions cannot establish a consolidated amount.
            if (
                member.tag != members
                or axis in dimensions
                or not all(_qname(label, namespaces)[0] for label in (axis, value))
            ):
                return None
            dimensions[axis] = value
    return {"cik": int(cik), "start": start, "end": end, "dimensions": dimensions}


def _measure(row: ET.Element, namespaces: dict[str, str]) -> str:
    uri, label = _qname(row.text or "", namespaces)
    if uri == _CURRENCY and re.fullmatch(r"[A-Z]{3}", label):
        return label
    return label if uri == _XBRL and label in {"shares", "pure"} else ""


def _unit(row: ET.Element, namespaces: dict[str, str]) -> str:
    if len(row) != 1:
        return ""
    if row.find("x:measure", _NS) is not None:
        return _measure(row[0], namespaces)
    if row.find("x:divide", _NS) is None:
        return ""
    parts = [row[0].findall(f"x:{side}/x:measure", _NS) for side in ("unitNumerator", "unitDenominator")]
    measures = [_measure(matches[0], namespaces) if len(matches) == 1 else "" for matches in parts]
    return "/".join(measures) if all(measures) else ""


def parse_document(raw: bytes) -> tuple[ET.Element, dict[str, str]]:
    """Parse the document and reject ambiguous prefix bindings during QName resolution."""
    parser = ET.iterparse(io.BytesIO(raw), events=("start-ns",))
    namespaces: dict[str, str] = {}
    for _, payload in parser:
        prefix, uri = cast(tuple[str, str], payload)
        if namespaces.setdefault(prefix, uri) != uri:
            namespaces[prefix] = ""
    return cast(ET.Element, getattr(parser, "root", None)), namespaces


def decode_number(token: str, attrs: dict[str, str | None], namespaces: dict[str, str]) -> tuple[int, int, str] | None:
    """Return the signed, scaled exact decimal text for a supported inline transform."""
    fmt = attrs.get("format") or ""
    uri, label = _qname(fmt, namespaces)
    exponent = attrs.get("scale") or "0"
    sign_attr = attrs.get("sign") or ""
    if (
        len(token) > 80
        or not re.fullmatch(r"[+-]?[0-9]{1,2}", exponent)
        or abs(int(exponent)) > 30
        or sign_attr not in {"", "-"}
        or "continuedat" in attrs
        or any((key.endswith(":nil") or key.endswith("}nil")) and val in {"true", "1"} for key, val in attrs.items())
        or (fmt and uri not in _TRANSFORMS)
    ):
        return None
    if label == "fixed-zero" or (label == "zerodash" and token in {"-", "\u2013", "\u2014"}):
        token, fmt = "0", ""
    transform = _DECIMAL_FORMATS.get(label if fmt else None)
    if not transform or not transform[0].fullmatch(token):
        return None
    number = token.translate(transform[1])
    if not _PLAIN_NUMBER.fullmatch(number):
        return None
    scale, sign = int(exponent), -1 if sign_attr == "-" else 1
    value = Decimal(f"{sign_attr}{number}e{scale}")
    return scale, sign, format(value, "f")


def resolve(raw: bytes, coordinates: dict[str, list[Mark]]) -> dict[str, list[dict[str, Any]]]:
    """Resolve exact inline numeric tags at the marked coordinates into issuer, unit and period evidence."""
    if not coordinates:
        return {}
    # An empty list marks a visible tag whose coordinate could not be proved.
    # Only absent coordinates are candidates for printed-only evidence.
    result: dict[str, list[dict[str, Any]]] = {key: [] for key in coordinates}
    try:
        root, namespaces = parse_document(raw)
    except (ET.ParseError, ValueError):
        return result
    if namespaces.get("ix") != _IX:
        return result
    path = ".//ix:resources//x:"
    scope = {**_NS, "ix": _IX}
    context_rows, unit_rows = (root.findall(path + name, scope) for name in ("context", "unit"))
    if any(len(rows) != len({row.get("id") for row in rows}) for rows in (context_rows, unit_rows)):
        return result
    contexts = {row.get("id", ""): data for row in context_rows if (data := _context(row, namespaces))}
    units = {row.get("id", ""): name for row in unit_rows if (name := _unit(row, namespaces))}
    for key, marks in coordinates.items():
        records = result[key]
        for _, token, attrs in marks:
            context_ref, unit_ref = attrs.get("contextref") or "", attrs.get("unitref") or ""
            tag = attrs.get("name") or ""
            context, unit = contexts.get(context_ref), units.get(unit_ref)
            measure = decode_number(token, attrs, namespaces)
            if not (context and unit and measure and _qname(tag, namespaces)[0]) or not (context_ref and unit_ref):
                records.clear()
                break
            scale, _, value = measure
            records.append(
                {
                    **context,
                    "tag": tag,
                    "unit": unit,
                    "scale": scale,
                    "value": value,
                    "text": token,
                    "format": attrs.get("format") or "",
                }
            )
    return result
