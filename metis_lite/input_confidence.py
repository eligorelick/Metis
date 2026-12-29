"""Confidence and dated selection of comparable filed financial inputs."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from statistics import median_high
from typing import Any

from . import figures as financial
from .reference_data import FILING_REFERENCE
from .same_date_claims import presentation_evidence
from .scorecard_inputs import perimeter
from .share_reconciliation import class_name, listed_classes
from .text import parse_number
from .xbrl_facts import FOREIGN_ANNUALS, SOURCE_ID, filed_statement

Row = dict[str, Any]
SCALE_CONFLICT = (
    "The filings give this figure at different scales, such as units in one place and thousands in another."
)
CONFLICT = "Comparable filed amounts disagree and their filing sequence or reporting scale is unresolved."
RESTATED = "Restated history"
SUPERSEDED = "Superseded by a later comparable filing."
LEVELS = ("Estimated", "Standard", "Verified")
GROUPS = {
    "shares": {"common_shares_outstanding", "economic_common_shares"},
    "cash": financial.CASH_METRICS | {"statement_cash"},
    "debt": financial.DEBT_METRICS | {"statement_debt", "line_of_credit"},
    "preferred": {"statement_preferred", "preferred_equity"},
}


def revenue_comparative(row: Row) -> bool:
    """Identify superseded revenue valid for a same-filing comparison."""
    return row.get("metric") == "revenue" and row.get("confidence_blocker") == SUPERSEDED


def weakest(levels: Iterable[str]) -> str:
    """Return the least certain input level, treating an unknown confidence as Estimated."""
    return min((v if v in LEVELS else "Estimated" for v in levels), key=LEVELS.index, default="Estimated")


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _authority(row: Row) -> Row:
    return next((a for a in _leaves(row) if a), {})


def _leaves(row: Row) -> list[Row]:
    if a := row.get("authority"):
        return [a]
    return [leaf.get("authority", {}) for leaf in row.get("derivation", {}).get("figures", [])]


def _same_amount(a: float, b: float, rounding: float = 0, tolerance: float = 0.02) -> bool:
    return abs(a - b) <= max(abs(a), abs(b)) * tolerance + rounding


def _scope(row: Row) -> tuple[Any, ...]:
    a = _authority(row)
    return (
        financial.cik(a.get("cik")),
        row.get("unit"),
        row.get("period_start", ""),
        row.get("period_end"),
        a.get("security_class", ""),
        tuple(sorted((a.get("dimensions") or {}).items())),
    )


def _note(rows: Iterable[Row], name: str, status: str, detail: str, refs: list[str]) -> None:
    check = {"name": name, "status": status, "detail": detail, "inputs": refs}
    for row in rows:
        row["cross_checks"].append(check)


def authority_error(row: Row, company: Row) -> str:
    """Validate the issuer, numeric observation, filing and cutoff before comparing amounts."""
    a = row.get("authority") or {}
    cik = financial.cik(company.get("cik"))
    day = _date(str(company.get("as_of") or company.get("cutoff", ""))[:10])
    excluded = financial.excluded_accessions(company)
    leaves = _leaves(row)
    amount: Any = row.get("number", row.get("value"))
    valid_amount = type(amount) in (int, float) and math.isfinite(amount)
    if row.get("incompatible") or row.get("company") or not leaves or not valid_amount:
        return row.get("incompatible") or "Missing a finite issuer amount with filing authority."
    if (
        not day
        or not cik
        or any(
            not leaf
            or financial.cik(leaf.get("cik")) != cik
            or not (filed := _date(leaf.get("filed")))
            or filed > day
            or (_date(leaf.get("end")) or date.max) > filed
            or not all(leaf.get(k) for k in ("basis", "source", "passage"))
            or leaf.get("scale") not in financial.SCALES
            or str(leaf.get("accession", "")).replace("-", "") in excluded
            or not leaf.get("accession")
            or leaf.get("end") != row.get("period_end")
            or leaf.get("start", "") != row.get("period_start", "")
            for leaf in leaves
        )
    ):
        return "Filing issuer, fiscal period or knowledge cutoff differs."
    if a and (
        any(a.get(key) != row.get(key) for key in ("metric", "unit"))
        or a.get("currency", "") != row.get("currency", "")
        or (
            a.get("value") != amount
            and not (row.get("metric") in financial.MAGNITUDES | {"noninterest_expense"} and a.get("value") == -amount)
        )
    ):
        return "Filing metric, amount, unit or currency differs from the observation."
    if row.get("currency") and company.get("reporting_currency") and row["currency"] != company["reporting_currency"]:
        return "Reporting currencies differ."
    return ""


def _initial(row: Row, company: Row, earnings_index: list[Row]) -> Row:
    row = {**row, "value": row.get("number", row.get("value"))}
    row.update(
        confidence="Standard",
        basis=row.get("definition") or _authority(row).get("basis") or "",
        cross_checks=[],
        confidence_reason="Filed financial statement or tagged fact.",
    )
    row.pop("confidence_blocker", None)
    reason = authority_error(row, company)
    if not reason and any(
        leaf.get("source") == SOURCE_ID
        and " filed " in leaf.get("passage", "").split(" | ")[-1]
        and not filed_statement(
            leaf, {}, company.get("annual_form", "").removesuffix("/A") in FOREIGN_ANNUALS, earnings_index
        )
        for leaf in _leaves(row)
    ):
        reason = "Statement figure cites an ineligible filing."
    if reason:
        row["confidence_blocker"] = row["confidence_reason"] = reason
    return row


def comparison_key(row: Row) -> tuple[Any, ...]:
    """Group only like issuer, fiscal period, accounting basis, unit and economic scope."""
    a = _authority(row)
    basis = row.get("derivation", {}).get("formula") or a.get("basis", "")
    return (
        row["metric"],
        basis.removeprefix("us-gaap:"),
        row.get("period_type"),
        row.get("currency"),
        perimeter(row),
        tuple(sorted(row.get("share_classes", []))),
        row.get("regulatory_approach", ""),
        *_scope(row),
    )


def _revision_note(row: Row, observations: Iterable[str]) -> str:
    metric = financial.METRICS.get(row["metric"], row["metric"].replace("_", " "))
    return f"Restated history for {metric} ending {row['period_end']}. Using the latest eligible filing. " + "; ".join(
        observations
    )


def _unproven_scale(peers: list[Row], latest: list[Row]) -> bool:
    """Company Facts alone cannot distinguish an unchanged numeral retagged in different units."""
    if any(_authority(r).get("source") != SOURCE_ID for r in latest):
        return False
    selected = _authority(latest[0])
    numeral = selected["value"] / financial.SCALES[selected["scale"]]
    return any(
        a["value"] != selected["value"] and a["value"] / financial.SCALES[a["scale"]] == numeral
        for a in map(_authority, peers)
    )


def reader_agreement(row: Row) -> str:
    """Say who confirmed a filing-reader figure: both readers, or one reader and the filing's own tag."""
    proof = row.get("reader_verification")
    if isinstance(proof, dict) and len(proof.get("located_by", ["reader", "checker"])) == 1:
        return "One reader located the cited cells and the filing's tag agreed."
    return "Reader and checker agreed on the cited filing cells."


def _reconcile_sources(rows: list[Row]) -> None:
    groups: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
    scopes = {(*_scope(r), _authority(r).get("accession"), r["metric"], r["value"]): r["scope"]
              for r in rows if r.get("scope") and r["id"].startswith("sec_data.primary_")}  # fmt: skip
    for row in rows:
        if row.get("confidence_blocker"):
            continue
        key = (*_scope(row), _authority(row).get("accession"), row["metric"], row["value"])
        if key in scopes:
            row.setdefault("scope", scopes[key])
        groups[comparison_key(row)].append(row)
        if history := (row.get("reader_evidence") or {}).get("restated_history"):
            _note([row], RESTATED, "selected", _revision_note(row, history), [row["id"]])
        if (row.get("reader_verification") and row.get("reader_evidence")) or (
            row.get("agent") == "filing_reader"
            and row.get("check_reason") == "Independent exact filing location and agreement"
        ):
            _note([row], "independent filing readers", "passed", reader_agreement(row), [row["id"]])
    for peers in groups.values():
        if len(peers) < 2:
            continue
        peers.sort(key=lambda r: (_authority(r)["filed"], _authority(r)["accession"], r["id"]))
        refs = [r["id"] for r in peers]
        dates: dict[str, list[Row]] = defaultdict(list)
        for r in peers:
            dates[_authority(r)["filed"]].append(r)
        filings = {(_authority(r)["accession"].replace("-", ""), _authority(r)["filed"]) for r in peers}
        accessions = {acc for acc, _ in filings}
        if financial.same_value(peers):
            if len(accessions) > 1:
                reason = "Separate dated filings agree to their printed precision."
                _note(peers, "separate filing comparatives", "passed", reason, refs)
                for r in peers:
                    r.update(confidence="Verified", confidence_reason=reason)
            continue
        latest = max(dates)
        dated = (
            len(dates) > 1
            and len(accessions) == len(filings)
            and all(r.get("authority", {}).get("basis") for r in peers)
            and all(map(financial.same_value, dates.values()))
        )
        if not dated or _unproven_scale(peers, dates[latest]):
            name, reason = ("reporting scale", SCALE_CONFLICT) if dated else ("comparable filed amounts", CONFLICT)
            _note(peers, name, "failed", reason, refs)
            for r in peers:
                r["confidence_blocker"] = reason
            continue
        observations = dict.fromkeys(
            (_authority(r)["filed"], _authority(r)["accession"], r["value"], r["unit"]) for r in peers
        )
        reason = _revision_note(peers[-1], (f"{day} ({acc}): {value} {unit}" for day, acc, value, unit in observations))
        _note(peers, RESTATED, "selected", reason, refs)
        superseded = [
            {"filed": _authority(r)["filed"], "value": r["value"]} for r in peers if _authority(r)["filed"] < latest
        ]
        for r in peers:
            if _authority(r)["filed"] < latest:
                r["confidence_blocker"] = SUPERSEDED
            else:
                r["superseded_values"] = superseded


def _accounting_identity(rows: list[Row], name: str, a: float, b: float, rounding: float) -> None:
    passed = _same_amount(a, b, rounding)
    detail = f"{a:g} compared with {b:g} in the same fiscal period."
    _note(rows, name, "passed" if passed else "failed", detail, [r["id"] for r in rows])
    if _same_amount(a, b, rounding, tolerance=1e-12):
        for row in rows:
            row["confidence"] = "Verified"
            row["confidence_reason"] = name + " independently reconciles the filed amount."


def _period_checks(rows: list[Row], structured: Row) -> None:
    periods: dict[tuple[str, str, str], dict[str, list[Row]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if not row.get("confidence_blocker") and not _authority(row).get("dimensions"):
            key = row.get("period_start", ""), row["period_end"], row.get("currency", "")
            periods[key][row["metric"]].append(row)
    eps_check = "diluted EPS \u00d7 weighted shares"
    for (start, end, currency), at in periods.items():
        if not start or not currency:
            continue
        eps, income = at.get("diluted_eps", []), at.get("diluted_common_income", [])
        shares = periods.get((start, end, ""), {}).get("diluted_shares", [])
        if eps and shares and income:
            e, s, i = eps[0], shares[0], income[0]
            precision = financial._precision
            rounding = precision(e) * s["value"] + precision(s) * abs(e["value"]) + precision(i)
            _accounting_identity([e, s, i], eps_check, e["value"] * s["value"], i["value"], rounding)
        elif eps:
            _note(eps, eps_check, "untested", "Matching diluted common income and weighted shares are required.", [])
    _balance_identity(rows, structured)


def _balance_identity(rows: list[Row], structured: Row) -> None:
    name = "assets = liabilities + consolidated equity"
    names: dict[str, str] = FILING_REFERENCE["balance_identity_roles"]
    columns: dict[tuple[str, str, str], dict[str, set[float]]] = defaultdict(lambda: defaultdict(set))
    for f in structured.get("rows", []):
        tag = str(f["tag"]).split(":")[-1]
        if tag in names and f.get("kind") == "instant" and not f.get("dimensions") and f.get("accession"):
            columns[f["end"], f["unit"], f["accession"]][names[tag]].add(f["val"])
    identity = {"total_assets": "assets", "total_equity": "equity", "total_liabilities": "liabilities"}
    for row in rows:
        if row["metric"] not in identity or row.get("confidence_blocker"):
            continue
        a = _authority(row)
        parts = columns.get((row["period_end"], row["unit"], a.get("accession", "")), {})
        if not parts.get("equity") and len(parts.get("parent equity", ())) == 1:
            parent = next(iter(parts["parent equity"]))
            minority = parts.get("minority equity", set())
            if len(minority) <= 1:
                parts = {**parts, "equity": {parent + next(iter(minority), 0)}}
        if all(len(parts.get(n, ())) == 1 for n in identity.values()):
            assets, liabilities, equity = (next(iter(parts[n])) for n in ("assets", "liabilities", "equity"))
            if row["value"] in parts[identity[row["metric"]]] or (
                row["metric"] == "total_equity"
                and row["value"] in parts.get("parent equity", set())
                and equity == row["value"] + next(iter(parts.get("minority equity", ())), 0)
            ):
                _accounting_identity([row], name, assets, liabilities + equity, financial._precision(row))
                continue
        _note([row], name, "untested", "Complete, same-accession consolidated operands unavailable.", [])


def assess(
    figures: list[Row],
    company: Row,
    *,
    structured: Row | None = None,
    market: Row | None = None,
    sources: dict[str, Any] | None = None,
) -> list[Row]:
    """Annotate source-validated filing observations without modifying their amounts, evidence or periods."""
    figures = financial.with_treasury_treatment(figures, sources or {}, company)
    structured = structured or {}
    rows = [_initial(r, company, structured.get("earnings_index", [])) for r in figures]
    splits = sorted(
        {
            d["end"]
            for d in structured.get("scorecard_disclosures", [])
            if d.get("scorecard_revision_metric") == "share_split"
        }
        | {
            str(day)[:10]
            for d in (market or {}).get("splits", [])
            if isinstance(d, dict) and (day := d.get("effective_at") or d.get("date"))
        }
    )
    competing = {"statement_debt": GROUPS["debt"], "statement_preferred": GROUPS["preferred"], "minority_interest": {"minority_interest", "redeemable_minority"},
                 "finance_lease_total": {"finance_lease_total", "finance_lease_current", "finance_lease_noncurrent"}}  # fmt: skip
    for row in rows:
        if row["metric"] == "common_shares_outstanding":
            row["share_split_dates"] = splits
        if presentation_evidence(row) and any(r["period_end"] == row["period_end"] and r["value"] and
             not r.get("confidence_blocker") and r["metric"] in competing[row["metric"]] for r in rows):  # fmt: skip
            row["confidence_blocker"] = CONFLICT
    _exclude_gross_sales(rows)
    _refuse_share_scale(rows)
    _reconcile_sources(rows)
    _period_checks(rows, structured)
    _scale_checks(rows, structured, splits, company.get("reporting_currency", ""))
    for row, original in zip(rows, figures, strict=True):
        row["value"] = original["value"]
        checks = row["cross_checks"]
        revision = next((c["detail"] for c in checks if c["name"] == RESTATED), None)
        if revision and row.get("confidence_blocker") in (None, SUPERSEDED):
            row.update(confidence="Standard", confidence_reason=revision)
        elif failed := next((c["name"] for c in checks if c["status"] == "failed"), None):
            row["confidence"] = "Standard"
            row["confidence_reason"] = row.get("confidence_blocker") or "A diagnostic needs review: " + failed
        elif any(c["name"] == "independent filing readers" and c["status"] == "passed" for c in checks):
            row["confidence"] = "Verified"
            row["confidence_reason"] = "Two independent filing readers agreed and the evidence was rebound."
    return rows


def _refuse_share_scale(rows: list[Row]) -> None:
    """Refuse a share count filed hundreds of times below or above the company's usual count on its filing covers."""
    metrics = GROUPS["shares"] | {"basic_shares", "diluted_shares"}
    counts = [r for r in rows if r["metric"] in metrics and r["value"] > 0 and not _authority(r).get("dimensions")]
    covers = [r["value"] for r in counts if _authority(r).get("basis") == "dei:EntityCommonStockSharesOutstanding"]
    for row in counts if covers else []:
        if not 1 / 500 < row["value"] / median_high(covers) < 500:
            row["confidence_blocker"] = row["confidence_reason"] = SCALE_CONFLICT


def _exclude_gross_sales(rows: list[Row]) -> None:
    """Keep sales before excise taxes and sales components out of consolidated revenue."""
    reconciled: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
    unresolved: dict[tuple[Any, ...], str] = {}
    for row in rows:
        if row["metric"] != "revenue" or row.get("confidence_blocker") or _authority(row).get("dimensions"):
            continue
        a = _authority(row)
        scope = a.get("cik"), a.get("unit"), a.get("start"), a.get("end"), perimeter(row)
        reconciled[(*scope, a.get("accession", "").replace("-", ""))].append(row)
        if row.get("unreconciled_excise"):
            unresolved[scope] = max(unresolved.get(scope, ""), a.get("filed", ""))
    for key, peers in reconciled.items():
        gross = {(row["gross_sales"], row.get("gross_sales_basis", "").removeprefix("us-gaap:"))
                 for row in peers if row.get("gross_sales") is not None}  # fmt: skip
        totals = {r["value"] for r in peers if r["id"].startswith("sec_data.primary_")
                  and _authority(r).get("basis") == "us-gaap:Revenues"}  # fmt: skip
        total = next(iter(totals)) if len(totals) == 1 and not gross else None
        for row in peers:
            a = _authority(row)
            basis = a.get("basis", "").removeprefix("us-gaap:")
            reason = ""
            if key[:-1] in unresolved and a.get("filed", "") <= unresolved[key[:-1]]:
                reason = "The filed income statement shows an excise deduction that does not reconcile to net sales."
            elif row.get("gross_sales") is None and ((row["value"], basis) in gross or (row["value"], "") in gross):
                reason = "The filed income statement deducts excise taxes from these sales."
            elif (
                total is not None
                and basis == "RevenueFromContractWithCustomerExcludingAssessedTax"
                and 0 <= row["value"] < total
            ):
                reason = "The income statement reports a larger consolidated revenue total for the same period."
            if reason:
                row["confidence_blocker"] = row["confidence_reason"] = reason


def _scale_checks(rows: list[Row], structured: Row, splits: list[str], currency: str) -> None:
    """Compare magnitudes without promoting, replacing or withholding a filed observation."""
    eligible = [r for r in rows if not r.get("confidence_blocker")]
    series: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
    periods: dict[tuple[Any, ...], list[Row]] = defaultdict(list)

    def series_key(r: Row) -> tuple[Any, ...]:
        """Identify the same fiscal series across years."""
        cik, unit, _, _, security, dims = _scope(r)
        basis = r["basis"].removeprefix("us-gaap:")
        return cik, unit, security, dims, r["metric"], r["period_type"], basis, r.get("regulatory_approach", "")

    for r in eligible:
        series[series_key(r)].append(r)
        cik, unit, start, end, security, dims = _scope(r)
        periods[cik, start, end, security, dims, r["metric"], unit].append(r)
        if start and r["metric"] == "revenue":
            periods[cik, "", end, security, dims, "revenue", unit].append(r)

    def compare(r: Row, name: str, value: float | None, peers: list[Row], limit: int, refs: list[str]) -> bool:
        """Record a magnitude comparison with its operands."""
        amounts = {p["value"] for p in peers}
        if value is None or value == 0 or len(amounts) != 1 or 0 in amounts:
            _note([r], name, "untested", "A nonzero, dimensionally comparable reference is unavailable.", [])
            return False
        ratio = abs(value / amounts.pop())
        flag = ratio >= (10 if r.get("period_start") else limit) or ratio <= 1 / limit
        _note(
            [r], name, "review" if flag else "passed", f"Magnitude ratio {ratio:.4g}.", [r["id"], *refs, peers[0]["id"]]
        )
        return flag

    for r in eligible:
        cik, unit, start, end, security, dims = _scope(r)
        prior = [
            p
            for p in series[series_key(r)]
            if p["period_end"] < end
            and financial.one_year_apart(p["period_end"], end)
            and (not start or financial.one_year_apart(p["period_start"], start))
        ]
        split = unit == "shares" or unit.endswith("/shares")
        prior = [p for p in prior if not split or not any(p["period_end"] < d <= end for d in splits)]
        review = compare(r, "scale vs prior year", r["value"], prior, 10, [])
        money = r.get("currency") or structured.get("currency") or currency
        amount, refs = r["value"], []
        key = (cik, start, end, security, dims)
        if r["metric"] in {"diluted_shares", "diluted_eps"}:
            metric, measure = ("diluted_eps", f"{money}/shares") if unit == "shares" else ("diluted_shares", "shares")
            partners = periods[*key, metric, measure]
            if len({p["value"] for p in partners}) == 1:
                amount *= partners[0]["value"]
                refs.append(partners[0]["id"])
        revenue = periods[*key, "revenue", money] if r["metric"] != "revenue" and (unit == money or refs) else []
        if not start and revenue:
            opening = min(p["period_start"] for p in revenue)
            revenue = [p for p in revenue if p["period_start"] == opening]
        relative = compare(r, "scale vs revenue", amount, revenue, 1000, refs)
        passage = _authority(r).get("passage", "")
        if " (printed scale: " in passage:
            _note([r], "filed scale", "passed", passage.split(" (printed scale: ", 1)[1].rstrip(")"), [r["id"]])
        elif " (same-period scale needs review)" in passage:
            differ = "Filings differ by an exact scale for this period. Check the printed units."
            _note([r], "filed scale", "review", differ, [r["id"]])
        elif relative or review:
            _recheck_filed_scale(r, structured)


def _recheck_filed_scale(row: Row, structured: Row) -> None:
    a = _authority(row)
    cells = [
        f
        for f in structured.get("rows", [])
        if f.get("column")
        and "exponent" in f
        and f.get("accession") == a["accession"]
        and f.get("filed") == a["filed"]
        and not f.get("share_components")
        and not f.get("segment_components")
        and financial.cik(f["issuer"]) == financial.cik(a["cik"])
        and f["tag"].removeprefix("us-gaap:") == row["basis"].removeprefix("us-gaap:")
        and all(f.get(k, "") == a.get(k, "") for k in ("unit", "start", "end", "security_class"))
        and (f.get("dimensions") or {}) == (a.get("dimensions") or {})
    ]
    confirmed = bool(cells) and all(
        (token := parse_number(f["printed"])) is not None
        and math.isclose(abs(token) * 10 ** f["exponent"], abs(row["value"]), rel_tol=1e-12)
        for f in cells
    )
    detail = "" if confirmed else "Recheck the printed statement cell, units and scale. "
    if cells:
        f = cells[0]
        detail += f"{f['accession']}, context {f['column']}: {f['printed']} with inline scale {f['exponent']}."
    _note([row], "filed scale", "passed" if confirmed else "review", detail, [f["row_id"] for f in cells])


def valuation_share_restriction(figures: list[Row]) -> str:
    """Identify when a legal cover count does not establish the economic denominator."""
    if any(r.get("consolidated_treasury") for r in figures if r["metric"] in GROUPS["shares"]):
        return "The filing treats shares held by consolidated entities as treasury stock"
    return ""


def valuation_share_counts(figures: list[Row], anchor: str, *, bank: bool = False, ticker: str = "") -> Row | None:
    """Sum the latest complete filed cover count, or use the latest diluted weighted average."""
    cover = [r for r in figures if _authority(r).get("basis") == "dei:EntityCommonStockSharesOutstanding"]
    multiple = [r for r in figures if r["metric"] in GROUPS["shares"] and len(r.get("share_classes", [])) > 1]
    if valuation_share_restriction(figures):
        listings = {a["accession"]: row["common_listings"] for row in figures
                    if row.get("common_listings") and (a := _authority(row))}  # fmt: skip
        net = [dict(r, common_listings=r.get("common_listings") or listings.get(_authority(r).get("accession"), []))
               for r in figures if r["metric"] == "economic_common_shares" and r["period_end"] == anchor
               and r.get("consolidated_treasury")]  # fmt: skip
        return _filed_share_counts(net, anchor, ticker)
    if multiple:
        eps = [r for r in figures if r["metric"] == "diluted_eps"]
        return _filed_share_counts(multiple + eps, anchor, ticker)
    if (shares := _filed_share_counts(figures if bank else cover, anchor, ticker)) or bank:
        return shares
    diluted = [r for r in figures if r["metric"] == "diluted_shares" and r["period_end"] <= anchor
               and not r.get("confidence_blocker") and r["value"] > 0 and _authority(r).get("unit") == "shares"
               and not _authority(r).get("dimensions") and not _authority(r).get("security_class")]  # fmt: skip
    if not diluted:
        return None

    def key(row: Row) -> tuple[str, bool, str, str]:
        """Order diluted counts by fiscal period and filing date."""
        return (
            row["period_end"],
            row["period_type"] == "fiscal_year",
            row.get("period_start", ""),
            _authority(row)["filed"],
        )

    latest = max(map(key, diluted))
    if selected := financial.same_value([r for r in diluted if key(r) == latest]):
        end = selected["period_end"]
        known = _filed_share_counts(figures, anchor)
        comparisons = [known] if known and not split_between(figures, known["period_end"], end) else []

        return dict(value=selected["value"], inputs=[selected["id"]], period_end=end, classes=["common"], confidence="Estimated",
                    formula="filed diluted weighted-average common shares", diluted=True, comparisons=comparisons)  # fmt: skip
    return None


def dilution(figures: list[Row]) -> Row | None:
    """How far the latest year's options and convertibles lower a value per share. A loss year shows no effect."""
    years = [{end: r for end, r in financial._series(figures, metric, "fiscal_year").items() if _authority(r)}
             for metric in ("basic_shares", "diluted_shares")]  # fmt: skip
    basic, diluted = (rows.get(max(years[0].keys() & years[1].keys(), default="")) for rows in years)
    if not basic or not diluted or min(basic["value"], diluted["value"]) <= 0:
        return None
    if _authority(basic)["accession"] != _authority(diluted)["accession"]:
        return None  # counts from two filings can differ by a share split
    return dict(period_end=basic["period_end"], effect=1 - basic["value"] / diluted["value"])


def split_between(rows: list[Row], first: str, last: str) -> bool:
    """Return whether a filed share split falls between two dates."""
    low, high = sorted((first, last))
    return any(low < day <= high for row in rows for day in row.get("share_split_dates", []))


def _share_class(member: str) -> str:
    return class_name(re.sub(r"(?:NoParValue|ParValue)(?=Member$)", "", member)) if member else ""


def _filed_share_counts(figures: list[Row], anchor: str, ticker: str = "") -> Row | None:
    """Choose the latest complete filed count and collect alternatives relevant to the model date."""
    filings: dict[tuple[str, str, str, str], list[Row]] = defaultdict(list)
    cover = {_authority(r).get("accession"): r["common_listings"] for r in figures if r.get("common_listings")}
    for row in figures:
        a = _authority(row)
        if row["metric"] not in GROUPS["shares"] or a.get("unit") != "shares":
            continue
        member = next((v for k, v in a.get("dimensions", {}).items() if k.endswith("ClassOfStockAxis")), "")
        security = _share_class(member or a.get("security_class", ""))
        classes = sorted({_share_class(c) for c in row.get("share_classes", [])} - {""})
        if security not in classes and "common" in classes and len(classes) > 1 and a.get("security_class") == "common":
            security = "common"
        elif security and security != "common" and classes == ["common"]:
            classes = []
        listings = [dict(entry, security_class=entry["security_class"] if entry["security_class"] in classes
                         else _share_class(entry.get("class_member") or entry["security_class"]))
                    for entry in row.get("common_listings") or cover.get(a["accession"], [])]  # fmt: skip
        if a["basis"] == "dei:EntityCommonStockSharesOutstanding" and member and security not in classes:
            security = next((entry["security_class"] for entry in listings if entry.get("class_member") == member
                             and entry["security_class"] in classes), security)  # fmt: skip
        basis = a["basis"].split(":")[-1]
        filings[row["period_end"], a["filed"], a["accession"], basis].append(
            dict(row, authority=dict(a, security_class=security), share_classes=classes, common_listings=listings)
        )
    counts = []
    eps = [r for r in figures if r["metric"] == "diluted_eps"]
    history = [r for rows in filings.values() for r in rows if len(r["share_classes"]) > 1]
    for (end, *_), group in sorted(filings.items(), reverse=True):
        evidence = [r for r in history if r["period_end"] != end]
        if count := financial.common_shares(group + eps + evidence, end):
            counts.append((count, group))
        elif not counts and any(len(r.get("share_classes", [])) > 1 for r in group):
            return None
    if not counts:
        return None
    shares, group = counts[0]
    end = shares["period_end"]
    active = {name for name, count in shares.get("class_counts", {}).items() if count > 0}
    matching = listed_classes(ticker.upper().replace(".", "-"), shares.get("common_listings", []))
    if len(shares["classes"]) > 1 and active and ticker and (len(matching) != 1 or not matching <= active):
        return None
    divisor = 1
    if ratios := shares.get("class_ratios"):  # the price is per listed share, so count in listed-class shares
        if not ticker or len(matching) != 1:
            return None
        listed = next(iter(matching))
        divisor = ratios[listed]
        shares = {**shares, "count_class": listed}  # ratio_unit_class stays the class the ratios are stated in
        if divisor != 1:
            unit = shares["ratio_unit_class"]
            shares = {**shares, "value": shares["value"] / divisor,
                      "formula": shares["formula"] + f"; divided by {divisor:,} for class {listed} shares, "
                      f"one of which equals {divisor:,} class {unit} shares"}  # fmt: skip
    scope_start = max((c["period_end"] for c, _ in counts if c["period_end"] <= anchor), default=anchor)
    shares["comparisons"] = [dict(period_end=c["period_end"], value=c["value"] / divisor, inputs=c["inputs"])
                            for c, alternative in counts[1:] if c["period_end"] >= scope_start
                            and bool(c.get("equal_eps_classes")) == bool(shares.get("equal_eps_classes"))
                            and c.get("class_ratios") == shares.get("class_ratios")
                            and not split_between(group + alternative, c["period_end"], end)]  # fmt: skip
    if end != anchor or any(c["value"] != shares["value"] for c in shares["comparisons"]):
        shares["confidence"] = "Estimated"
    shares["filed_inputs"] = {r["id"]: dict(_authority(r), period_type=r["period_type"])
                              for r in figures if r["metric"] == "economic_common_shares" and r["id"] in shares["inputs"]}  # fmt: skip
    return shares


def capitalization_check(shares: Row, price: Row) -> str:
    """Compare dated common shares and close with an independent whole-company capitalization."""
    cap = price.get("market_cap")
    if not isinstance(cap, dict) or not cap.get("source") or cap.get("derived") or cap.get("scope") != "company":
        return "unavailable"
    if (
        not all(price.get(k) and price[k] == cap.get(k) for k in ("ticker", "currency", "instrument", "date"))
        or cap.get("as_of_date", cap["date"]) != price["date"]
        or cap.get("security_class", "common") != "common"
        or price.get("security_type") != "common_share"
    ):
        return "unavailable"
    count, close, amount = shares.get("value", 0), price.get("price", 0), cap.get("value", 0)
    if not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in (count, close, amount)):
        return "unavailable"
    return "fail" if abs(count * close - amount) > 0.05 * amount else "pass"


def standard_balance(figures: list[Row], metric: str, anchor: str) -> Row | None:
    """Select the eligible filed balance at the requested date."""
    metrics = GROUPS.get(metric, {metric})
    at = [
        {**r, "value": r.get("number", r["value"])}
        for r in figures
        if r["metric"] in metrics
        and r["period_end"] == anchor
        and r.get("period_type") == "balance_sheet_date"
        and r.get("confidence") in ("Standard", "Verified")
        and r.get("confidence_blocker") in (None, CONFLICT, SCALE_CONFLICT)
        and not r.get("incompatible")
        and _authority(r)
    ]
    scopes = {(_authority(r).get("cik"), r.get("unit")) for r in at}
    if len(scopes) != 1 or any(r.get("confidence_blocker") for r in at):
        return None
    if metric == "shares":
        choice = financial.common_shares(at + [r for r in figures if r["metric"] == "diluted_eps"], anchor)
    elif metric in ("debt", "cash"):
        total = (financial.debt_total if metric == "debt" else financial.cash_total)(at)
        choice = dict(total) if total else None
    else:
        choice = _single(at)
    if not choice:
        return None
    if metric == "statement_marketable_equity":
        cash = standard_balance(figures, "cash", anchor)
        source = _authority(at[0]).get("accession")
        if not cash or not any(r["id"] in cash["inputs"] and r["metric"] == "statement_cash"
                               and _authority(r).get("accession") == source for r in figures):  # fmt: skip
            return None
    used = [r for r in at if r["id"] in choice["inputs"]]
    return {**choice, "ids": choice["inputs"], "period_end": anchor, "currency": used[0].get("currency", ""),
            "cik": _authority(used[0])["cik"], "basis": choice["formula"],
            "confidence": weakest([choice.get("confidence", "Verified"), *(r["confidence"] for r in used)])}  # fmt: skip


def _single(rows: list[Row]) -> Row | None:
    if len({_scope(r) for r in rows}) != 1:
        return None
    chosen = min(rows, key=lambda r: (r["confidence"] != "Verified", financial._precision(r), r["id"]))
    rounding = financial._precision(chosen)
    if not all(_same_amount(chosen["value"], r["value"], rounding + financial._precision(r)) for r in rows):
        return None
    return {"value": chosen["value"], "inputs": [chosen["id"]], "formula": chosen["basis"]}
