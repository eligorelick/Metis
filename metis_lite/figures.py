"""Financial figures, units, periods and balance sheet totals."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from typing import Any, NotRequired, TypedDict, Unpack

from .share_reconciliation import CommonListing

SCALES = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
_LABELS: dict[str, dict[str, str]] = json.loads(Path(__file__).with_name("filing_metrics.json").read_bytes())
GENERAL_METRICS = _LABELS["general"]
BANK_METRICS = _LABELS["bank"]
AGENT_METRICS = {**GENERAL_METRICS, **BANK_METRICS}  # quoted from filings by research agents
EXTRA_METRICS = _LABELS["extra"]  # read by code from the SEC's structured data only
METRICS = {**AGENT_METRICS, **EXTRA_METRICS, **_LABELS["derived"]}
CASH_METRICS = {"cash_and_equivalents", "short_term_investments", "cash_investments_total"}
DEBT_METRICS = {"short_borrowings", "current_borrowings", "long_term_debt", "current_debt", "long_term_debt_total"}
CASH_PARTS = ("cash_investments_total", "cash_and_equivalents", "short_term_investments")  # total, then components
BRIDGE_METRICS = CASH_METRICS | DEBT_METRICS | {"common_shares_outstanding", "preferred_equity", "total_equity"}
# Lines that are amounts paid or charged whatever sign the statement prints them with.
MAGNITUDES = {"capital_expenditures", "depreciation_amortization", *EXTRA_METRICS} - {"interest_expense"}


class _FiledObservation(TypedDict):
    """Filing passage and accounting scope supporting a single measured value."""

    cik: str
    metric: str
    basis: str
    start: str
    end: str
    filed: str
    accession: str
    unit: str
    scale: str
    value: float
    source: str
    passage: str


class FigureAuthority(_FiledObservation):
    """A filed observation with its reporting currency and optional class and column."""

    currency: str
    dimensions: NotRequired[dict[str, str]]
    security_class: NotRequired[str]
    column: NotRequired[str]


FILING_FIELDS = _FiledObservation.__required_keys__ | {"currency"}


def cik(value: Any) -> str:
    """Normalize a CIK value to digits without leading zeroes."""
    raw = str(value).removeprefix("CIK")
    return raw.lstrip("0") if raw.isascii() and raw.isdigit() else ""


def _valid_observation(raw: Any) -> bool:
    if not isinstance(raw, dict) or not raw.keys() >= FILING_FIELDS:
        return False
    if any(not isinstance(raw[k], str) for k in FILING_FIELDS - {"value", "cik"}):
        return False
    if not cik(raw["cik"]) or not all(raw[k].strip() for k in ("basis", "metric", "unit", "source", "passage")):
        return False
    a = raw["value"]
    if not isinstance(a, int | float) or isinstance(a, bool):
        return False
    try:
        end, filed = (dt.date.fromisoformat(raw[k]) for k in ("end", "filed"))
        start = dt.date.fromisoformat(raw["start"]) if raw["start"] else None
        return bool(
            end.isoformat() == raw["end"]
            and filed.isoformat() == raw["filed"]
            and end <= filed
            and (not start or (start.isoformat() == raw["start"] and start < end))
            and raw["accession"]
            and raw["scale"] in SCALES
            and math.isfinite(a)
        )
    except (ValueError, OverflowError):
        return False


def filed_shape(raw: Any) -> bool:
    """Check that an observation offered as filing evidence identifies a full SEC accession."""
    return _valid_observation(raw) and re.fullmatch(r"\d{10}-?\d{2}-?\d{6}", raw["accession"]) is not None


def filed_authority(**observation: Unpack[_FiledObservation]) -> FigureAuthority | None:
    """Build a typed monetary or nonmonetary filing observation from its quoted fields."""
    unit = observation["unit"]
    observation["cik"] = cik(observation["cik"])
    currency = "" if unit in ("shares", "percent", "ratio") else unit.split("/")[0]
    record = FigureAuthority(**observation, currency=currency)
    return record if _valid_observation(record) else None


@dataclass
class Calc:
    """A computed value with the formula and input identifiers needed to reproduce it."""

    id: str
    label: str
    value: float
    unit: str  # percent, usd, usd_per_share, ratio
    formula: str
    inputs: list[str] = field(default_factory=list)
    display: str = ""

    def __post_init__(self) -> None:
        if not self.display:
            self.display = fmt(self.value, self.unit)


def rounded(
    amount: float,
    places: int,
    *,
    legacy: bool = False,
    signed: bool = False,
    grouping: bool = True,
    absolute: float = 1e-6,
) -> str:
    """Add the fewest decimal places needed to meet the display's relative error limit."""
    if amount and math.isfinite(amount):
        if legacy and abs(round(amount, places) - amount) > 0.01 * abs(amount):
            places = max(places, 2 - math.floor(math.log10(abs(amount))))
        # The absolute error floor may shorten the display once at least one digit is nonzero.
        while not round(amount, places) or abs(round(amount, places) - amount) > max(0.02 * abs(amount), absolute):
            places += 1
    return format(amount, f"{'+' if signed else ''}{',' if grouping else ''}.{places}f")


def fmt(value: float, unit: str) -> str:
    """Format a numeric figure or calculation in the supplied unit."""
    if unit == "shares":
        if abs(value) >= 1e6:
            return f"{rounded(value / 1e6, 1, legacy=True)} million shares"
        return f"{rounded(value, 0)} shares"
    if unit == "percent":
        return rounded(value, 1, legacy=True) + "%"
    if unit == "usd_per_share":
        return "$" + rounded(value, 2, legacy=True)
    if unit == "ratio":
        return rounded(value, 2, grouping=False)
    if unit == "multiple":
        return rounded(value, 1, grouping=False) + "x"
    if unit.endswith("/shares"):
        return f"{unit.split('/')[0]} {rounded(value, 2)}"
    if len(unit) == 3 and unit.isupper() and unit != "USD":
        return fmt(value, "usd").replace("$", unit + " ")
    a = abs(value)
    sign = "-" if value < 0 else ""
    if a >= 1e12:
        return f"{sign}${rounded(a / 1e12, 2)} trillion"
    if a >= 1e9:
        return f"{sign}${rounded(a / 1e9, 2)} billion"
    if a >= 1e6:
        return f"{sign}${rounded(a / 1e6, 1, legacy=True)} million"
    return f"{sign}${rounded(a, 0, legacy=True)}"


def _series(figs: list[dict[str, Any]], metric: str, ptype: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in figs:
        if f["metric"] == metric and f["period_type"] == ptype and f["period_end"] not in out:
            out[f["period_end"]] = f
    return out


PERIOD_RANK = {"quarter": 3, "year_to_date": 2, "fiscal_year": 1}


def preferred_at(figs: list[dict[str, Any]], date: str, *, verified: bool = False) -> dict[str, Any] | None:
    """Return preferred equity from figures at the supplied date, with optional filing verification."""
    rows = [
        f
        for f in figs
        if f["metric"] in {"preferred_equity", "statement_preferred"}
        and f["period_end"] == date
        and f["period_type"] == "balance_sheet_date"
    ]
    if not verified:
        return next(iter(rows), None)
    rows = [f for f in rows if f.get("authority") or f.get("derivation")]
    if len({_scope(f) for f in rows}) != 1:
        return None
    return same_value(rows)


def one_year_apart(a: str, b: str) -> bool:
    """True when two period-end dates (YYYY-MM-DD) are about one year apart, as fiscal years are."""
    try:
        days = abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except ValueError:
        return False
    return 350 <= days <= 380


def _scope(f: dict[str, Any]) -> tuple[str, str]:
    authority = f.get("authority") or f
    return str(authority.get("cik", authority.get("issuer", ""))).lstrip("0"), authority.get("currency", "")


def _precision(f: dict[str, Any]) -> float:
    decimals = f.get("decimals", "")
    return 0.5 * 10 ** -int(decimals) if str(decimals).lstrip("-").isdigit() else 0.0


def _agrees(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    return abs(sum(f["value"] for f in a) - sum(f["value"] for f in b)) <= sum(map(_precision, a + b))


def _bridge_rows(figs: list[dict[str, Any]], metrics: set[str]) -> tuple[str, list[dict[str, Any]]]:
    relevant = [f for f in figs if f["metric"] in metrics and f["period_type"] == "balance_sheet_date"]
    end = max((f["period_end"] for f in relevant), default="")
    at = [f for f in relevant if f["period_end"] == end and f.get("authority")]
    if len({_scope(f) for f in at}) != 1 or any(f["value"] < 0 for f in at):
        return end, []
    return end, at


def selection_rank(row: dict[str, Any]) -> tuple[float, str]:
    """Rank equivalent filed rows by precision and stable evidence identifier."""
    return _precision(row), row["id"]


def same_value(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the most precise observation when all amounts agree within reported precision."""
    first = min(rows, key=selection_rank, default=None)
    return first if first and all(_agrees([first], [row]) for row in rows) else None


def reconciled_groups(
    rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], str] = itemgetter("metric")
) -> dict[str, dict[str, Any]] | None:
    """Select one agreeing amount for each metric or common class, preserving the filing order."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    selected = {}
    for name, group in groups.items():
        if not (first := same_value(group)):
            return None
        selected[name] = first
    return selected


class StructuredMatch(TypedDict):
    """The reconciliation result for a figure compared with SEC fact rows."""

    status: str
    tag: NotRequired[str]


class DerivationInput(TypedDict):
    """An identified filed fact used to derive a figure."""

    id: str
    authority: FigureAuthority


class FigureDerivation(TypedDict):
    """The formula and cited filing facts behind a derived figure."""

    formula: str
    inputs: list[str]
    figures: list[DerivationInput]


class FiledFigure(TypedDict):
    """A kept evidence figure emitted by the structured and filed-table readers."""

    id: str
    agent: str
    type: str
    question: str
    metric: str
    period_type: str
    period_end: str
    value: str
    scale: str
    source: str
    passage: str
    context: str
    company: str
    period_start: str
    unit: str
    definition: str
    issuer: str
    filing: str
    sign_convention: str
    currency: str
    number: float
    status: str
    source_kind: str
    checker: str
    check_reason: str
    text: NotRequired[str]
    structured: NotRequired[StructuredMatch]
    authority: NotRequired[FigureAuthority]
    derivation: NotRequired[FigureDerivation]
    decimals: NotRequired[str]
    share_classes: NotRequired[list[str]]
    common_listings: NotRequired[list[CommonListing]]


class BridgeTotal(TypedDict):
    """Reconciled amount with the filing scope and contributing figure IDs."""

    value: float
    period_end: str
    ids: list[str]
    inputs: list[str]
    what: str
    formula: str
    cik: str
    currency: str


class TrailingTotal(TypedDict):
    """A trailing-twelve-month amount and its fiscal-year and interim inputs."""

    value: float
    period_end: str
    ids: list[str]


def _result(parts: list[dict[str, Any]], end: str) -> BridgeTotal:
    formula = " + ".join(
        METRICS[f["metric"]].lower()
        + (f" (class {cls})" if (cls := f.get("authority", {}).get("security_class")) else "")
        for f in parts
    )
    ids = [f["id"] for f in parts]
    return BridgeTotal(
        value=sum(f["value"] for f in parts),
        period_end=end,
        ids=ids,
        inputs=ids,
        what=formula,
        formula=formula,
        cik=_scope(parts[0])[0],
        currency=_scope(parts[0])[1],
    )


def _share_count(used: list[dict[str, Any]], end: str, classes: Iterable[str]) -> dict[str, Any]:
    """Total a dated common share count, identified by its first part, with its sorted classes."""
    return {**_result(used, end), "id": used[0]["id"], "period_type": "balance_sheet_date", "classes": sorted(classes)}


def _reconcile(rows: dict[str, dict[str, Any]], total: str, first: str, second: str) -> list[dict[str, Any]]:
    parts = [rows[m] for m in (first, second) if m in rows]
    filed = rows.get(total)
    if not filed:
        return parts if len(parts) == 2 else []
    # A filed total stands unless its components disagree with it, or a lone component exceeds it.
    if parts and (len(parts) == 2 or parts[0]["value"] > filed["value"]) and not _agrees([filed], parts):
        return []
    return [filed]


def cash_total(figs: list[dict[str, Any]]) -> BridgeTotal | None:
    """Reconcile cash and short-term investments from the latest usable filing figures."""
    end, at = _bridge_rows(figs, CASH_METRICS | {"statement_cash"})
    if statement := same_value([f for f in at if f["metric"] == "statement_cash"]):
        context = statement.get("context", "").splitlines()
        if len(context) == 1 and context[0].split(" | ")[1:2] == ["CashAndCashEquivalentsAtCarryingValue"]:
            claim = statement["authority"]
            peers = [f for f in at if f["authority"].get("accession") == claim.get("accession")]
            if claim.get("accession") and any(
                f["metric"] == "short_term_investments"
                and f["authority"].get("basis") == "us-gaap:ShortTermInvestments"
                for f in peers
            ):
                rows = reconciled_groups([f for f in peers if f["metric"] != "statement_cash"])
                if not rows or "cash_and_equivalents" not in rows:
                    return None
                if not _agrees([statement], [rows["cash_and_equivalents"]]) or not _reconcile(rows, *CASH_PARTS):
                    return None
                return _result([statement, rows["short_term_investments"]], end)
        return _result([statement], end)
    rows = reconciled_groups(at)
    parts = _reconcile(rows, *CASH_PARTS) if rows else []
    return _result(parts, end) if parts else None


def debt_total(figs: list[dict[str, Any]]) -> BridgeTotal | None:
    """Reconcile dated debt figures across current, noncurrent and short-term borrowing lines."""
    end, at = _bridge_rows(figs, DEBT_METRICS | {"statement_debt", "line_of_credit"})
    if statement := same_value([f for f in at if f["metric"] == "statement_debt"]):
        return _result([statement], end)
    rows = reconciled_groups(at)
    if not rows:
        return None
    total, current, short = (rows.get(k) for k in ("long_term_debt_total", "current_borrowings", "short_borrowings"))
    short = short or rows.get("line_of_credit")
    noncurrent, maturity = (rows.get(k) for k in ("long_term_debt", "current_debt"))
    parts = _reconcile(rows, "long_term_debt_total", "long_term_debt", "current_debt")
    if total and not parts:
        return None
    if not current:
        return _result([*parts, *([short] if short else [])], end) if parts else None
    if any(r and r["value"] > current["value"] and not _agrees([r], [current]) for r in (maturity, short)):
        return None
    if maturity and short and not _agrees([current], [maturity, short]):
        return None
    if noncurrent:
        combined = [noncurrent, current]
        if total and (short or not maturity) and not _agrees(combined, [total, *([short] if short else [])]):
            return None
        return _result(combined, end)
    if not total or not maturity:
        return None
    if short:
        return _result([total, short], end)
    result = _result([total, current, maturity], end)
    result["value"] = total["value"] + current["value"] - maturity["value"]
    result["formula"] = result["what"] = (
        "long-term debt including current maturities + total current borrowings - current portion of long-term debt"
    )
    return result


def common_shares(figs: list[dict[str, Any]], end: str) -> dict[str, Any] | None:
    """Count disjoint filed common classes once and identify any economic-rights qualification."""
    dated = [r for r in figs if r["period_end"] == end and r["period_type"] == "balance_sheet_date"]
    parts = [r for r in dated if r["metric"] == "common_shares_outstanding"]
    components = _class_shares(parts, end, figs)
    reported = [r for r in dated if r["metric"] == "economic_common_shares"]
    if not reported:
        return components
    if any((r.get("authority") or {}).get("unit") != "shares" or not r.get("share_classes") for r in reported):
        return None
    scopes = {(_scope(r), tuple(sorted(r["share_classes"]))) for r in reported}
    total = same_value(reported)
    if not total or total["value"] <= 0 or len(scopes) != 1:
        return None
    if parts and (
        not components
        or set(total["share_classes"]) != set(components["classes"])
        or any(_scope(total) != _scope(r) for r in parts)
        or not _agrees([total], [{"value": components["value"], "decimals": components.get("decimals", "")}])
    ):
        return None
    result = {**(components or {}), **_share_count([total], end, total["share_classes"])}
    if components:
        result["formula"] += ". " + components["formula"]
    if total.get("common_listings"):
        result["common_listings"] = total["common_listings"]
    return result


def _class_eps_periods(
    figures: list[dict[str, Any]], source: dict[str, Any], classes: set[str], latest_end: str, *, any_end: bool = False
) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    """Filed per-class diluted EPS in the count's own filing, by period (end, start, unit)."""
    cover = source["basis"] == "dei:EntityCommonStockSharesOutstanding"
    periods: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in figures:
        a = row.get("authority") or {}
        start, stop, unit = a.get("start", ""), a.get("end", ""), a.get("unit", "")
        if (row["metric"] == "diluted_eps" and not row.get("confidence_blocker") and a.get("security_class") in classes
            and a.get("basis") == "us-gaap:EarningsPerShareDiluted" and a.get("accession") == source["accession"]
            and a.get("cik") == source["cik"] and start and unit.endswith("/shares")
            and (stop <= latest_end if any_end else stop == row.get("filing_period", stop) <= latest_end if cover
                 else stop == latest_end)):  # fmt: skip
            periods.setdefault((stop, start, unit), []).append(row)
    return periods


def _share_eps(
    figures: list[dict[str, Any]], source: dict[str, Any], classes: set[str], end: str
) -> dict[str, dict[str, Any]]:
    """Find equal, nonzero per-class diluted EPS in the count's own filing."""
    periods = _class_eps_periods(figures, source, classes, end)
    if not periods:
        return {}
    latest = max(p[:2] for p in periods)
    matching = [rows for p, rows in periods.items() if p[:2] == latest]
    if len(matching) == 1:
        selected = reconciled_groups(matching[0], lambda r: r["authority"]["security_class"])
        if selected and set(selected) == classes:
            values = {f["value"] for f in selected.values()}
            if len(values) == 1 and 0 not in values:
                return selected
    return {}


EPS_CENT = 0.005  # half a cent: the rounding of a per-share amount printed to the cent
EPS_RATIO_SLACK = 0.005  # a fixed ratio must also hold to half a percent, so cent-sized EPS can't fake one


def _ratio_eps(
    figures: list[dict[str, Any]], source: dict[str, Any], classes: set[str], end: str
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Classes whose filed diluted EPS keep one fixed whole-number ratio, such as Berkshire's Class A at 1,500
    Class B. A conversion right fixes the ratio, so the filing must show the same ratio in every period it prints
    for all the classes, at least two, within the rounding of amounts printed to the cent. Returns the latest
    period's EPS by class and each class's ratio to the class with the smallest EPS (ratio 1)."""
    periods = _class_eps_periods(figures, source, classes, end, any_end=True)
    ratios: dict[str, int] = {}
    latest: dict[str, dict[str, Any]] = {}
    seen = 0
    for _, rows in sorted(periods.items(), reverse=True):
        selected = reconciled_groups(rows, lambda r: r["authority"]["security_class"])
        if not selected or set(selected) != classes:
            continue
        values = {name: row["value"] for name, row in selected.items()}
        base = min(values.values(), key=abs)
        if not base or any((value > 0) != (base > 0) for value in values.values()):
            return {}, {}
        found = {name: round(value / base) for name, value in values.items()}
        if any(
            n < 1 or abs(values[name] - n * base) > min(EPS_CENT * (n + 1), EPS_RATIO_SLACK * abs(n * base))
            for name, n in found.items()
            if n != 1 or values[name] != base
        ):
            return {}, {}
        if ratios and found != ratios:
            return {}, {}
        ratios, latest, seen = found, latest or selected, seen + 1
    if seen < 2 or max(ratios.values(), default=1) < 2 or list(ratios.values()).count(1) != 1:
        return {}, {}
    return latest, ratios


EQUIVALENT_CLASS = re.compile(r"EquivalentClass([A-Z])Member$")


def _equivalent_ratios(figs: list[dict[str, Any]], cik: str, active: set[str]) -> tuple[dict[str, int], list[str]]:
    """The fixed conversion ratio between two common classes, from the company's own filed total in one class's
    equivalents, such as Berkshire's Class A equivalents: A + B / 1,500. Every filing date that gives the total must
    reconcile to the same whole-number ratio, within the rounding of the total to whole shares."""
    if len(active) != 2:
        return {}, []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in figs:
        a = row.get("authority") or {}
        if (row["metric"] == "common_shares_outstanding" and row.get("period_type") == "balance_sheet_date"
                and not row.get("confidence_blocker") and a.get("unit") == "shares" and a.get("cik") == cik
                and a.get("accession")):  # fmt: skip
            groups.setdefault((row["period_end"], a["accession"]), []).append(row)
    found: set[tuple[str, int]] = set()
    proof: list[str] = []
    for rows in groups.values():
        by = reconciled_groups(rows, lambda r: r["authority"].get("security_class", ""))
        equivalent = [(name, m[1]) for name in by or {} if (m := EQUIVALENT_CLASS.search(name))]
        if not by or len(equivalent) != 1 or equivalent[0][1] not in active or not active <= set(by):
            continue
        name, letter = equivalent[0]
        other = next(iter(active - {letter}))
        own, rest, total = by[letter]["value"], by[other]["value"], by[name]["value"]
        if min(own, rest, total - own) <= 0:
            return {}, []
        if rest > total - own:  # each `other` share is a fixed fraction of a `letter` share
            n = round(rest / (total - own))
            if n < 2 or abs(rest / n - (total - own)) > 1:
                return {}, []
            found.add((letter, n))
        else:  # each `other` share equals n `letter` shares
            n = round((total - own) / rest)
            if n < 2 or abs(rest * n - (total - own)) > 1:
                return {}, []
            found.add((other, n))
        proof += [by[k]["id"] for k in (letter, other, name)]
    if len(found) != 1:
        return {}, []
    high, n = found.pop()
    return {name: n if name == high else 1 for name in active}, proof


def _class_shares(dated: list[dict[str, Any]], end: str, figs: list[dict[str, Any]]) -> dict[str, Any] | None:
    from .binding import derived_authority

    dated = [
        {**f, "authority": derived_authority(f, None)} if f.get("derivation") and not f.get("authority") else f
        for f in dated
    ]
    _, rows = _bridge_rows(dated, {"common_shares_outstanding"})
    if not rows or any(f["authority"]["unit"] != "shares" for f in rows):
        return None
    if len({f["authority"]["accession"] for f in rows}) != 1:
        return None
    classes = {c for f in rows for c in f.get("share_classes", [])}
    selected = reconciled_groups(rows, lambda f: f["authority"].get("security_class", ""))
    if not selected:
        return None
    total = selected.pop("", None)
    classes.update(selected)
    equivalents = {name for name in classes if EQUIVALENT_CLASS.search(name)}  # a total, not a class of its own
    classes -= equivalents
    for name in equivalents:
        selected.pop(name, None)
    if equivalents and len(classes) < 2:  # an equivalents total with one class counted leaves the other out
        return None
    if any(re.search(r"preferred|depositary|treasury|warrant|^ADS$|^ADR$", name, re.I) for name in classes):
        return None
    parts = list(selected.values())
    if len(classes) > 1 and set(selected) != classes:
        return None
    active = {name for name, row in selected.items() if row["value"] > 0}
    eps = _share_eps(figs, rows[0]["authority"], active, end) if len(active) > 1 else {}
    ratios: dict[str, int] = {}
    proof: list[str] = []
    basis = "the company's filed share count in class equivalents reconciles to"
    if len(active) > 1 and not eps:
        ratios, proof = _equivalent_ratios(figs, rows[0]["authority"]["cik"], active)
        if not ratios:
            ratio_eps, ratios = _ratio_eps(figs, rows[0]["authority"], active, end)
            proof, basis = [ratio_eps[name]["id"] for name in sorted(ratio_eps)], "the filed diluted EPS keeps"
        if not ratios:
            return None
    if total and parts and not _agrees([total], parts):
        return None
    used = [selected[name] for name in sorted(eps or ratios)] or ([total] if total else parts)
    if ratios:  # count every class in shares of the class with the smallest economic interest
        used = [{**row, "value": row["value"] * ratios[name]} for name, row in zip(sorted(ratios), used, strict=True)]
    if not used or sum(f["value"] for f in used) <= 0:
        return None
    result = _share_count(used, end, classes)
    if len(classes) > 1:
        result["class_counts"] = {name: r["value"] for name, r in selected.items()}
    if ratios:
        unit = next(name for name, n in ratios.items() if n == 1)
        result["class_ratios"], result["ratio_unit_class"] = ratios, unit
        result["ids"] += list(dict.fromkeys(i for i in proof if i not in result["ids"]))
        terms = ", ".join(
            f"one class {name} share = {n:,} class {unit} shares" for name, n in sorted(ratios.items()) if n > 1
        )
        result["formula"] += f", in class {unit} equivalents: {basis} one fixed ratio on every date, {terms}"
    elif eps:
        result["equal_eps_classes"] = sorted(eps)
        result["ids"] += [eps[name]["id"] for name in result["equal_eps_classes"]]
        result["formula"] += ". The filed diluted EPS is equal across the common classes"
    listings = [f["common_listings"] for f in rows if f.get("common_listings")]
    if listings and all(listing == listings[0] for listing in listings):
        result["common_listings"] = listings[0]
        result["listing_accession"] = used[0]["authority"]["accession"]
    return result


def tax_signs(figs: list[dict[str, Any]]) -> dict[str, float]:
    """Return tax expense sign corrections by figure ID when the filed income statement reconciles."""
    first: dict[tuple[str, str, str], dict[str, Any]] = {}
    for f in figs:
        first.setdefault((f["metric"], f["period_type"], f["period_end"]), f)
    out: dict[str, float] = {}
    for f in figs:
        if f["metric"] != "income_tax_expense" or not f["value"]:
            continue
        pre = first.get(("pretax_income", f["period_type"], f["period_end"]))
        ni = first.get(("net_income", f["period_type"], f["period_end"]))
        if not pre or not ni or len({(_scope(v), v.get("period_start")) for v in (f, pre, ni)}) != 1:
            continue
        size = abs(f["value"])
        expense, benefit = abs(pre["value"] - size - ni["value"]), abs(pre["value"] + size - ni["value"])
        if expense == benefit or min(expense, benefit) > max(1e-9, 1e-12 * abs(pre["value"])):
            continue
        value = size if expense < benefit else -size
        if value != f["value"]:
            out[f["id"]] = value
    return out


def _filed(row: dict[str, Any]) -> str:
    return str((row.get("authority") or {}).get("filed", ""))


def trailing_parts(figs: list[dict[str, Any]], metric: str) -> list[dict[str, Any]]:
    """Find the latest fiscal year, current interim, and corresponding prior interim figures."""
    fy, ytd = _series(figs, metric, "fiscal_year"), _series(figs, metric, "year_to_date")
    if not fy:
        return []
    last = fy[max(fy)]
    cur_end = max((e for e in ytd if e > last["period_end"]), default=None)
    if cur_end is None:
        return []
    prev_end = next((e for e in ytd if e < last["period_end"] and one_year_apart(e, cur_end)), None)
    if prev_end is None:
        return []
    parts = [last, ytd[cur_end], ytd[prev_end]]
    prior, filed = parts[2], _filed(last)
    if _filed(prior) > filed and any(  # restated after the fiscal year was filed: the parts mix two bases
        v["filed"] <= filed and v["value"] != prior["value"] for v in prior.get("superseded_values", [])
    ):
        return []
    if any("period_start" in p for p in parts) and (
        not all(p.get("period_start") for p in parts)
        or ytd[prev_end]["period_start"] != last["period_start"]
        or ytd[cur_end]["period_start"]
        != (dt.date.fromisoformat(last["period_end"]) + dt.timedelta(days=1)).isoformat()
        or any(
            len({str(p.get(k, "")).split(":")[-1].lstrip("0") for p in parts}) != 1
            for k in ("issuer", "unit", "definition")
        )
    ):
        return []
    return parts


def trailing(figs: list[dict[str, Any]], metric: str) -> TrailingTotal | None:
    """Return the trailing total of an additive flow where all three periods are available."""
    if not (parts := trailing_parts(figs, metric)):
        return None
    a, b, c = (abs(p["value"]) if metric in MAGNITUDES else p["value"] for p in parts)
    return {"value": a + b - c, "period_end": parts[1]["period_end"], "ids": [p["id"] for p in parts]}


TRAILING_FORMULA = "latest fiscal year + year to date since then - the same period a year earlier"
