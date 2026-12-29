"""Run, seal and reopen the primary paired filing read."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from . import (
    figures,
    reader_acceptance,
    reader_inventory,
    reader_provider,
    reader_statements,
    run_settings,
    xbrl_facts,
)
from .reader_acceptance import DISAGREEMENT, TAG_CONFLICT, TAG_DISAGREEMENT, Amount, Reading
from .reader_inventory import json_digest as _digest
from .reader_provider import Answer
from .reference_data import FILING_REFERENCE
from .source_records import SourceIndex

POLICY = "reader-policy.json"
QUESTIONS = "paired-statement-plan.json"
DECISIONS = "reader-decisions.json"
LABEL = "Located by AI"  # shown after a confidence level such as "Verified"
CLAIM_PREFIX = "reader:"
PERIOD_CONFLICT = "The same amount would be accepted for different filing periods."
Row = dict[str, Any]
_BASIS: dict[str, str] = FILING_REFERENCE["reader_basis"]
_SAME_MEASURE = {"statement_interest": "interest_expense", "statement_preferred": "preferred_equity"}
CONFIDENCE_FIELDS = tuple(FILING_REFERENCE["reader_confidence_fields"])
_METADATA = {*CONFIDENCE_FIELDS, "display"}


class ReaderSources(dict[str, Any]):
    """Sources that carry claims and requested periods rebuilt from the saved pair."""

    def __init__(self, sources: SourceIndex, claims: list[Row], decisions: list[Row]) -> None:
        super().__init__(sources)
        self.reader_claims = {claim["id"]: deepcopy(_core(claim)) for claim in claims}
        self.reader_periods = {
            (d["metric"], d["period_type"], d["period_end"])
            for d in decisions
            if d.get("component_read") or d["reason"] in {DISAGREEMENT, TAG_DISAGREEMENT, TAG_CONFLICT}
        }


class ReaderOverlayError(RuntimeError):
    """A failed provider or archive check stops the run before further model calls."""


def _read(run: Path, name: str) -> Any:
    return json.loads((run / name).read_bytes())


def _eligible(src: Row, company: Row) -> bool:
    return (
        figures.cik(src["cik"]) == figures.cik(company["cik"])
        and src["period"] <= src["filed"] <= company["as_of"]
        and src["accession"].replace("-", "") not in figures.excluded_accessions(company)
        and (not (cutoff := company.get("cutoff")) or dt.datetime.fromisoformat(src["accepted"]) <= dt.datetime.fromisoformat(cutoff))
    )  # fmt: skip


def _inputs(run: Path, company: Row) -> tuple[dict[str, Row], Row, list[Row]]:
    inventory = {sid: src for sid, src in reader_inventory.load(run).items() if _eligible(src, company)}
    snapshot = _read(run, xbrl_facts.ROWS_FILE) if (run / xbrl_facts.ROWS_FILE).is_file() else {}
    packets = list(reader_statements.packets(company, snapshot, inventory))
    return inventory, snapshot, packets


def _plan(company: Row, policy: Row, inventory: dict[str, Row], snapshot: Row, packets: list[Row]) -> list[Row]:
    texts = {"content", "cell_contexts"}  # the manifest metadata carries their digests
    corpus = {sid: {key: src[key] for key in src.keys() - texts} for sid, src in inventory.items()}
    fingerprint = _digest([company, policy, _digest(corpus), _digest(snapshot), _digest(packets)])
    return [
        {**q, "archive_sha256": fingerprint, "source_id": packet["source_id"]}
        for packet in packets for q in packet["requests"]
    ]  # fmt: skip


def _load(run: Path, company: Row) -> tuple[Row, dict[str, Row], Row, list[Row]]:
    policy = run_settings.validate_policy(_read(run, POLICY))
    inventory, snapshot, packets = _inputs(run, company)
    if _read(run, QUESTIONS) != _plan(company, policy, inventory, snapshot, packets):
        raise ValueError("The saved issuer, filing text, tagged facts, periods or reader policy changed.")
    return policy, inventory, snapshot, packets


def prepare(run: Path, company: Row, _first: list[Row], cache: Path, policy: Row) -> None:
    """Freeze the selected filings and prompt inputs before starting either reader."""
    policy = run_settings.validate_policy(policy)
    policy_file = run / POLICY
    if policy_file.exists() and _read(run, POLICY) != policy:
        raise ValueError("The saved filing reader policy differs from the pinned report settings.")
    if (run / QUESTIONS).exists():
        return
    if (run / "paired-reader-requests.json").exists():
        raise ValueError("The saved report uses the previous filing reader protocol.")
    inventory_dir = run / reader_inventory.DIRECTORY
    if not inventory_dir.exists():
        now = dt.datetime.now().astimezone()
        end = dt.datetime.combine(dt.date.fromisoformat(company["as_of"]), dt.time.max, now.tzinfo)
        cutoff = company.get("cutoff") or min(now, end).isoformat()
        with TemporaryDirectory(prefix="reader-freeze-", dir=run) as directory:
            staged = Path(directory)
            reader_inventory.freeze(staged, {**company, "cutoff": cutoff}, cache)
            (staged / reader_inventory.DIRECTORY).rename(inventory_dir)
    inventory, snapshot, packets = _inputs(run, company)
    if not policy_file.exists():
        run_settings.write(policy_file, policy, immutable=True)
    plan = _plan(company, policy, inventory, snapshot, packets)
    run_settings.write(run / QUESTIONS, plan, immutable=True)


def _record(
    q: Row,
    sid: str,
    src: Row,
    result: Reading,
    answers: list[Answer],
    *,
    operands: tuple[Row, ...] = (),
) -> Row:
    from .binding import display

    assert result.value is not None
    value = float(result.value)
    metric: str = q["metric"]
    components = q.get("components")
    basis = "gross profit less operating expenses" if operands and not components else _BASIS.get(metric, metric)
    if result.footing_start:
        basis = "reconciled balance sheet presentation of " + metric
    formula = result.reason if components else basis
    a = figures.filed_authority(
        cik=q["cik"], metric=q["metric"], basis=basis, start=q["start"], end=q["end"],
        filed=src["filed"], accession=src["accession"], unit=q["unit"], scale=result.scale, value=value,
        source=sid, passage=result.passage,
    )  # fmt: skip
    if a is None:
        raise ValueError("Invalid filed authority for a paired statement amount.")
    loc = dict(
        source_id=sid, row_line=result.line if result.line is not None else src["content"].splitlines().index(result.passage),
        value=value, unit=q["unit"], passage=result.passage,
    )  # fmt: skip
    proofs: dict[str, Row] = {
        p["role"]: {"provenance": p, "locators": [loc] if row["status"] == "located" else [], "answer": row}
        for row, p in answers
    }
    for role in run_settings.ROLES if operands else ():
        evidence = [part["reader_evidence"][role] for part in operands]
        proofs[role] = dict(
            provenance=evidence[0]["provenance"], locators=[loc for e in evidence for loc in e["locators"]]
        )
    first, second = (proofs[role]["provenance"]["model"] for role in run_settings.ROLES)
    located_by = [proofs[role]["provenance"]["model"] for role in run_settings.ROLES if proofs[role]["locators"]]
    zero = result.footing_start
    if zero:
        loc["first_row_line"] = src["content"].splitlines().index(zero)
    approaches = set(re.findall(r"\b(standardized|advanced) approach\b", result.passage.casefold()))
    regulatory = metric in {"cet1_minimum", "cet1_ratio"} and len(approaches) == 1
    return dict(
        id=CLAIM_PREFIX + _digest(q), type="figure", status="kept",
        issuer=q["cik"], metric=q["metric"], definition=formula if operands else basis,
        period_start=q["start"], period_end=q["end"], period_type=q["period_type"],
        currency=a["currency"], unit=q["unit"], scale=result.scale, number=value, value=display(dict(a)),
        source=sid, passage=result.passage, filing=src["accession"], authority=a,
        text="", agent="code" if zero else "filing_reader", source_kind="sec", checker=second,
        evidence_label="Reconciled balance sheet" if zero else "Located by AI · verified",  # as sealed in saved claims
        check_reason=result.reason if zero else "Independent filing evidence agrees with the printed disclosure.",
        **({} if zero else {"reader_verification": {"request_id": q["id"], "reader": first, "checker": second,
                                                    "located_by": located_by}}),
        reader_evidence={"question": q, **proofs, **({"formula": formula} if operands else {}),
                         **({"balance_sheet_footing": loc} if zero else {})},
        **({"regulatory_approach": approaches.pop()} if regulatory else {}),
    )  # fmt: skip


def _components(
    q: Row, sid: str, src: Row, sections: list[str], answers: list[Answer]
) -> tuple[Reading, tuple[Row, ...]]:
    roles = {proof["role"]: proof for _, proof in answers}
    if len(roles) != 2:
        return Reading(reason=reader_acceptance.UNAVAILABLE), ()
    groups: dict[str, dict[str, Answer]] = defaultdict(dict)
    for row, proof in answers:
        if row["status"] != "located":
            continue
        vote = reader_acceptance._amount(row, q["metric"])
        if vote is None:
            return Reading(reason=DISAGREEMENT), ()
        part = reader_acceptance._match_text(q, row, vote[0], sections)
        if not part.passage:
            return part, ()
        passage = next(iter(groups), part.passage) if len(answers) == 2 else part.passage
        groups[passage][proof["role"]] = row, proof
    lines = src["content"].splitlines()
    parts: dict[str, Row] = {}
    value = Decimal(0)
    for passage, group in groups.items():
        row = next(iter(group.values()))[0]
        if len(group) == 1 and not reader_acceptance.decimal(row["value"]):
            continue
        missing = {**row, "status": "missing", "quote": "", "value": "", "scale": ""}
        paired = [group.get(role, (missing, proof)) for role, proof in roles.items()]
        prefix = f"{lines.index(passage)}:"
        # Compare tags on the component row, since the same concept can appear on several rows.
        facts = (
            {**fact, "tag": "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment", "dimensions": {}}
            for key, facts in src.get("cell_contexts", {}).items()
            if key.startswith(prefix)
            for fact in facts
            if fact["dimensions"].keys() <= {"us-gaap:PropertyPlantAndEquipmentByTypeAxis"}
        )
        tags = xbrl_facts.paired_votes({**q, "metric": "capital_expenditures"}, facts)
        part = reader_acceptance.evaluate(q, [r for r, _ in paired], sections, tags=tags)
        if tags and part.value is not None and tags[0][1].adjusted() <= int(part.value.as_tuple().exponent):
            part = Reading(tags[0][0], scale=part.scale, passage=passage)
        if part.value is None:
            return Reading(reason=f"{row['quote']} was withheld. {part.reason}"), ()
        value += part.value
        parts[passage] = _record(q, sid, src, part, paired)
    if not parts:
        return Reading(reason=reader_acceptance.NO_VOTES), ()
    formula = "Sum of " + " + ".join(line.partition("|")[0].strip() for line in parts)
    return Reading(value, formula, passage=next(iter(parts))), tuple(parts.values())


def _precise(q: Row, lines: list[str], facts: list[Row], tags: list[Amount], read: Reading) -> Reading:
    if read.value is None or read.footing_start or not tags:
        return read
    tag_value, precision = tags[0]
    if tag_value != read.value and precision.adjusted() > int(read.value.as_tuple().exponent):
        return read
    for name in xbrl_facts.paired_statement_tags().get(q["metric"], ()):
        for fact in facts:
            if fact["tag"] == name and xbrl_facts.paired_votes(q, [fact]) == tags[:1]:
                passage = lines[fact["line"]]
                if q["metric"] == "interest_expense" and not reader_acceptance.gross_interest_label(
                    passage.partition("|")[0]
                ):
                    continue
                scale = next((s for s, exp in reader_acceptance.SCALE.items() if exp == fact["scale"]), "units")
                return Reading(tag_value, scale=scale, passage=passage, line=fact["line"])
    if q["metric"] == "interest_expense":
        return read
    return read if read.value == tag_value else Reading(reason="The precise tag has no saved filing citation.")


def _review(
    packet: Row,
    src: Row,
    by_request: dict[str, list[Answer]],
    snapshot: Row,
) -> tuple[list[Row], dict[str, Row]]:
    decisions, claims = [], {}
    sid = packet["source_id"]
    content = src.get("content", "")
    sections, lines = [*packet["sections"], content], content.splitlines()
    inline = list(reader_statements._contexts(src))
    fallback = list(xbrl_facts.paired_snapshot_facts(snapshot, src["accession"]))
    for q in packet["requests"]:
        answers = by_request.get(q["id"], [])
        rows = [row for row, _ in answers]
        component_read = q.get("components") and any(row["status"] == "located" for row in rows)
        tags = []
        operands: tuple[Row, ...] = ()
        if component_read:
            result, operands = _components(q, sid, src, sections, answers)
        else:
            if not q.get("components"):
                tags = xbrl_facts.paired_votes(q, inline) or xbrl_facts.paired_votes(q, fallback)
            result = reader_acceptance.evaluate(q, rows, sections, tags=tags)
            result = _precise(q, lines, inline, tags, result)
        if result.value is not None:
            claims[q["id"]] = _record(q, sid, src, result, answers if not operands else [], operands=operands)
        reason = result.reason or "The filed amount agrees with the available votes."
        periods = {(r["start"], r["end"]) for r in rows if r["status"] == "located"}
        period_name = result.value is not None and periods != {(q["start"], q["end"])}
        decisions.append(dict(
            request_id=q["id"], metric=q["metric"], period_end=q["end"], period_start=q["start"],
            period_type=q["period_type"], source_id=sid,
            status="withheld" if result.value is None else "accepted",
            reason=reason,
            amount=str(result.value) if result.value is not None else None, unit=q["unit"],
            evidence=rows, tagged_votes=[[str(value), str(step)] for value, step in tags],
            figure_ids=[claims[q["id"]]["id"]] if q["id"] in claims else [],
            **({"component_read": True} if component_read else {}),
            **({"rule": "A zero"} if result.footing_start else {"rule": "B period-name"} if period_name else {}),
        ))  # fmt: skip
    return decisions, claims


def _resolve_period_names(decisions: list[Row], claims: dict[str, Row]) -> None:
    periods = {
        (row["metric"], Decimal(row["amount"]), row["period_start"], row["period_end"])
        for row in decisions
        if row["status"] == "accepted"
    }
    counts = Counter((metric, amount) for metric, amount, _, _ in periods)
    for row in decisions:
        if row.get("rule") != "B period-name" or counts[row["metric"], Decimal(row["amount"])] < 2:
            continue
        del row["rule"]
        claims.pop(row["request_id"])
        row.update(status="withheld", reason=PERIOD_CONFLICT, amount=None, figure_ids=[])


def _derive(decisions: list[Row], claims: dict[str, Row], inventory: dict[str, Row], requests: dict[str, Row]) -> None:
    for decision in decisions:
        if decision["metric"] != "operating_income" or decision["tagged_votes"]:
            continue
        if decision["reason"] != reader_acceptance.NO_VOTES or any(
            row["status"] == "located" for row in decision["evidence"]
        ):
            continue
        rid = decision["request_id"]
        gross = claims.get(rid.replace("operating_income:", "gross_profit:", 1))
        cost = claims.get(rid.replace("operating_income:", "operating_expenses:", 1))
        if not gross or not cost or gross["source"] != cost["source"]:
            continue
        value = reader_acceptance.decimal(str(gross["number"])) - abs(reader_acceptance.decimal(str(cost["number"])))
        result = Reading(value, passage=gross["passage"])
        sid = gross["source"]
        claim = claims[rid] = _record(requests[rid], sid, inventory[sid], result, [], operands=(gross, cost))
        decision.update(status="accepted", reason=claim["definition"], amount=str(value), figure_ids=[claim["id"]])


def _replay(run: Path, company: Row, *, generate: bool = False) -> tuple[list[Row], list[Row], dict[str, Row]]:
    policy, inventory, snapshot, packets = _load(run, company)
    saved = _read(run, DECISIONS) if (run / DECISIONS).exists() else None
    batches = [reader_provider._Batch(p, policy) for p in packets]
    if {path.parent.name for path in (run / ".paired-reader").glob("*/*.json")} - {b.key for b in batches}:
        raise ValueError("Saved filing answers do not match the statement plan.")
    answers, usage = reader_provider.responses(run, batches, generate=generate and saved is None)
    indexed = defaultdict(list)
    for row, proof in answers:
        indexed[row["request_id"]].append((row, proof))
    decisions, claims = [], {}
    for packet in packets:
        checked, accepted = _review(packet, inventory[packet["source_id"]], indexed, snapshot)
        decisions.extend(checked)
        claims.update(accepted)
    _resolve_period_names(decisions, claims)
    _derive(decisions, claims, inventory, {q["id"]: q for p in packets for q in p["requests"]})
    receipt = {"attempted": bool(packets), "questions": decisions, "usage": usage}
    if saved is not None and receipt != saved:
        raise ValueError("The completed filing decisions differ from the sealed responses. Start a new report.")
    if generate and saved is None:
        _load(run, company)
        run_settings.write(run / DECISIONS, receipt, immutable=True)
    return decisions, list(claims.values()), inventory


def _sources(sources: SourceIndex, inventory: dict[str, Row], claims: list[Row], decisions: list[Row]) -> ReaderSources:
    if sources.keys() & inventory.keys():
        raise ValueError("A frozen reader source ID collides with existing report evidence.")
    cited = {f["source"] for f in claims}
    records = {
        sid: {**src, "id": sid, "kind": "sec", "title": f"{src['form']} filed {src['filed']}",
              "cik": str(src["cik"]), "content_sha": src["sha256"], "reader_inventory": True}
        for sid, src in inventory.items() if sid in cited
    }  # fmt: skip
    return ReaderSources({**sources, **records}, claims, decisions)


_LEGACY_LIMIT_STOP = {
    "fatal": "Claude reported an included usage limit.",
    "provider_stop": True,
    "subscription_stop": True,
}


def legacy_limit_stop(run: Path) -> bool:
    """Return whether .reader-stop.json only records the earlier resumable included-limit stop."""
    path = run / ".reader-stop.json"
    return path.is_file() and run_settings.read(path) == _LEGACY_LIMIT_STOP


def read_inputs(run: Path, company: Row, _first: list[Row], sources: SourceIndex) -> tuple[list[Row], dict[str, Any]]:
    """Run the independent pair under the report lock and reopen exact archived answers on resume."""
    if not (run / QUESTIONS).is_file():
        return [], dict(sources)
    try:
        check_stop(run)
        decisions, claims, inventory = _replay(run, company, generate=True)
        return claims, _sources(sources, inventory, claims, decisions)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        path = run / ".reader-stop.json"
        if not path.exists() and not isinstance(error, (OSError, reader_provider.ResumableReaderError)):
            failure = {
                "fatal": str(error),
                "provider_stop": isinstance(error, reader_provider.ReaderProviderError),
                "subscription_stop": isinstance(error, reader_provider.SubscriptionStop),
            }
            run_settings.write(path, failure, immutable=True)
            if not (run / DECISIONS).exists():
                run_settings.write(run / DECISIONS, failure, immutable=True)
        raise ReaderOverlayError(f"Filing reader stopped. {error}") from error


def check_stop(run: Path, *, verify_existing: bool = False) -> None:
    """Stop on an earlier subscription failure or changed archived evidence."""
    stop_path = run / ".reader-stop.json"
    if legacy_limit_stop(run):
        stop_path.unlink(missing_ok=True)
        decisions = run / DECISIONS
        if decisions.is_file() and run_settings.read(decisions) == _LEGACY_LIMIT_STOP:
            decisions.unlink(missing_ok=True)
    if stop_path.is_file():
        raise ReaderOverlayError(f"The filing reader previously stopped. {_read(run, '.reader-stop.json')['fatal']}")
    if verify_existing and (run / QUESTIONS).is_file() and (run / DECISIONS).is_file():
        try:
            _replay(run, _read(run, "company.json"))
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:  # not saved: a file lock passes
            raise ReaderOverlayError(f"Filing reader stopped. {error}") from error


def _core(row: Row) -> Row:
    return {key: value for key, value in row.items() if key not in _METADATA}


def replay_authority(claim: Row, sources: SourceIndex) -> Row | None:
    """Bind only observations replayed from the issuer's sealed paired read."""
    original = getattr(sources, "reader_claims", {}).get(claim["id"])
    if original is None or claim.get("source") not in sources:
        return None
    core = _core(claim)
    # Early v6 reports predate this display field. Only the sealed replay can supply it.
    verified = core.get("reader_verification")
    if isinstance(verified, dict) and "located_by" not in verified and "reader_verification" in original:
        core["reader_verification"] = dict(verified, located_by=original["reader_verification"]["located_by"])
    if core != original:
        return None
    return {**original["authority"], "period_type": original["period_type"]}


def publication_sources(run: Path, company: Row, claims: list[Row], sources: SourceIndex) -> dict[str, Any]:
    """Recreate the paired evidence and compare it to the stored publication claims."""
    used = [row for row in claims if str(row.get("id", "")).startswith(CLAIM_PREFIX) or "reader_verification" in row]
    if not used and (run / ".reader-stop.json").is_file():
        return dict(sources)
    if not (run / QUESTIONS).is_file():
        if used:
            raise ValueError("Saved filing reader evidence uses a previous protocol. Rebuild the report to verify it.")
        return dict(sources)
    decisions, replayed, inventory = _replay(run, company)
    bound = _sources(sources, inventory, replayed, decisions)
    if {row["id"] for row in used} != bound.reader_claims.keys() or any(
        not replay_authority(row, bound) for row in used
    ):
        raise ValueError("The saved reader claims differ from their verified evidence.")
    return bound


def primary_rows(rows: list[Row], sources: SourceIndex) -> list[Row]:
    """Preserve filed rows unless the paired evidence contradicts or supersedes them."""
    contradicted: set[tuple[str, str, str]] = getattr(sources, "reader_periods", set())
    return [
        row
        for row in rows
        if row.get("type") not in (None, "figure")
        or row.get("company")
        or row.get("reader_verification")
        or row.get("id", "").startswith(("sec_data.primary_", "sec_data.bridge_"))
        or (_SAME_MEASURE.get(row.get("metric", ""), row.get("metric")), row.get("period_type"), row.get("period_end"))
        not in contradicted
    ]
