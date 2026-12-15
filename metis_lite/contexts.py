"""Validate financial contexts before arithmetic and retain the filing inputs of calculated results."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from . import scorecard_inputs
from .binding import derived_authority, figure_context_matches, filed_shape
from .figures import Calc, fmt
from .source_records import SourceIndex


def validate(items: list[dict[str, Any]], company: dict[str, Any], sources: SourceIndex) -> None:
    """Mark archived figures whose filed authority cannot support their quoted context."""
    spans: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    canonical: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    series: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    figures = [i for i in items if i["type"] == "figure" and i["status"] == "kept" and not i.get("incompatible")]
    for i in figures:
        authority = i.get("authority")
        source = sources.get(i["source"], {})
        issuer = str(i.get("issuer", "")).lstrip("0")
        if authority is None:
            if derived_authority(i, company, sources) is None:
                i["incompatible"] = "verified filing derivation is unavailable"
                continue
        elif not (filed_shape(authority) and figure_context_matches(i, authority, source, company, sources)):
            i["incompatible"] = "figure is outside the filing cutoff or its recorded context"
            continue
        if (
            not issuer
            or not all(i.get(k) for k in ("sign_convention", "definition", "filing"))
            or (bool(i.get("period_start")) != (i["period_type"] != "balance_sheet_date"))
        ):
            i["incompatible"] = "incomplete period or financial definition"
        else:
            spans[issuer, i["period_type"], i["period_end"]].add(i["period_start"])
            if i.get("structured", {}).get("status") in ("confirmed", "filled"):
                canonical[issuer, i["period_type"], i["period_end"]].add(i["period_start"])
            series[issuer, i["metric"], i["period_type"]].add(i.get("currency", ""))
    for i in figures:
        issuer = str(i.get("issuer", "")).lstrip("0")
        key = (issuer, i["period_type"], i["period_end"])
        if len(spans[key]) > 1 and (len(canonical[key]) != 1 or i.get("period_start") not in canonical[key]):
            i["incompatible"] = "different start dates for the same named period"
        if len(series[issuer, i["metric"], i["period_type"]]) > 1:
            i["incompatible"] = "the series changes reporting currency"


def checked(
    calcs: list[Calc], figs: list[dict[str, Any]], notes: list[str], known: list[Calc] | None = None
) -> list[Calc]:
    """Reject arithmetic on mixed issuers, currencies or a measure that changes definition."""
    by_id = {i["id"]: i for i in figs}
    lineage = {cid: {cid} for cid in by_id}
    refused = set()
    out = []
    for k in [*(known or []), *calcs]:
        leaves = set().union(*(lineage.get(cid, set()) for cid in k.inputs))
        inputs = [by_id[cid] for cid in leaves]
        definitions: dict[str, set[str]] = defaultdict(set)
        # Compare whole capital-spending definitions across periods, retaining the individual filed lines.
        spending = {f["id"] for f in inputs if f["metric"] == "capital_expenditures"}
        for f in scorecard_inputs.with_spending_totals(inputs):
            if f["metric"] == "capital_expenditures":
                spending.difference_update(f["inputs"])
            definitions[f["metric"]].add(f["definition"].removeprefix("us-gaap:"))
        reason = ""
        if any(cid in refused for cid in k.inputs):
            reason = "an input calculation was refused"
        elif any(cid not in lineage for cid in k.inputs):
            reason = "an input reference is unavailable"
        elif len({str(f["issuer"]).lstrip("0") for f in inputs}) > 1:
            reason = "inputs are for different issuers"
        elif len({f["currency"] for f in inputs if f["currency"]}) > 1:
            reason = "inputs use different currencies"
        elif spending or any(len(defs) > 1 for defs in definitions.values()):
            reason = "the filing definition changes between inputs"
        if reason:
            notes.append(f"{k.label} not comparable: {reason}")
            refused.add("calc:" + k.id)
        else:
            currencies = {f["currency"] for f in inputs if f["currency"]}
            if k.unit in ("usd", "usd_per_share") and len(currencies) == 1:
                currency = next(iter(currencies))
                if currency != "USD":
                    k.unit = currency if k.unit == "usd" else currency + "/shares"
                    k.display = fmt(k.value, k.unit)
            lineage["calc:" + k.id] = leaves
            if k in calcs:
                out.append(k)
    return out


def trace(calcs: list[dict[str, Any]], figs: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> None:
    """Store the source context once per leaf and refer to it by ID at every arithmetic step."""
    leaves = {i: {i} for i in (*(f["id"] for f in figs), *(extra or {}))}
    for k in calcs:
        refs = set().union(*(leaves.get(i, set()) for i in k["inputs"]))
        k["figure_inputs"] = sorted(refs)
        leaves["calc:" + k["id"]] = refs
