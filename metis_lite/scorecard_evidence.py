"""Adverse filing searches and dated, checked qualitative findings from filings and the web."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any, cast

from .figures import METRICS, excluded_accessions
from .figures import cik as normalize_cik
from .filing_types import archive_cik
from .reference_data import SCORECARD_RUBRIC
from .scorecard_types import QualitativeSlot
from .text import WRAP, normalize, normalized_source, parse_number, passage_found

_FACTORS = json.loads(Path(__file__).with_name("qualitative_factors.json").read_bytes())
SLOTS = {key: row["family"] for key, row in _FACTORS.items()}
_BUSINESS_SCOPE = (
    " For a finding about just one business, name it and cite evidence that it accounts for at least 10% of"
    " company revenue or operating profit. Exclude moves below 1% in a single quarter."
)
GUIDES = {
    key: row["evidence"]
    + (_BUSINESS_SCOPE if row["family"] == "moat" else "")
    + " Give at least two findings covering the strongest evidence for and against."
    for key, row in _FACTORS.items()
}


# Each trigger combines an exposure with an observed event or an active structural restriction.
# No broad one-word triggers (e.g. target, auditor, price, distribution, default).
TRIGGERS: dict[str, dict[str, str]] = {key: row["triggers"] for key, row in _FACTORS.items()}
# A localized hypothetical or negation prevents a general warning from becoming a filed adverse event.
HYPOTHETICAL = re.compile(
    r"(?:\b(?:if|whether) (?:we|the company|our auditor|a regulator) (?:were to|were unable to|would)|\b(?:could|may|might|would) (?:be|have|identify|result in|constitute|lead to)|\b(?:no|not)(?: identified)? (?:such |any |a )?(?:material weakness(?:es)?|disagreements?|related party transactions?)|\b(?:do|does|did) not (?:depend|rely))",
    re.I,
)
ANCHORS = {"adverse": 0, "mixed": 50, "favorable": 100}
ACTIVE_ADVERSE = "A previously checked adverse finding remains active."
WORST_ANCHOR = "Worst applicable anchor from the dated findings."
CONFLICT = "Checked findings read the same event both ways, so the slot takes the adverse reading."
BALANCE = "Average of the checked findings' anchors, each event counted once at its lowest reading."
TOO_FEW = "Fewer than two checked findings, so one item cannot decide this area."


def assess(
    current: list[dict[str, Any]],
    prior: list[dict[str, Any]],
    incomplete: str,
    resolved: set[str] | None = None,
    *,
    carried: Sequence[dict[str, Any]] = (),
    balance: bool = False,
) -> dict[str, Any]:
    """Grade current and carried findings against the dated retirements and search coverage.

    ``incomplete`` says why the search or its review is incomplete, and is empty when it is complete. A ``balance``
    area (moat) averages two or more of this report's checked events; otherwise the worst finding decides, so a
    material weakness or a regulator's order dominates, as does an adverse finding carried from an earlier report.
    Carried findings are all adverse, so counting them in a balance would sink a moat area a little more each run.
    """

    def key(finding: dict[str, Any]) -> str:
        """Identify a retained finding across saves."""
        return finding.get("fingerprint", finding["id"])

    retired = resolved or set()
    active = {key(f) for f in current} | retired
    missing = [f for f in prior if key(f) not in active]
    retained = {key(f): f for f in [*current, *missing, *(() if balance else carried)] if key(f) not in retired}
    adverse = [f for f in retained.values() if f["stance"] == "adverse"]
    # Opposite readings of one economic event conflict; each event counts once, at its lowest reading.
    events = {s: {f.get("event", key(f)) for f in [*current, *adverse] if f["stance"] == s} for s in ANCHORS}
    readings: dict[str, int] = {}
    for f in [*current, *adverse]:
        event = f.get("event", key(f))
        readings[event] = min(ANCHORS[f["stance"]], readings.get(event, 100))
    missing_reason = "Previously checked findings are missing or revised without dated resolution."
    conflict = bool(events["adverse"] & events["favorable"])
    if conflict and not balance:
        reason = CONFLICT
    elif adverse and not balance and any(key(f) in retained for f in carried):
        reason = ACTIVE_ADVERSE
    elif balance:  # a withdrawn adverse finding still counts; other missing or unreviewed evidence could move it
        withdrawn = any(f["stance"] != "adverse" for f in missing)
        reason = missing_reason if withdrawn else incomplete or (BALANCE if len(readings) >= 2 else TOO_FEW)
    # An adverse finding is the lowest anchor, so missing or unreviewed evidence cannot lower the slot further.
    elif adverse:
        reason = WORST_ANCHOR
    elif missing:
        reason = missing_reason
    elif incomplete:
        reason = incomplete
    elif not current:
        reason = "No substantiated economic finding."
    else:
        reason = WORST_ANCHOR
    score = sum(readings.values()) / len(readings) if reason == BALANCE else None
    return {
        "score": min(readings.values()) if reason in (CONFLICT, ACTIVE_ADVERSE, WORST_ANCHOR) else score,
        "adverse": adverse,
        "conflict": conflict,
        "reason": reason,
        "retained_findings": list(retained.values()),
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
        and s["accession"].replace("-", "") not in excluded_accessions(company)
        and "" < s.get("filed", "") <= _cutoff(company)
    }


def evidence_sources(company: dict[str, Any], sources: dict[str, Any]) -> dict[str, Any]:
    """Add web pages that name their publisher and carry a publication date within the cutoff to own filings."""
    web = {}
    for sid, s in sources.items():
        try:
            day = date.fromisoformat(s.get("published") or "").isoformat()
        except ValueError:
            continue
        if s.get("kind") == "web" and s.get("host") and day == s["published"] <= _cutoff(company):
            web[sid] = s
    return own_sources(company, sources) | web


def latest_fiscal_year(company: dict[str, Any], sources: dict[str, Any], figures: list[dict[str, Any]]) -> str:
    """Use owned annual filings first and verified annual figures as a fallback."""
    periods = (row["period"] for row in own_sources(company, sources, annual=True).values())
    return max(periods, default="") or max(
        (r["period_end"] for r in figures if r["period_type"] == "fiscal_year"), default=""
    )


def _scanned(company: dict[str, Any], filed: dict[str, Any]) -> dict[str, Any]:
    """Search the latest annual report and every filing after it, in full."""
    annual = company.get("annual_form", "10-K")
    day = max((s["filed"] for s in filed.values() if s.get("form") == annual), default="")
    return {sid: s for sid, s in filed.items() if s["filed"] >= day}


SENTENCE_BOUNDARY = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+(?=[A-Z])")
ORDER_ID = re.compile(r"\b(?:order|docket|case) (?:no\. ?|number )([a-z0-9]+(?:[-:/][a-z0-9]+)+)", re.I)


def _passages(lines: list[str]) -> list[tuple[int, str]]:
    blocks: list[tuple[int, str]] = []
    for i, raw in enumerate(lines):
        line = raw.strip()
        if (
            blocks
            and len(lines[i - 1].strip()) >= WRAP - 40
            and line
            # A wrapped line continues unless the line before ended a sentence: "Inc." can still be mid-sentence.
            and (re.match(r"[a-z$]", line) or not re.search(r"[.!?:]$", lines[i - 1].strip()))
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
    """Build the adverse filing search used by both research and grading, with all sightings retained."""
    return _checklist(company, own_sources(company, sources))


def _checklist(company: dict[str, Any], filed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    @cache
    def sentences(sid: str) -> tuple[int, list[tuple[int, str]]]:
        """Return the excluded-heading count and numbered sentences of a saved filing."""
        excluded = 0
        blocks: list[tuple[int, str]] = []
        for number, line in _passages(filed[sid]["content"].splitlines()):
            if re.match(r"^(?:item\s+\d+[a-z]?\b|changes in and disagreements with accountants\b)", line, re.I):
                excluded += 1
            else:
                blocks.extend((number, sentence) for sentence in SENTENCE_BOUNDARY.split(line))
        return excluded, blocks

    scanned = _scanned(company, filed)
    output = {}
    for slot in SLOTS:
        searches = []
        events: dict[str, dict[str, Any]] = {}
        patterns = [(rule, re.compile(pattern, re.I)) for rule, pattern in TRIGGERS[slot].items()]
        for sid, src in sorted(scanned.items()):
            if not src.get("content", "").strip():
                continue
            ref = {"source": sid, "accession": src["accession"], "filed": src["filed"]}
            matches = []
            excluded, blocks = sentences(sid)
            for line_number, sentence in blocks:
                for rule, pattern in patterns:
                    for match in pattern.finditer(sentence):
                        prefix = sentence[max(0, match.start() - 65) : match.start()]
                        local = re.split(r"[;:]|\b(?:but|however|although)\b", prefix, flags=re.I)[-1]
                        if HYPOTHETICAL.search(local + match[0]) or (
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
            digest = _hash(src["content"])
            searches.append(
                {**ref, "sha256": digest, "hit_count": len(matches), "matches": matches, "generic_exclusions": excluded}
            )
        output[slot] = {"searches": searches, "candidates": list(events.values())}
    return output


QUESTION = re.compile(r"scorecard\.([a-z_]+)\.(adverse|mixed|favorable|resolution|screened)")
INELIGIBLE = "the source is neither this company's filing nor a web page with a named publisher and a publication date by the cutoff"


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
    if (issuer := archive_cik(finding.get("url", ""))) and issuer != normalize_cik(company["cik"]):
        raise RuntimeError("Scorecard evidence belongs to another issuer.")
    try:
        day = date.fromisoformat(finding.get("filed", ""))
    except (ValueError, TypeError):
        return False
    return (
        finding["filed"] == day.isoformat() <= _cutoff(company)
        and bool(finding.get("accession"))
        and finding["accession"].replace("-", "") not in excluded_accessions(company)
    )


def confirms_end(finding: dict[str, Any], company: dict[str, Any]) -> bool:
    """Accept a company filing, or a U.S. government page dated by the cutoff, as proof that a matter ended."""
    return bool(finding.get("official")) and finding["filed"] <= _cutoff(company) or eligible_filing(finding, company)


def _ends(r: dict[str, Any], target: dict[str, Any] | None, carried: list[Any], findings: list[Any]) -> bool:
    """Check that a finding the resolution was judged against is still on record and older than the resolution."""
    if not target or r["stance"] != "resolution":
        return False
    known = [*carried, *(f for f in findings if f["stance"] == "adverse")]
    return any(
        t["filed"] < r["filed"] and any(t == {key: f.get(key) for key in t} for f in known)
        for t in (target, *r.get("also", []))
    )


def bind_claims(
    items: list[dict[str, Any]], company: dict[str, Any], sources: dict[str, Any], history: dict[str, Any]
) -> None:
    """Attach code-derived evidence to the exact classification the checker will judge."""
    filed, eligible = own_sources(company, sources), evidence_sources(company, sources)
    inventory: dict[str, dict[str, Any]] = {}
    opened: dict[tuple[str, str], list[dict[str, Any]]] = {}  # this report's filed weaknesses, by event and by ID
    endings = []
    for claim in items:
        claim.pop("scorecard_binding", None)
        claim.pop("scorecard_verdict", None)
        match = QUESTION.fullmatch(claim.get("question", ""))
        if not match or match[1] not in SLOTS:
            continue
        slot, stance = match.groups()
        sid = claim.get("source")
        waiting = "quotation limit" in claim.get("reason", "")  # the checker can still free words for it
        if sid not in eligible and (waiting or claim.get("status") == "passage ok"):
            claim.update(status="dropped", reason=INELIGIBLE)
            continue
        event = claim.get("score_event", "").strip().lower()
        if stance == "resolution" and sid in eligible:
            endings.append((claim, slot, event))
        if stance == "resolution" or sid not in filed:
            continue
        sightings: list[dict[str, Any]] = []
        if claim.get("score_candidate"):
            inventory = inventory or _checklist(company, filed)
            _, sightings = _matched_candidate(claim, inventory[slot]["candidates"])
        if sightings:
            claim["scorecard_binding"] = {"sightings": sightings}
        if stance == "adverse" and claim.get("status") != "dropped":
            finding = _open_finding(claim, filed[sid], slot, sightings)
            for key in {event, finding["resolution_id"]} - {""}:
                opened.setdefault((slot, key), []).append(finding)
    for claim, slot, event in endings:
        source, candidate_id = eligible[claim["source"]], claim.get("score_candidate", "")
        day = source.get("filed") or source["published"]
        named = [f for f in history.get("adverse", {}).get(slot, []) if f["resolution_id"] == candidate_id]
        keys = dict.fromkeys([candidate_id, event, *(f.get("event", "") for f in named)])
        matter = [f for f in [*named, *(f for key in keys for f in opened.get((slot, key), []))] if f["filed"] < day]
        inventory = inventory or _checklist(company, filed)
        last = {c["id"]: max(s["filed"] for s in c["sightings"]) for c in inventory[slot]["candidates"]}
        if any(last.get(f["resolution_id"], "") > day for f in matter):
            continue  # a filing after the end still states the weakness, whether or not the agent quoted it
        # An end counts only against the statements of the matter that the checker is shown with it, newest first.
        unique = {(f["id"], f["filed"]): f for f in matter}.values()
        if ordered := sorted(unique, key=lambda f: f["filed"], reverse=True):
            claim["scorecard_binding"] = {"target": ordered[0]} | ({"also": ordered[1:]} if ordered[1:] else {})


def verdict_digest(claim: dict[str, Any], source: Mapping[str, Any], *, legacy_sec: bool = False) -> str:
    """Hash the claim and source material that a qualitative verdict covers."""
    fields = ("id", "question", "source", "passage", "text", "score_event", "score_candidate", "scorecard_binding")
    dates = ("url", "accession", "filed") + (() if legacy_sec else ("published",))
    evidence = {
        "claim": {key: claim.get(key) for key in fields},
        "filing": {key: source.get(key) for key in dates},
        "source_sha256": _hash(source["content"]),
    }
    return _hash(json.dumps(evidence, sort_keys=True))


def _checked_source(claim: dict[str, Any], filed: dict[str, Any]) -> dict[str, Any] | None:
    source = filed.get(claim.get("source", ""))
    if not source or claim.get("status") != "kept" or claim.get("incompatible"):
        return None
    if not claim.get("check_reason") or claim.get("checker") in (None, "", "none"):
        return None
    verdict = claim.get("scorecard_verdict")
    # Older SEC verdicts bound the filing date before web research added a publication date.
    legacy = source.get("kind") == "sec" and "published" not in source
    if (claim.get("question", "").startswith("scorecard.") and verdict != verdict_digest(claim, source)
            and not (legacy and verdict == verdict_digest(claim, source, legacy_sec=True))):  # fmt: skip
        return None
    return source if passage_found(claim.get("passage") or "", source["content"]) else None


def _filed_finding(claim: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    record = {key: claim[key] for key in ("id", "source", "passage")}
    filed = source.get("filed") or source["published"]
    return dict(record, accession=source.get("accession", ""), filed=filed, reason=claim["text"])


def _open_finding(claim: dict[str, Any], source: dict[str, Any], slot: str, sightings: list[Any]) -> dict[str, Any]:
    """Identify a finding by its filing candidate, or by its passage, so that later evidence can end it."""
    finding = _filed_finding(claim, source)
    passage, reason = finding["passage"].strip(), finding["reason"].strip()
    identity = claim["score_candidate"] if sightings else _hash(slot, normalize(passage))
    return {**finding, "passage": passage, "reason": reason, "url": source["url"], "resolution_id": identity}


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


def _paired_delivery(reviewed: list[dict[str, Any]], filed: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Compare a checked annual target and actual independently of claim tags."""
    plans: dict[tuple[str, str, str], dict[Any, Any]] = {}
    outcomes: dict[tuple[str, str, str], dict[Any, Any]] = {}
    for claim in sorted(reviewed, key=lambda row: row["id"]):
        source = filed[claim["source"]]
        if source.get("form") != "10-K":
            continue
        passage = " ".join(claim["passage"].split())
        above = normalized_source(source["content"]).partition(normalize(passage))[0]
        scales = set(FILED_SCALE.findall(above))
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
            "text": f"FY{year} {METRICS[metric].lower()} of ${value:,.15g} {scale[:-1]} was within the filed ${low:,.15g}–${high:,.15g} {scale[:-1]} plan.",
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
    passages: dict[str, str] = {}
    reviewed = [c for c in claims if _checked_source(c, filed)]
    for claim in sorted([*reviewed, *_paired_delivery(reviewed, filed)], key=lambda c: c["id"]):
        match = QUESTION.fullmatch(claim.get("question", ""))
        if not match or match[1] not in SLOTS:
            continue
        source = filed[claim["source"]]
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
        checked = bool(sightings) and binding.get("sightings") == sightings
        if checked and stance != "resolution":
            inventory[slot]["candidate_dispositions"][candidate_id].append(claim["id"])
        if stance not in ("screened", "resolution"):
            for identity in (event, passage_id):
                other = assigned.setdefault(identity, slot)
                if other != slot:
                    blocked.update((slot, other))
            event = passages.setdefault(passage_id, event)
        verified, target = eligible_filing(source, company), binding.get("target")
        official = source.get("host", "").endswith(".gov") and not archive_cik(source["url"])
        ended = target if verified or official else None
        candidates[slot].append(
            {
                **_open_finding(claim, source, slot, sightings),
                "stance": stance,
                "event": event,
                "candidate": target["resolution_id"] if target else candidate_id,
                "fingerprint": _hash(
                    source.get("accession") or source["url"], passage, reason, stance, event, *binding.get("pair", [])
                ),
                "source_sha256": _hash(source["content"]),
                "checker": claim.get("checker"),
                "check_reason": claim.get("check_reason"),
                "verdict_digest": claim.get("scorecard_verdict"),
                "checked_adverse": stance == "adverse" and verified and (not candidate_id or checked),
                "checked_disposition": checked,
                "resolution_target": ended,
                **({"official": True} if official and target else {}),
                **({"also": binding["also"]} if binding.get("also") else {}),
                **({"reported_end": target} if target and not ended else {}),
                **({"inputs": binding["pair"]} if binding.get("pair") else {}),
            }
        )
    return candidates, blocked


def retirement_dates(prior: dict[str, str], resolutions: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Keep the latest checked resolution date for each target."""
    dates = prior.copy()
    for r in resolutions:
        for key in (r["candidate"], *(f["resolution_id"] for f in r.get("also", []))):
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
    gaps: list[str] = []
    carried = (history or {}).get("adverse", {}).get(slot, [])
    checked = {r["source"]: r["sha256"] for r in state["searches"]}
    old_sources = old.get("inventory_history", {})
    for sid, digest in old_sources.items():
        actual = checked.get(sid) or (_hash(filed[sid]["content"]) if sid in filed else None)
        if actual != digest:
            gaps.append(f"Previously checked source missing or changed: {sid}")
    unresolved = [key for key, claims in state["candidate_dispositions"].items() if not claims]
    findings = {f["fingerprint"]: f for f in candidates if f["stance"] not in ("resolution", "screened")}
    prior = old.get("retained_findings", [])
    own = list(findings.values())
    resolutions = [r for r in candidates if _ends(r, r["resolution_target"], carried, own)]
    reported = [r for r in candidates if _ends(r, r.get("reported_end"), carried, own)]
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
            or any(p["event"] == f["event"] and p["filed"] < f["filed"] for p in candidates)
        }
    current = [f for k, f in findings.items() if k not in resolved]
    incomplete = ""
    if gaps:
        incomplete = "Previously checked findings or sources changed, or one event was classified in two slots."
    elif unresolved:
        incomplete = "One or more adverse checklist candidates remain unclassified."
    result = assess(current, prior, incomplete, resolved, carried=carried, balance=SLOTS[slot] == "moat")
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
        "checklist_version": 3,
        "search_pattern": "|".join(TRIGGERS[slot].values()),
        "trigger_rules": list(TRIGGERS[slot]),
        "event_groups": event_groups,
        "inventory_history": checked | old_sources,
        "inventory_gaps": gaps,
        "unresolved_hits": unresolved,
        "findings": current,
        "dispositions": [f for f in candidates if f["stance"] in ("screened", "resolution")],
        "resolved_findings": sorted(resolved),
        "checked_resolutions": resolutions,
        **({"reported_ends": reported} if reported else {}),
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
    """Grade each qualitative slot from checked filing and web findings, the filing search and prior findings."""
    filed = evidence_sources(company, sources)
    inventory = checklist(company, sources)
    previous_slots = {s["id"]: s for f in previous.get("factors", []) for s in f.get("slots", [])}
    candidates, blocked = _classify_claims(company, claims, filed, inventory, previous_slots, history)
    return {
        slot: _assess_slot(slot, state, candidates[slot], filed, previous_slots.get(slot, {}), slot in blocked, history)
        for slot, state in inventory.items()
    }


FACTOR_FEATURES: dict[str, list[str]] = SCORECARD_RUBRIC["factor_features"]


def checked_features(
    company: dict[str, Any], sources: dict[str, Any], claims: list[dict[str, Any]]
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
