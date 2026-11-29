"""Presentation of the saved business rubric and dated valuation cases."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from html import escape
from typing import Any, cast
from urllib.parse import urlsplit

from . import reader, scorecard
from .assumptions import SCENARIOS
from .figures import METRICS, fmt, rounded
from .input_confidence import weakest
from .market_metrics import long_date
from .narrative_checks import style_amounts
from .scenario_model import comparable_model_quote
from .scenario_records import ScenarioResult
from .scorecard_types import CalculatedScorecard, Factor, Grade, MarketGrade, ScorecardView, UnboundMarketGrade
from .valuation import CASE_NAMES

SLOT_NAMES = {
    "retention": "Customer retention and switching costs",
    "pricing": "Pricing durability",
    "cost_distribution": "Cost and distribution advantage",
    "controls_audit": "Controls and audit",
    "rights_related": "Shareholder rights and related parties",
    "delivery": "Delivery on commitments",
}
Row = dict[str, Any]
FINANCIAL_LABELS = {
    "Sector-normalized operating margin": "Operating margin",
    "Three-year free cash flow margin": "Three-year free cash flow as a share of revenue",
    "Three-year (operating cash flow - cash capex) / common earnings": "Three-year free cash flow as a share of common earnings",
}
FILING_ITEMS = {
    "1": "Business description",
    "1A": "Risk factors",
    "3": "Legal proceedings",
    "5": "Shareholder and market information",
    "7": "Management discussion",
    "9": "Changes in accountants",
    "9A": "Internal controls",
    "10": "Directors and governance",
    "12": "Beneficial ownership",
    "13": "Related-party transactions and independence",
}
BODY_NUMBER = re.compile(
    r"(?<![\w.+-])(?P<dollar>-?\$)?(?P<number>-?\d[\d,]*(?:\.\d+)?(?:e[+-]?\d+)?)"
    r"(?P<unit>%| (?:USD(?:/shares?)?|shares)(?![\w/])|(?(dollar)(?![\d.,])|(?!)))",
)
MONEY_RANGE = re.compile(r"\$([\d,.]+)(\s*(?:[-–—]|\bto\b)\s*)\$?([\d,.]+)\s*([mb])(?:illion)?\b", re.I)


def esc(value: Any) -> str:
    """Escape a value for HTML text or attribute content."""
    return escape(str(value))


def label(origin: str) -> str:
    """Render a label for the supplied evidence origin."""
    return f'<span class="origin">{esc(origin)}</span>'


def source_url(url: Any) -> str:
    """Return a safe source URL or an empty string."""
    if url == "https://www.secform4.com/insider-trading/2087546.htm":
        return "https://www.sec.gov/Archives/edgar/data/909832/000090983226000098/xslF345X06/form4.xml"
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
    if unit == "shares":
        return f"{rounded(value / 1e6, 1, absolute=5e-7)} million shares"
    if unit in ("multiple", "ratio"):
        return rounded(value, 1) + ("×" if unit == "multiple" else "")
    if unit == "usd_per_share" or unit.endswith("/shares"):
        prefix = "$" if unit in ("usd_per_share", "USD/shares") else unit.split("/")[0] + " "
        return f"{'-' if value < 0 else ''}{prefix}{rounded(abs(value), 2)}"
    if abs(value) >= 1e12:
        return f"{'-' if value < 0 else ''}{'$' if unit.upper() == 'USD' else unit + ' '}{rounded(abs(value) / 1e12, 2)} trillion"
    return fmt(value, unit).replace(".0 million", " million")


def readable_text(text: str) -> str:
    """Format explicit units in saved prose for display alone."""

    def replace(match: re.Match[str]) -> str:
        """Normalize a matched figure while preserving readable dollar amounts."""
        unit = match["unit"].strip()
        value = float(match["number"].replace(",", ""))
        if match["dollar"] == "-$":
            value = -value
        if unit.startswith("USD/"):
            return amount(value, "usd_per_share") + " per share"
        if not unit and abs(value) < 1e6:
            return match[0]
        return amount(value, "percent" if unit == "%" else unit or "USD")

    text = MONEY_RANGE.sub(lambda m: f"${m[1]} {m[4]}illion{m[2]}${m[3]} {m[4]}illion", text)
    return BODY_NUMBER.sub(replace, style_amounts(text))


def detail(ev: dict[str, Row], ref: str, title: str, text: str, inputs: list[str]) -> str:
    """Put technical notes behind a readable evidence link."""
    ev[ref] = {"t": "judgment", "label": title, "text": text, "inputs": inputs}
    return cite([ref], esc(title), ev)


# Match stable parts of saved reasons, including reasons from older reports.
# fmt: off
_PLAIN_REASONS = (
    ('carrying borrowings could not|no filed borrowing balance', 'The filings do not establish how much the company owed on{}'),
    ('overlap with carrying borrowings|finance leases and borrowings|overlap between current borrowings|finance lease liabilities cannot', 'The filings do not show how lease payments fit into the reported debt{}'),
    ('conflicting .*borrowing components|borrowing and finance lease balances', 'The debt figures in the filings cannot be used together{}'),
    ('aligned operating profit and sales|starting revenue and margin', 'Comparable operating profit and sales figures are missing for the period ending{}'),
    ('no comparable common share count|diluted share counts require|filed split multiplier', 'The share counts cannot be compared across reporting dates{}'),
    ("diluted shares require|annual report's diluted share counts", 'The latest annual report lacks enough share counts to measure how the number of shares changed'),
    ('revenue is unavailable on one concept|revenue business perimeter|material acquisition', 'Sales figures are missing or cover different parts of the company across years'),
    ('revenue cagr|cagr requires|positive denominator|arithmetic falls', 'The figures cannot support a reliable calculation'),
    ('unmatched fiscal-year|fiscal-year (start|gap)|consecutive filed fiscal year|fiscal calendar|verified comparable fiscal year', 'The filings lack a reliable set of matching reporting periods{}'),
    ('common cash dividends|completed common buybacks', 'The filings lack the dividend or share buyback figures needed for this grade'),
    ('same-period external industrial debt', 'Debt, cash and assets for the company outside its financing business could not be confirmed for the same date'),
    ('no filed cash and equivalents|cash and (short-term investment balances|current liquid investments)', 'The filings lack usable cash and short-term investment figures{}'),
    ('common book equity|nonfinite common equity', 'The filings do not establish the net assets belonging to common shareholders{}'),
    ('filed .*could not be established|uncertainty in .*could move the base value', 'The filings lack a reliable balance for an item that affects share value{}'),
    ('binding cet1|same-approach stress', "The bank's capital figures could not be checked against its required minimum"),
    ('average loans require', 'The filings lack comparable loan balances'),
    ('no eligible (?!observations)|changes accounting basis|conflicting (scope|or unsupported)|scope or amount', 'The financial figures needed for this grade are missing or cannot be compared{}'),
    ('required saved filing inventory', "Parts of the company's filings needed for this grade are missing"),
    ('checklist candidates|no substantiated economic finding|no eligible observations', 'The filings provide too little confirmed evidence for this grade'),
    ('previously checked findings|conflicting evidence prevents', 'Evidence that could change this grade is missing or conflicts with other findings'),
    ('financial rubric|business rubric|valuation route|insurance equity valuation|outside the supported routes|valuation not supported', 'This type of company needs a different grading method'),
    ('rate depends on an estimated input', 'The rate used to value the shares relies on an estimate'),
    ('discount rate|beta|risk-free|treasury|weight debt and equity|derive the cost of capital', 'The rate needed to value the shares could not be verified'),
    ('reconciled positive base value', 'A reliable share value and a matching closing price are required'),
    ('loss-making baseline', 'The company is operating at a loss and its filings do not support a forecast of a return to profit'),
    ('denominator|model(?:-date)? share basis|filed share basis could not|listed security .* common share count', 'The closing price could not be matched to the shares used to calculate their value'),
    ('technical history|full year of comparable|daily bars|split events', 'A full year of reliable closing prices that account for stock splits is missing'),
    ('exchange|sec listing|symbol|issuer cik|instrument metadata', "The price record could not be matched to the company's listing"),
    ('market data is disabled', 'This report did not use stock market data'),
    ('yahoo finance|market cutoff', 'The stock price data needed for this grade could not be confirmed'),
    ('saved model', 'The saved model does not match the verified inputs'),
    ('saved (scorecard|market)', 'The saved grade could not be checked against the evidence for this report'),
)
# fmt: on


def _plain_reason(reasons: Sequence[str], *, grade: bool = True) -> str:
    if failed := [r for r in reasons if re.match(r"(?:Bear|Base|Bull) case unavailable\.", r)]:
        return " ".join(failed) + (" The grade is withheld." if grade else "")
    if reasons and reasons[0].startswith(("Common shares on the ", "Filed shares times the ", "Uncertainty in borrowing cost ",
        "The filing treats shares held by consolidated entities as treasury stock", "The filings lack a complete dated share count ")):  # fmt: skip
        return reasons[0]
    groups: dict[str, list[str]] = {}
    for reason in reasons:
        template = next((text for pattern, text in _PLAIN_REASONS if re.search(pattern, reason, re.I)), "")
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
        template = template.removesuffix(" on{}").removesuffix(" for the period ending{}")
    return template.format(when) + "." + (" The grade is withheld to avoid guessing." if grade else "")


def _withheld(row: Mapping[str, Any], ev: dict[str, Row], ref: str, *, grade: bool = True) -> str:
    reason = row.get("reason", "")
    reasons = row.get("unavailable") or [reason]
    audit = "\n".join(dict.fromkeys(filter(None, [reason, *reasons])))
    evidence = detail(ev, ref, "Grade evidence" if grade else "Scenario evidence", audit, [])
    return f"<p>{esc(_plain_reason(reasons, grade=grade))} {evidence}</p>"


def grade_coverage(grade: Grade) -> str:
    """Describe how much of the weighted grade has supporting evidence."""
    return f"{amount(grade['coverage'], 'percent')} weighted coverage"


def grade_text(grade: Grade) -> str:
    """Return the display label for a grade and its evidence range."""
    if grade["status"] != "graded":
        return "Grade withheld"
    if grade["letter"]:
        return str(grade["letter"])
    return " to ".join(cast(list[str], grade["band_range"]))


def _grade_label(key: str, text: str) -> str:
    tag = "strong" if key == "business" else "b"
    return f'<{tag} data-grade="{esc(key)}">{esc(text)}</{tag}>'


def grades_present(score: ScorecardView, html: str) -> bool:
    """Check each available grade against its visible label in the rendered report."""
    if score["status"] != "calculated":
        return False
    grades = {"business": score["business"], "fundamentals": score["fundamentals"]}
    grades.update((f["id"], f["grade"]) for f in score["factors"])
    grades.update((name, row["grade"]) for name, row in score["market"].items() if row["status"] == "graded")
    return all(_grade_label(key, grade_text(g)) in html for key, g in grades.items() if g["status"] == "graded")


def grade_stats(grade: Grade) -> str:
    """Format a grade's coverage and score bounds."""
    return (
        (f"{grade['confidence']} confidence · " if grade.get("confidence") else "")
        + f"{grade['lower']!r} to {grade['upper']!r} points out of 100 · "
        f"{grade['coverage']:g}% coverage ({grade['observed_weight']:g} of {grade['weight']:g} weight)"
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
    accession, cik = record.get("accession"), str(record.get("cik", "")).lstrip("0")
    source = sources.get(record.get("source", ""), {})
    url = record.get("url") or source.get("url")
    form = record.get("form") or source.get("form")
    if form == "XBRL":
        form = next((s["form"] for s in sources.values() if s.get("accession") == accession and s.get("form")), "")
    title = "Form " + form if form else "SEC filing"
    if cik.isdecimal() and accession and accession.replace("-", "").isdecimal():
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"
    return link(url, f"{title} filed {filed}" if (filed := record.get("filed")) else title)


def finding(record: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render a qualitative finding with its filing reference and excerpt."""
    inputs = record.get("inputs", [])
    excerpt = detail(ev, "report:finding:" + record["fingerprint"], "Filed passage", record["passage"], inputs)
    reason = esc(readable_text(record["reason"]))
    kind = "Calculated" if inputs else "AI judgment"
    return f"<li>{label(kind)}{esc(record.get('stance', 'context').capitalize())} · {reason} ({filing(record, sources)} · {excerpt})</li>"


def items(values: list[str], heading: str = "") -> str:
    """Render the supplied list items and optional heading."""
    if not values:
        return ""
    title = f"<h4>{esc(heading)}</h4>" if heading else ""
    return title + "<ul>" + "".join(f"<li>{esc(readable_text(v))}</li>" for v in dict.fromkeys(values)) + "</ul>"


def financial_input(row: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render a financial input with its period and source."""
    a = row.get("authority") or {}
    name = METRICS.get(row["metric"], row["metric"].replace("_", " ").capitalize())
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
        f"<p>{_grade_label(details['id'], grade_text(grade))} · {grade_coverage(grade)}</p>",
    ]
    details_link = detail(
        ev,
        "report:factor:" + details["id"],
        "Factor evidence",
        "\n".join(
            [
                grade_stats(grade),
                *(f"{k}: {details[k]}" for k in ("value", "unit", "score", "weight") if k in details),
                *dict.fromkeys([details["reason"], *details.get("unavailable", [])]),
                *(str(details[k]) for k in ("notes", "positive", "negative") if k in details),
                *(
                    f"{slot['id']}: {slot['score']} points; {slot['inventory_gaps']}"
                    for slot in details.get("slots", [])
                ),
            ]
        ),
        [*details.get("calculation_ids", []), *(i["id"] for i in details.get("inputs", []))],
    )
    result.append(f"<p class='note'>{details_link}</p>")
    if grade["status"] != "graded":
        result.append(f"<p>{esc(_plain_reason(details.get('unavailable') or [details['reason']]))}</p>")
    if value:
        result.append(f"<p>{cite(details['calculation_ids'], esc(plain_measure(details)), ev)}</p>")
    if details.get("slots"):
        for slot in details["slots"]:
            result.append(f"<h4>{esc(SLOT_NAMES[slot['id']])}</h4>")
            if slot["score"] is not None or grade["status"] == "graded":
                reason = (
                    readable_text(slot["reason"])
                    if slot["score"] is not None
                    else _plain_reason([slot["reason"]], grade=False)
                )
                result.append(f"<p>{esc(reason)}</p>")
            findings = {
                f["fingerprint"]: f for f in [*slot["findings"], *slot["adverse"], *slot.get("checked_resolutions", [])]
            }
            if findings:
                result.append("<ul>" + "".join(finding(f, sources, ev) for f in findings.values()) + "</ul>")
            gaps = [FILING_ITEMS.get(gap, gap) for gap in slot["inventory_gaps"]]
            result.append(items(gaps, "Missing filing evidence"))
            for source in slot["searches"]:
                if sources.get(source["source"], {}).get("form") == "DEF 14A":
                    result.append(f"<p>{filing(source, sources)}</p>")
            candidate_links = []
            for candidate in slot.get("candidates", []):
                if candidate["id"] in slot["unresolved_hits"] and candidate["sightings"]:
                    s = candidate["sightings"][0]
                    excerpt = detail(ev, "report:unresolved:" + candidate["id"], "Read passage", s["passage"], [])
                    candidate_links.append(f"<li>{filing(s, sources)} · {excerpt}</li>")
            if candidate_links:
                links = "".join(candidate_links)
                result.append(f"<details><summary>Unresolved filing passages</summary><ul>{links}</ul></details>")
    else:
        for key, title in (("positive", "Supports the grade"), ("negative", "Weighs against the grade"), ("notes", "Reading the result")):  # fmt: skip
            notes = [n for n in details.get(key, []) if "points before weighting" not in n and "point anchors" not in n]
            result.append(items(notes, title))
        if evidence := details.get("evidence"):
            result.append("<ul>" + "".join(finding(f, sources, ev) for f in evidence) + "</ul>")
        if inputs := details.get("inputs"):
            result.append(
                "<details><summary>Financial inputs and filing dates</summary><ul>"
                + "".join(financial_input(i, sources, ev) for i in inputs)
                + "</ul></details>"
            )
    return "".join(result) + "</article>"


def measure_name(factor: Mapping[str, Any]) -> str:
    """Derive the reader label from the saved rubric's measurement wording."""
    name = factor["label"].removesuffix(" (general anchors)")
    return FINANCIAL_LABELS.get(name, name.replace(" CAGR", " growth, annualized").replace(" / ", " as a share of "))


def plain_measure(factor: Mapping[str, Any]) -> str:
    """Pair the saved measurement's meaning with its reader-facing value."""
    return f"{measure_name(factor)} was {observation(factor)}" if observation(factor) else measure_name(factor)


def explain(score: CalculatedScorecard, company: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Put the issuer's main observed economics and qualitative evidence next to the headline."""
    factors: list[Mapping[str, Any]] = list(score["factors"])
    measured = [f for f in factors if f.get("score") is not None]
    economic = ""
    if measured:
        best, weakest = max(measured, key=lambda f: f["score"]), min(measured, key=lambda f: f["score"])
        text = f"For {company['name']}, the strongest measured factor was {factor_name(cast(Factor, best)).lower()}. {plain_measure(best)}."
        if best is not weakest:
            text += f" {factor_name(cast(Factor, weakest))} was the weakest. {plain_measure(weakest)}."
        economic = f"<p>{label('Calculated')}{esc(text)}</p>"
        context = next((v for v in [*best["positive"], *weakest["negative"]] if "points before weighting" not in v), "")
        if context:
            economic += f"<p>{label('Calculated')}{esc(readable_text(context))}</p>"
    findings: list[Row] = []
    for f in factors:
        for s in f.get("slots", []):
            findings.extend(s["adverse"] or [x for x in s["findings"] if x["stance"] in ("favorable", "mixed")])
    head = list({f["fingerprint"]: f for f in findings}.values())
    head.sort(key=lambda f: f["stance"] != "adverse")
    if head:
        if any(f.get("checker") == "synthetic fixture" for f in head):
            economic += "<p class='note'>Fixture report. Semantic verdicts were supplied by a test.</p>"
        economic += "<ul>" + "".join(finding(f, sources, ev) for f in head[:2]) + "</ul>"
    return economic


def scorecard_block(score: ScorecardView, company: Row, sources: dict[str, Row], ev: dict[str, Row]) -> str:
    """Render the scorecard and register its evidence in the panel."""
    out = ['<section class="assessment" aria-labelledby="business-grade"><h2 id="business-grade">Business grade</h2>']
    if score["status"] != "calculated":
        out.append(_withheld(score, ev, "report:business"))
        if score["status"] == "unbound" and score.get("market"):
            out.append(_market_grade_block(score["market"], ev))
        return "".join(out) + "</section>"
    business = score["business"]
    grade = _grade_label("business", grade_text(business))
    meta = detail(
        ev,
        "report:rubric",
        "Grading methodology",
        f"Rubric {score['rubric_version']} · Evidence cutoff {score['cutoff']} · SEC CIK {score['cik']}\n"
        f"Business: {grade_stats(business)}\nFundamentals: {grade_stats(score['fundamentals'])}",
        [],
    )
    out.append(f"<div class='grade'>{label('Calculated')}{grade}<span>{esc(grade_coverage(business))}</span></div>")
    if business["status"] != "graded":
        out.append(_withheld(business, ev, "report:business"))
    elif not business["letter"]:
        out.append(
            "<p>Missing evidence leaves more than one possible grade band. "
            "The range shows the lowest and highest attainable scores.</p>"
        )
    out.append(
        f"<p class='note'>{meta}"
        + (f" · Fiscal year ended {esc(score['fiscal_year_end'])}" if score["fiscal_year_end"] else "")
        + f" · Reports in {esc(score['currency'])}</p>"
    )
    out.append(explain(score, company, sources, ev))
    g = score["fundamentals"]
    out.append(
        f"<h2 id='fundamentals'>Fundamentals and factors</h2><p>{label('Calculated')}Fundamentals {_grade_label('fundamentals', grade_text(g))}"
        f" · {grade_coverage(g)}</p>"
    )
    if g["status"] == "conflict":
        out.append("<p>Conflicting financial figures prevent a reliable grade.</p>")
    elif g["status"] == "withheld":
        out.append("<p>At least four financial factors need verified figures to give a grade.</p>")
    out.append("<div class='cards'>")
    out.extend(factor_block(f, sources, ev) for f in score["factors"])
    return "".join(out) + "</div>" + _market_grade_block(score["market"], ev) + "</section>"


def _market_grade_block(market: Mapping[str, MarketGrade | UnboundMarketGrade], ev: dict[str, Row]) -> str:
    out = [
        "<h2 id='market-grades'>Market grades</h2><p>Valuation and price trend are scored independently of business quality.</p>"
        "<div class='cards'>"
    ]
    for key, row in market.items():
        title = "Valuation" if key == "valuation" else "Price trend"
        out.append(f"<article class='card' id='{key}-grade'><h3>{title}</h3>")
        if row["status"] == "unavailable":
            out.append("<p><b>Grade withheld</b></p>" + _withheld(row, ev, f"report:market:{key}"))
        elif (raw := row["value"]) is None:
            out.append(f"<p>{_grade_label(key, str(row['letter']))} · {esc(row['reason'])}</p>")
        else:
            info = row["inputs"][0]
            value = amount(raw, "multiple" if key == "valuation" else "percent")
            evidence = detail(ev, f"report:market:{key}", "Grade evidence", str(row), [])
            grade = f"<p>{_grade_label(key, str(row['letter']))} · {value} · {evidence}</p>"
            if key == "valuation":
                quote = info["price"]
                gap = 100 * (raw - 1)
                spread = f"{amount(abs(gap), 'percent')} {'premium' if gap > 0 else 'discount'}" if gap else "at parity"
                rank = "Retrospective rank" if info["reference"]["retrospective"] else "Rank"
                sample = "the development sample built using the current valuation policy"
                if info["reference"]["frozen_at"] == scorecard.LEGACY_VALUATION_REFERENCE["frozen_at"]:
                    sample = "the legacy development sample, which used 52-week betas and uncapped growth"
                out.append(
                    f"<p>Price versus base · {spread}.</p>{grade}"
                    f"<p>{rank} against {sample}.</p>"
                    f"<p>Closing price {amount(quote['price'], 'usd_per_share')} on {esc(row['price_date'])} · "
                    f"{link(quote.get('source_url') or quote['source'], 'Price source')}</p>"
                    f"<p>Estimated base value {amount(info['per_share'], 'usd_per_share')} as of {esc(info['model_date'])}.</p>"
                )
                if comparison := info.get("bridge_comparability"):
                    out.append(
                        f"<p>Filed measurement confidence {esc(info['measurement_confidence'])}. "
                        f"Bridge comparability {esc(comparison)}. Model assumptions Estimated. "
                        f"Market-value cross-check {esc(info['capitalization_check'])}.</p>"
                    )
                    if comparison == "Estimated":
                        timing = "before" if info["model_date"] < row["price_date"] else "after"
                        out.append(
                            f"<p>The balance sheet is dated {esc(info['model_date'])}, "
                            f"{info['balance_to_close_days']} days {timing} the close on {esc(row['price_date'])}.</p>"
                        )
            else:
                series = link(row.get("source_url") or info["source"], "Price source")
                unit = info["currency"] + "/shares"
                out.append(
                    f"{grade}<p>Split-adjusted price return before dividends. "
                    f"{amount(info['opening'], unit)} to {amount(info['closing'], unit)} from "
                    f"{esc(info['start'])} to {esc(info['end'])} · {series}</p>"
                )
            out.extend(f"<p>{esc(reason)}</p>" for reason in row["unavailable"])
        out.append("</article>")
    return "".join(out) + "</div>"


def _calculated_cell(
    ev: dict[str, Row], ref: str, title: str, value: float, unit: str, formula: str, inputs: list[str]
) -> str:
    display = amount(value, unit)
    ev[ref] = dict(
        t="calc", label=title, value=value, display=display, exact=f"{value!r} {unit}", formula=formula, inputs=inputs
    )
    return cite([ref], esc(display), ev)


def _analyst_table(head: list[str], rows: list[str]) -> str:
    columns = "".join(f"<th scope='col'>{esc(name)}</th>" for name in head)
    return f"<div class='wrap'><table class='analyst'><thead><tr>{columns}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


def _forecast_row(end: str, basis: str, cells: list[str], estimate: bool = False) -> str:
    style = " class='forecast'" if estimate else ""
    values = "".join(f"<td class='n'>{cell}</td>" for cell in cells)
    return f"<tr{style}><th scope='row'>{esc(end)}</th><td>{basis}</td>{values}</tr>"


def _annual_forecast(val: Row, annual: dict[tuple[str, str], Row], calcs: dict[str, Row], ev: dict[str, Row]) -> str:
    heading = "<h3>Annual results and base-case forecast</h3>"
    currency = val.get("currency", "USD")
    model = val.get("scenarios", {}).get("base", {})
    projected = [r for r in model.get("rows", []) if r.get("end") and "revenue" in r]
    fields = ("revenue", "operating_margin", "fcff")
    units = (currency, "percent", currency)
    names = ("Revenue", "Operating margin", "Free cash flow to the firm")
    dates = sorted(end for metric, end in annual if metric == "revenue")[-3:]
    rows = []
    for end in dates:
        rev = annual["revenue", end]
        cells = [cite([rev["id"]], esc(amount(rev["value"], currency)), ev)]
        for field, unit in zip(fields[1:], units[1:], strict=True):
            calc = calcs.get(f"{field}_{end}")
            cells.append(cite(["calc:" + calc["id"]], esc(amount(calc["value"], unit)), ev) if calc else "Unavailable")
        rows.append(_forecast_row(end, "Historical", cells))
    model_inputs = ["calc:value_per_share_base"] if "calc:value_per_share_base" in ev else []
    for row in projected if model_inputs else []:
        end = row["end"]
        period = "Remainder of fiscal year (forecast)" if row["duration"] < 0.99 else "Base-case forecast"
        cells = [
            _calculated_cell(ev, f"forecast:{key}:{end}", f"Base case {title.lower()} through {end}",
                             row[key], unit, "Saved base-case discounted cash flow projection", model_inputs)
            for key, unit, title in zip(fields, units, names, strict=True)
        ]  # fmt: skip
        rows.append(_forecast_row(end, period, cells, estimate=True))
    start = val.get("starting_state", {}).get("end", val.get("valuation_date", ""))
    note = "An annual discounted cash flow forecast is unavailable for this report."
    if projected and model_inputs:
        note = f"Forecast rows show base-case estimates using financials dated {esc(start)}."
    if dates:
        note = (
            "For historical rows, revenue comes from filings. Operating margin and free cash flow "
            f"to the firm are calculated. {note}"
        )
    table = _analyst_table(["Period ended", "Basis", *names], rows) if rows else ""
    return heading + table + f"<p class='note'>{note}</p>"


def _issuer_multiples(val: Row, annual: dict[tuple[str, str], Row], calcs: dict[str, Row], ev: dict[str, Row]) -> str:
    market, shares, bridge = (val.get(k) or {} for k in ("market_relative", "shares", "equity_bridge"))
    heading = "<h3>Issuer trading multiples</h3>"
    close_id = "calc:fiscal_close_price"
    price = market.get("observation") or {}
    close = price.get("price", 0)
    anchor, year, currency = (val.get(k, "") for k in ("valuation_date", "fiscal_anchor", "currency"))
    quoted = (market.get("close"), market.get("date"), market.get("valuation_date"))
    quote_bound = close_id in ev and comparable_model_quote(val, price) and quoted == (close, price["date"], anchor)
    year = year if quote_bound and year <= anchor else ""
    share_ids = shares.get("inputs", [])
    filed_basis = f"{val.get('ticker')}:economic-common:{shares.get('period_end')}"
    shares_bound = (
        quote_bound
        and shares.get("value", 0) > 0
        and (shares.get("period_end") == anchor or (val.get("scenarios") and val.get("share_basis") == filed_basis))
    )
    equity = close * shares["value"] if shares_bound and share_ids and all(i in ev for i in share_ids) else None
    equity_id, enterprise_id = "calc:issuer_equity", "calc:issuer_enterprise"
    if equity is not None:
        formula = f"Closing share price ({close!r}) × {_share_caption(shares)} ({shares['value']!r})"
        _calculated_cell(ev, equity_id, "Common equity market value", equity, currency, formula, [close_id, *share_ids])
    bridge_ids = bridge.get("inputs", [])
    bridge_bound = bridge.get("currency") == currency and bridge.get("period_end") == anchor
    enterprise = (
        equity - bridge["value"]
        if equity is not None and bridge_bound and bridge_ids and all(i in ev for i in bridge_ids)
        else None
    )
    if enterprise is not None:
        formula = f"Common equity market value ({equity!r}) − signed common equity bridge ({bridge['value']!r}). "
        formula += bridge["formula"] + ". " + " ".join(bridge.get("treatments", {}).values())
        _calculated_cell(
            ev, enterprise_id, "Estimated enterprise value", enterprise, currency, formula, [equity_id, *bridge_ids]
        )
    eps = annual.get(("diluted_eps", year), {}) if len(shares.get("classes", [])) <= 1 else {}
    revenue = annual.get(("revenue", year), {})
    ebitda, fcf = (calcs.get(f"{key}_{year}", {}) for key in ("ebitda", "free_cash_flow"))
    rows = []
    ratios = (
        ("pe", "P/E", close, close_id, eps, "Diluted earnings per share", "Closing share price ÷ diluted earnings per share"),
        ("ev_ebitda", "EV/EBITDA", enterprise, enterprise_id, ebitda, "EBITDA", "Estimated enterprise value ÷ EBITDA"),
        ("ev_sales", "EV/sales", enterprise, enterprise_id, revenue, "Revenue", "Estimated enterprise value ÷ revenue"),
        ("fcf_yield", "Free cash flow yield", equity, equity_id, fcf, "Free cash flow",
         "100 × (cash from operations − capital spending) ÷ common equity market value"),
    )  # fmt: skip
    for key, title, top, top_id, bottom, measure, formula in ratios:
        is_yield = key == "fcf_yield"
        bottom_id = ("calc:" if key in ("ev_ebitda", "fcf_yield") else "") + bottom.get("id", "")
        if not quote_bound:
            result = "A comparable dated closing price is unavailable."
        elif top is None and equity is None:
            result = "Dated common shares are unavailable."
        elif top is None:
            result = "The bridge could not be used for this dated market comparison."
        elif not bottom or bottom_id not in ev:
            result = f"{measure} is unavailable for the comparable fiscal year."
        elif not is_yield and bottom["value"] <= 0:
            result = f"{measure} must be positive."
        else:
            value = 100 * bottom["value"] / top if is_yield else top / bottom["value"]
            unit = "percent" if is_yield else "multiple"
            result = _calculated_cell(ev, "calc:issuer_" + key, title, value, unit, formula, [top_id, bottom_id])
            if key.startswith("ev_") or is_yield and shares.get("confidence") == "Estimated":
                result += " estimated"
        rows.append(f"<tr><th scope='row'>{title}</th><td>{result}</td></tr>")
    if quote_bound:
        filed_later = any((f.get("authority") or {}).get("filed", "") > price["date"] for f in (eps, revenue))
        heading += (
            f"<p>Closing price {amount(close, 'usd_per_share')} on {esc(price['date'])}. "
            f"Financials for the fiscal year ended {esc(year)}. "
            + ("Retrospective comparison. The annual figures were filed after the price date. " if filed_later else "")
            + "</p>"
        )
    return heading + _analyst_table(["Measure", "Value or reason withheld"], rows)


def analyst_tables(val: Row, figures: list[Row], calcs: list[Row], ev: dict[str, Row]) -> str:
    """Render the annual model comparison and issuer-only trading multiples with their inputs."""
    cutoff = val.get("fiscal_anchor", "9999")
    currency = val.get("currency") or next((f.get("currency") for f in figures if f.get("currency")), "USD")
    annual: dict[tuple[str, str], Row] = {}
    for f in figures:
        if (
            f["period_type"] == "fiscal_year"
            and f.get("currency") == currency
            and f["period_end"] <= cutoff
            and f["id"] in ev
            and not f.get("confidence_blocker")
        ):
            annual.setdefault((f["metric"], f["period_end"]), f)
    by_id = {k["id"]: k for k in calcs if "calc:" + k["id"] in ev}
    forecast = _annual_forecast({**val, "currency": currency}, annual, by_id, ev)
    return forecast + _issuer_multiples(val, annual, by_id, ev)


def case_block(val: Mapping[str, Any], ev: dict[str, Row], *, valuation_reasons: Sequence[str] = ()) -> str:
    """Render cases or point readers to the grade when it already explains their absence."""
    if val.get("scenarios") and not val.get("research_only"):
        return _modeled_cases(cast(ScenarioResult, val), ev)
    reason = val.get("research_only", "")
    reasons = [reason] if reason else [*val.get("case_problems", {}).values(), *val.get("problems", [])]
    reasons = reasons or ["No saved cases."]
    title = "No valuation offered." if reason else "Scenario values withheld."
    out = f"<p><strong>{title}</strong></p>"
    if set(reasons).issubset(valuation_reasons):
        return out + '<p>See the <a href="#valuation-grade">valuation grade</a> for the reason.</p>'
    return out + _withheld({"unavailable": reasons}, ev, "report:scenarios", grade=False)


def _projected_sales(rows: list[dict[str, Any]]) -> str:
    if len(rows) != 11 or any("revenue" not in row or not row.get("end") for row in (rows[0], rows[-2])):
        return ""
    periods = (f"{esc(amount(r['revenue'], 'USD'))} for the period ending {esc(r['end'])}" for r in (rows[0], rows[-2]))
    return f"<p>{label('Estimated')}Projected revenue is {' and '.join(periods)}.</p>"


def _share_caption(shares: Mapping[str, Any]) -> str:
    """Identify the date or duration of the selected valuation denominator."""
    basis = ("diluted weighted-average common shares for the period ended" if shares.get("diluted")
             else "common shares outstanding at")  # fmt: skip
    equivalents = f" in Class {shares['share_class']} equivalents" if shares.get("share_class") else ""
    return f"{basis} {shares['period_end']}{equivalents}"


def _modeled_cases(val: ScenarioResult, ev: dict[str, Row]) -> str:
    start, shares = val["starting_state"], val["shares"]
    baseline = (
        f"Revenue {amount(start['revenue'], 'USD')}, operating margin {amount(start['margin'] * 100, 'percent')}"
        if "revenue" in start else f"Opening common equity {amount(start['value'], 'USD')}"
    )  # fmt: skip
    start_level = weakest(ev.get(i, {}).get("confidence", "Standard") for i in start["inputs"])
    out = [
        f"<p>{esc(val['method']).capitalize()} · {esc(val['valuation_date'])} measurement · "
        f"Filing cutoff {esc(val['knowledge_cutoff'][:10])}</p>",
        "<h3>Shared starting financials</h3>",
        f"<p>{label(start_level)}{cite(start['inputs'], esc(baseline), ev)} · {esc(start['period'])}.</p>",
        f"<p>{label(str(shares.get('confidence', 'Standard')))}{cite(shares['inputs'], esc(amount(shares['value'], 'shares')), ev)} "
        f"{esc(_share_caption(shares))}.</p>",
    ]
    for note in dict.fromkeys(cast(list[str], val.get("estimates", []))):
        out.append(f"<p>{label('Estimated')}{esc(note)}</p>")
    bridge = val.get("equity_bridge", {})
    if components := bridge.get("components", []):
        out.append("<details><summary>Common equity bridge</summary><ul>")
        for row in components:
            component = f"{row['name']} {amount(row['value'], 'USD')}"
            basis = f" {esc(readable_text(row['basis']))}" if row.get("confidence") == "Estimated" and row.get("basis") else ""  # fmt: skip
            out.append(
                f"<li>{label(row.get('confidence', 'Standard'))}{cite(row['inputs'], esc(component), ev)} as of {esc(row.get('period_end', bridge.get('period_end', '')))}.{basis}</li>"
            )
        out.append("</ul>" + items(list(bridge.get("treatments", {}).values())) + "</details>")
    span = list(val.get("range", {}).values())
    if span != sorted(span):
        out.append("<p>The calculated case values fall out of bear-to-bull order.</p>")
    out.append("<div class='cards cases'>")
    base = base_case["per_share"] if (base_case := val["scenarios"].get("base")) else 0
    for case in SCENARIOS:
        out.append(f"<article class='card'><h3>{CASE_NAMES[case]}</h3>")
        row = val["scenarios"].get(case)
        if row is None:
            out.append(f"<p>{esc(val.get('case_problems', {}).get(case, 'Case value unavailable.'))}</p></article>")
            continue
        out.append(
            f"<span class='case-value'>{cite(['calc:value_per_share_' + case], esc(amount(row['per_share'], 'usd_per_share')), ev)}</span>"
            f"<p>Estimated value per common share</p>"
        )
        if case != "base" and (delta := row.get("delta_from_base")) is not None:
            diff = f" · {rounded(delta / base * 100, 1, signed=True, grouping=False)}%" if base > 0 else ""
            out.append(f"<p>{'+' if delta > 0 else ''}{amount(delta, 'usd_per_share')} vs. base{diff}</p>")
        out.append(_projected_sales(row["rows"]))
        if (signed := row.get("enterprise_value", 0.0) + bridge.get("value", 0.0)) < 0 and row["per_share"] == 0:
            out.append(f"<p>Senior claims leave a {amount(-signed, 'USD')} shortfall. Common equity is $0.</p>")
        if row["rows"] and "period_return_on_opening_equity" in (first := row["rows"][0]) and first["duration"] < 1:
            out.append(f"<p>Return on opening equity for the remainder of the year {amount(first['period_return_on_opening_equity'], 'percent')}. "
                       f"Annualized return {amount(first['effective_annual_return_on_opening_equity'], 'percent')}.</p>")  # fmt: skip
        changes = [
            f"{name.replace('_', ' ').capitalize()} {amount(row['drivers'][name], 'percent')} "
            f"({rounded(delta, 1, signed=True, grouping=False)} percentage points)"
            for name, delta in row.get("driver_delta_from_base", {}).items()
            if delta
        ]
        if changes:
            out.append("<p>Drivers differing from base</p>" + items(changes))
        invalid = []
        for rule in row["invalidation"]:
            threshold = amount(rule["threshold"], "percent")
            if rule["comparison"] == "outside":
                low, high = rule["band"]
                threshold = f"{amount(low, 'percent')} to {amount(high, 'percent')}"
            invalid.append(
                f"{rule['driver'].replace('_', ' ').capitalize()} {rule['comparison']} "
                f"{threshold} in a comparable filing for the period ended {rule['period_end']}."
            )
        out.append(items(invalid, "What would invalidate the case") + "</article>")
    return "".join(out) + "</div>" + _assumptions_table(val, ev)


def _assumptions_table(val: ScenarioResult, ev: dict[str, Row]) -> str:
    out = [
        "<h3>Assumptions and rates</h3><div class='wrap'><table><thead><tr><th scope='col'>Assumption</th>"
        + "".join(f"<th scope='col'>{CASE_NAMES[case]}</th>" for case in SCENARIOS)
        + "</tr></thead><tbody>"
    ]
    for name, assumption in val["assumptions"].items():
        title = name.replace("ronic", "return on new invested capital").replace("_", " ").capitalize()
        out.append(f"<tr><th scope='row'>{esc(title)}</th>")
        for case in SCENARIOS:
            spec = assumption["cases"][case]
            market = spec["source_type"] == "market"
            kind = str(val.get("market_rate", {}).get("confidence", "Standard")) if market else "Estimated"
            value = cite([f"assumption:{name}", *spec["inputs"]], amount(spec["value"], "percent"), ev)
            origin = "Model default" if spec.get("default") else ("Market inputs" if market else "Filing evidence")
            out.append(f"<td>{label(kind)}{value}<br><small>{origin}</small></td>")
        out.append(f"</tr><tr><td colspan='4'>{esc(readable_text(assumption['reason']))}</td></tr>")
    out.append("</tbody></table></div>")
    rejected = [
        f"<li>{esc(name.replace('ronic', 'return on new invested capital').replace('_', ' ').capitalize())}, {esc(row['end'])} · "
        f"{cite(row['inputs'], amount(row['value'], 'percent'), ev)}. {esc(row['formula'])}. {esc(row['rejection'])}</li>"
        for name, assumption in val["assumptions"].items()
        for row in assumption.get("rejected_observations", [])
    ]
    if rejected:
        out.extend(("<h4>Historical observations excluded from the forecast</h4><ul>", *rejected, "</ul>"))
    return "".join(out)
