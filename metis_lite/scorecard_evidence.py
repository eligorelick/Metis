"""Adverse filing searches and dated, checked qualitative findings from filings and the web."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, cast

from .figures import METRICS, Row, excluded_accessions
from .figures import cik as normalize_cik
from .filing_types import archive_accession, archive_cik
from .reference_data import REPORT_LABELS, SCORECARD_RUBRIC
from .scorecard_types import QualitativeSlot
from .text import WRAP, normalize, normalized_source, parse_number, passage_found

_FACTORS = json.loads(Path(__file__).with_name("qualitative_factors.json").read_bytes())
SLOTS = {key: row["family"] for key, row in _FACTORS.items()}
GUIDES = {key: row["evidence"] + SCORECARD_RUBRIC["finding_rules"][row["family"]] for key, row in _FACTORS.items()}


# Each trigger combines an exposure with an observed event or an active structural restriction.
# No broad one-word triggers (e.g. target, auditor, price, distribution, default).
TRIGGERS: dict[str, dict[str, str]] = {key: row["triggers"] for key, row in _FACTORS.items()}
# A localized hypothetical or negation prevents a general warning from becoming a filed adverse event.
HYPOTHETICAL = re.compile(SCORECARD_RUBRIC["hypothetical_pattern"], re.I)
ANCHORS = {"adverse": 0, "mixed": 50, "favorable": 100}
ACTIVE_ADVERSE = "A previously checked adverse finding remains active."
WORST_ANCHOR = "Worst applicable anchor from the dated findings."
CONFLICT = "Checked findings read the same event both ways, so the slot takes the adverse reading."
BALANCE = "Average of the checked findings' anchors, each event counted once at its lowest reading."
TOO_FEW = "Fewer than two checked findings, so one item cannot decide this area."


def assess(
    current: list[Row],
    prior: list[Row],
    incomplete: str,
    resolved: set[str] | None = None,
    *,
    carried: Sequence[Row] = (),
    balance: bool = False,
) -> Row:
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
    events: dict[str, set[str]] = {}
    for f in [*current, *adverse]:
        events.setdefault(f.get("event", key(f)), set()).add(f["stance"])
    readings = [min(ANCHORS[stance] for stance in stances) for stances in events.values()]
    missing_reason = "Previously checked findings are missing or revised without dated resolution."
    conflict = any({"adverse", "favorable"} <= stances for stances in events.values())
    if balance:  # a withdrawn adverse finding still counts; other missing or unreviewed evidence could move it
        withdrawn = any(f["stance"] != "adverse" for f in missing)
        reason = missing_reason if withdrawn else incomplete or (BALANCE if len(readings) >= 2 else TOO_FEW)
    elif conflict:
        reason = CONFLICT
    elif adverse and any(key(f) in retained for f in carried):
        reason = ACTIVE_ADVERSE
    # An adverse finding is the lowest anchor, so missing or unreviewed evidence cannot lower the slot further.
    elif adverse or (current and not missing and not incomplete):
        reason = WORST_ANCHOR
    elif missing:
        reason = missing_reason
    else:
        reason = incomplete or "No substantiated economic finding."
    score = sum(readings) / len(readings) if reason == BALANCE else None
    return {
        "score": min(readings) if reason in (CONFLICT, ACTIVE_ADVERSE, WORST_ANCHOR) else score,
        "adverse": adverse,
        "conflict": conflict,
        "reason": reason,
        "retained_findings": list(retained.values()),
    }


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _cutoff(company: Row) -> str:
    return min(company["as_of"], company.get("cutoff") or company["as_of"])[:10]


def own_sources(company: Row, sources: Row, *, annual: bool = False, opened: bool = False) -> Row:
    """Select company filings dated within the scorecard cutoff, with those that an agent opened if asked."""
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
        and (accession := s.get("accession") or opened and archive_accession(s["url"]))
        and accession.replace("-", "") not in excluded_accessions(company)
        and "" < s.get("filed", "") <= _cutoff(company)
    }


Lines = list[tuple[str, list[float]]]  # a statement's rows: the label and the printed amount of each column


def statement_sections(text: str, heading: str, total: str) -> Iterator[tuple[Lines, list[float]]]:
    """Yield the rows and the printed total of each statement section whose rows add up to that total in every column.

    A row keeps the sub-heading printed above it. A section that does not add up was not read whole and is left out.
    """
    rows: Lines = []
    above = ""
    for line in text.splitlines():
        label, *cells = (cell.strip(" \u200b") for cell in line.split("|"))
        numbers = (0.0 if c.strip("$ ") in ("\u2014", "\u2013", "-") else parse_number(c) for c in cells)
        amounts = [n for n in numbers if n is not None]
        if re.fullmatch(heading, label, re.I) and not amounts:
            rows, above = [], ""
        elif amounts and re.fullmatch(total, label, re.I):
            whole = rows and all(len(row) == len(amounts) for _, row in rows)
            if whole and all(abs(sum(row[i] for _, row in rows) - t) <= 2 for i, t in enumerate(amounts)):
                yield rows, amounts
            rows = []
        elif not amounts:
            above = label or above
        elif label.lower().startswith("total "):
            above = ""
        else:
            rows.append((f"{above}: {label}" if above else label, amounts))


def evidence_sources(company: Row, sources: Row) -> Row:
    """Add filings that an agent opened, and web pages with a publisher and a date within the cutoff, to own filings."""
    web = {}
    for sid, s in sources.items():
        try:
            day = date.fromisoformat(s.get("published") or "").isoformat()
        except ValueError:
            continue
        if s.get("kind") == "web" and s.get("host") and day == s["published"] <= _cutoff(company):
            web[sid] = s
    return own_sources(company, sources, opened=True) | web


def latest_fiscal_year(company: Row, sources: Row, figures: list[Row]) -> str:
    """Use owned annual filings first and verified annual figures as a fallback."""
    periods = [row["period"] for row in own_sources(company, sources, annual=True).values()]
    return max(periods or [r["period_end"] for r in figures if r["period_type"] == "fiscal_year"], default="")


SENTENCE_BOUNDARY = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+(?=[A-Z])")
NOT_FINDINGS = re.compile(r"(?:item\s+\d+[a-z]?\b|changes in and disagreements with accountants\b)", re.I)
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


def checklist(company: Row, sources: Row) -> dict[str, Row]:
    """Build the adverse filing search used by both research and grading, with all sightings retained."""
    filed = own_sources(company, sources)
    annual = company.get("annual_form", "10-K")
    latest = max((s["filed"] for s in filed.values() if s.get("form") == annual), default="")
    texts = []  # the latest annual report and every filing after it: headings left out, and numbered sentences
    for sid, src in filed.items():
        if src["filed"] >= latest and src.get("content", "").strip():
            lines = _passages(src["content"].splitlines())
            kept = [(number, line) for number, line in lines if not NOT_FINDINGS.match(line)]
            sentences = [(number, part) for number, line in kept for part in SENTENCE_BOUNDARY.split(line)]
            texts.append((sid, src, len(lines) - len(kept), sentences))
    output = {}
    for slot in SLOTS:
        searches = []
        events: dict[str, Row] = {}
        patterns = [(rule, re.compile(pattern, re.I)) for rule, pattern in TRIGGERS[slot].items()]
        for sid, src, excluded, sentences in texts:
            ref = {"source": sid, "accession": src["accession"], "filed": src["filed"]}
            for line_number, sentence in sentences:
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
                        # A docket groups a proceeding without merging distinct candidate passages.
                        docket = ORDER_ID.search(sentence) if rule == "regulatory_order" else None
                        identity = _hash(slot, rule, docket[1].lower()) if docket else ""
                        found = dict(id=identifier, rule=rule, sightings=[], economic_event=identity)
                        event = events.setdefault(identifier, found)
                        if sighting not in event["sightings"]:
                            event["sightings"].append(sighting)
            searches.append({**ref, "sha256": _hash(src["content"]), "generic_exclusions": excluded})
        output[slot] = {"searches": searches, "candidates": list(events.values())}
    return output


QUESTION = re.compile(r"scorecard\.([a-z_]+)\.(adverse|mixed|favorable|resolution|screened)")
INELIGIBLE = "the source is neither this company's filing nor a web page with a named publisher and a publication date by the cutoff"


def _matched_candidate(claim: Row, candidates: list[Row]) -> tuple[Row, list[Row]]:
    """Find the one candidate a claim quotes, if it is also the one it names, with the sightings quoted."""
    passage, quoted = normalize(claim["passage"]), []
    for candidate in candidates if claim.get("score_candidate") else ():
        sightings = [
            s
            for s in candidate["sightings"]
            if claim["source"] == s["source"]
            and normalize(s["trigger"]) in passage
            and (normalize(s["passage"]) in passage or passage in normalize(s["passage"]))
        ]
        if sightings:
            quoted.append((candidate, sightings))
    return quoted[0] if len(quoted) == 1 and quoted[0][0]["id"] == claim["score_candidate"] else ({}, [])


def eligible_filing(finding: Row, company: Row) -> bool:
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


def confirms_end(finding: Row, company: Row) -> bool:
    """Accept a company filing, or a U.S. government page dated by the cutoff, as proof that a matter ended."""
    return bool(finding.get("official")) and finding["filed"] <= _cutoff(company) or eligible_filing(finding, company)


def _ends(r: Row, target: Row | None, known: list[Row]) -> bool:
    """Check that a finding the resolution was judged against is still on record and no newer than the resolution."""
    if not target or r["stance"] != "resolution":
        return False
    return any(
        t["filed"] <= r.get("through", r["filed"]) and any(t == {key: f.get(key) for key in t} for f in known)
        for t in (target, *r.get("also", []))
    )


def refuse_label(claim: Row, reason: str) -> None:
    """Turn a scorecard finding into ordinary research, keeping the label and why it was refused for one repair."""
    claim.update(label_refused=claim["question"], label_reason=reason, question="")


def bind_claims(items: list[Row], company: Row, sources: Row, history: Row) -> None:
    """Attach code-derived evidence to the exact classification the checker will judge."""
    eligible = evidence_sources(company, sources)
    inventory: dict[str, Row] = {}
    opened: dict[tuple[str, str], list[Row]] = {}  # this report's weaknesses, by event and by ID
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
            page = sources.get(sid or "", {})
            own = archive_cik(page.get("url", "")) == normalize_cik(company.get("cik"))
            if (own or page.get("kind") == "web") and not (page.get("published") or page.get("filed")):
                refuse_label(claim, INELIGIBLE)  # an undated page can hold a true statement, but supports no grade
            else:
                claim.update(status="dropped", reason=INELIGIBLE)
            continue
        event = claim.get("score_event", "").strip().lower()
        if stance == "resolution" and sid in eligible:
            endings.append((claim, slot, event))
        if stance == "resolution" or sid not in eligible:
            continue
        sightings: list[Row] = []
        if claim.get("score_candidate"):
            inventory = inventory or checklist(company, sources)
            _, sightings = _matched_candidate(claim, inventory[slot]["candidates"])
        if sightings:
            claim["scorecard_binding"] = {"sightings": sightings}
        if stance == "adverse" and claim.get("status") != "dropped":
            finding = _open_finding(claim, eligible[sid], slot, sightings)
            for key in {event, finding["resolution_id"]} - {""}:
                opened.setdefault((slot, key), []).append(finding)
    for claim, slot, event in endings:
        source, candidate_id = eligible[claim["source"]], claim.get("score_candidate", "")
        inventory = inventory or checklist(company, sources)
        last = {c["id"]: max(s["filed"] for s in c["sightings"]) for c in inventory[slot]["candidates"]}
        # Risk factors repeat a weakness and its repair for years, so the end is as new as its latest copy.
        filed = source.get("filed") or source["published"]
        day = max(filed, last.get(_matched_candidate(claim, inventory[slot]["candidates"])[0].get("id"), ""))
        named = [f for f in history.get("adverse", {}).get(slot, []) if f["resolution_id"] == candidate_id]
        keys = dict.fromkeys([candidate_id, event, *(f.get("event", "") for f in named)])
        matter = [f for f in [*named, *(f for key in keys for f in opened.get((slot, key), []))] if f["filed"] <= day]
        if any(last.get(f["resolution_id"], "") > day for f in matter):
            continue  # a filing after the end still states the weakness, whether or not the agent quoted it
        # An end counts only against the statements of the matter that the checker is shown with it, newest first.
        unique = {(f["id"], f["filed"], f["resolution_id"]): f for f in matter}.values()  # reports reuse claim IDs
        if ordered := sorted(unique, key=lambda f: f["filed"], reverse=True):
            claim["scorecard_binding"] = {"target": ordered[0]} | ({"also": ordered[1:]} if ordered[1:] else {})
            if day > filed:
                claim["scorecard_binding"]["through"] = day


def verdict_digest(claim: Row, source: Mapping[str, Any]) -> str:
    """Hash the claim and source material that a qualitative verdict covers."""
    fields = ("id", "question", "source", "passage", "text", "score_event", "score_candidate", "scorecard_binding")
    evidence = {
        "claim": {key: claim.get(key) for key in fields},
        "filing": {key: source.get(key) for key in ("url", "accession", "filed", "published")},
        "source_sha256": _hash(source["content"]),
    }
    return _hash(json.dumps(evidence, sort_keys=True))


def _checked_source(claim: Row, filed: Row) -> Row | None:
    source = filed.get(claim.get("source", ""))
    if not source or claim.get("status") != "kept" or claim.get("incompatible"):
        return None
    if not claim.get("check_reason") or claim.get("checker") in (None, "", "none"):
        return None
    graded = claim.get("question", "").startswith("scorecard.")
    if graded and claim.get("scorecard_verdict") != verdict_digest(claim, source):
        return None
    return source if passage_found(claim.get("passage") or "", source["content"]) else None


def _filed_finding(claim: Row, source: Row) -> Row:
    record = {key: claim[key] for key in ("id", "source", "passage")}
    filed = source.get("filed") or source["published"]
    return dict(record, accession=source.get("accession", ""), filed=filed, reason=claim["text"])


def _open_finding(claim: Row, source: Row, slot: str, sightings: list[Any]) -> Row:
    """Identify a finding by its filing candidate, or by its passage, so that later evidence can end it."""
    finding = _filed_finding(claim, source)
    passage, reason = finding["passage"].strip(), finding["reason"].strip()
    identity = claim["score_candidate"] if sightings else _hash(slot, normalize(passage))
    return {**finding, "passage": passage, "reason": reason, "url": source["url"], "resolution_id": identity}


DELIVERY_MEASURES = {label: key for key, title in METRICS.items() for label in (title.lower(), key.replace("_", " "))}
DELIVERY_MEASURES["capex"] = "capital_expenditures"
MEASURE = "(?P<metric>" + "|".join(map(re.escape, sorted(DELIVERY_MEASURES, key=len, reverse=True))) + ")"
PLAN, OUTCOME, ANNUAL_AMOUNT = (
    re.compile(SCORECARD_RUBRIC["delivery_patterns"][name].replace("{measure}", MEASURE), re.I)
    for name in ("plan", "outcome", "annual_amount")
)
FILED_SCALE = re.compile(r"\(amounts in (thousands|millions|billions)\b", re.I)


def _paired_delivery(reviewed: list[Row], filed: Row) -> Iterator[Row]:
    """Compare a checked annual target and actual independently of claim tags."""
    plans: dict[tuple[str, str, str], dict[Any, Any]] = {}
    outcomes: dict[tuple[str, str, str], dict[Any, Any]] = {}
    for claim in sorted(reviewed, key=lambda row: row["id"]):
        source = filed[claim["source"]]
        if source.get("form") != "10-K" or claim.get("label_refused"):  # the checker saw it and refused it as a result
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
    company: Row,
    claims: list[Row],
    filed: Row,
    inventory: dict[str, Row],
    previous_slots: Row,
    history: Row | None,
) -> dict[str, list[Row]]:
    assigned: dict[str, str] = {}
    carried_by_slot = (history or {}).get("adverse", {})
    for slot in SLOTS:
        inventory[slot]["candidate_dispositions"] = {e["id"]: [] for e in inventory[slot]["candidates"]}
        old = previous_slots.get(slot, {}).get("retained_findings", [])
        for finding in [*old, *carried_by_slot.get(slot, [])]:
            if event := finding.get("event"):
                assigned.setdefault(event, slot)
    candidates: dict[str, list[Row]] = {slot: [] for slot in SLOTS}
    passages: dict[str, str] = {}
    reviewed = [c for c in claims if _checked_source(c, filed)]
    found = [*reviewed, *_paired_delivery(reviewed, filed)]
    for claim in sorted(found, key=lambda c: (not c.get("question", "").endswith("adverse"), c["id"])):  # adverse first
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
            # A good or mixed finding counts in one area, an adverse one in every area it was filed under.
            if stance != "adverse" and any(assigned.get(identity, slot) != slot for identity in (event, passage_id)):
                continue
            for identity in (event, passage_id):
                assigned.setdefault(identity, slot)
            event = passages.setdefault(passage_id, event)
            if SLOTS[slot] == "moat" and source["kind"] == "web":  # one page is one finding per area and direction
                event = passages.setdefault(_hash(slot, stance, source["url"]), event)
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
                "resolution_target": ended,
                **({"official": True} if official and target else {}),
                **{key: binding[key] for key in ("also", "through") if binding.get(key)},
                **({"reported_end": target} if target and not ended else {}),
                **({"inputs": binding["pair"]} if binding.get("pair") else {}),
            }
        )
    return candidates


def retirement_dates(prior: dict[str, str], resolutions: Iterable[Row]) -> dict[str, str]:
    """Keep the latest checked resolution date for each target."""
    dates = prior.copy()
    for r in resolutions:
        for key in (r["candidate"], *(f["resolution_id"] for f in r.get("also", []))):
            dates[key] = max(str(r.get("through", r["filed"])), dates.get(key, ""))
    return dates


def _assess_slot(
    slot: str,
    state: Row,
    candidates: list[Row],
    filed: Row,
    old: Row,
    history: Row | None,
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
    known = [*carried, *(f for f in findings.values() if f["stance"] == "adverse")]
    resolutions = [r for r in candidates if _ends(r, r["resolution_target"], known)]
    reported = [r for r in candidates if _ends(r, r.get("reported_end"), known)]
    retired = retirement_dates((history or {}).get("retired", {}).get(slot, {}), resolutions)
    resolved = {
        f["fingerprint"]
        for f in [*prior, *carried, *findings.values()]
        if f["stance"] == "adverse" and f["filed"] <= retired.get(f.get("resolution_id"), "")
    }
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
        incomplete = "Previously checked findings or sources changed."
    elif unresolved:
        incomplete = "One or more adverse checklist candidates remain unclassified."
    result = assess(current, prior, incomplete, resolved, carried=carried, balance=SLOTS[slot] == "moat")
    output = {
        "id": slot,
        **result,
        "weight": 5,
        "anchors": ANCHORS,
        **state,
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


def latest_word(slot: Mapping[str, Any]) -> list[Row]:
    """Return the latest finding that counts, by its filing and the last year it names, or else a reported end."""
    found = slot["adverse"] or [f for f in slot["findings"] if f["stance"] in ("favorable", "mixed")]
    ends = slot.get("reported_ends", [])
    order = []
    for place, row in enumerate(found):
        years = [y for y in re.findall(r"\b(?:19|20)\d\d\b", f"{row['reason']} {row['passage']}") if y <= row["filed"]]
        # An end can cover several statements of a matter. One still in force comes first.
        over = [e for e in ends if any(t.items() <= row.items() for t in (e["reported_end"], *e.get("also", [])))]
        order.append((not over, row["filed"], max(years, default=""), place, over))
    *_, place, over = max(order, default=(0, []))
    return [{**over[0], "stance": REPORT_LABELS["reported_end"]}] if over else found[place : place + 1]


def qualitative(
    company: Row,
    sources: Row,
    claims: list[Row],
    previous: Mapping[str, Any],
    history: Row | None = None,
) -> dict[str, QualitativeSlot]:
    """Grade each qualitative slot from checked filing and web findings, the filing search and prior findings."""
    filed = evidence_sources(company, sources)
    inventory = checklist(company, sources)
    previous_slots = {s["id"]: s for f in previous.get("factors", []) for s in f.get("slots", [])}
    candidates = _classify_claims(company, claims, filed, inventory, previous_slots, history)
    slots = {
        slot: _assess_slot(slot, state, candidates[slot], filed, previous_slots.get(slot, {}), history)
        for slot, state in inventory.items()
    }
    # Beside an adverse finding stands what else was checked about the same event, such as a fine that a court cut.
    events = {c["id"]: c["score_event"].strip().lower() for c in claims if c.get("score_event", "").strip()}
    for state in slots.values():
        listed = {f["id"] for f in (*state["adverse"], *state["dispositions"])}
        for finding in state["adverse"]:
            same = [c for c in claims if c["id"] not in listed and events.get(c["id"], "") == events.get(finding["id"])]
            rows = [{**_filed_finding(c, s), "url": s["url"]} for c in same if (s := _checked_source(c, filed))]
            if later := [r for r in rows if r["filed"] >= finding["filed"]]:
                finding["developments"] = later
    return slots


FACTOR_FEATURES: dict[str, list[str]] = SCORECARD_RUBRIC["factor_features"]


def checked_features(company: Row, sources: Row, claims: list[Row]) -> dict[str, list[Row]]:
    """Bind score modifiers to checked issuer passages available at the cutoff."""
    filed = own_sources(company, sources)
    out: dict[str, list[Row]] = {}
    allowed = {kind for kinds in FACTOR_FEATURES.values() for kind in kinds}
    for claim in claims:
        kind = claim.get("question", "").removeprefix("scorecard.feature.")
        if kind in allowed and (source := _checked_source(claim, filed)):
            record = _filed_finding(claim, source)
            record["fingerprint"] = _hash(json.dumps(record, sort_keys=True))
            if kind == "acquisition":
                record["event"] = claim.get("score_event", "").strip().lower()
            out.setdefault(kind, []).append(record)
    return out
