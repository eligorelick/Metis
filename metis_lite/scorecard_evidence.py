"""Closed filing searches and dated, checked qualitative findings."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date
from functools import cache
from typing import Any, cast

from .figures import METRICS
from .figures import cik as normalize_cik
from .filing_types import archive_cik
from .scorecard_types import QualitativeSlot
from .sec import FORM_PROXY, proxy_floor
from .text import WRAP, normalize, parse_number

SLOTS = {
    "retention": ("moat", ("1", "1A", "7", "8")),
    "pricing": ("moat", ("1A", "7", "8")),
    "cost_distribution": ("moat", ("1", "1A", "7")),
    "controls_audit": ("leadership", ("8", "9", "9A")),
    "rights_related": ("leadership", ("5", "10", "12", "13")),
    "delivery": ("leadership", ("3", "7", "8")),
}
UPDATES = ("8-K", "8-K/A", "10-Q", "10-Q/A", "10-K/A", "20-F/A", "6-K", "6-K/A")


# Each trigger combines an exposure with an observed event or an active structural restriction.
# No broad one-word triggers (e.g. target, auditor, price, distribution, default).
TRIGGERS = {
    "retention": dict(
        retention_deterioration=r"(?:renewal|retention) rates? (?:declined|decreased|fell|dropped|deteriorated)|(?:higher|increased) (?:customer|member) churn",
        material_customer_concentration=r"(?:one|single|largest|major|top (?:three|five|ten)) customers?.{0,95}(?:accounted for|represented|comprised|generated).{0,45}(?:[1-9]\d|100)\s*%",
        customer_loss=r"(?:lost|loss of|termination by|failed to renew with) (?:an? |our )?(?:largest |major |significant |material |key )?(?:customers?|accounts?)\b|customer churn (?:increased|caused|rose)",
        deposit_attrition=r"\b(?:sustained|significant|material) deposit outflows?\b|\bdeposit outflows? (?:increased|accelerated|led to)\b",
    ),
    "pricing": dict(
        pricing_pressure=r"(?:price reductions|lower selling prices|discounting|price concessions|pricing pressure).{0,75}(?:reduced|led to|drove|adversely affected|were required)|(?:due to|driven by|resulted from) (?:higher deposit costs|price reductions|discounting|price concessions)",
        deposit_funding_pressure=r"(?:higher (?:deposit|funding) costs|deposit margin compression).{0,65}(?:reduced|drove|pressured|resulted in)|net interest margin (?:decreased|declined).{0,65}(?:deposit|funding) costs",
    ),
    "cost_distribution": dict(
        supplier_dependency=r"\b(?:depend|rely|reliant)\w* on (?:a |one |our )?(?:single|sole|limited number of) (?:supplier|manufacturer|distributor)\w*",
        distribution_disruption=r"(?:facility|warehouse|distribution center|sole supplier).{0,75}(?:closed|shut down|ceased operations|was disrupted).{0,45}(?:due to|result|following)|(?:lost|terminated) (?:our|its) (?:exclusive|sole) distribution",
    ),
    "controls_audit": dict(
        material_weakness=r"(?:identified|reported|disclosed|remediated|constituted) (?:[a-z]+ ){0,4}material weakness|material weakness(?:es)? (?:exist|were identified|was identified|remain|was remediated)|internal control over financial reporting was not effective",
        auditor_change=r"(?:dismissed|terminated|resigned as|declined to stand for re-appointment as) (?:our |the |its )?(?:independent |registered public )?(?:auditor|accounting firm|accountant)|(?:auditor|accountant|accounting firm) (?:was dismissed|resigned|declined to stand)|disagreements? (?:with|between).{0,32}(?:auditor|accountant|accounting firm)",
        restatement=r"(?:we|the company) (?:have |has )?restated (?:our |its |the )?(?:historical |previously issued |consolidated )?financial statements|(?:financial statements|financial reports).{0,32}(?:should no longer be relied|were restated)|non-reliance on previously issued financial statements",
        audit_exception=r"(?:adverse|qualified|disclaimer of) opinion (?:on|regarding) (?:the |our )?(?:consolidated financial statements|internal control)",
    ),
    "rights_related": dict(
        related_party_transaction=r"(?:entered into|purchased|sold|leased|paid|borrowed|loaned|made payments).{0,95}(?:related part(?:y|ies)|spouse|family member|a director-owned)|(?:related party|director-owned|family member).{0,85}(?:was paid|received \$|entered into|leased|loaned|was a party)|(?:loans|lines of credit) for directors.{0,175}(?:immediate family members|and/or)",
        restricted_shareholder_rights=r"\b(?:dual.class (?:stock|capital|share)|non-voting common stock|shares? of nonvoting common stock|(?:stockholders?|shareholders?) (?:are not permitted to|cannot|may not) (?:call (?:a )?special meeting|act by written consent)|classified board of directors|supermajority voting requirement)\b|class [a-z] (?:common stock|shares?) (?:are entitled to|has|have) (?:[2-9]|\d{2,}) votes per share",
    ),
    "delivery": dict(
        missed_commitment=r"(?:failed to meet|fell short of|did not achieve|missed) (?:our |the |its )?(?:previously (?:announced|stated) )?(?:operating|capital|financial|production|cost reduction|delivery) (?:commitment|target|goal|milestone)",
        solvency=r"(?:substantial doubt|material uncertainty).{0,90}(?:continue as a going concern)|(?:we|the company) (?:were |was |are |is )?in default under|(?:breached|failed to comply with).{0,40}(?:debt|financial|liquidity) covenant|(?:we|the company) (?:do|does|did) not have sufficient liquidity",
        regulatory_order=r"(?:entered into|issued|imposed|terminated|lifted|remains subject to) (?:an? |the |our )?(?:[a-z]+ ){0,4}(?:consent order|cease.and.desist order|enforcement action|supervisory order|order fining)|(?:subject to|under) (?:an? |the )?(?:existing |outstanding |active )?(?:consent order|enforcement action)|(?:required|prohibited) by (?:the |our )?(?:regulator|federal reserve|office of the comptroller|fdic) to (?:suspend|restrict|reduce|raise|maintain).{0,45}(?:dividends|repurchases|capital|distributions)|(?:civil money penalt(?:y|ies)|regulatory fines?) of \$[\d,]|pleaded guilty to (?:a |an |a single )?(?:count|violation)|court.{0,50}(?:imposed|re.impose).{0,25}(?:penalty|fine)",
    ),
}
# A localized hypothetical or negation prevents a general warning from becoming a filed adverse event.
HYPOTHETICAL = re.compile(
    r"(?:\b(?:if|whether) (?:we|the company|our auditor|a regulator) (?:were to|were unable to|would)|\b(?:could|may|might|would) (?:be|have|identify|result in|constitute|lead to)|\b(?:no|not) (?:such |any |a )?(?:material weaknesses?|disagreements?|related party transactions?))",
    re.I,
)
ANCHORS = {"adverse": 0, "mixed": 50, "favorable": 100}
ACTIVE_ADVERSE = "A previously checked adverse finding remains active."


def assess(
    current: list[dict[str, Any]],
    prior: list[dict[str, Any]],
    complete: bool,
    resolved: set[str] | None = None,
    *,
    carried: Sequence[dict[str, Any]] = (),
    incomplete_reason: str = "Required saved filing inventory is incomplete.",
) -> dict[str, Any]:
    """Grade current and carried findings against the dated retirements and search coverage."""

    def key(finding: dict[str, Any]) -> str:
        """Identify a retained finding across saves."""
        return finding.get("fingerprint", finding["id"])

    retired = resolved or set()
    active = {key(f) for f in current} | retired
    missing = [f for f in prior if key(f) not in active]
    retained = {key(f): f for f in [*current, *missing, *carried] if key(f) not in retired}
    adverse = [f for f in retained.values() if f["stance"] == "adverse"]
    stances = {f["stance"] for f in [*current, *adverse]}
    ongoing = bool(carried and adverse)
    if ongoing:
        reason = ACTIVE_ADVERSE
    elif missing:
        reason = "Previously checked findings are missing or revised without dated resolution."
    elif not complete:
        reason = incomplete_reason
    elif not current:
        reason = "No substantiated economic finding."
    else:
        reason = "Worst applicable anchor from the dated findings."
    return {
        "score": min(ANCHORS[s] for s in stances) if complete and stances and (ongoing or not missing) else None,
        "adverse": adverse,
        "conflict": {"adverse", "favorable"} <= stances,
        "reason": reason,
        "retained_findings": list(retained.values()),
        **({"upper_score": 0} if any(f.get("checked_adverse") for f in adverse) else {}),
    }


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _cutoff(company: dict[str, Any]) -> str:
    return min(company["as_of"], company.get("cutoff") or company["as_of"])[:10]


def own_sources(company: dict[str, Any], sources: dict[str, Any], *, annual: bool = False) -> dict[str, Any]:
    """Select company filings dated within the scorecard cutoff."""
    cik = normalize_cik(company.get("cik"))
    return {
        sid: s
        for sid, s in sorted(sources.items())
        if s.get("kind") == "sec"
        and not s.get("rival")
        and not s.get("reader_inventory")
        and cik
        and archive_cik(s.get("url", "")) == cik
        and (not annual or (s.get("period") and s.get("form") == company.get("annual_form", "10-K")))
        and s.get("accession")
        and s["accession"] not in company.get("excluded_accessions", [])
        and "" < s.get("filed", "") <= _cutoff(company)
    }


def latest_fiscal_year(company: dict[str, Any], sources: dict[str, Any], figures: list[dict[str, Any]]) -> str:
    """Use owned annual filings first and verified annual figures as a fallback."""
    periods = (row["period"] for row in own_sources(company, sources, annual=True).values())
    return max(periods, default="") or max(
        (r["period_end"] for r in figures if r["period_type"] == "fiscal_year"), default=""
    )


def _continuation(source: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Locate substantive MD&A and statements after the exhibits index in a saved annual filing."""
    lines = source["content"].splitlines()
    mda, statements = (
        next((i for i, line in enumerate(lines) if re.fullmatch(heading, line.strip(), re.I)), -1)
        for heading in (
            r"management.s discussion and analysis",
            r"report of independent registered public accounting firm",
        )
    )
    return {"7": (mda, statements), "8": (statements, len(lines))} if 0 <= mda < statements else {}


QUARTER_ITEMS = {
    "controls_audit": ("I-1", "I-4"),
    "rights_related": ("I-1", "II-2"),
    "delivery": ("I-2", "II-1", "II-1A", "II-3"),
}
PROXY_REFERENCE = re.compile(
    r"incorporat\w+(?: herein)? by reference.{0,250}proxy|proxy statement.{0,250}incorporat\w+(?: herein)? by reference",
    re.I | re.S,
)
ANNUAL_MEETING = re.compile(r"\bannual meeting of (?:shareowners|shareholders|stockholders)\b", re.I)
PAGE_POINTER = re.compile(r"\bappear(?:s)? on pages \d+\s*[-\u2013\u2014]\s*\d+", re.I)


def _inventory(company: dict[str, Any], sources: dict[str, Any]) -> dict[str, Any]:
    annual = company.get("annual_form", "10-K")
    annuals = sorted({(s["filed"], s["accession"]) for s in sources.values() if s.get("form") == annual})
    if not annuals:
        return {slot: (["latest annual filing"], ["latest annual filing"], {}) for slot in SLOTS}
    day, latest = annuals[-1]
    previous = annuals[-2][1] if len(annuals) > 1 else None
    domestic = annual.startswith("10-K")
    updates: set[str] = set()
    pointers: set[tuple[str, str]] = set()
    bodies: dict[str, dict[str, tuple[int, int]]] = {}
    incorporated = False
    current, filed, proxy = max(
        (
            (p["filed"] >= day and bool(ANNUAL_MEETING.search(p["content"])), p["filed"], p["accession"])
            for p in sources.values()
            if p.get("form") in FORM_PROXY and p["content"].strip()
        ),
        default=(False, "", ""),
    )
    proxy_requirement = "current incorporated proxy" if current else "Proxy filed within 15 months of the cutoff"
    present = {proxy_requirement} if current or filed >= proxy_floor(_cutoff(company)) else set()
    checked: dict[str, dict[str, tuple[tuple[int, int], ...] | None]] = {slot: {} for slot in SLOTS}
    for sid, src in sources.items():
        aid, form = src["accession"], src.get("form", "")
        item = section[1] if (section := re.search(r"_item-([\w-]+)\.txt$", sid)) else ""
        update = src["filed"] >= day and form in UPDATES
        if update:
            updates.add(aid)
        content = src.get("content", "")
        if not content.strip():
            continue
        if item == "15":
            bodies[sid] = _continuation(src)
        if item in ("7", "8") and PAGE_POINTER.search(content) and len(content.split()) < 200:
            pointers.add((aid, item))
        if aid == latest:
            present.add(item if domestic or item else annual)
            incorporated |= item in ("10", "12", "13", "") and bool(PROXY_REFERENCE.search(content))
        if aid == previous and item in ("", "7"):
            present.add("prior annual commitment")
        for slot, (_, sections) in SLOTS.items():
            if sid in bodies and (aid == latest or (aid == previous and slot == "delivery")):
                continue  # Resolve the exhibit after all short item references have been read.
            if aid == latest:
                use = not item or item in sections or (item == "1A" and slot in ("delivery", "controls_audit"))
            elif form in FORM_PROXY:
                use = slot == "rights_related" and aid == proxy and proxy_requirement in present
            elif aid == previous and slot == "delivery":
                use = item in ("", "7")
            else:
                use = update and (
                    not item or not form.startswith("10-Q") or item in QUARTER_ITEMS.get(slot, ("I-1", "I-2", "II-1A"))
                )
            if use:
                checked[slot][sid] = None

    output = {}
    for slot, (_, sections) in SLOTS.items():
        required = list(sections) if domestic else [annual]
        references = {(latest, item) for item in sections}
        if slot == "delivery":
            required.append("prior annual commitment")
            if previous:
                references.add((previous, "7"))
        if slot == "rights_related" and incorporated:
            required.append(proxy_requirement)
        needed = pointers & references
        followed = set()
        for sid, bounds in bodies.items():
            aid = sources[sid]["accession"]
            covered = {(aid, item) for item in bounds} & needed
            if covered or sid in checked[slot]:
                followed.update(covered)
                items = ("7",) if sources[sid]["filed"] < day else sections
                checked[slot][sid] = tuple(span for item, span in bounds.items() if item in items)
        unread = updates - {sources[sid]["accession"] for sid in checked[slot]}
        gaps = [*sorted(set(required) - present), *sorted(unread)]
        gaps.extend(f"Unresolved Item {item} body in {aid}" for aid, item in sorted(needed - followed))
        output[slot] = ([*required, *sorted(updates)], gaps, dict(sorted(checked[slot].items())))
    return output


SENTENCE_BOUNDARY = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+(?=[A-Z])")
ORDER_ID = re.compile(r"\b(?:order|docket|case) (?:no\. ?|number )([a-z0-9]+(?:[-:/][a-z0-9]+)+)", re.I)


def _passages(lines: list[str], first: int, stop: int) -> list[tuple[int, str]]:
    blocks: list[tuple[int, str]] = []
    for i in range(first, stop):
        line = lines[i].strip()
        if (
            blocks
            and len(lines[i - 1].strip()) >= WRAP - 40
            and line
            and re.match(r"[a-z$]", line)
            and "|" not in line
            and "|" not in lines[i - 1]
        ):
            start, previous = blocks[-1]
            blocks[-1] = start, previous + " " + line
        else:
            blocks.append((i + 1, line))
    return blocks


def _excerpt(text: str, start: int, stop: int) -> str:
    # Keep the exact triggering phrase in a quote-sized contiguous excerpt even on very long filing lines.
    before = list(re.finditer(r"\S+", text[:start]))
    after = list(re.finditer(r"\S+", text[stop:]))
    lo = before[max(0, len(before) - 14)].start() if before else 0
    hi = stop + after[min(13, len(after) - 1)].end() if after else len(text)
    return text[lo:hi].strip()


def checklist(company: dict[str, Any], sources: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build the exact inventory used by both research and grading, with all sightings retained."""
    return _checklist(company, own_sources(company, sources))


def _checklist(company: dict[str, Any], filed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    @cache
    def sentences(sid: str, ranges: tuple[tuple[int, int], ...] | None) -> tuple[int, list[tuple[int, str]]]:
        """Return the excluded-heading count and numbered sentences for the requested filing sections."""
        lines = filed[sid]["content"].splitlines()
        spans = ((0, len(lines)),) if ranges is None else ranges
        excluded = 0
        blocks: list[tuple[int, str]] = []
        for start, stop in spans:
            for number, line in _passages(lines, start, stop):
                if re.match(r"^(?:item\s+\d+[a-z]?\b|changes in and disagreements with accountants\b)", line, re.I):
                    excluded += 1
                else:
                    blocks.extend((number, sentence) for sentence in SENTENCE_BOUNDARY.split(line))
        return excluded, blocks

    digests = {sid: _hash(src.get("content", "")) for sid, src in filed.items()}
    output = {}
    for slot, (required, gaps, checked) in _inventory(company, filed).items():
        searches = []
        events: dict[str, dict[str, Any]] = {}
        patterns = [(rule, re.compile(pattern, re.I)) for rule, pattern in TRIGGERS[slot].items()]
        for sid, ranges in checked.items():
            src = filed[sid]
            ref = {"source": sid, "accession": src["accession"], "filed": src["filed"]}
            matches = []
            excluded, blocks = sentences(sid, ranges)
            for line_number, sentence in blocks:
                for rule, pattern in patterns:
                    for match in pattern.finditer(sentence):
                        prefix = sentence[max(0, match.start() - 65) : match.start()]
                        local = re.split(r"[;:]|\b(?:but|however|although)\b", prefix, flags=re.I)[-1]
                        if HYPOTHETICAL.search(local + match[0].split()[0]) or (
                            rule == "material_weakness" and re.search(r"assess\w* the risk that a\s*$", local, re.I)
                        ):
                            excluded += 1
                            continue
                        passage = _excerpt(sentence, *match.span())
                        identifier = _hash(slot, rule, normalize(sentence))
                        sighting = {**ref, "line": line_number, "passage": passage, "trigger": match[0]}
                        matches.append({"id": identifier, "passage": passage})
                        if identifier not in events:
                            # A docket groups a proceeding without merging distinct candidate passages.
                            docket = ORDER_ID.search(sentence) if rule == "regulatory_order" else None
                            identity = _hash(slot, rule, docket[1].lower()) if docket else ""
                            events[identifier] = dict(id=identifier, rule=rule, sightings=[], economic_event=identity)
                        event = events[identifier]
                        if sighting not in event["sightings"]:
                            event["sightings"].append(sighting)
            searches.append(
                {
                    **ref,
                    "sha256": digests[sid],
                    "hit_count": len(matches),
                    "matches": matches,
                    "generic_exclusions": excluded,
                }
            )
        output[slot] = {
            "required_inventory": required,
            "inventory_gaps": gaps,
            "searches": searches,
            "candidates": list(events.values()),
        }
    return output


QUESTION = re.compile(r"scorecard\.([a-z_]+)\.(adverse|mixed|favorable|resolution|screened)")


def _matching_sightings(claim: dict[str, Any], candidate: dict[str, Any]) -> list[dict[str, Any]]:
    passage = normalize(claim["passage"])
    return [
        sighting
        for sighting in candidate["sightings"]
        if claim["source"] == sighting["source"]
        and normalize(sighting["trigger"]) in passage
        and (normalize(sighting["passage"]) in passage or passage in normalize(sighting["passage"]))
    ]


def _matched_candidate(
    claim: dict[str, Any], candidates: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if candidate_id := claim.get("score_candidate"):
        matches = [(c, hits) for c in candidates if (hits := _matching_sightings(claim, c))]
        if len(matches) == 1 and matches[0][0]["id"] == candidate_id:
            return matches[0]
    return {}, []


def eligible_filing(finding: dict[str, Any], company: dict[str, Any]) -> bool:
    """Check that a finding comes from an eligible dated company filing."""
    if (issuer := archive_cik(finding.get("url", ""))) and issuer != str(company["cik"]).lstrip("0"):
        raise RuntimeError("Scorecard evidence belongs to another issuer.")
    try:
        day = date.fromisoformat(finding.get("filed", ""))
    except (ValueError, TypeError):
        return False
    return (
        finding["filed"] == day.isoformat() <= _cutoff(company)
        and bool(finding.get("accession"))
        and finding["accession"] not in company.get("excluded_accessions", [])
    )


def _resolution_target(findings: list[dict[str, Any]], candidate: str, filed: str) -> dict[str, Any] | None:
    earlier = (f for f in findings if f["resolution_id"] == candidate and f["filed"] < filed)
    return max(earlier, key=lambda f: f["filed"], default=None)


def bind_claims(
    items: list[dict[str, Any]],
    company: dict[str, Any],
    sources: dict[str, Any],
    history: dict[str, Any],
) -> None:
    """Attach code-derived evidence to the exact classification the checker will judge."""
    filed = own_sources(company, sources)
    inventory = None
    for claim in items:
        claim.pop("scorecard_binding", None)
        claim.pop("scorecard_verdict", None)
        match = QUESTION.fullmatch(claim.get("question", ""))
        if not match or match[1] not in SLOTS:
            continue
        slot, stance = match.groups()
        sid = claim.get("source")
        if inventory is None:
            inventory = _checklist(company, filed)
        state = inventory[slot]
        eligible = [r["source"] for r in state["searches"]]
        if claim.get("status") == "passage ok" and sid not in eligible:
            reason = "the filing is outside the scorecard slot. Eligible sources: " + ", ".join(eligible)
            claim.update(status="dropped", reason=reason, scorecard_binding={"eligible_sources": eligible})
            continue
        if not (candidate_id := claim.get("score_candidate")) or sid not in filed:
            continue
        if stance == "resolution":
            if target := _resolution_target(
                history.get("adverse", {}).get(slot, []), candidate_id, filed[sid]["filed"]
            ):
                claim["scorecard_binding"] = {"target": target}
            continue
        _, sightings = _matched_candidate(claim, state["candidates"])
        if sightings:
            claim["scorecard_binding"] = {"sightings": sightings}


def verdict_digest(claim: dict[str, Any], source: Mapping[str, Any]) -> str:
    """Hash the claim and source material that a qualitative verdict covers."""
    fields = ("id", "question", "source", "passage", "text", "score_event", "score_candidate", "scorecard_binding")
    evidence = {
        "claim": {key: claim.get(key) for key in fields},
        "filing": {key: source.get(key) for key in ("url", "accession", "filed")},
        "source_sha256": _hash(source["content"]),
    }
    return _hash(json.dumps(evidence, sort_keys=True))


def _checked_source(claim: dict[str, Any], filed: dict[str, Any]) -> dict[str, Any] | None:
    source = filed.get(claim.get("source", ""))
    if not source or claim.get("status") != "kept" or claim.get("incompatible"):
        return None
    passage = " ".join((claim.get("passage") or "").split())
    return source if passage and passage in " ".join(source["content"].split()) else None


def _filed_finding(claim: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    record = {key: claim[key] for key in ("id", "source", "passage")}
    return dict(record, accession=source["accession"], filed=source["filed"], reason=claim["text"])


def fingerprint_feature(record: dict[str, Any]) -> dict[str, Any]:
    """Add a stable identity to a financial finding without replacing a saved identity."""
    record.setdefault("fingerprint", _hash(json.dumps(record, sort_keys=True)))
    return record


DELIVERY_MEASURES = {label: key for key, title in METRICS.items() for label in (title.lower(), key.replace("_", " "))}
DELIVERY_MEASURES["capex"] = "capital_expenditures"
MEASURE = "(?P<metric>" + "|".join(map(re.escape, sorted(DELIVERY_MEASURES, key=len, reverse=True))) + ")"
PLAN = re.compile(
    rf"\b{MEASURE}(?:,? and it is our (?:current intention|plan) to spend| (?:is|are) expected to be) "
    r"\$(?P<low>[\d,.]+)(?: to \$(?P<high>[\d,.]+))? (?:in|during) fiscal (?P<year>20\d{2})",
    re.I,
)
OUTCOME = re.compile(rf"\bin (?:fiscal )?(?P<year>20\d{{2}}),? we spent \$(?P<low>[\d,.]+) on {MEASURE}\b", re.I)
ANNUAL_AMOUNT = re.compile(
    rf"\b{MEASURE} (?:was|were) \$(?P<low>[\d,.]+) (?:in|during) fiscal (?P<year>20\d{{2}})", re.I
)
FILED_SCALE = re.compile(r"\(amounts in (thousands|millions|billions)\b", re.I)


def _paired_delivery(claims: list[dict[str, Any]], filed: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Compute delivery of an explicit filed annual target independently of claim tags."""
    plans: dict[tuple[str, str, str], dict[Any, Any]] = {}
    outcomes: dict[tuple[str, str, str], dict[Any, Any]] = {}
    for claim in sorted(claims, key=lambda row: row["id"]):
        if not claim.get("check_reason") or claim.get("checker") in (None, "", "none"):
            continue
        if not (source := _checked_source(claim, filed)) or source.get("form") != "10-K":
            continue
        if claim.get("question", "").startswith("scorecard.") and claim.get("scorecard_verdict") != verdict_digest(
            claim, source
        ):
            continue
        passage = " ".join(claim["passage"].split())
        above = " ".join(source["content"].split()).partition(passage)[0]
        scales = set(FILED_SCALE.findall(above.lower()))
        if len(scales) != 1:
            continue
        statement = claim.get("text", "").lower()
        amounts = {parse_number(n) for n in re.findall(r"(?:\$|[–—-]\s*\$?)\s*([\d,.]+)", statement)}
        named = {DELIVERY_MEASURES[m["metric"]] for m in re.finditer(rf"\b{MEASURE}\b", statement)}
        for pattern, records in ((PLAN, plans), (OUTCOME, outcomes), (ANNUAL_AMOUNT, outcomes)):
            for match in pattern.finditer(passage):
                year, metric = match["year"], DELIVERY_MEASURES[match["metric"].lower()]
                bounds = (match["low"], match["high"] or match["low"]) if pattern is PLAN else (match["low"],)
                values = tuple(map(parse_number, bounds))
                if metric in named and re.search(rf"\b(?:fy\s*)?{year}\b", statement) and set(values) <= amounts:
                    receipts = records.setdefault((year, next(iter(scales)), metric), {})
                    prior = receipts.setdefault(values, (claim, source))
                    pick = min if pattern is PLAN else max
                    receipts[values] = pick(prior, (claim, source), key=lambda pair: pair[1]["filed"])
    for (year, scale, metric), targets in plans.items():
        results = outcomes.get((year, scale, metric), {})
        if len(targets) != 1 or len(results) != 1:
            continue
        (((low, high), (plan_claim, plan_filing)),) = targets.items()
        (((value,), (outcome, outcome_filing)),) = results.items()
        if None in (low, high, value) or not low <= value <= high or plan_filing["filed"] >= outcome_filing["filed"]:
            continue
        yield {
            **outcome,
            "question": "scorecard.delivery.favorable",
            "score_event": plan_claim.get("score_event") or _hash(" ".join(plan_claim["passage"].lower().split())),
            "text": f"FY{year} {METRICS[metric].lower()} of ${value:,g} {scale[:-1]} was within the filed ${low:,g}–${high:,g} {scale[:-1]} plan.",
            "scorecard_binding": {"pair": [plan_claim["id"], outcome["id"]]},
        }


def _classify_claims(
    company: dict[str, Any],
    claims: list[dict[str, Any]],
    filed: dict[str, Any],
    inventory: dict[str, dict[str, Any]],
    previous_slots: dict[str, Any],
    history: dict[str, Any] | None,
) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    assigned: dict[str, str] = {}
    blocked: set[str] = set()
    carried_by_slot = (history or {}).get("adverse", {})
    for slot in SLOTS:
        inventory[slot]["candidate_dispositions"] = {e["id"]: [] for e in inventory[slot]["candidates"]}
        old = previous_slots.get(slot, {}).get("retained_findings", [])
        for finding in [*old, *carried_by_slot.get(slot, [])]:
            if event := finding.get("event"):
                assigned.setdefault(event, slot)
    candidates: dict[str, list[dict[str, Any]]] = {slot: [] for slot in SLOTS}
    delivery_sources = {r["source"]: filed[r["source"]] for r in inventory["delivery"]["searches"]}
    for claim in sorted([*claims, *_paired_delivery(claims, delivery_sources)], key=lambda c: c["id"]):
        match = QUESTION.fullmatch(claim.get("question", ""))
        if not match or match[1] not in SLOTS or not (source := _checked_source(claim, filed)):
            continue
        slot, stance = match.groups()
        passage, reason = claim["passage"].strip(), claim.get("text", "").strip()
        if not reason:
            continue
        candidate_id = claim.get("score_candidate", "")
        candidate, sightings = _matched_candidate(claim, inventory[slot]["candidates"])
        passage_id = _hash(" ".join(passage.lower().split()))
        # The event key identifies the same economic event across claims and accessions.
        event = candidate.get("economic_event") or claim.get("score_event", "").strip().lower() or passage_id
        binding = claim.get("scorecard_binding") or {}
        has_verdict = (
            claim.get("checker") not in (None, "", "none")
            and bool(claim.get("check_reason"))
            and claim.get("scorecard_verdict") == verdict_digest(claim, source)
        )
        checked = bool(sightings) and has_verdict and binding.get("sightings") == sightings
        if sightings and stance != "resolution" and (checked or (history is None and stance != "screened")):
            inventory[slot]["candidate_dispositions"][candidate_id].append(claim["id"])
        if stance not in ("screened", "resolution"):
            for identity in (event, passage_id):
                other = assigned.setdefault(identity, slot)
                if other != slot:
                    blocked.update((slot, other))
        candidates[slot].append(
            {
                **_filed_finding(claim, source),
                "stance": stance,
                "passage": passage,
                "reason": reason,
                "event": event,
                "candidate": candidate_id,
                "fingerprint": _hash(source["accession"], passage, reason, stance, event, *binding.get("pair", [])),
                "resolution_id": candidate_id if sightings else _hash(slot, normalize(passage)),
                "url": source["url"],
                "source_sha256": _hash(source["content"]),
                "checker": claim.get("checker"),
                "check_reason": claim.get("check_reason"),
                "verdict_digest": claim.get("scorecard_verdict"),
                "checked_adverse": stance == "adverse"
                and has_verdict
                and eligible_filing(source, company)
                and (not candidate_id or checked),
                "checked_disposition": checked,
                "resolution_target": binding.get("target")
                if has_verdict and eligible_filing(source, company)
                else None,
                **({"inputs": binding["pair"]} if binding.get("pair") else {}),
            }
        )
    return candidates, blocked


def retirement_dates(prior: dict[str, str], resolutions: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Keep the latest checked resolution date for each target."""
    dates = prior.copy()
    for r in resolutions:
        key = r["candidate"]
        dates[key] = max(r["filed"], dates.get(key, ""))
    return dates


def _assess_slot(
    slot: str,
    state: dict[str, Any],
    candidates: list[dict[str, Any]],
    filed: dict[str, Any],
    old: dict[str, Any],
    blocked: bool,
    history: dict[str, Any] | None,
) -> QualitativeSlot:
    gaps = list(state["inventory_gaps"])
    carried = (history or {}).get("adverse", {}).get(slot, [])
    checked = {r["source"]: r["sha256"] for r in state["searches"]}
    old_sources = old.get("inventory_history", {})
    for sid, digest in old_sources.items():
        actual = checked.get(sid) or (_hash(filed[sid]["content"]) if sid in filed else None)
        if actual != digest:
            gaps.append(f"Previously checked source missing or changed: {sid}")
    classified = [f for f in candidates if f["source"] in checked]
    unresolved = [key for key, claims in state["candidate_dispositions"].items() if not claims]
    findings = {f["fingerprint"]: f for f in classified if f["stance"] not in ("resolution", "screened")}
    prior = old.get("retained_findings", [])
    resolutions = [
        r
        for r in classified
        if r["stance"] == "resolution"
        and r["resolution_target"]
        and r["resolution_target"] == _resolution_target(carried, r["candidate"], r["filed"])
    ]
    retired = retirement_dates((history or {}).get("retired", {}).get(slot, {}), resolutions)
    resolved = {
        f["fingerprint"]
        for f in [*prior, *carried, *findings.values()]
        if f["stance"] == "adverse" and f["filed"] < retired.get(f.get("resolution_id"), "")
    }
    if blocked:
        # One economic event cannot supply credit or a penalty in more than one score slot.
        gaps.append("The same economic evidence was classified in more than one slot.")
    if slot == "delivery":
        findings = {
            k: f
            for k, f in findings.items()
            if f["stance"] == "adverse"
            or f.get("inputs")
            or any(p["event"] == f["event"] and p["filed"] < f["filed"] for p in classified)
        }
    current = [f for k, f in findings.items() if k not in resolved]
    reason = (
        "Required saved filing inventory is incomplete."
        if gaps
        else "One or more adverse checklist candidates remain unclassified."
    )
    result = assess(current, prior, not gaps and not unresolved, resolved, carried=carried, incomplete_reason=reason)
    event_groups: dict[str, list[str]] = {}
    for f in result["retained_findings"]:
        group = event_groups.setdefault(f["event"], [])
        if f["id"] not in group:
            group.append(f["id"])
    output = {
        "id": slot,
        **result,
        "weight": 5,
        "anchors": ANCHORS,
        **state,
        "checklist_version": 2,
        "search_pattern": "|".join(TRIGGERS[slot].values()),
        "trigger_rules": list(TRIGGERS[slot]),
        "event_groups": event_groups,
        "inventory_history": checked | old_sources,
        "inventory_gaps": gaps,
        "unresolved_hits": unresolved,
        "findings": current,
        "dispositions": [f for f in classified if f["stance"] in ("screened", "resolution")],
        "resolved_findings": sorted(resolved),
        "checked_resolutions": resolutions,
        "checked_adverse": [f for f in findings.values() if f["checked_adverse"]],
    }
    return cast(QualitativeSlot, output)


def qualitative(
    company: dict[str, Any],
    sources: dict[str, Any],
    claims: list[dict[str, Any]],
    previous: Mapping[str, Any],
    history: dict[str, Any] | None = None,
) -> dict[str, QualitativeSlot]:
    """Grade each qualitative slot from filed evidence, checked claims and prior findings."""
    filed = own_sources(company, sources)
    inventory = _checklist(company, filed)
    previous_slots = {s["id"]: s for f in previous.get("factors", []) for s in f.get("slots", [])}
    candidates, blocked = _classify_claims(company, claims, filed, inventory, previous_slots, history)
    slots = {}
    for slot, state in inventory.items():
        slots[slot] = _assess_slot(
            slot, state, candidates[slot], filed, previous_slots.get(slot, {}), slot in blocked, history
        )
    return slots


FACTOR_FEATURES = {
    "growth": ("acquisition",),
    "cash_generation": ("working_capital", "tax"),
    "credit_quality": ("reserve_release",),
    "balance_sheet": ("capital_needs", "capital_loss", "capital_stress"),
    "capital_allocation": ("recurring_fcf", "split"),
}


def checked_features(
    company: dict[str, Any],
    sources: dict[str, Any],
    claims: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Bind score modifiers to checked issuer passages available at the cutoff."""
    filed = own_sources(company, sources)
    out: dict[str, list[dict[str, Any]]] = {}
    allowed = {kind for kinds in FACTOR_FEATURES.values() for kind in kinds}
    for claim in claims:
        kind = claim.get("question", "").removeprefix("scorecard.feature.")
        if kind in allowed and (source := _checked_source(claim, filed)):
            out.setdefault(kind, []).append(fingerprint_feature(_filed_finding(claim, source)))
    return out
