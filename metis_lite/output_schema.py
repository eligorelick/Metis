"""Closed JSON output contracts for the research, checking and writing stages."""

from typing import Any

STRING = {"type": "string"}


def record(**fields: dict[str, Any]) -> dict[str, Any]:
    """Return an object schema requiring exactly the supplied named fields."""
    return {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}


def array(item: dict[str, Any]) -> dict[str, Any]:
    """Return the array schema for items described by the supplied schema."""
    return {"type": "array", "items": item}


def choice(values: list[str]) -> dict[str, Any]:
    """Return a string schema limited to the supplied values."""
    return {**STRING, "enum": values}
