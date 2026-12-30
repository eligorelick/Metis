"""Presentation of the saved business rubric and dated valuation cases."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from html import escape
from typing import Any, cast
from urllib.parse import urlsplit

from . import reader, scorecard_evidence
from .assumptions import FEDERAL_TAX_RATE, LONG_RUN, REVENUE_GROWTH_CAP, SCENARIOS
from .figures import METRICS, Row, fmt, rounded
from .filing_types import filing_index
from .input_confidence import weakest
from .market_metrics import long_date, price_gap, share_caption
from .narrative_checks import style_amounts
from .reference_data import REPORT_LABELS as _LABELS
from .scenario_drivers import _listed, competitive_capital, interim_sales, seasonal_sales
from .scenario_model import case_price, comparable_model_quote
from .scenario_records import ScenarioResult
from .scorecard import letter_near, letter_range
from .scorecard_types import CalculatedScorecard, Factor, Grade, MarketGrade, ScorecardView, UnboundMarketGrade
from .text import company_name
from .valuation import CASE_NAMES

SLOT_NAMES = _LABELS["slot_names"]
FINANCIAL_LABELS = _LABELS["financial_labels"]
BODY_NUMBER = re.compile(_LABELS["wording_patterns"]["body_number"])
MONEY_RANGE = re.compile(r"\$([\d,.]+)(\s*(?:[-–—]|\bto\b)\s*)\$?([\d,.]+)\s*([mb])(?:illion)?\b", re.I)
WITHHELD_MARK = '<span class="withheld-mark" aria-hidden="true"></span>'


def esc(value: Any) -> str:
    """Escape a value for HTML text or attribute content."""
    return escape(str(value))


def label(origin: str) -> str:
    """Render a label for the supplied evidence origin; a figure as filed ("Standard") carries none."""
    origin = origin.removeprefix("Standard").removeprefix(" · ")
    return f'<span class="origin">{esc(origin)}</span>' if origin else ""


def source_url(url: Any) -> str:
    """Return a safe source URL or an empty string."""
    if match := re.fullmatch(r"https://data\.sec\.gov/api/xbrl/companyfacts/CIK(\d+)\.json", str(url)):
        return f"https://www.sec.gov/edgar/browse/?CIK={match[1]}"
    if match := re.fullmatch(r"https?://efts\.sec\.gov/LATEST/search-index(?:\?([^#]*))?(?:#.*)?", str(url)):
        query = re.sub(r"(^|&)keysTyped=", r"\1entityName=", (match[1] or "").replace("+", "%20"))
        forms = "&category=custom" if re.search(r"(^|&)forms=", query) else ""
        dates = "custom" if re.search(r"(^|&)(startdt|enddt)=", query) else "all"
        return f"https://www.sec.gov/edgar/search/#/{query}{forms}&dateRange={dates}"
    try:
        parsed = urlsplit(url or "")
    except ValueError:
        return ""
    return str(url) if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username else ""


def link(url: Any, text: Any, *, prefix: str | None = None) -> str:
    """Render a source link, or omit a prefixed link when the URL is unsafe."""
    url = source_url(url)
    return f'{esc(prefix or "")}<a href="{esc(url)}">{esc(text)}</a>' if url else esc(text if prefix is None else "")


def cite(ids: list[str], content: str, ev: dict[str, Row]) -> str:
    """Render content with an evidence citation when the IDs are available."""
    refs = " ".join(dict.fromkeys(i for i in ids if i in ev))
    return f'<span class="s" data-c="{esc(refs)}">{content}</span>' if refs else content


def amount(value: float, unit: str) -> str:
    """Format a reader-facing value without changing the underlying financial record."""
    if unit in ("percent", "percentage_points"):
        return rounded(value, 1, grouping=False) + ("%" if unit == "percent" else " percentage points")
    if unit == "shares" and abs(value) >= 1e6:
        return f"{rounded(value / 1e6, 1, absolute=5e-7)} million shares"
    if unit in ("multiple", "ratio"):
        return rounded(value, 1) + ("×" if unit == "multiple" else "")
    if unit == "usd_per_share" or unit.endswith("/shares"):
        prefix = "$" if unit in ("usd_per_share", "USD/shares") else unit.split("/")[0] + " "
        return f"{'-' if value < 0 else ''}{prefix}{rounded(abs(value), 2)}"
    return fmt(value, unit).replace(".0 million", " million")


def readable_text(text: str) -> str:
    """Format explicit units in saved prose for display alone."""

    def replace(match: re.Match[str]) -> str:
        """Normalize a matched figure while preserving readable dollar amounts."""
        unit = match["unit"].strip()
        if unit in ("%", "") and len(match["number"].partition(".")[2]) <= 3 and "e" not in match["number"]:
            return match[0]  # a percentage or dollar amount as a source wrote it keeps its digits
        if unit == "shares" and re.fullmatch(r"(?:19|20)\d\d", match["number"]):
            return match[0]  # "2025 shares of 11.8%" names a year, not a count of shares
        value = float(match["number"].replace(",", ""))
        if match["dollar"] == "-$":
            value = -value
        if unit.startswith("USD/"):
            return amount(value, "usd_per_share") + " per share"
        if not unit and abs(value) < 1e6:
            return match[0]
        return amount(value, "percent" if unit == "%" else unit or "USD")

    text = MONEY_RANGE.sub(lambda m: f"${m[1]} {m[4].lower()}illion{m[2]}${m[3]} {m[4].lower()}illion", text)
    return BODY_NUMBER.sub(replace, style_amounts(text))


def detail(ev: dict[str, Row], ref: str, title: str, text: str, inputs: list[str]) -> str:
    """Put technical notes behind a readable evidence link."""
    ev[ref] = {"t": "judgment", "label": title, "text": text, "inputs": inputs}
    return cite([ref], esc(title), ev)


def _plain_reason(reasons: Sequence[str], *, grade: bool = True) -> str:
    readable = (*_LABELS["readable_reasons"], *_LABELS["method_limits"].values())
    stated = [r for r in reasons[:1] if r.startswith(readable)]
    failed = [r for r in reasons if re.match(r"(?:Bear|Base|Bull) case unavailable\.|Métis could not establish ", r)]
    if stated or failed:
        return " ".join(stated + failed) + (" The grade is withheld." if grade and failed else "")
    groups: dict[str, list[str]] = {}
    for reason in reasons:
        # Match stable parts of saved reasons, including reasons from older reports.
        template = next((text for pattern, text in _LABELS["plain_reasons"] if re.search(pattern, reason, re.I)), "")
        if template:
            groups.setdefault(template, []).extend(re.findall(r"\b\d{4}-\d\d-\d\d\b", reason))
    template, dates = next(iter(groups.items()), ("The information needed to make a reliable assessment is missing or could not be verified", []))  # fmt: skip
    days = list(dict.fromkeys(formatted for day in dates if (formatted := long_date(day)) != day))
    when = " " + " and ".join(days[:2]) if days else ""
    if len(days) > 2:
        when += " and other reporting dates"
    if len(days) > 1:
        template = template.replace("for the period ending", "for periods ending")
    if not days:
        template = re.sub(r" (?:on|for|for the period ending)\{\}$", "{}", template)
    return template.format(when) + "." + (" The grade is withheld to avoid guessing." if grade else "")


def _withheld(row: Mapping[str, Any], ev: dict[str, Row], ref: str, *, grade: bool = True, mark: bool = False) -> str:
    reason = row.get("reason", "")
    reasons = row.get("unavailable") or [reason]
    audit = "\n".join(dict.fromkeys(filter(None, [reason, *reasons])))
    evidence = detail(ev, ref, "Grade evidence" if grade else "Scenario evidence", audit, [])
    return f"<p>{WITHHELD_MARK if mark else ''}{esc(_plain_reason(reasons, grade=grade))} {evidence}</p>"


def graded_on(parts: Sequence[Mapping[str, Any]], noun: str) -> str:
    """Count the parts of a grade that could be scored."""
    return f"Graded on {sum(part['score'] is not None for part in parts)} of {len(parts)} {noun}"


def grade_text(grade: Grade) -> str:
    """Return the display label for a grade: one letter, or withheld."""
    return str(grade["letter"]) if grade["status"] == "graded" else "Grade withheld"


def business_note(score: CalculatedScorecard) -> str:
    """Say in plain sentences what the business grade rests on and which parts could not be graded, and why."""
    business = score["business"]
    if business["status"] != "graded":
        return business["reason"]

    def why(part: Mapping[str, Any]) -> str:
        """The plain reason a factor or evidence area was not graded, lower-cased to follow a colon."""
        text = _plain_reason(part.get("unavailable") or [part["reason"]], grade=False).rstrip(".")
        return text if text.startswith("Métis") else text[:1].lower() + text[1:]

    def said(within: str, reason: str, names: list[str]) -> str:
        """One plain sentence naming the parts left out for one reason."""
        text = f"{within}{_listed(names)} {'was' if len(names) == 1 else 'were'} not graded: {reason}."
        return text[:1].upper() + text[1:]

    factors = cast(list[Mapping[str, Any]], score["factors"])
    graded = sum(f["score"] is not None for f in factors)
    head = f"Graded on all {len(factors)} factors." if graded == len(factors) else graded_on(factors, "factors") + "."
    gaps: dict[tuple[str, str], list[str]] = {}  # whole factors first, then areas within a graded factor
    for factor in factors:
        name, slots = factor_name(cast(Factor, factor)).lower(), factor.get("slots", [])
        if factor["score"] is None:
            reasons = {why(s) for s in slots if s["score"] is None}
            shared = len(reasons) == 1 and all(s["score"] is None for s in slots)
            reason = reasons.pop() if shared else why({"reason": factor["reason"]} if slots else factor)
            gaps.setdefault(("", reason), []).append(name)
        for slot in (s for s in slots if s["score"] is None and factor["score"] is not None):
            gaps.setdefault((f"Within {name}, ", why(slot)), []).append(SLOT_NAMES[slot["id"]].lower())
    return " ".join([head, *(said(*key, n) for key, n in sorted(gaps.items(), key=lambda gap: bool(gap[0][0])))])


def _grade_label(key: str, text: str) -> str:
    tag = "strong" if key == "business" else "b"
    return (WITHHELD_MARK if text == "Grade withheld" else "") + f'<{tag} data-grade="{esc(key)}">{esc(text)}</{tag}>'


def grades_present(score: ScorecardView, html: str) -> bool:
    """Check each available grade against its visible label in the rendered report."""
    if score["status"] != "calculated":
        return False
    grades = {"business": score["business"], "fundamentals": score["fundamentals"]}
    grades.update((f["id"], f["grade"]) for f in score["factors"])
    grades.update((name, row["grade"]) for name, row in score["market"].items() if row["status"] == "graded")
    return all(_grade_label(key, grade_text(g)) in html for key, g in grades.items() if g["status"] == "graded")


def grade_stats(grade: Grade) -> str:
    """Format a grade's score and the weight it was scored on."""
    return (
        (f"{grade['confidence']} confidence · " if grade.get("confidence") else "")
        + (f"{grade['score']!r} points out of 100 · " if grade["score"] is not None else "")
        + f"scored on {grade['observed_weight']:g} of {grade['weight']:g} weight"
    )


def factor_name(factor: Factor) -> str:
    """Use the rubric category for financial measures and the saved title for qualitative grades."""
    return factor["label"] if "slots" in factor else factor["id"].replace("_", " ").capitalize()


def observation(factor: Mapping[str, Any]) -> str:
    """Format the measured value of a financial factor."""
    value = factor.get("value")
    return amount(value, factor["unit"]) if value is not None else ""


def filing(record: Mapping[str, Any], sources: dict[str, Row]) -> str:
    """Render the filed source reference for an evidence record."""
    accession = record.get("accession")
    source = sources.get(record.get("source", ""), {})
    url = filing_index(record) or record.get("url") or source.get("url")
    form = record.get("form") or source.get("form")
    if form == "XBRL":
        form = next((s["form"] for s in sources.values() if s.get("accession") == accession and s.get("form")), "")
    title = "Form " + form if form else "SEC filing"
    return link(url, f"{title} filed {filed}" if (filed := record.get("filed")) else title)


def finding(record: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render a qualitative finding with its filing reference and excerpt."""
    inputs = record.get("inputs", [])
    key = record.get("fingerprint") or f"{record['id']}:{record['source']}"
    excerpt = detail(ev, "report:finding:" + key, "Quoted passage", record["passage"], inputs)
    # The stance label already precedes the finding, so a leading "Adverse:" in its text is dropped.
    reason = re.sub(r"^(?:Adverse|Favorable|Mixed|Strength|Weakness)\s*:\s*", "", record["reason"])
    reason = esc(readable_text(reason[:1].upper() + reason[1:]))
    kind = "Calculated" if inputs else "AI judgment"
    page = sources.get(record.get("source", ""), {})
    where = link(record["url"], f"{page['host']}, published {record['filed']}") if page.get("kind") == "web" else ""
    also = "".join(finding({**f, "stance": "also reported"}, sources, ev) for f in record.get("developments", []))
    also = f"<ul>{also}</ul>" if also else ""
    return f"<li>{label(kind)}{esc(record.get('stance', 'context').capitalize())} · {reason} ({where or filing(record, sources)} · {excerpt}){also}</li>"


def items(values: list[str], heading: str = "") -> str:
    """Render the supplied list items and optional heading."""
    if not values:
        return ""
    title = f"<h4>{esc(heading)}</h4>" if heading else ""
    return title + "<ul>" + "".join(f"<li>{esc(readable_text(v))}</li>" for v in dict.fromkeys(values)) + "</ul>"


def financial_input(row: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render a financial input with its period and source."""
    a = row.get("authority") or {}
    name = METRICS.get(row["metric"], row["metric"].replace("_", " ").capitalize().replace("Cet1", "CET1"))
    origin = row.get("confidence", "Standard")
    if sources.get(a.get("source", ""), {}).get("reader_inventory"):
        origin += " · " + reader.LABEL
    period = " to ".join(str(d) for d in (a.get("start"), a.get("end")) if d)
    details = f" · {esc(period)} · {filing(a, sources)}" if a else ""
    value = cite([row["id"]], esc(f"{name} {amount(row['value'], row['unit'])}"), ev)
    return f"<li>{label(origin)}{value}{details}</li>"


def factor_block(factor: Factor, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render a factor's grade explanation and register its panel evidence."""
    details: Mapping[str, Any] = factor
    grade, value = factor["grade"], observation(details)
    result = [
        f"<article class='card'><h3>{esc(factor_name(factor))}</h3>",
        f"<p>{_grade_label(details['id'], grade_text(grade))}"
        + (f" · {graded_on(details['slots'], 'evidence areas')}</p>" if "slots" in details else "</p>"),
    ]
    headings = (("positive", "Supports the grade"), ("negative", "Weighs against the grade"), ("notes", "Reading the result"))  # fmt: skip
    audit = [grade_stats(grade), *dict.fromkeys([details["reason"], *details.get("unavailable", [])])]
    if value:
        audit.append(f"Exact measure · {details['value']!r} {details['unit']}")
    audit.extend(f"{title} · {note}" for key, title in headings for note in details.get(key, []))
    for slot in details.get("slots", []):
        points = "ungraded" if slot["score"] is None else f"{slot['score']} points"
        audit.extend([f"{SLOT_NAMES[slot['id']]} · {points}", *slot["inventory_gaps"]])
    refs = [*details.get("calculation_ids", []), *(i["id"] for i in details.get("inputs", []))]
    details_link = detail(ev, "report:factor:" + details["id"], "Factor evidence", "\n".join(audit), refs)
    result.append(f"<p class='note'>{details_link}</p>")
    if grade["status"] != "graded":
        reasons = details.get("unavailable") or [details["reason"]]
        reasons = [details["reason"], *reasons] if "slots" in details else reasons  # a family's own reason first
        result.append(f"<p>{esc(_plain_reason(reasons))}</p>")
    if value:
        result.append(f"<p>{cite(details['calculation_ids'], esc(plain_measure(details)), ev)}</p>")
    if details.get("slots"):
        for slot in details["slots"]:
            result.append(f"<h4>{esc(SLOT_NAMES[slot['id']])}</h4>")
            reason = slot["reason"].replace(scorecard_evidence.WORST_ANCHOR, "Scored on the weakest finding below.")
            reason = reason.replace(scorecard_evidence.BALANCE, "Scored on the balance of the findings below.")
            reason = readable_text(reason) if slot["score"] is not None else _plain_reason([reason], grade=False)
            result.append(f"<p>{esc(reason)}</p>")
            reported = [{**f, "stance": _LABELS["reported_end"]} for f in slot.get("reported_ends", [])]
            beside = [d["id"] for f in slot["adverse"] for d in f.get("developments", [])]  # shown under that finding
            counted = [f for f in slot["findings"] if f["id"] not in beside]
            results = {f["event"]: f["filed"] for f in slot["findings"]} if slot["id"] == "delivery" else {}
            plans = [{**d, "stance": _LABELS["earlier_plan"]} for d in slot.get("dispositions", [])
                     if not d["candidate"] and d["filed"] < results.get(d["event"], "")]  # fmt: skip
            findings = _distinct([*plans, *counted, *slot["adverse"], *slot.get("checked_resolutions", []), *reported])
            if findings:
                result.append("<ul>" + "".join(finding(f, sources, ev) for f in findings) + "</ul>")
            result.append(items(slot["inventory_gaps"], "Evidence problems"))
            links = ""
            for candidate in slot.get("candidates", []):
                if candidate["id"] in slot["unresolved_hits"] and candidate["sightings"]:
                    s = candidate["sightings"][0]
                    excerpt = detail(ev, "report:unresolved:" + candidate["id"], "Read passage", s["passage"], [])
                    links += f"<li>{filing(s, sources)} · {excerpt}</li>"
            if links:
                result.append(f"<details><summary>Unresolved filing passages</summary><ul>{links}</ul></details>")
    else:
        for key, title in headings:
            notes = [n for n in details.get(key, []) if "points before weighting" not in n and "point anchors" not in n]
            result.append(items(notes, title))
        if evidence := details.get("evidence"):
            result.append("<ul>" + "".join(finding(f, sources, ev) for f in evidence) + "</ul>")
        dates = ("start", "end")  # one row per dated amount, however many records carry it
        if inputs := {(i["metric"], i["value"], *map((i.get("authority") or {}).get, dates)): i for i in details.get("inputs", [])}:  # fmt: skip
            result.append(
                "<details><summary>Financial inputs and filing dates</summary><ul>"
                + "".join(financial_input(i, sources, ev) for i in inputs.values())
                + "</ul></details>"
            )
    return "".join(result) + "</article>"


def measure_name(factor: Mapping[str, Any]) -> str:
    """Derive the reader label from the saved rubric's measurement wording."""
    name = factor["label"].removesuffix(" (general anchors)")
    name = re.sub(r"Annualized diluted weighted-average share change \((\d+) annual intervals\)", r"Yearly change in diluted share count over \1 years", name)  # fmt: skip
    return FINANCIAL_LABELS.get(name, name.replace(" CAGR", " growth, annualized").replace(" / ", " as a share of "))


def plain_measure(factor: Mapping[str, Any]) -> str:
    """Pair the saved measurement's meaning with its reader-facing value."""
    return f"{measure_name(factor)} was {observation(factor)}" if observation(factor) else measure_name(factor)


def _distinct(findings: list[Row]) -> list[Row]:
    """One finding per quoted passage and reading: one carried from an earlier report quotes the same words again."""
    return list({(" ".join(f["passage"].split()), f.get("stance")): f for f in findings}.values())


def explain(score: CalculatedScorecard, company: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Put the issuer's main observed economics and qualitative evidence next to the headline."""
    factors: list[Mapping[str, Any]] = list(score["factors"])
    measured = [f for f in factors if f.get("score") is not None]
    economic = ""
    head: list[Row] = []
    slots = [s for f in factors for s in f.get("slots", []) if s["score"] is not None and f["score"] is not None]
    for s in slots:  # the latest finding of each area that counts, and an order still in force before one that ended
        ends = {x["reported_end"]["id"]: {**x, "stance": _LABELS["reported_end"]} for x in s.get("reported_ends", [])}
        found = s["adverse"] or [x for x in s["findings"] if x["stance"] in ("favorable", "mixed")]
        head += [ends.get(x["id"], x) for x in scorecard_evidence.last_told(found, ends)]
    head = sorted(_distinct(head), key=lambda f: f["stance"] != "adverse")[:2]
    if len({f["score"] for f in measured}) > 1:  # one factor, or a tie, has no strongest
        best, weakest = max(measured, key=lambda f: f["score"]), min(measured, key=lambda f: f["score"])
        strongest = factor_name(cast(Factor, best)).lower()
        text = f"For {company_name(company)}, the strongest measured factor was {strongest}."
        text += f" {plain_measure(best)}." if observation(best) else ""
        text += f" {factor_name(cast(Factor, weakest))} was the weakest."
        text += f" {plain_measure(weakest)}." if observation(weakest) else ""
        economic = f"<p>{esc(text)}</p>"
        listed = {x["reason"] for x in [*head, *(x for s in slots for x in s["adverse"])]}  # not repeated as a note
        notes = ((v, f) for f, key in ((best, "positive"), (weakest, "negative")) for v in f[key] if v not in listed)
        if context := next(((v, "slots" in f) for v, f in notes if "points before weighting" not in v), None):
            economic += f"<p>{label('AI judgment') if context[1] else ''}{esc(readable_text(context[0]))}</p>"
    if head:
        economic += "<ul>" + "".join(finding(f, sources, ev) for f in head) + "</ul>"
    return economic


def scorecard_block(score: ScorecardView, company: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render the scorecard and register its evidence in the panel."""
    out = ['<section class="assessment" aria-labelledby="business-grade"><h2 id="business-grade">Business grade</h2>']
    if score["status"] != "calculated":
        out.append(_withheld(score, ev, "report:business", mark=True))
        if score["status"] == "unbound" and score.get("market"):
            out.append(_market_grade_block(score["market"], ev))
        return "".join(out) + "</section>"
    out.append(f"<div class='grade'><span>{_grade_label('business', grade_text(score['business']))}</span></div>")
    out.append(f"<p class='coverage'>{esc(business_note(score))} {letter_range(score['business'])}</p>")
    out.append(explain(score, company, sources, ev))
    g = score["fundamentals"]
    out.append(
        f"<h2 id='fundamentals'>Fundamentals and factors</h2><p>Fundamentals {_grade_label('fundamentals', grade_text(g))}"
        f" · {graded_on([f for f in score['factors'] if 'slots' not in f], 'factors')}</p>"
    )
    if g["status"] == "withheld":
        out.append("<p>At least four financial factors must be graded to give this grade.</p>")
    out.append("<div class='cards'>")
    out.extend(factor_block(f, sources, ev) for f in score["factors"])
    return "".join(out) + "</div>" + _market_grade_block(score["market"], ev) + "</section>"


def _case_comparison(info: Row) -> str:
    missing, close = info.get("missing_cases", []), info["price"]["price"]
    cases = {"Bear": None if "lower" in missing else info["bear"], "base": info["per_share"],
             "bull": None if "upper" in missing else info["bull"]}  # fmt: skip
    counted = {"Bear": "unavailable, counted as $0", "bull": "unavailable, counted as the base value"}
    values = " · ".join(f"{k} {counted[k] if v is None else amount(v, 'usd_per_share')}" for k, v in cases.items())
    return f"{values}. {price_gap(close, cases)}"


def valuation_close(quote: Row, ev: dict[str, Row]) -> str:
    """Bind the grade and price comparison to the same as-traded close."""
    ref, title = "market:valuation_close", f"Valuation close on {quote['date']}"
    calculated_cell(ev, ref, title, quote["price"], "usd_per_share", quote["source"], [])
    ev[ref]["url"] = source_url(quote.get("source_url") or quote["source"])
    return ref


def _market_grade_block(market: Mapping[str, MarketGrade | UnboundMarketGrade], ev: dict[str, Row]) -> str:
    out = [
        "<h2 id='market-grades'>Market grades</h2><p>Valuation and price trend are scored independently of business quality.</p>"
        "<div class='cards'>"
    ]
    for key, row in market.items():
        title = "Valuation" if key == "valuation" else "Price trend"
        out.append(f"<article class='card' id='{key}-grade'><h3>{title}</h3>")
        if row["status"] == "unavailable":
            out.append(f"<p>{WITHHELD_MARK}<b>Grade withheld</b></p>" + _withheld(row, ev, f"report:market:{key}"))
        elif (raw := row["value"]) is None:
            out.append(f"<p>{_grade_label(key, str(row['letter']))} · {esc(row['reason'])}</p>")
        else:
            info = row["inputs"][0]
            value = amount(raw, "multiple" if key == "valuation" else "percent")
            notes = _LABELS["grade_evidence"][key].format(**info)
            refs = [valuation_close(info["price"], ev), *(f"calc:value_per_share_{c}" for c in SCENARIOS)] if key == "valuation" else ["calc:price_return"]  # fmt: skip
            evidence = detail(ev, f"report:market:{key}", "Grade evidence", notes, [r for r in refs if r in ev])
            grade = f"<p>{_grade_label(key, str(row['letter']))} · {value} · {evidence}</p>"
            if key == "valuation":
                quote = info["price"]
                gap = 100 * (raw - 1)
                spread = f"{amount(abs(gap), 'percent')} {'premium' if gap > 0 else 'discount'}" if gap else "at parity"
                grade = (
                    f"<p>Price versus base · {spread}.</p>{grade}<p>{esc(row['reason'])}</p>"
                    f"<p>Closing price {amount(quote['price'], 'usd_per_share')} on {esc(row['price_date'])} · "
                    f"{link(quote.get('source_url') or quote['source'], 'Price source')}</p>"
                    f"<p>Estimated values per share as of {esc(info['model_date'])} · {_case_comparison(info)} {letter_near(info)}</p>"
                )
                if info.get("bridge_comparability") == "Estimated":
                    timing = "before" if info["model_date"] < row["price_date"] else "after"
                    grade += (
                        f"<p>The balance sheet is dated {esc(info['model_date'])}, "
                        f"{info['balance_to_close_days']} days {timing} the close on {esc(row['price_date'])}.</p>"
                    )
            out.append(grade)
            out.extend(f"<p>{esc(reason)}</p>" for reason in row["unavailable"])
        out.append((_price_block(ev) if key == "technicals" else "") + "</article>")
    return "".join(out) + "</div>"


def _price_block(ev: dict[str, Row]) -> str:
    from .report import _bars  # the report module imports this one

    if not (history := ev.get("market:history")):
        return ""
    rows = [analysis_row(k["label"], [cite([ref], esc(k["display"]), ev)])
            for ref, k in ev.items() if ref.startswith("calc:price_") and "to_earnings" not in ref]  # fmt: skip
    floor = 0.95 * min((v for _, v in history["points"]), default=0)
    points = [(long_date(d)[:3], v - floor, rounded(v, 0 if v >= 10 else 2)) for d, v in history["points"]]
    chart = _bars(points, "Month-end closes and latest available close, split-adjusted (US dollars)", line=True)
    notes = "".join(f"<p class='note'>{esc(reason)}</p>" for reason in history["omitted"])
    table = analyst_table(["Price history", "Value"], rows)
    return chart + table + notes + f"<p>{link(history['url'], 'Price source')}</p>" if rows else ""


def calculated_cell(
    ev: dict[str, Row], ref: str, title: str, value: float, unit: str, formula: str, inputs: list[str]
) -> str:
    """Record an exact amount and its input references alongside the rounded display."""
    display = amount(value, unit)
    ev[ref] = dict(
        t="calc", label=title, value=value, display=display, exact=f"{value!r} {unit}", formula=formula, inputs=inputs
    )
    return cite([ref], esc(display), ev)


def analyst_table(head: list[str], rows: list[str]) -> str:
    """Render a scrollable financial table with column headers."""
    columns = "".join(f"<th scope='col'>{esc(name)}</th>" for name in head)
    return f"<div class='wrap'><table class='analyst'><thead><tr>{columns}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


def analysis_row(title: str, cells: list[str], basis: str = "") -> str:
    """Render a measure or date, its optional basis and the cited numeric cells."""
    values = "".join(f"<td class='n'>{cell}</td>" for cell in cells)
    return f"<tr><th scope='row'>{esc(title)}</th>{f'<td>{esc(basis)}</td>' if basis else ''}{values}</tr>"


def _annual_forecast(val: Row, annual: dict[tuple[str, str], Row], calcs: dict[str, Row], ev: dict[str, Row],
                     figures: list[Row] | None = None) -> str:  # fmt: skip
    heading = "<h3>Annual results and base-case forecast</h3>"
    currency = val.get("currency", "USD")
    model = val.get("scenarios", {}).get("base", {})
    fields = ("revenue", "operating_margin", "fcff")
    if bank := "residual" in val.get("method", ""):
        fields = ("common_equity", "effective_annual_return_on_opening_equity", "residual_income")
    labels = _LABELS["forecast"]
    names = [labels["headings"][field] for field in fields]
    projected = [r for r in model.get("rows", []) if r.get("end") and fields[0] in r]
    units = (currency, "percent", currency)
    dates = [] if bank else sorted(end for metric, end in annual if metric == "revenue")[-3:]
    rows = []
    for end in dates:
        rev = annual["revenue", end]
        cells = [cite([rev["id"]], esc(amount(rev["value"], currency)), ev)]
        for field, unit in zip(fields[1:], units[1:], strict=True):
            calc = calcs.get(f"{field}_{end}")
            cells.append(cite(["calc:" + calc["id"]], esc(amount(calc["value"], unit)), ev) if calc else "Unavailable")
        rows.append(analysis_row(end, cells, "Historical"))
    model_inputs = ["calc:value_per_share_base"] if "calc:value_per_share_base" in ev else []
    for row in projected if model_inputs else []:
        end = row["end"]
        period = "Remainder of fiscal year (forecast)" if row["duration"] < 0.99 else "Base-case forecast"
        cells = [
            calculated_cell(ev, f"forecast:{key}:{end}", f"Base case {title.lower()} through {end}",
                             row[key], unit, labels["formulas"][key], model_inputs)
            for key, unit, title in zip(fields, units, names, strict=True)
        ]  # fmt: skip
        rows.append(analysis_row(end, cells, period))
    opening = val.get("starting_state", {})
    note = "An annual base-case forecast is unavailable for this report."
    if projected and model_inputs:
        start = opening.get("end", val.get("valuation_date", ""))
        note = f"Forecast rows show base-case estimates using financials dated {esc(start)}."
        first = projected[0]
        if not bank and first["duration"] < 1 and (sales := interim_sales(opening, figures or [])):
            end, ytd, ref = first["end"], sales[1]["value"], sales[1]["id"]
            formula = f"Reported sales through {start} ({ytd!r}) + projected remaining sales ({first['revenue']!r})"
            full = calculated_cell(ev, f"forecast:full_year_revenue:{end}", "Base-case full-year sales",
                                   ytd + first["revenue"], currency, formula, [ref, f"forecast:revenue:{end}"])  # fmt: skip
            heading += (f"<p>Base sales for the full fiscal year ending {esc(end)} are {full}, including "
                        f"{cite([ref], esc(amount(ytd, currency)), ev)} already reported through {esc(start)}.</p>")  # fmt: skip
            if test := seasonal_sales(sales, end):
                result = calculated_cell(
                    ev, "forecast:" + test.id, test.label, test.value, test.unit, test.formula, test.inputs
                )
                heading += f"<p>{esc(test.label)} · {result}. This check uses year-to-date growth capped at ±{REVENUE_GROWTH_CAP:g}%.</p>"
    if dates:
        note = f"{labels['history']} {note}"
    table = analyst_table(["Period ended", "Basis", *names], rows) if rows else ""
    return heading + table + f"<p class='note'>{note}</p>"


def _issuer_multiples(val: Row, annual: dict[tuple[str, str], Row], calcs: dict[str, Row], ev: dict[str, Row]) -> str:
    market, shares, bridge = (val.get(k) or {} for k in ("market_relative", "shares", "equity_bridge"))
    close_id, equity_id, enterprise_id = "calc:fiscal_close_price", "calc:issuer_equity", "calc:issuer_enterprise"
    rate = val.get("market_rate") or {}  # without a base case, only the capital record holds the model-date quote
    price = market.get("observation") or rate.get("quote") or {}
    close = price.get("price", 0)
    anchor, year, currency = (val.get(k, "") for k in ("valuation_date", "fiscal_anchor", "currency"))
    quoted = (market.get("close"), market.get("date"), market.get("valuation_date"))
    comparable = comparable_model_quote(val, price)
    quote_bound = close_id in ev and comparable and (not market or quoted == (close, price["date"], anchor))
    year = year if quote_bound and year <= anchor else ""
    share_ids = shares.get("inputs", [])
    filed_basis = f"{val.get('ticker')}:economic-common:{shares.get('period_end')}"
    shares_bound = (
        quote_bound
        and shares.get("value", 0) > 0
        and (shares.get("period_end") == anchor or val.get("share_basis") == filed_basis)
    )
    equity = close * shares["value"] if shares_bound and share_ids and all(i in ev for i in share_ids) else None
    if equity is not None:
        formula = f"Closing share price ({close!r}) × {share_caption(shares)} ({shares['value']!r})"
        calculated_cell(ev, equity_id, "Common equity market value", equity, currency, formula, [close_id, *share_ids])
    bridge_ids = bridge.get("inputs", [])
    # The bridge is built in the valuation's currency; one with problems has no value.
    bridge_bound = bridge.get("period_end") == anchor and bridge.get("value") is not None
    enterprise = None
    if equity is not None and bridge_bound and bridge_ids and all(i in ev for i in bridge_ids):
        enterprise = equity - bridge["value"]
        formula = f"Common equity market value ({equity!r}) − signed common equity bridge ({bridge['value']!r}). "
        formula += bridge["formula"] + ". " + " ".join(bridge.get("treatments", {}).values())
        refs = [equity_id, *bridge_ids]
        calculated_cell(ev, enterprise_id, "Estimated enterprise value", enterprise, currency, formula, refs)
    eps = annual.get(("diluted_eps", year), {}) if len(shares.get("classes", [])) <= 1 else {}
    revenue = annual.get(("revenue", year), {})
    ebitda, fcf = (calcs.get(f"{key}_{year}", {}) for key in ("ebitda", "free_cash_flow"))
    rows = []
    ratios = [
        ("pe", "P/E", close, close_id, eps, "Diluted earnings per share", "Closing share price ÷ diluted earnings per share"),
        ("ev_ebitda", "EV/EBITDA", enterprise, enterprise_id, ebitda, "EBITDA", "Estimated enterprise value ÷ EBITDA"),
        ("ev_sales", "EV/sales", enterprise, enterprise_id, revenue, "Revenue", "Estimated enterprise value ÷ revenue"),
        ("fcf_yield", "Free cash flow yield", equity, equity_id, fcf, "Free cash flow",
         "100 × (cash from operations − capital spending) ÷ common equity market value"),
    ]  # fmt: skip
    if "residual" in val.get("method", ""):  # a bank is priced against its book value, not its cash flow
        book = {**val.get("starting_state", {}), "id": "issuer_book"}
        ratios[1:] = [("pb", f"Price to book at {anchor}", equity, equity_id, book, "Common equity", "Common equity market value ÷ common equity")]  # fmt: skip
        if book.get("inputs") and all(i in ev for i in book["inputs"]):
            calculated_cell(ev, "calc:issuer_book", "Common equity", book["value"], currency, book["formula"], book["inputs"])  # fmt: skip
    for key, title, top, top_id, bottom, measure, formula in ratios:
        is_yield = key == "fcf_yield"
        reason = ""
        bottom_id = ("calc:" if key in ("ev_ebitda", "fcf_yield", "pb") else "") + bottom.get("id", "")
        if not quote_bound:
            reason = "The discount rate could not be derived, so the dated close is not used." if comparable and rate.get("status") == "unavailable" else "A comparable dated closing price is unavailable."  # fmt: skip
        elif top is None and equity is None:
            reason = "Dated common shares are unavailable."
        elif top is None:
            reason = " ".join(bridge.get("problems") or [_LABELS["no_enterprise_value"]])
        elif not bottom or bottom_id not in ev:
            reason = f"{measure} is unavailable for the comparable fiscal year."
        elif not is_yield and bottom["value"] <= 0:
            reason = f"{measure} must be positive."
        else:
            value = 100 * bottom["value"] / top if is_yield else top / bottom["value"]
            unit = "percent" if is_yield else "multiple"
            result = calculated_cell(ev, "calc:issuer_" + key, title, value, unit, formula, [top_id, bottom_id])
            if key.startswith("ev_") or is_yield and shares.get("confidence") == "Estimated":
                result += " estimated"
        rows.append(analysis_row(title, [] if reason else [result], reason))
    heading = "<h3>Issuer trading multiples</h3>"
    if quote_bound:
        filed_later = any((f.get("authority") or {}).get("filed", "") > price["date"] for f in (eps, revenue))
        later = "Retrospective comparison. The annual figures were filed after the price date. " if filed_later else ""
        heading += f"<p>Closing price {amount(close, 'usd_per_share')} on {esc(price['date'])}. "
        heading += f"Financials for the fiscal year ended {esc(year)}. {later}</p>"
    return heading + analyst_table(["Measure", "Value or reason withheld"], rows)


def analyst_tables(val: Row, figures: list[Row], calcs: list[Row], ev: dict[str, Row]) -> str:
    """Render the annual model comparison and issuer-only trading multiples with their inputs."""
    cutoff = val.get("fiscal_anchor", "9999")
    currency = val.get("currency") or next((f.get("currency") for f in figures if f.get("currency")), "USD")
    annual: dict[tuple[str, str], Row] = {}
    bound = [f for f in figures if f["id"] in ev and not f.get("confidence_blocker") and f.get("currency") == currency]
    for f in bound:
        if f["period_type"] == "fiscal_year" and f["period_end"] <= cutoff:
            annual.setdefault((f["metric"], f["period_end"]), f)
    by_id = {k["id"]: k for k in calcs if "calc:" + k["id"] in ev}
    forecast = _annual_forecast({**val, "currency": currency}, annual, by_id, ev, bound)
    return forecast + ("" if val.get("research_only") else _issuer_multiples(val, annual, by_id, ev))


def case_block(val: Mapping[str, Any], ev: dict[str, Row], *, valuation_reasons: Sequence[str] = ()) -> str:
    """Render cases or point readers to the grade when it already explains their absence."""
    if val.get("scenarios") and not val.get("research_only"):
        return _modeled_cases(cast(ScenarioResult, val), ev)
    reason = val.get("research_only", "")
    reasons = [reason] if reason else [*val.get("case_problems", {}).values(), *val.get("problems", [])]
    reasons = reasons or ["No saved cases."]
    out = f"<p><strong>{'No valuation offered.' if reason else 'Valuation not available.'}</strong></p>"
    if set(reasons).issubset(valuation_reasons):
        return out + '<p>See the <a href="#valuation-grade">valuation grade</a> for the reason.</p>'
    return out + _withheld({"unavailable": reasons}, ev, "report:scenarios", grade=False)


def _projected_sales(rows: list[dict[str, Any]]) -> str:
    if len(rows) != 11 or any("revenue" not in row or not row.get("end") for row in (rows[0], rows[-2])):
        return ""
    periods = (f"{esc(amount(r['revenue'], 'USD'))} for the {'remainder of the fiscal year' if r.get('duration', 1) < 0.99 else 'fiscal year'}"
               f" ending {esc(r['end'])}" for r in (rows[0], rows[-2]))  # fmt: skip
    return f"<p>{label('Estimated')}Projected revenue is {' and '.join(periods)}.</p>"


def _cash_flow_checks(val: ScenarioResult, case: str, ev: dict[str, Row]) -> str:
    row = val["scenarios"][case]
    ref = "calc:value_per_share_" + case
    if ref not in ev or "pv_cash_flows" not in row:
        return ""
    enterprise, later, a = row["enterprise_value"], row["pv_terminal"], row["drivers"]
    text = ""
    if later > enterprise > 0:
        text = f"<p>{esc(_LABELS['all_value_later'])}</p>"
    elif enterprise > 0:
        formula = f"100 × terminal PV ({later!r}) ÷ operating value ({row['pv_cash_flows']!r} + {later!r})"
        share = calculated_cell(ev, f"calc:terminal_share_{case}", "Terminal share of operating value",
                                100 * (later / enterprise), "percent", formula, [ref])  # fmt: skip
        text = f"<p>Cash flows after the forecast account for {share} of operating value.</p>"
    checks: list[tuple[str, dict[str, float]]] = []
    if case == "lower" and a["revenue_growth"] == a["terminal_growth"] < 0:
        checks.append(("stable", {"terminal_growth": 0.0}))
    elif a["terminal_growth"] > 0:
        rate = competitive_capital(a["operating_margin"], a["tax_rate"], a["discount_rate"])
        checks.append(("competitive", {LONG_RUN: rate}))
    if case == "base" and a["tax_rate"] < FEDERAL_TAX_RATE:  # past losses or credits hold a rate down only for a time
        fair = competitive_capital(a["operating_margin"], FEDERAL_TAX_RATE, a["discount_rate"])
        checks.append(("taxed", {"tax_rate": FEDERAL_TAX_RATE, LONG_RUN: min(a[LONG_RUN], fair)}))
    for key, changes in checks:
        if all(math.isclose(rate, a[driver]) for driver, rate in changes.items()):
            continue
        try:
            price = case_price(val, case, **changes)
        except (ArithmeticError, ValueError):
            continue
        question = _LABELS["case_tests"][key].format(amount(abs(a["revenue_growth"]), "percent"))
        changed = " and ".join(f"{driver.replace('_', ' ')} to {rate!r}%" for driver, rate in changes.items())
        formula = f"Reprice the {CASE_NAMES[case].lower()} case changing only {changed}."
        value = calculated_cell(ev, f"calc:{key}_{case}", question, price, "usd_per_share", formula, [ref])
        text += f"<p>{question}, the value is {value} per share.</p>"
    return text


def _modeled_cases(val: ScenarioResult, ev: dict[str, Row]) -> str:
    start, shares = val["starting_state"], val["shares"]
    baseline = (
        f"Revenue {amount(start['revenue'], 'USD')}, operating margin {amount(start['margin'] * 100, 'percent')}"
        if "revenue" in start else f"Opening common equity {amount(start['value'], 'USD')}"
    )  # fmt: skip
    start_level = weakest(ev.get(i, {}).get("confidence", "Standard") for i in start["inputs"])
    out = [
        f"<p>{esc(val['method']).capitalize()} · {esc(val.get('discount_anchor') or val['valuation_date'])} measurement · "
        f"Filing cutoff {esc(val['knowledge_cutoff'][:10])}</p>",
        "<h3>Shared starting financials</h3>",
        f"<p>{label(start_level)}{cite(start['inputs'], esc(baseline), ev)} · {esc(start['period'])}.</p>",
        f"<p>{label(str(shares.get('confidence', 'Standard')))}{cite(shares['inputs'], esc(amount(shares['value'], 'shares').removesuffix(' shares')), ev)} "
        f"{esc(share_caption(shares))}.</p>",
    ]
    bridge = val.get("equity_bridge", {})
    omitted = bridge.get("omitted", {})
    for note in dict.fromkeys(cast(list[str], val.get("estimates", []))):
        filed = omitted["inputs"] if note == omitted.get("note") else []
        out.append(f"<p>{label('Estimated')}{cite(filed, esc(note), ev)}</p>")
    if components := bridge.get("components", []):
        out.append("<details><summary>Common equity bridge</summary><ul>")
        for row in components:
            component = f"{row['name']} {amount(row['value'], 'USD')}"
            basis = f" {esc(readable_text(row['basis']))}" if row.get("confidence") == "Estimated" and row.get("basis") else ""  # fmt: skip
            out.append(
                f"<li>{label(row.get('confidence', 'Standard'))}{cite(row['inputs'], esc(component), ev)} as of {esc(row.get('period_end', bridge.get('period_end', '')))}.{basis}</li>"
            )
        out.append("</ul>" + items(list(bridge.get("treatments", {}).values())) + "</details>")
    out.append(f"<p class='note'>{_LABELS['case_tests']['note']}</p><div class='cards cases'>")
    base = base_case["per_share"] if (base_case := val["scenarios"].get("base")) else 0
    for case in SCENARIOS:
        out.append(f"<article class='card'><h3>{CASE_NAMES[case]}</h3>")
        if (row := val["scenarios"].get(case)) is None:
            out.append(f"<p>{esc(val.get('case_problems', {}).get(case, 'Case value unavailable.'))}</p></article>")
            continue
        out.append(
            f"<span class='case-value'>{cite(['calc:value_per_share_' + case], esc(amount(row['per_share'], 'usd_per_share')), ev)}</span>"
            "<p>Estimated value per common share</p>"
        )
        if case != "base" and (delta := row.get("delta_from_base")) is not None:
            diff = f" · {rounded(delta / base * 100, 1, signed=True, grouping=False)}%" if base > 0 else ""
            out.append(f"<p>{'+' if delta > 0 else ''}{amount(delta, 'usd_per_share')} vs. base{diff}</p>")
        if (signed := row.get("enterprise_value", 0.0) + bridge.get("value", 0.0)) < 0 and row["per_share"] == 0:
            counted = bridge.get("omitted", {}).get("cases", {}).get(case)
            more = f" With the investments that it leaves out, it would be {amount(counted, 'usd_per_share')}." if counted else ""  # fmt: skip
            out.append(
                f"<p>Debt and other claims exceed the value of the business by {amount(-signed, 'USD')}, so the model value is $0.{more}</p>"
            )
        out.append(_projected_sales(row["rows"]) + _cash_flow_checks(val, case, ev))
        if row["rows"] and "period_return_on_opening_equity" in (first := row["rows"][0]) and first["duration"] < 1:
            out.append(f"<p>Return on opening equity for the remainder of the year {amount(first['period_return_on_opening_equity'], 'percent')}. "
                       f"Annualized return {amount(first['effective_annual_return_on_opening_equity'], 'percent')}.</p>")  # fmt: skip
        out.append("</article>")
    return "".join(out) + "</div>" + _assumptions_table(val, ev)


def _assumptions_table(val: ScenarioResult, ev: dict[str, Row]) -> str:
    head = "<h3>Assumptions and rates</h3><div class='wrap'><table><thead><tr><th scope='col'>Assumption</th>"
    out = [head + "".join(f"<th scope='col' class='n'>{CASE_NAMES[c]}</th>" for c in SCENARIOS) + "</tr></thead>"]
    for name, assumption in val["assumptions"].items():
        title = name.replace("_", " ").replace("roe", "return on equity").capitalize()
        out.append(f"<tbody class='assumption'><tr><th scope='row'>{esc(title)}</th>")
        for case in SCENARIOS:
            spec = assumption["cases"][case]
            market = spec["source_type"] == "market"
            kind = str(val.get("market_rate", {}).get("confidence", "Standard")) if market else "Estimated"
            value = cite([f"assumption:{name}"], amount(spec["value"], "percent"), ev)
            origin = "Market inputs" if market else "Filing evidence"
            outcome = val["scenarios"].get(case)
            if outcome and (delta := outcome.get("driver_delta_from_base", {}).get(name)):
                change = rounded(delta, 1, signed=True, grouping=False)
                value += f"<br><small>{change} percentage points vs. base</small>"
            out.append(f"<td class='n'>{label(kind)}{value}<br><small>{origin}</small></td>")
        out.append(f"</tr><tr><td colspan='4'>{esc(readable_text(assumption['reason']))}</td></tr></tbody>")
    out.append("</table></div>")
    if val["method"] == "discounted cash flow to the firm":
        out.append("<p class='note'>Each year's cash flow is discounted from the middle of its period, since cash arrives "
                   "through the year, and the value after year ten on the same basis.</p>")  # fmt: skip
    rejected = [
        f"<li>{esc(name.replace('_', ' ').capitalize())}, {esc(row['end'])} · "
        f"{cite(row['inputs'], amount(row['value'], 'percent'), ev)}. {esc(row['formula'])}. {esc(row['rejection'])}</li>"
        for name, assumption in val["assumptions"].items()
        for row in assumption.get("rejected_observations", [])
    ]
    if rejected:
        out.extend(("<h4>Historical observations excluded from the forecast</h4><ul>", *rejected, "</ul>"))
    return "".join(out)
