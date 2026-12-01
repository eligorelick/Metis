"""Typed authority for financial figures and conservative bindings for report numbers."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any, cast

from . import reader, reader_statements, share_reconciliation
from .figures import MAGNITUDES, METRICS, SCALES, cik, filed_shape, fmt
from .filing_recovery import PRIMARY_TAGS, REPORT_BASES, TABLE_PREFIX
from .reference_data import FILING_REFERENCE
from .same_date_claims import BASES as BRIDGE_BASES
from .same_date_claims import NONCURRENT_MARKETABLE_DEBT_TAG
from .source_records import EvidenceSource, SourceIndex
from .text import NUM_RE, normalize, parse_number
from .xbrl_facts import FOREIGN_ANNUALS, TAGS, UNIT_WORDS, filed_statement, statement_unit, value_text

PERIODS: dict[str, str] = FILING_REFERENCE["period_labels"]
BRIDGE_FLOWS = {"statement_interest", "statement_cash_interest", "statement_consolidated_pretax"}
PERIOD_LENGTHS = {"fiscal_year": (350, 380), "quarter": (65, 105), "year_to_date": (65, 349)}


def amount(authority: dict[str, Any]) -> float:
    """Read a numeric authority value after checking its scale."""
    if authority["scale"] not in SCALES or isinstance(authority["value"], bool):
        raise ValueError("invalid figure value or scale")
    return float(authority["value"])


def _structured_amount(authority: dict[str, Any], cells: list[str]) -> float | None:
    """Read one formatted filing row only when its concept, units, date and accession agree."""
    unit = authority["unit"]
    unit_label = UNIT_WORDS.get(unit, unit.replace("/shares", " per share"))
    if authority["scale"] != "units":
        unit_label += f", in {authority['scale']}"
    if (
        len(cells) != 6
        or cells[1] != authority["basis"]
        or cells[4] != unit_label
        or any(authority[key] not in cells[5] for key in ("filed", "accession"))
        or any(authority[key] not in cells[2] for key in ("start", "end"))
    ):
        return None
    return parse_number(cells[3])


def _derived_leaves_match(
    row: dict[str, Any],
    authorities: list[dict[str, Any]],
    issuer: str,
    cutoff: str,
    excluded: list[str],
    sources: SourceIndex | None,
) -> bool:
    first = authorities[0]
    if sources is not None:
        source = sources.get(first["source"], {})
        content = source.get("content") or ""
        url_issuer = re.search(r"/companyfacts/CIK(\d+)\.json", source.get("url", ""))
        source_cik = cik(source.get("cik") or (url_issuer[1] if url_issuer else ""))
        if (
            source.get("kind") != "sec"
            or not source.get("structured")
            or source_cik != issuer
            or (row.get("company") or "") != (source.get("rival") or "")
            or any(source.get(key) and source[key] != first[key] for key in ("accession", "filed"))
            or not isinstance(content, str)
            or not isinstance(row.get("passage"), str)
            or not row["passage"]
        ):
            return False
        if not {row["passage"], *(a["passage"] for a in authorities)} <= set(content.splitlines()):
            return False
    for authority in authorities:
        if (
            cik(authority["cik"]) != issuer
            or authority["filed"] > cutoff
            or authority["accession"] in excluded
            or any(authority[key] != first[key] for key in ("start", "end", "filed", "accession", "source"))
            or row.get("source") != first["source"]
        ):
            return False
        printed = _structured_amount(authority, authority["passage"].split(" | "))
        if printed is None or printed * SCALES[authority["scale"]] != authority["value"]:
            return False
    return True


def _evaluate_derivation(
    row: dict[str, Any],
    authorities: list[dict[str, Any]],
    metric: str | None,
    period_type: str,
    currency: str,
    formula: Any,
) -> float | None:
    first = authorities[0]
    tags = [a["basis"].removeprefix("us-gaap:") for a in authorities]
    vals = [a["value"] for a in authorities]
    if metric == "preferred_equity":
        if (
            period_type != "balance_sheet_date"
            or row.get("definition") != "NoPreferredSharesOutstanding"
            or formula != "zero outstanding preferred shares imply zero preferred equity"
            or tags != ["PreferredStockSharesOutstanding"]
            or first["metric"] != tags[0]
            or first["unit"] != "shares"
            or first["currency"]
            or vals != [0]
            or first.get("dimensions")
            or first.get("security_class")
        ):
            return None
        calculated = 0
    elif metric == "common_shares_outstanding":
        if not share_reconciliation.valid_net_authority(row, authorities, tags, formula):
            return None
        calculated = vals[0] - vals[1]
    elif metric == "operating_income":
        # Recompute the producer's pretax-reconciled subtotal from exactly its typed operating leaves.
        methods: dict[str, list[str]] = FILING_REFERENCE["operating_income_methods"]
        if (
            not isinstance(formula, str)
            or formula not in methods
            or period_type == "balance_sheet_date"
            or row.get("definition") != "derived by code"
            or tags != ["GrossProfit", *methods[formula]]
            or any(
                a["unit"] != currency or a["currency"] != currency or a.get("dimensions") or a.get("security_class")
                for a in authorities
            )
            or [a["metric"] for a in authorities] != ["gross_profit", *methods[formula]]
        ):
            return None
        added = FILING_REFERENCE["operating_income_additions"]
        calculated = vals[0] - sum(-v if tag in added else v for tag, v in zip(tags[1:], vals[1:], strict=True))
    else:
        return None
    return calculated


def derived_authority(
    row: dict[str, Any],
    company: dict[str, Any] | None,
    sources: SourceIndex | None = None,
) -> dict[str, Any] | None:
    """Recompute supported producer derivations from their typed embedded filing leaves."""
    derivation = row.get("derivation")
    if not isinstance(derivation, dict) or row.get("incompatible") or row.get("status") not in (None, "kept"):
        return None
    leaves, refs = derivation.get("figures"), derivation.get("inputs")
    if not isinstance(leaves, list) or not leaves or not isinstance(refs, list):
        return None
    if not all(isinstance(ref, str) and ref and ref != row.get("id") for ref in refs) or len(set(refs)) != len(refs):
        return None
    if any(not isinstance(leaf, dict) or not filed_shape(leaf.get("authority")) for leaf in leaves):
        return None
    if refs != [leaf.get("id") for leaf in leaves]:
        return None

    authorities = [leaf["authority"] for leaf in leaves]
    first = authorities[0]
    issuer = cik(row.get("issuer"))
    cutoff = (company or {}).get("as_of", "9999-12-31")
    excluded = (company or {}).get("excluded_accessions", [])
    currency, metric, period_type = (row.get(k) for k in ("currency", "metric", "period_type"))
    shares = metric == "common_shares_outstanding"
    if (
        not issuer
        or (company and not row.get("company") and issuer != cik(company.get("cik")))
        or not isinstance(cutoff, str)
        or not isinstance(currency, str)
        or (currency != "" if shares else not re.fullmatch(r"[A-Z]{3}", currency))
        or (not shares and company and not row.get("company") and currency != company.get("reporting_currency", "USD"))
        or row.get("unit") != ("shares" if shares else currency)
        or row.get("period_end") != first["end"]
        or row.get("period_start") != first["start"]
        or row.get("filing") != first["accession"]
        or not isinstance(period_type, str)
        or period_type not in PERIODS
        or not isinstance(row.get("scale"), str)
        or row["scale"] not in SCALES
        or bool(first["start"]) != (period_type != "balance_sheet_date")
    ):
        return None

    foreign = (company or {}).get("annual_form", "").removesuffix("/A") in FOREIGN_ANNUALS
    if not all(filed_statement(a, {}, foreign, sources.values() if sources is not None else None) for a in authorities):
        return None
    if not _derived_leaves_match(row, authorities, issuer, cutoff, excluded, sources):
        return None

    calculated = _evaluate_derivation(row, authorities, metric, period_type, currency, derivation.get("formula"))
    if calculated is None:
        return None

    # Figure records carry a numeric value. Claims carry display text and a numeric number.
    reported = row.get("number", row.get("value"))
    if isinstance(reported, bool) or reported != calculated:
        return None
    if (
        "value" in row
        and not isinstance(row["value"], str)
        and (isinstance(row["value"], bool) or row["value"] != calculated)
    ):
        return None
    return {
        **first,
        "metric": metric,
        "basis": row["definition"],
        "value": calculated,
        "unit": "shares" if shares else currency,
        "currency": currency,
        "period_type": period_type,
        "passage": row.get("passage", ""),
        "scale": row.get("scale", "units"),
        "derivation": derivation,
    }


def _bridge_amount(claim: dict[str, Any], authority: dict[str, Any], source: Mapping[str, Any]) -> float | None:
    context = claim.get("context")
    unit = authority["unit"]
    cells = authority["passage"].split(" | ")
    start, end = authority["start"], authority["end"]
    span = f"{start} to {end}" if start else end
    if (
        not source.get("bridge_table")
        or (
            authority["basis"] != BRIDGE_BASES.get(authority["metric"]) and authority["metric"] != "finance_lease_total"
        )
        or bool(start) != (authority["metric"] in BRIDGE_FLOWS)
        or authority["scale"] != "units"
        or not isinstance(context, str)
        or len(cells) != 5
        or cells[:2] != [authority["basis"], span]
        or cells[3:] != [unit, f"{authority['filed']} {authority['accession']}"]
        or authority["end"] > source.get("period", "")
        or authority["passage"] + "\n" + context not in source.get("content", "").replace("\r\n", "\n")
    ):
        return None
    rows = context.splitlines()
    if not rows or len(set(rows)) != len(rows):
        return None
    parts = [row.split(" | ", 3) for row in rows]
    tags = [part[1] for part in parts if len(part) == 4]
    metric = authority["metric"]
    if metric == "statement_marketable_equity" and tags != ["EquitySecuritiesFvNi"]:
        return None
    if metric == "statement_cash" and {NONCURRENT_MARKETABLE_DEBT_TAG, "EquitySecuritiesFvNi"}.intersection(tags):
        return None
    if metric == "statement_marketable_debt" and tags != [NONCURRENT_MARKETABLE_DEBT_TAG]:
        return None
    values = [
        parse_number(part[2].removesuffix(" " + unit))
        for part in parts
        if len(part) == 4 and all(part) and part[2].endswith(" " + unit)
    ]
    signed = metric == "statement_consolidated_pretax"
    if len(values) != len(rows) or any(v is None or (v < 0 and not signed) for v in values):
        return None
    total = sum(v for v in values if v is not None)
    return total if parse_number(cells[2]) == total else None


def _printed_value_matches(
    a: dict[str, Any],
    src: EvidenceSource,
    metric: str,
    period_type: str,
    value: float,
) -> bool:
    basis = a["basis"]
    factor = SCALES[a["scale"]]
    cells = a["passage"].split(" | ")
    if src.get("structured"):
        if src.get("filing_table"):
            primary = a["source"].startswith("sources/sec/primary-table-") and (
                PRIMARY_TAGS.get(basis.removeprefix("us-gaap:")) == metric
            )
            period = {
                "balance_sheet_date": f"at {a['end']}",
                "fiscal_year": f"fiscal year ended {a['end']} ({a['start']} to {a['end']})",
            }.get(period_type)
            if primary and metric in {"revenue", "diluted_eps"} and period_type in ("year_to_date", "quarter"):
                period = f"{a['start']} to {a['end']}"
            label = METRICS[metric]
            if primary and metric == "diluted_eps":
                if not a.get("security_class"):
                    return False
                label += f" (Class {a['security_class']})"
            if (
                len(cells) != 7
                or cells[0] != label
                or not (
                    basis == REPORT_BASES.get(metric)
                    or primary
                    or metric == "capital_expenditures"
                    and basis.split(":")[-1]
                    in {"PaymentsToAcquirePropertyAndEquipment", "PaymentsToAcquireOtherPropertyPlantAndEquipment"}
                )
                or cells[2] != period
                or not a.get("column")
                or cells[6] != "Column " + a["column"]
            ):
                return False
            cells = cells[:6]
        elif basis.removeprefix("us-gaap:") not in TAGS.get(metric, []):
            return False
        printed = [_structured_amount(a, cells)]
    else:
        printed = [parse_number(token.group()) for token in NUM_RE.finditer(a["passage"])]
    return any(raw is not None and (abs(raw) if metric in MAGNITUDES else raw) * factor == value for raw in printed)


def figure_context_matches(
    figure: dict[str, Any],
    authority: dict[str, Any],
    source: Mapping[str, Any],
    company: dict[str, Any] | None,
    sources: SourceIndex | None = None,
) -> bool:
    """Check that an observation and its filing identify the same issuer, period, metric and units."""
    issuer, currency = cik(authority["cik"]), authority["currency"]
    metric = authority["metric"]
    unit = statement_unit(metric, currency)
    embedded = re.search(r"(?:/edgar/data/|/companyfacts/CIK)(\d+)(?:/|\.json)", source.get("url", ""), re.I)
    source_cik = cik(source.get("cik") or (embedded[1] if embedded else ""))
    peer = figure.get("company") or ""
    if not isinstance(peer, str):
        return False
    own = company if not peer else None
    if company and (peer.upper() != (source.get("rival") or "").upper() or peer and not source_cik):
        return False
    if company and (
        authority["filed"][:10] > company.get("as_of", "9999-12-31")[:10]
        or authority["accession"] in company.get("excluded_accessions", [])
    ):
        return False
    return bool(
        issuer
        and (not source_cik or issuer == source_cik)
        and (not own or issuer == cik(own.get("cik")))
        and (not figure.get("issuer") or issuer == cik(figure["issuer"]))
        and all(not source.get(key) or authority[key] == source[key] for key in ("accession", "filed"))
        and metric in METRICS
        and metric == figure.get("metric")
        and figure.get("period_type") in PERIODS
        and authority["basis"]
        and figure.get("definition") in (authority["basis"], authority["basis"].removeprefix("us-gaap:"))
        and authority["end"] == figure.get("period_end")
        and authority["start"] == figure.get("period_start", authority["start"])
        and authority["unit"] == unit == figure.get("unit", unit)
        and currency == figure.get("currency", "")
        and (not currency if unit in ("shares", "percent") else re.fullmatch(r"[A-Z]{3}", currency))
        and (not own or not currency or currency == own.get("reporting_currency", "USD"))
        and all(authority[key] == figure.get(key) for key in ("source", "passage"))
        and source.get("kind") == "sec"
        and filed_statement(
            authority,
            source,
            ((own or {}).get("annual_form") or source.get("form", "")).removesuffix("/A") in FOREIGN_ANNUALS,
            sources.values() if sources is not None else None,
        )
    )


def authorities(
    claims: list[dict[str, Any]], sources: SourceIndex, company: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    """Validate producer-supplied authority against the saved figure and its source."""
    figures = [f for f in claims if f.get("type") == "figure"]
    counts = Counter(f["id"] for f in figures)
    valid: dict[str, dict[str, Any]] = {}
    texts: dict[str, str] = {}
    for claim in figures:
        fid = claim["id"]
        if counts[fid] != 1:
            continue
        source_id = claim.get("source")
        source = sources.get(source_id, {}) if isinstance(source_id, str) else {}
        if (
            str(fid).startswith(reader.CLAIM_PREFIX)
            or "reader_evidence" in claim
            or "evidence_label" in claim
            or (isinstance(source_id, str) and source_id.startswith("reader-inventory/"))
            or source.get("reader_inventory") is True
        ):
            checked = reader.replay_authority(claim, sources)
        elif claim.get("authority") is None:
            checked = derived_authority(claim, company, sources)
        else:
            checked = _filed_observation(claim, sources, company, texts)
        if checked is not None:
            valid[fid] = checked
    return valid


def _filed_observation(
    f: dict[str, Any], sources: SourceIndex, company: dict[str, Any] | None, texts: dict[str, str]
) -> dict[str, Any] | None:
    a = f["authority"]
    if not filed_shape(a) or f.get("incompatible") or f.get("status") != "kept":
        return None
    metric = a["metric"]
    src = cast(EvidenceSource, sources.get(a["source"], {}))
    if a["source"] not in texts:
        texts[a["source"]] = normalize(src.get("content", ""))
    if not figure_context_matches(f, a, src, company, sources):
        return None
    passage = normalize(a["passage"])
    if not passage or passage not in texts[a["source"]]:
        return None
    end = dt.date.fromisoformat(a["end"])
    start = dt.date.fromisoformat(a["start"]) if a["start"] else None
    value = abs(a["value"]) if metric in MAGNITUDES else a["value"]
    period_type = f["period_type"]
    if (start is None) != (period_type == "balance_sheet_date"):
        return None
    if start:
        days = (end - start).days + 1
        lower, upper = PERIOD_LENGTHS[period_type]
        if not lower <= days <= upper:
            return None
    if not math.isfinite(value) or value != f.get("number"):
        return None
    if a.get("inputs") or a.get("formula") or f.get("derived"):
        return None
    if metric in BRIDGE_BASES and (
        metric not in {"statement_cash_interest", "redeemable_minority", "finance_lease_total"}
        or src.get("bridge_table")
    ):
        if _bridge_amount(f, a, src) != value:
            return None
    elif not _printed_value_matches(a, src, metric, period_type, value):
        return None
    return {**a, "period_type": period_type}


def display(a: dict[str, Any]) -> str:
    """Format an authoritative figure in the scale and unit used for display."""
    metric, unit, value = a["metric"], a["unit"], amount(a)
    if metric in MAGNITUDES:
        value = abs(value)
    if metric in REPORT_BASES and a.get("source", "").startswith(TABLE_PREFIX):
        scale = a["scale"]
        digits, _ = value_text(value / SCALES[scale], unit + "/shares")
        prefix = "$" if unit == "USD" else unit + " "
        return prefix + digits + ("" if scale == "units" else " " + scale.removesuffix("s"))
    rendered = fmt(value, {"USD": "usd", "USD/shares": "usd_per_share"}.get(unit, unit))
    return rendered + " per share" if unit.endswith("/shares") else rendered


def _valid_scenario_parameters(calc: dict[str, Any]) -> bool:
    model = calc.get("model")
    if model is None:
        return not calc["id"].startswith("value_per_share_")
    if not isinstance(model, dict) or not model.get("version") or not isinstance(model.get("parameters"), dict):
        return False
    case = model.get("case")
    if case not in ("lower", "base", "upper") or calc["id"] != f"value_per_share_{case}":
        return False
    for name, field in model["parameters"].items():
        if not isinstance(field, dict):
            return False
        value = field.get("value")
        refs = field.get("inputs")
        kind = field.get("source_type")
        if (
            not isinstance(value, int | float)
            or isinstance(value, bool)
            or not math.isfinite(value)
            or field.get("unit") != "percent"
            or not field.get("formula")
            or not field.get("as_of")
            or not isinstance(refs, list)
            or any(ref not in calc["inputs"] for ref in refs)
        ):
            return False
        if kind == "default":
            if refs or field.get("default") != f"{model['version']}:{name}":
                return False
        elif kind not in ("company", "market") or not refs or field.get("default"):
            return False
    return bool(model["parameters"])


def output_currency(unit: str) -> str | None:
    """Currency for a monetary unit, empty for a dimensionless unit, None for unknown units."""
    if unit in ("percent", "ratio", "multiple"):
        return ""
    if unit in ("usd", "usd_per_share"):
        return "USD"
    match = re.fullmatch(r"([A-Z]{3})(?:/shares)?", unit)
    return match[1] if match else None


def calc_authorities(calcs: list[dict[str, Any]], figures: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Validate each calculation against the ultimate filing inputs of its arithmetic."""
    by_id = {"calc:" + c["id"]: c for c in calcs}
    duplicate = {cid for cid, count in Counter("calc:" + c["id"] for c in calcs).items() if count > 1}
    valid: dict[str, dict[str, Any]] = {}
    resolved: dict[str, frozenset[str]] = {}

    def resolve(cid: str, seen: frozenset[str]) -> frozenset[str]:
        """Resolve an authority by ID while tracking visited derivation inputs."""
        if cid in seen or cid in duplicate:
            return frozenset()
        if cid in resolved:
            return resolved[cid]
        figure = figures.get(cid)
        node = figure if figure is not None else by_id.get(cid)
        if node is None:
            return frozenset()
        refs = node.get("inputs")
        if figure is not None and not refs:
            resolved[cid] = frozenset((cid,))
            return resolved[cid]
        formula = node.get("formula")
        if not isinstance(formula, str) or not formula.strip() or not isinstance(refs, list) or not refs:
            return frozenset()
        if not all(isinstance(ref, str) for ref in refs):
            return frozenset()
        branches = [resolve(ref, seen | {cid}) for ref in refs]
        if not all(branches):
            return frozenset()
        leaves = frozenset().union(*branches)
        if figure is None:
            if not _valid_scenario_parameters(node) or any(
                figures[leaf].get("period_type") not in PERIODS for leaf in leaves
            ):
                return frozenset()
            issuers = {cik(figures[leaf]["cik"]) for leaf in leaves}
            currencies = {figures[leaf]["currency"] for leaf in leaves if figures[leaf]["currency"]}
            try:
                value = float(node["value"])
                currency = output_currency(node["unit"])
                expected = fmt(value, node["unit"])
            except (KeyError, TypeError, ValueError, OverflowError):
                return frozenset()
            if (
                len(issuers) != 1
                or "" in issuers
                or len(currencies) > 1
                or currency is None
                or (currency and currencies != {currency})
                or not math.isfinite(value)
                or expected != node.get("display")
            ):
                return frozenset()
            periods = sorted(
                {(figures[leaf]["end"], figures[leaf]["start"] or "", figures[leaf]["period_type"]) for leaf in leaves}
            )
            valid[cid] = {
                **node,
                "lineage": {
                    "cik": next(iter(issuers)),
                    "currency": next(iter(currencies), ""),
                    "periods": periods,
                    "leaves": sorted(leaf for leaf in leaves if not leaf.startswith("market:")),
                    "market_inputs": sorted(leaf for leaf in leaves if leaf.startswith("market:")),
                },
            }
        resolved[cid] = leaves
        return leaves

    for cid in by_id:
        resolve(cid, frozenset())
    return valid


def _normalized(value: str) -> str:
    return normalize(value).casefold().replace(",", "").rstrip(".")


def _metric_labels(a: dict[str, Any]) -> tuple[str, ...]:
    label = METRICS.get(a["metric"]) or reader_statements.LABELS[a["metric"]]
    if a.get("security_class"):
        return (f"{label} (class {a['security_class']})",)
    return (label, a["metric"].replace("_", " "))


def _period_label(a: dict[str, Any]) -> str:
    if a["period_type"] == "year_to_date":
        return f"year to date from {a['start']} to {a['end']}"
    return f"{PERIODS[a['period_type']]} {a['end']}"


def figure_phrase(a: dict[str, Any], issuer: str) -> str:
    """Format a sourced figure with the issuer, measure and period."""
    return f"{issuer} {_metric_labels(a)[0]} for {_period_label(a)} was {display(a)}"


def calc_scope(atom: dict[str, Any]) -> tuple[str, str, str]:
    """Return the issuer, period and scenario labels of a calculation."""
    lineage = atom["lineage"]
    periods = ", ".join(
        f"{basis.replace('_', ' ')} from {start} to {end}" if start else f"as of {end}"
        for end, start, basis in lineage["periods"]
    )
    return f"SEC CIK {lineage['cik']}", atom["label"], periods


def calc_display(atom: dict[str, Any]) -> str:
    """Format a calculation output with its declared unit."""
    unit = atom["unit"]
    if unit.endswith("/shares") or unit == "usd_per_share":
        return atom["display"] + " per share"
    return str(atom["display"])


def calc_phrase(atom: dict[str, Any]) -> str:
    """Format a calculation with its measured output and any scenario label."""
    issuer, label, periods = calc_scope(atom)
    return f"{issuer} {label} using {periods} was {calc_display(atom)}"


def matches(text: str, atom: dict[str, Any], issuer: str, scope: tuple[str, str, str] | None) -> bool:
    """Match a complete numeric statement or a numeric cell in an exact column scope."""
    normalized = _normalized(text)
    if "lineage" in atom:
        if scope is None:
            return normalized == _normalized(calc_phrase(atom))
        wanted = (*calc_scope(atom), calc_display(atom))
        return [*map(_normalized, scope), normalized] == [*map(_normalized, wanted)]
    period, rendered = _period_label(atom), display(atom)
    if scope is None:
        phrases = (f"{issuer} {label} for {period} was {rendered}" for label in _metric_labels(atom))
        return normalized in map(_normalized, phrases)
    # A title may go on to name the table's subject; a row or column may add only a note.
    return (
        normalized == _normalized(rendered)
        and _normalized(scope[0]).startswith(_normalized(issuer))
        and _leads(scope[2], period)
        and any(_leads(scope[1], label) for label in _metric_labels(atom))
    )


def _leads(heading: str, wording: str) -> bool:
    """Whether a row or column heading is the exact wording, alone or with a note set off by punctuation."""
    heading, wording = _normalized(heading).replace("fy ended", "fiscal year ended"), _normalized(wording)
    return heading.startswith(wording) and not heading[len(wording) :].lstrip()[:1].isalnum()
