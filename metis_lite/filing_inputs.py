"""Read primary statements when the Company Facts feed lags the filing in the run."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta
from itertools import chain
from pathlib import Path
from typing import Any

from . import captive_finance, meaning, sec, share_reconciliation, storage, xbrl_facts
from .figures import Row
from .filing_types import FilingSource
from .reference_data import FILING_REFERENCE
from .share_reconciliation import CommonListing
from .text import html_to_text, parse_number

COVER_SHARES = "dei:EntityCommonStockSharesOutstanding"
SHARE_COUNTS = {COVER_SHARES, "us-gaap:CommonStockSharesOutstanding"}
INLINE_FIELDS = ("column", "dimensions", "decimals", "printed", "exponent")
SHARE_FIELDS = {
    "security_class": "",
    "share_classes": [],
    "consolidated_treasury": "",
    "share_components": [],
    "segment_components": [],
}

CURRENCY_NAMES: dict[str, str] = FILING_REFERENCE["currency_names"]
_CURRENCY_NAME = re.compile(r"\b(?:" + "|".join(CURRENCY_NAMES) + r"|(?:u\.?s\.?|united states) dollars)\b", re.I)


def normalize_currency_names(declaration: str) -> str:
    """Normalize spelled currency names in a filed units declaration to ISO codes."""
    return _CURRENCY_NAME.sub(lambda m: CURRENCY_NAMES.get(m[0].casefold(), "USD"), declaration)


def declared_currency(text: str) -> str:
    """Return the currency declared in the filing text, or an empty string."""
    words = " ".join(text.split())
    m = re.search(
        r"(?:presentation currency (?:of (?:the |these )?consolidated financial statements )?(?:are both|is)|consolidated financial statements (?:are (?:presented|expressed) )?in)\s+("
        + _CURRENCY_NAME.pattern
        + r")",
        words,
        re.I,
    )
    return normalize_currency_names(m[1]) if m else ""


def _share_contexts(
    rows: list[Row], text: str, end: str, listings: list[CommonListing] | None = None, *, cover_only: bool = False
) -> list[Row]:
    """Use cover classes to tell consolidated counts from a separately reported primary class."""
    cover = [r for r in rows if r["definition"] == COVER_SHARES and r["unit"] == "shares"]
    balance = [r for r in rows if r["period_end"] == end and not r["period_start"] and r["unit"] == "shares"]

    dimensional_cover = any(r["dimensions"] for r in cover)

    def member(row: Row) -> str:
        """Return the share-class member from a filing row with one dimension."""
        if len(row["dimensions"]) != 1:
            return ""
        [(dimension, value)] = row["dimensions"].items()
        axis = dimension.split(":")[-1]
        if axis == "StatementClassOfStockAxis" or (
            axis == "StatementEquityComponentsAxis" and value == "us-gaap:CommonStockMember" and not dimensional_cover
        ):
            return value
        return ""

    named = {entry["class_member"]: entry["security_class"] for entry in listings or [] if entry.get("class_member")}

    def security(row: Row, implicit: str = "") -> str:
        """Return the listed or filed economic class of the supplied share row."""
        if name := member(row):
            return named.get(name, share_reconciliation.class_name(name))
        return implicit if re.match(r"^common stock\b", row["row_text"].strip(), re.I) else ""

    classes = {security(r) for r in [*cover, *balance] if member(r) and r["definition"] in SHARE_COUNTS}
    balance = share_reconciliation.instant_outstanding(balance, " ".join(text.split()), multi_class=len(classes) > 1)
    balance = [r for r in balance if member(r) or not r["dimensions"]]
    later = [
        r
        for r in cover
        if (cover_only or r["period_end"] > end or not balance)
        and not r["period_start"]
        and (r["signed"] > 0 or r["signed"] == 0 and member(r) and r["decimals"] in {"0", "INF"})
        and (member(r) or not r["dimensions"])
    ]
    scoped = {security(r) for r in balance if member(r)}
    treasury = share_reconciliation.consolidated_treasury(text)
    cover_classes = {security(r) for r in cover if member(r) or not r["dimensions"]}
    # Assign an unqualified common row only when it is the sole class missing from the dated balance.
    residual = classes - scoped
    implicit = (
        "common" if residual == {"common"} and scoped and "common" in cover_classes and "" not in cover_classes else ""
    )
    return [
        dict(r, security_class=security(r, implicit), share_classes=sorted(classes), consolidated_treasury=treasury)
        for r in [*balance, *later]
    ]


def dated_sources(records: Iterable[FilingSource], as_of: str, excluded: Iterable[str]) -> Iterator[FilingSource]:
    """Keep filings with a dated accession eligible at the request cutoff."""
    blocked = {a.replace("-", "") for a in excluded}
    for s in records:
        if not s.get("url") or not (accession := s.get("accession")):
            continue
        if "" < s.get("filed", "") <= as_of and accession.replace("-", "") not in blocked:
            yield s


def cache_path(cache: Path, url: str) -> Path:
    """Return the local SEC cache file for the original document URL."""
    return cache / hashlib.sha256(url.encode()).hexdigest()[:32]


def primary_sources(run: Path, as_of: str, excluded: Iterable[str], forms: Iterable[str]) -> list[FilingSource]:
    """Select original filing items, ordered by filing date and item."""
    sources = (
        s
        for s in dated_sources(sec._read_index(run), as_of, excluded)
        if s.get("form", "") in forms
        and s.get("period")
        and not (s.get("rival") or s.get("structured") or s.get("bridge_table") or s.get("filing_table"))
    )
    return sorted(sources, key=lambda s: (s["filed"], s["id"]))


def read_inline(path: Path, cik: int, digest: str = "") -> meaning.InlineFiling | None:
    """Parse local filing bytes after verifying any digest supplied by the frozen inventory."""
    try:
        raw = path.read_bytes()
        if digest and hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Archived filing digest differs from the frozen inventory")
        return meaning.InlineFiling(raw, cik)
    except (FileNotFoundError, ET.ParseError):
        return None


def cached_filings(
    run: Path, cache: Path, cik: int, sources: Iterable[FilingSource]
) -> Iterator[tuple[FilingSource, meaning.InlineFiling]]:
    """Read the issuer's inline facts once from the cache or its digest-verified inventory file."""
    for source in sources:
        digest = source.get("raw_sha256")
        path = run / (source["id"] + ".html") if digest else cache_path(cache, source["url"])
        if filing := read_inline(path, cik, digest or ""):
            yield source, filing


def cell_text(element: ET.Element) -> str:
    """Return the visible filing text of a cell or row with normalized whitespace."""
    return " ".join("".join(element.itertext()).replace("\u200b", "").split())


def has_statement_amount(row: ET.Element, table: Iterable[ET.Element]) -> bool:
    """Check for a nonzero balance, excluding an integer under a matching note-number heading."""
    cells = list(row)[1:]
    if len(cells) > 1 and re.fullmatch(r"[0-9]{1,3}", cell_text(cells[0])):
        for header in table:
            if header is row:
                break
            heading = cell_text(header[1]).replace(" ", "") if len(header) > 2 else ""
            if re.fullmatch(r"notes?(?:reference)?(?:number)?", heading, re.I) and all(
                header[i].get("colspan", "1") == row[i].get("colspan", "1") for i in (0, 1)
            ):
                cells = cells[1:]
                break
    return any(parse_number(cell_text(cell)) for cell in cells)


def save_excerpt(run: Path, source: FilingSource, text: str) -> None:
    """Replace the dated evidence excerpt and update its indexed character count."""
    storage.write_evidence(run / source["id"], text)
    updated: FilingSource = {**source, "chars": len(text)}
    index = [s for s in sec._read_index(run) if s["id"] != source["id"]]
    sec._write_index(run, [*index, updated])


def include_filed_statements(
    raw: dict[str, Any],
    run: Path,
    cache: Path,
    cik: int,
    as_of: str,
    exclude: set[str] | None = None,
    *,
    scorecard_rows: list[dict[str, Any]] | None = None,
    source: FilingSource | None = None,
) -> str:
    """Merge filing statement rows into company facts and return the reporting currency."""
    records = [source] if source is not None else [s for s in sec._read_index(run) if not s.get("rival")]
    sources = {s["url"]: s for s in dated_sources(records, as_of, exclude or ())}
    raw.update(xbrl_facts.statement_policy(sources.values(), str(cik)))
    currency = ""
    segment_operating: set[tuple[str, str, str, float]] = set()
    consolidated_operating: set[tuple[str, str, str, float]] = set()
    concepts = {tag if ":" in tag else "us-gaap:" + tag for tag in xbrl_facts.statement_concepts()}
    eligible = sorted((s for s in sources.values() if xbrl_facts.statement_source(raw, s)), key=lambda s: s["filed"])
    for src, filing in cached_filings(run, cache, cik, eligible):
        rows = filing.facts
        for r in rows:
            if r["definition"] != "us-gaap:OperatingIncomeLoss":
                continue
            identity = r["unit"], r["period_start"], r["period_end"], r["signed"]
            if not r["dimensions"]:
                consolidated_operating.add(identity)
            elif r["dimensions"] == {"srt:ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember"}:
                segment_operating.add(identity)
        text = html_to_text(filing.raw.decode("utf8", errors="replace"))
        if scorecard_rows is not None:
            scorecard_rows.extend(scorecard_disclosures(src, text, cik, facts=rows))
        if src["form"].removesuffix("/A") in xbrl_facts.FOREIGN_ANNUALS:
            currency = declared_currency(text) or currency
        listings = share_reconciliation.common_listings(filing.root)
        shares = _share_contexts(rows, text, src.get("period", ""), listings)
        consolidated = (r for r in rows if not r["dimensions"] and r["definition"] not in SHARE_COUNTS)
        for r in chain(consolidated, shares, segment_totals(rows, concepts)):
            if r.get("cash_label") and xbrl_facts.CHANGE_EXTENSION.fullmatch(r["definition"]):
                raw.setdefault("change_extensions", {})[r["definition"]] = (
                    "operating_capital_change",
                    r["cash_label"],
                )
            elif r["definition"] not in concepts or (
                r["definition"] == COVER_SHARES and r["period_end"] > src["filed"]
            ):
                continue
            ns, _, tag = r["definition"].partition(":")
            units = raw["facts"].setdefault(ns, {}).setdefault(tag, {"units": {}})["units"]
            is_share = tag == share_reconciliation.OUTSTANDING or r["definition"] == COVER_SHARES
            units.setdefault(r["unit"], []).append(dict(
                start=r["period_start"], end=r["period_end"], val=r["signed"], common_listings=listings if is_share else [],
                accn=src["accession"], filed=src["filed"], form=src["form"],
                **{k: r[k] for k in (*INLINE_FIELDS, "cash_flow", "cash_label", "segment_assets") if k in r},
                **{k: r.get(k, default) for k, default in SHARE_FIELDS.items()},
            ))  # fmt: skip
    _filter_operating_scope(raw, segment_operating, consolidated_operating)
    _recheck_vintages(raw, cache, cik, as_of, sources)
    return currency


def segment_totals(rows: list[dict[str, Any]], concepts: set[str]) -> list[dict[str, Any]]:
    """A balance the filing gives only by segment, such as Berkshire's cash for "Insurance and Other" and for
    "Railroad, Utilities and Energy", summed into one company total. Kept only when the same segments' total assets
    add up to the filed consolidated total assets on that date, so together the segments are the whole company,
    and every segment files the balance once."""
    instant = [r for r in rows if not r["period_start"] and r["definition"] in concepts | {"us-gaap:Assets"}]
    consolidated = {(r["definition"], r["period_end"], r["unit"]) for r in instant if not r["dimensions"]}
    totals: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    by: dict[tuple[str, str, str, str], dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in instant:
        if r["definition"] == "us-gaap:Assets" and not r["dimensions"]:
            totals[r["period_end"], r["unit"]].append(r)
        elif len(r["dimensions"]) == 1:
            [(axis, member)] = r["dimensions"].items()
            if not axis.endswith(("ClassOfStockAxis", "EquityComponentsAxis")):
                by[r["definition"], r["period_end"], r["unit"], axis][member].append(r)
    found: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for (definition, end, unit, axis), members in by.items():
        balances = totals[end, unit]
        assets = by.get(("us-gaap:Assets", end, unit, axis), {})
        if definition == "us-gaap:Assets" or (definition, end, unit) in consolidated or len(members) < 2:
            continue
        if set(assets) != set(members) or any(
            len({f["signed"] for f in group}) != 1 for group in (balances, *assets.values(), *members.values())
        ):
            continue
        parts = [assets[m][0] for m in sorted(members)] + [balances[0]]
        if not xbrl_facts.assets_reconcile(parts):
            continue
        facts = [members[m][0] for m in sorted(members)]
        precision = [int(d) for f in facts if share_reconciliation.DECIMALS.fullmatch(str(d := f.get("decimals", "")))]
        found[definition, end, unit].append({**facts[0], "dimensions": {}, "column": "", "printed": "",
                    "signed": sum(f["signed"] for f in facts),
                    "decimals": str(min(precision)) if len(precision) == len(facts) else "",  # unknown, never exact
                    "segment_components": facts, "segment_assets": parts})  # fmt: skip
    # two breakdowns that both make up the company must give the same total, or neither is used
    return [sums[0] for sums in found.values()
            if all(abs(r["signed"] - sums[0]["signed"]) <= sum(map(share_reconciliation.rounding,
                   (*r["segment_components"], *sums[0]["segment_components"]))) for r in sums)]  # fmt: skip


def _recheck_vintages(raw: dict[str, Any], cache: Path, cik: int, as_of: str, sources: dict[str, FilingSource]) -> None:
    """Reopen cached statements when the same period and concept differ by an exact reporting scale."""
    requests: dict[str, dict[tuple[Any, ...], tuple[list[dict[str, Any]], set[float]]]] = defaultdict(dict)
    floor = (date.fromisoformat(as_of) - timedelta(days=366 * (xbrl_facts.YEARS_KEPT + 1))).isoformat()
    for tag in {tag for tags in xbrl_facts.TAGS.values() for tag in tags}:
        ns, _, name = tag.rpartition(":")
        for unit, values in xbrl_facts.fact_units(raw, tag).items():
            periods: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
            for r in values:
                if (
                    r.get("accn")
                    and not (
                        r.get("security_class")
                        or r.get("dimensions")
                        or r.get("share_components")
                        or r.get("segment_components")
                    )
                    and floor <= r.get("end", "")
                    and xbrl_facts.dated_fact(r, as_of)
                    and xbrl_facts.statement_source(raw, r)
                    and isinstance(r.get("val"), (float, int))
                    and r["val"]
                ):
                    periods[(ns or "us-gaap") + ":" + name, unit, r.get("start", ""), r["end"]].append(r)
            for key, peers in periods.items():
                amounts = {r["val"] for r in peers}
                if len(amounts) > 1 and any(v * scale in amounts for v in amounts for scale in (1000, 1e6, 1e9)):
                    for r in peers:
                        requests[r["accn"]][key] = peers, amounts
                        r["scale_vintage_review"] = True
    if not requests:
        return

    documents = {
        (s["accession"], s["form"], s["filed"], url)
        for url, s in sources.items()
        if s["accession"] in requests and xbrl_facts.statement_source(raw, s)
    }
    subs = cache_path(cache, f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    if subs.is_file() and str((index := json.loads(subs.read_bytes())).get("cik", "")).lstrip("0") == str(cik):
        for filing in sec.recent_filings(index):
            if filing.accession in requests and filing.filed <= as_of:
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{filing.accession.replace('-', '')}/{filing.primary}"
                documents.add((filing.accession, filing.form, filing.filed, url))
    evidence: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for accession, form, filed, url in sorted(documents):
        path = cache_path(cache, url)
        if not (filing_doc := read_inline(path, cik)):
            continue
        for f in filing_doc.facts:
            key = f["definition"], f["unit"], f["period_start"], f["period_end"]
            if key in requests[accession] and not f["dimensions"] and f.get("table_scale"):
                evidence[accession, form, filed, key].append({**f, "document": url.rsplit("/", 1)[-1]})
    for (accession, form, filed, key), cells in evidence.items():
        peers, amounts = requests[accession][key]
        printed = {}
        for f in cells:
            header, exponent = f["table_scale"]
            per_share = f["unit"].endswith("/shares")
            if per_share and "except per" not in header:
                continue
            exponent = 0 if per_share else exponent
            value = f["signed"] * 10 ** (exponent - f["exponent"])
            printed[value] = f, header, exponent
        if len(printed) != 1 or (value := next(iter(printed))) not in amounts:
            continue
        f, header, exponent = printed[value]
        for r in peers:
            if (r["accn"], r["form"], r["filed"]) == (accession, form, filed) and (
                r["val"] == value or any(r["val"] == cell["signed"] for cell in cells)
            ):
                r.update(
                    val=value,
                    column=f["column"],
                    printed=f["printed"],
                    exponent=exponent,
                    scale_evidence=f"{f['printed']} under '{header}' in {f['document']} (inline scale {f['exponent']})",
                )
                r.pop("scale_vintage_review", None)


def _filter_operating_scope(
    raw: dict[str, Any],
    segment_operating: set[tuple[str, str, str, float]],
    consolidated_operating: set[tuple[str, str, str, float]],
) -> None:
    """Reject feed observations contradicted by the filing's dimensional scope."""
    segment_only = segment_operating - consolidated_operating
    operating = xbrl_facts.fact_units(raw, "OperatingIncomeLoss")
    for unit, candidates in operating.items():
        # A feed value proved only for a segment cannot establish consolidated operating income.
        kept = [r for r in candidates if (unit, r.get("start", ""), r["end"], r["val"]) not in segment_only]
        # A flattened segment series needs consolidated evidence before any of its older numbers are used.
        if not consolidated_operating and len(kept) != len(candidates):
            for key in operating:
                operating[key] = []
            break
        operating[unit] = kept


FILED_DATE = r"(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}"
INTEGER = r"[\d,]+"


def _day(printed: str) -> str:
    return datetime.strptime(printed, "%B %d, %Y").date().isoformat()


def split_disclosure(text: str) -> tuple[str, int, str] | None:
    """Return the split date, ratio and passage from the filing text when disclosed."""
    words = " ".join(text.split())
    matches = list(
        re.finditer(
            rf"\b([a-z]+|\d+)-for-(?:one|1) stock split(?:, or the Stock Split,)? (?:of|in) "
            rf"(?:our |the (?:company['’]s )?)?(?:issued (?:and outstanding )?)?common stock"
            rf".{{0,720}}?received ([a-z]+|\d+) additional shares?(?: of common stock)?, "
            rf"(?:which (?:were|was) )?distributed (?:after the close of (?:the )?market )?on ({FILED_DATE})",
            words,
            re.I,
        )
    )
    if len(matches) != 1:
        return None
    match = matches[0]
    amounts = {word: n for n, word in enumerate(FILING_REFERENCE["split_number_words"])}
    ratio, extra = (int(v) if v.isdecimal() else amounts.get(v.lower(), -1) for v in match.group(1, 2))
    if ratio < 2 or extra != ratio - 1:
        return None
    return _day(match[3]), ratio, match[0]


def economic_share_balances(text: str, facts: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    """Return dated common and Class B balances and their filing passages."""
    table = re.search(
        r"^Common stock \| Class B common stock \| Additional paid-in capital \| "
        r"Treasury stock - Common and Class B \| Retained earnings[^\n]*\n"
        r"Shares \| Amount \| Shares \| Amount \| Shares \| Amount\n"
        r"(.*?)(?=^The accompanying notes|^CONSOLIDATED|\Z)",
        text,
        re.M | re.S,
    )
    if not table:
        return []
    eps: dict[tuple[str, str, str], dict[str, set[float]]] = defaultdict(lambda: defaultdict(set))
    for fact in facts:
        dims = fact["dimensions"]
        if set(dims) == {share_reconciliation.CLASS_AXIS} and fact["definition"] == "us-gaap:EarningsPerShareDiluted":
            security = share_reconciliation.class_name(dims[share_reconciliation.CLASS_AXIS])
            eps[fact["period_end"], fact["period_start"], fact["unit"]][security].add(fact["signed"])
    equal = {end for (end, start, unit), rows in eps.items() if unit.endswith("/shares")
             and 349 <= xbrl_facts.period_days(start, end) <= 380 and set(rows) == {"common", "B"}
             and rows["common"] == rows["B"] and len(rows["B"]) == 1 and 0 not in rows["B"]}  # fmt: skip
    out = []
    for row in re.finditer(
        rf"^Balance as of ({FILED_DATE}) \| ({INTEGER}) \| [^|\n]+ \| ({INTEGER}) \| [^|\n]+"
        rf" \| [^|\n]+ \| ({INTEGER}) \| ",
        table[1],
        re.M,
    ):
        common, class_b, treasury = (int(row[i].replace(",", "")) for i in (2, 3, 4))
        day = _day(row[1])
        if day in equal and (total := common + class_b - treasury):
            out.append((day, total, f"{table[0].splitlines()[0]}. {row[0]}"))
    return out


def binding_cet1(text: str, end: str, *, quarterly: bool = False) -> tuple[str, float, float, str] | None:
    """Read the binding approach, actual ratio and buffered minimum from its two dated columns."""
    current = date.fromisoformat(end)
    day = re.escape(f"{current:%B} {current.day}, {current.year}")
    binding_pattern = (
        r"the (Standardized|Advanced) ratios (?:are|were) more binding than the "
        r"(Standardized|Advanced) ratios with respect to the CET1(?: and Tier 1)? risk-based ratios\."
        if quarterly
        else r"the (Advanced|Standardized) risk-based ratios (?:became|were) more binding on the Firm "
        r"than the (Advanced|Standardized) risk-based ratios[^.]*\."
    )
    bindings = list(re.finditer(rf"\bas of {day}, {binding_pattern}", " ".join(text.split()), re.I))
    if not bindings or len({(m[1].lower(), m[2].lower()) for m in bindings}) != 1:
        return None
    binding = bindings[0]
    if binding[1].lower() == binding[2].lower():
        return None
    note_ref = r"\((?P<note>[a-z])\)" if quarterly else r"(?:\(d\))?"
    second_ref = r"\((?P=note)\)" if quarterly else note_ref
    heading = (
        r"^(The following tables? present the Firm[’']s risk-based capital metrics under both the "
        r"Standardized and Advanced approaches[^\n]*)\n"
        if quarterly
        else ""
    )
    units = r"\(in millions, except ratios\)" if quarterly else r"[^\n]*?"
    prior = r"(?P=prior)" if quarterly else FILED_DATE
    buffer_caption = r"Represents minimum requirements and regulatory buffers applicable to the Firm"
    template = (
        rf"{heading}^Standardized \| Advanced\n{units} \| {day} \| (?P<prior>{FILED_DATE}) "
        rf"\| Capital ratio requirements{note_ref} \| {day} \| {prior} "
        rf"\| Capital ratio requirements{second_ref}\n"
        r"(?:(?!^Standardized \| Advanced).){0,1500}?^CET1 capital ratio \| (?P<ratios>[^\n]+)"
    )
    buffer = ""
    if quarterly:
        template += rf"\n(?:(?!^Standardized \| Advanced|^\([a-z]\)).){{0,1000}}?^\((?P=note)\){buffer_caption}\.[^\n]*"
    else:
        if not (note := re.search(rf"\(d\){buffer_caption} for the year ended {day}", text)):
            return None
        buffer = " " + note[0]
    observations = {}
    for table in re.finditer(template, text, re.M | re.S):
        cells = [cell.strip() for cell in table["ratios"].split("|")]
        if not quarterly:
            cells = [cell for cell in cells if not re.fullmatch(r"\([a-z]\)", cell)]
        if len(cells) != 6 or not all(re.fullmatch(r"\d+(?:\.\d+)?%", cell) for cell in cells):
            return None
        ratios = tuple(float(cell[:-1]) for cell in cells)
        if not all(0 < ratio <= 100 for ratio in ratios):
            return None
        observations[ratios] = table[0] + buffer
    if len(observations) != 1:
        return None
    ratios, passage = next(iter(observations.items()))
    approach = binding[1].lower()
    i = 0 if approach == "standardized" else 3
    return approach, ratios[i], ratios[i + 2], f"{binding[0]} {passage}"


def _annual_fact(fact: dict[str, Any], cutoff: str) -> bool:
    start, end = fact["period_start"], fact["period_end"]
    return bool(start and end <= cutoff and 350 <= xbrl_facts.period_days(start, end) + 1 <= 378)


def _filed_basic_eps_numerators(facts: list[dict[str, Any]], end: str) -> list[dict[str, Any]]:
    """Identify parent income explicitly used by a filed, dated basic EPS reconciliation."""
    columns: dict[tuple[int, str, str], dict[str, list[dict[str, Any]]]] = {}
    for f in facts:
        if f.get("eps_table") is not None and not f["dimensions"] and _annual_fact(f, end):
            key = f["eps_table"], f["column"], f["issuer"]
            columns.setdefault(key, {}).setdefault(f["definition"], []).append(f)
    out = {}
    for column in columns.values():
        rows = [column.get("us-gaap:" + tag, []) for tag in meaning.EPS_TAGS]
        if not all(row and len({r["signed"] for r in row}) == 1 for row in rows):
            continue
        income, shares, eps = (row[0] for row in rows)
        currency = income["unit"]
        if (
            not re.fullmatch(r"[A-Z]{3}", currency)
            or shares["unit"] != "shares"
            or eps["unit"] != currency + "/shares"
            or shares["signed"] <= 0
            or not re.match(r"^net (?:income|loss) attributable to ", income["row_text"], re.I)
        ):
            continue

        def rounding(row: dict[str, Any]) -> float:
            """Return half a unit at the filed precision."""
            decimals = row["decimals"]
            if decimals == "INF" or share_reconciliation.DECIMALS.fullmatch(decimals):
                return share_reconciliation.rounding(row)
            return 0.5 * 10 ** (row["exponent"] - len(row["printed"].partition(".")[2]))

        tolerance = rounding(income) + abs(eps["signed"]) * rounding(shares)
        tolerance += rounding(eps) * (shares["signed"] + rounding(shares))
        if abs(income["signed"] - shares["signed"] * eps["signed"]) > tolerance:
            continue
        key = income["period_start"], income["period_end"], income["signed"]
        out[key] = {**income, "eps_passage": " / ".join(r["row_text"] for r in (income, shares, eps))}
    return list(out.values())


def _annual_scorecard_disclosures(text: str, end: str, facts: list[dict[str, Any]], add: Callable[..., None]) -> None:
    retained_earnings = {"us-gaap:StatementEquityComponentsAxis": "us-gaap:RetainedEarningsMember"}
    for fact in facts:
        if (
            fact["definition"] == "us-gaap:DividendsCommonStockCash"
            and fact["unit"] == "USD"
            and fact["dimensions"] in ({}, retained_earnings)
            and _annual_fact(fact, end)
        ):
            scope = ", ".join(f"{axis}={member}" for axis, member in fact["dimensions"].items()) or "consolidated"
            passage = (
                f"Common cash dividends declared | {fact['printed']} × 10^{fact['exponent']} USD"
                f" | context {fact['column']} | {scope}"
            )
            add("common_cash_dividends_declared", fact["definition"], passage, fact)
    if split := split_disclosure(text):
        day, ratio, passage = split
        add("share_split", "filing:issued common stock split", passage, (day, ratio, "ratio"))
    for day, shares, passage in economic_share_balances(text, facts):
        if shares > 0 and day <= end:
            add(
                "economic_common_shares",
                "filing:issued common and Class B less treasury",
                passage,
                (day, shares, "shares"),
                classes=("common", "B"),
            )
    for row in _filed_basic_eps_numerators(facts, end):
        add("common_income_eps", "filing:parent income in the basic EPS reconciliation", row["eps_passage"], row)


def _capital_and_industrial_disclosures(
    text: str, end: str, facts: list[dict[str, Any]], add: Callable[..., None], *, quarterly: bool
) -> None:
    captive = captive_finance.disclosures(text, end)
    if not captive and (passage := captive_finance.segment_scope(facts, end)):
        captive[captive_finance.SCOPE] = (1, passage)
    for metric, (value, passage) in captive.items():
        unit = "ratio" if metric == captive_finance.SCOPE else "USD"
        add(metric, f"filing:{metric}", passage, (end, value, unit))
    if regulatory := binding_cet1(text, end, quarterly=quarterly):
        approach, actual, minimum, passage = regulatory
        for metric, value in (("cet1_ratio", actual), ("cet1_minimum", minimum)):
            add(
                metric,
                f"filing:reported {metric} under {approach} approach",
                passage,
                (end, value, "percent"),
                approach=approach,
            )


def scorecard_disclosures(
    src: FilingSource, text: str, cik: int, *, facts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Exact filing-column evidence kept outside the financial figure and valuation catalog."""
    out: list[dict[str, Any]] = []

    def add(
        metric: str,
        basis: str,
        passage: str,
        observation: dict[str, Any] | tuple[str, float, str],
        *,
        approach: str = "",
        classes: tuple[str, ...] = (),
    ) -> None:
        """Append a scorecard evidence row for the supplied metric, value and filing passage."""
        if isinstance(observation, tuple):
            end, val, unit = observation
            start = column = decimals = ""
        else:
            start, end, val, unit = (observation[k] for k in ("period_start", "period_end", "signed", "unit"))
            column, decimals = observation["column"], observation["decimals"]
        line = f"{src['accession']} | {src['url']} | {basis} | {start} to {end} | {' '.join(passage.split())}"
        digest = hashlib.sha256(repr((cik, metric, unit, val, line)).encode()).hexdigest()[:20]
        out.append(dict(
            row_id="sec_data.disclosure_" + digest, issuer=str(cik), tag=basis, scorecard_revision_metric=metric,
            start=start, end=end, kind="fiscal_year" if start else "instant",
            filed=src["filed"], accession=src["accession"], line=line, column=column,
            unit=unit, scale="units", val=val, decimals=decimals, share_classes=classes, regulatory_approach=approach,
        ))  # fmt: skip

    end = src.get("period", "")
    if not end or end > src["filed"]:
        return out
    if src["form"] in sec.FORM_10K:
        _annual_scorecard_disclosures(text, end, facts, add)
    if src["form"] in (*sec.FORM_10K, *sec.FORM_10Q):
        _capital_and_industrial_disclosures(text, end, facts, add, quarterly=src["form"] in sec.FORM_10Q)
    return out
