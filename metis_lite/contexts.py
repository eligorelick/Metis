"""Validate financial contexts before arithmetic and retain the filing inputs of calculated results."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .calc import Calc


def validate(items: list[dict[str, Any]], company: dict[str, Any], sources: dict[str, dict[str, Any]]) -> None:
    spans: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    canonical: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    series: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    figures = [i for i in items if i["type"] == "figure" and i["status"] == "kept" and not i.get("incompatible")]
    for i in figures:
        issuer = str(i.get("issuer", "")).lstrip("0")
        url = sources.get(i["source"], {}).get("url", "")
        filing_issuer = re.search(r"/edgar/data/(\d+)/", url, re.I)
        expected = (filing_issuer[1] if filing_issuer else "") if i.get("company") else str(company["cik"])
        unit = i.get("unit", "")
        correct = (
            "shares"
            if i["metric"] == "diluted_shares"
            else "percent"
            if i["metric"] == "reported_roe"
            else i.get("currency", "") + ("/shares" if i["metric"] == "diluted_eps" else "")
        )
        source = sources.get(i["source"], {})
        if str(i.get("company") or "").upper() != str(source.get("rival") or "").upper():
            i["incompatible"] = "quoted issuer differs from the source filing"
        elif not issuer or issuer != expected.lstrip("0"):
            i["incompatible"] = "issuer does not match the filing"
        elif (
            not unit
            or unit != correct
            or (not i.get("company") and i.get("currency") not in ("", company.get("reporting_currency", "USD")))
        ):
            i["incompatible"] = "unit or reporting currency differs"
        elif not all(i.get(k) for k in ("period_end", "sign_convention", "definition", "filing")) or (
            bool(i.get("period_start")) != (i["period_type"] != "balance_sheet_date")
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
        for f in inputs:
            definitions[f["metric"]].add(f["definition"].split(":")[-1])
        reason = ""
        if any(cid in refused for cid in k.inputs):
            reason = "an input calculation was refused"
        elif len({str(f["issuer"]).lstrip("0") for f in inputs}) > 1:
            reason = "inputs are for different issuers"
        elif len({f["currency"] for f in inputs if f["currency"]}) > 1:
            reason = "inputs use different currencies"
        elif any(len(defs) > 1 for defs in definitions.values()):
            reason = "the filing definition changes between inputs"
        if reason:
            notes.append(f"{k.label} not comparable: {reason}")
            refused.add("calc:" + k.id)
        else:
            lineage["calc:" + k.id] = leaves
            if k in calcs:
                out.append(k)
    return out


def trace(calcs: list[dict[str, Any]], figs: list[dict[str, Any]]) -> None:
    """Store the source context once per leaf and refer to it by ID at every arithmetic step."""
    leaves = {i["id"]: {i["id"]} for i in figs}
    for k in calcs:
        refs = set().union(*(leaves.get(i, set()) for i in k["inputs"]))
        k["figure_inputs"] = sorted(refs)
        leaves["calc:" + k["id"]] = refs
