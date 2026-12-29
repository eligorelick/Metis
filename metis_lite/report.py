"""Lay out the report as one self-contained HTML file from the saved run files. No AI call."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from itertools import count
from typing import Any

from . import binding, brand, input_confidence, reader, scenario_model, scorecard_evidence, scorecard_inputs
from . import report_presentation as presentation
from .agents import cost_label, total_cost
from .assumptions import REVENUE_GROWTH_CAP
from .figures import AGENT_METRICS, EXTRA_METRICS, METRICS, Row, common_shares, fmt, one_year_apart
from .filing_types import filing_index
from .financial_factors import BOUGHT_GROWTH
from .market_metrics import price_gap
from .reference_data import REPORT_LABELS, bank_method
from .report_presentation import esc as esc
from .scorecard_types import ScorecardView
from .share_reconciliation import listed_classes
from .text import company_name, numbers_in
from .writer import MISSING, SECTIONS

CSS = """
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 var(--sans)}
main{max-width:62rem;margin:auto;padding:clamp(24px,5vw,56px) clamp(16px,4vw,32px) 100px}
h1{font:600 2.1rem/1.12 var(--serif);margin:.5em 0 .25em;overflow-wrap:anywhere}
h2{font:600 1.35rem/1.2 var(--serif);border-top:1px solid var(--rule);margin:2em 0 .7em;padding-top:.8em;scroll-margin-top:12px}
h3{font:600 .95rem/1.4 var(--sans);color:var(--muted);margin:1.5em 0 .4em}
h4{margin:1em 0 .35em}p,main ul,blockquote{max-width:70ch}main ul{padding-left:1.25em}li+li{margin-top:.35em}
.brandline{display:flex;align-items:center;justify-content:space-between;gap:10px;text-align:right}.brandline svg{height:22px;width:auto;flex:none}
.meta,.note,.small{color:var(--muted);font-size:.875em}.cover>p{margin:.65em 0 1.25em}.cover h1+.meta{max-width:none;margin:0}
.cover-data dl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 16px;margin:0}.cover-data .cover-price{margin-top:12px;grid-template-columns:1fr}
.cover-label{margin:0 0 .35em;color:var(--muted);font-size:.8em;font-weight:600}.cover-data .cover-label+dl dt{font-weight:400}
.cover-data{display:grid;grid-template-columns:3fr 4fr;gap:16px 24px;margin:0;padding:16px;
background:var(--surface);border-top:2px solid var(--accent);font-variant-numeric:tabular-nums lining-nums}
.cover-data dl>div{min-width:0;overflow-wrap:anywhere}.cover-data dt{color:var(--muted);font-weight:600;font-size:.8em}.cover-data dd{margin:.35em 0 0;font-weight:600}
.cover-data dd small{display:block;font-weight:400;color:var(--muted)}
.badge,[data-grade],.withheld-mark{display:inline-flex;align-items:center;justify-content:center;vertical-align:middle;
min-width:1.75em;height:1.75em;padding:0 .15em;border:1px solid var(--muted);border-radius:2px;color:var(--ink);font:600 1em/1 var(--sans)}
.withheld-mark{margin-right:.35em}.withheld-mark::before{content:'—' / ''}.withheld-mark+[data-grade]{display:inline;height:auto;border:0;padding:0}
.grade{display:flex;align-items:center;flex-wrap:wrap;gap:.5em;margin:1em 0}.grade .coverage{color:var(--muted)}
.notice,.judg{border-left:1px solid var(--rule);padding-left:1em}.strip{max-width:70ch}
.s{cursor:pointer}.s:not(:has(sup)),.s sup{text-decoration:underline dotted var(--muted);text-underline-offset:.2em}
.s:is(:hover,:focus-visible,.on),.s:is(:hover,:focus-visible,.on) sup{text-decoration-color:var(--accent)}
button.s{border:0;background:none;padding:0;color:inherit;font:inherit;text-align:inherit}
sup,.origin,main a,.panel a{font-size:.78em;color:var(--muted)}sup,.origin{margin-inline-end:.35em}
main a,.panel a{color:var(--accent);text-decoration:underline 1px currentColor;text-underline-offset:2px}
main a:is(:hover,:focus),.panel a:is(:hover,:focus){color:var(--accent);text-decoration-color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:.6em 0;font:.875rem/1.45 var(--sans);overflow-wrap:normal}
.n,.chart,.case-value{font-variant-numeric:tabular-nums lining-nums}
th,td{border-bottom:1px solid var(--line);padding:.5em .65em;text-align:left;vertical-align:top}
th{font-weight:600}thead th{color:var(--muted);font-size:.9em;border-bottom-color:var(--rule)}
.n,.analyst thead th:nth-child(n+3),.analyst:has(tbody th+td.n) thead th:nth-child(2){text-align:right}td.n,.analyst tbody th{white-space:nowrap}.n .origin,.n small{white-space:normal}
.panel{position:fixed;inset:auto 0 0;width:auto;max-width:none;max-height:62vh;margin:0;overflow:auto;background:var(--bg);color:var(--ink);
border:0;border-top:1px solid var(--rule);padding:16px 20px;font-size:.9rem;overflow-wrap:anywhere}
.panel::backdrop{background:transparent}.panel .x{float:right;border:1px solid var(--muted);background:var(--bg);color:inherit;
border-radius:2px;padding:5px 12px;font:600 .85rem var(--sans);cursor:pointer}
.ev{border-top:1px solid var(--line);padding:10px 0}.ev .detail,.ev blockquote{white-space:pre-line}
.ev blockquote{margin:8px 0;padding-left:12px;border-left:1px solid var(--rule)}
details{margin:.7em 0}summary{cursor:pointer;font-weight:600;font-size:.95em}
.chart{margin:1em 0}.chart svg{width:100%;height:auto;max-width:560px;font-family:var(--sans)}
.chart figcaption{font-weight:600;font-size:.875em;color:var(--muted)}
.chart rect,.chart circle,.chart text{fill:var(--ink)}.chart rect.neg{fill:var(--neg)}
.chart polyline{stroke:var(--ink)}.chart text.ax{fill:var(--muted)}.chart line{stroke:var(--rule)}
.assessment,ul.small{overflow-wrap:anywhere}.cover-data .small{font-size:.875rem;margin:1em 0 0}.cover-data a{font-size:inherit}.cards{display:grid;gap:0 24px;grid-template-columns:repeat(2,minmax(0,1fr))}
.card{padding:.75em 0;border-top:1px solid var(--line);min-width:0}.card h3{margin:0 0 .5em}.card p{margin:.5em 0}
.cases{grid-template-columns:repeat(3,minmax(0,1fr));gap:0 16px}.cases .card{border:0}.cases h3{text-transform:uppercase;border-bottom:1px solid var(--rule);padding-bottom:.45em}
.case-value{display:block;text-align:right;font-size:1.15em;font-weight:600}
@media(min-width:900px){.panel{left:auto;right:20px;bottom:20px;width:460px;border:1px solid var(--rule)}}
@media screen and (max-width:680px), print and (max-width:760px){.cover-data{grid-template-columns:1fr}.cards,.cases{grid-template-columns:1fr}}
@media screen and (max-width:480px){table{font-size:.8rem}th,td{padding:.45em .3em}.assumption .origin{display:block}.analyst tbody th,.analyst td.n{white-space:normal}}
@page{size:auto;margin:18mm 16mm;font:9pt 'Schibsted Grotesk',system-ui,sans-serif;color:#575a5e;
@bottom-right{content:'Page ' counter(page) ' of ' counter(pages)}}
@media print{
:root,:root[data-theme]{color-scheme:light}body{font-size:11pt}main{max-width:none;padding:0}
.cover-data{column-gap:8px;print-color-adjust:exact}
.panel,.tapnote{display:none!important}.s,.s:not(:has(sup)),.s sup{text-decoration:none;cursor:auto}
h2,h3,h4,summary,figcaption,thead{break-after:avoid}tr,figure,blockquote,.cover-data,.assumption{break-inside:avoid}
.cards,.cases{display:block}.wrap{overflow:visible}.analyst,.price-test,.cases .card{break-inside:avoid}
table{table-layout:fixed;font-size:8pt}thead{display:table-header-group}
th,td,td.n,.analyst tbody th{white-space:normal;overflow-wrap:anywhere;padding:4px}
details::details-content{content-visibility:visible}
}
"""
JS = """
const E=JSON.parse(document.getElementById('ev').textContent);const P=document.getElementById('panel');
function esc(t){return String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function item(id,seen){const e=E[id];if(!e||seen.has(id))return '';seen.add(id);
const source=e.url?` · <a href="${esc(e.url)}" target="_blank" rel="noopener">open source</a>`:'';
const sub=()=>e.inputs.map(i=>item(i,seen)).join('');if(e.t==='assumption'){const how=e.how==='derived'?
['worked out by code','How it was worked out']:e.how==='convention'?['a stated convention','What it is']:
['analyst judgment','Reason given by the valuation agent (judgment; only the claims below were checked)'];
return `<div class="ev"><b>Assumption (${how[0]})</b>: ${esc(e.label)}, ${esc(e.values)}<br>${how[1]}: ${esc(e.reason)}`+
(e.inputs.length?sub():e.how?'':'<br><span class="note">None of the claims this reason cites passed the checks.</span>')+'</div>'}if(e.t==='calc'){return `<div class="ev"><b>${e.inputs.length?'Calculated':'Market data'}</b>: `+
`${esc(e.label)} = <b>${esc(e.display)}</b>`+(e.exact?`<br>Exact value: ${esc(e.exact)}`:'')+
`<br><span class="note">Formula: ${esc(e.formula)}</span>${source}`+sub()+'</div>'}
if(e.t==='judgment')return `<div class="ev"><b>${esc(e.label)}</b><div class="detail">${esc(e.text)}</div>`+sub()+'</div>';
let h=`<div class="ev"><b>${esc(e.origin)} · ${esc(e.title)}</b>${source}<br>${esc(e.text)}`;
if(e.context)h+=`<blockquote>${esc(e.context)}</blockquote>`;
h+=(e.locations||[]).map(x=>`<p><a href="${esc(x.url)}" target="_blank" rel="noopener">Filing passage</a> · ${esc(x.where)}</p><blockquote>${esc(x.text)}</blockquote>`).join('');
h+=`<blockquote><b>${esc(e.passage_origin)}</b> ${esc(e.passage)}</blockquote><span class="note">Exact passage confirmed in the saved copy by code. `+
`Checked as supported by ${esc(e.checker)}${e.why?': '+esc(e.why):''}.</span></div>`;return h}
function show(s){document.querySelectorAll('.on').forEach(x=>x.classList.remove('on'));s.classList.add('on');
const ids=s.dataset.c.split(' ').filter(Boolean);P.innerHTML='<button class="x" aria-label="Close">Close</button>'+
(ids.length?ids.map(i=>item(i,new Set())).join(''):'<p>No source: this cell records that nothing was found.</p>');
const x=P.querySelector('.x');x.onclick=()=>P.close();P.onclose=()=>{P.classList.remove('open');s.classList.remove('on');s.focus()};
P.showModal();P.classList.add('open')}
P.onkeydown=ev=>{if(ev.key!=='Tab')return;const stops=P.querySelectorAll('button,a[href]');
const first=stops[0],last=stops[stops.length-1];if(document.activeElement===(ev.shiftKey?first:last)){
ev.preventDefault();(ev.shiftKey?last:first).focus()}};
document.querySelectorAll('[data-c]').forEach(s=>{s.onclick=()=>show(s);if(s.tagName==='BUTTON')return;
s.tabIndex=0;s.setAttribute('role','button');s.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();s.click()}}});
"""


# The reader sees each concept once under its ordinary name; the model's statement-level lines stay in the panel.
TABLE_METRICS = [*AGENT_METRICS, *EXTRA_METRICS, "finance_lease_total", "operating_lease_total", "common_shares_outstanding",
                 "managed_net_interest_income", "ffo", "normalized_ffo"]  # fmt: skip
FALLBACK = {"cash_taxes": "cash_taxes_paid", "interest_expense": "statement_interest"}
HISTORICAL_CALCS = REPORT_LABELS["historical_calcs"]


def figures_table(figs: list[Row], calcs: list[Row], *, ticker: str = "") -> str:
    """Render filing figures and their historical calculations in an annual table and a latest interim table."""
    # Several filed components share the working-capital metric in one period, so no single cell can show it.
    figs = [f for f in figs if not f.get("confidence_blocker") and f["metric"] != "operating_capital_change"]
    years = sorted({f["period_end"] for f in figs if f["period_type"] == "fiscal_year"})[-5:]
    if not years:
        return "<p class='note'>No headline figures passed the checks.</p>"
    listed = listed_classes(ticker.upper().replace(".", "-"), [x for f in figs for x in f.get("common_listings", [])])
    multi = any(len(f.get("share_classes", [])) > 1 for f in figs)
    by_period: dict[tuple[str, str, str], Row] = {}
    for figure in scorecard_inputs.with_spending_totals(figs):
        balance = figure["period_type"] == "balance_sheet_date"  # shown at the year or quarter end it falls on
        for kind in ("fiscal_year", "quarter") if balance else (figure["period_type"],):
            key = figure["metric"], kind, figure["period_end"]
            previous = by_period.setdefault(key, figure)
            if key[0] == "diluted_eps" and figure is not previous:
                security, prior = ((f.get("authority") or {}).get("security_class") for f in (figure, previous))
                if (listed == {security} and security != prior) or (security and not prior):
                    by_period[key] = figure
    by_calc = {k["id"]: k for k in calcs}
    levels = {f["id"]: f.get("confidence", "Standard") for f in figs}

    def _level(ids: list[str]) -> str:  # the weakest confidence among a cell's inputs
        return input_confidence.weakest(levels.get(i, "Estimated") for i in ids)

    def _cell(ref: str, origin: str, amount: str) -> str:
        return f'<td class="n"><button type="button" class="s" data-c="{esc(ref)}">{presentation.label(origin)}{esc(amount)}</button></td>'

    def grid(columns: list[tuple[str, str]]) -> str:
        """One row per figure with a cell per (period type, period end) column, labelling missing cells."""
        annual = columns[0][0] == "fiscal_year"

        def _row(title: str, cells: dict[tuple[str, str], str]) -> str:
            values = "".join(cells.get(col, "<td class='n note'>—</td>") for col in columns)
            return f"<tr><th>{title}</th>{values}</tr>" if cells else ""

        rows = []
        for metric in TABLE_METRICS:
            cells = {}
            point = metric == "common_shares_outstanding"
            for col in columns:
                if metric == "common_shares_outstanding":
                    if col[0] != "year_to_date" and (shares := common_shares(figs, col[1])):
                        amount = fmt(shares["value"], "shares")
                        if unit := shares.get("ratio_unit_class"):
                            amount += f" in Class {unit} equivalents"
                        cells[col] = _cell(" ".join(shares["ids"]), _level(shares["ids"]), amount)
                elif f := by_period.get((metric, *col)) or by_period.get((FALLBACK.get(metric, ""), *col)):
                    point = f["period_type"] == "balance_sheet_date"
                    origin = levels[f["id"]] + (" · " + reader.LABEL if f.get("reader_verification") else "")
                    amount = presentation.amount(f["value"], f["unit"])
                    if metric == "diluted_eps":
                        security = (f.get("authority") or {}).get("security_class")
                        if security and security != "common" and listed != {security}:
                            equivalent = " equivalent" if f.get("eps_equivalent") else ""
                            amount += f" per Class {security}{equivalent} share"
                        elif multi and not security:
                            amount += " (filed share class unspecified)"
                    ids = f["inputs"] if metric == "capital_expenditures" else [f["id"]]
                    cells[col] = _cell(" ".join(ids), "Calculated" if len(ids) > 1 else origin, amount)
            if point and cells:  # a balance has no year-to-date value
                cells |= {col: "<td class='n note'>—</td>" for col in columns if col[0] == "year_to_date"}
            basis = f" <span class='small'>({'as of date shown' if point else 'year ended'})</span>"
            rows.append(_row(esc(METRICS[metric]) + (basis if annual or point else ""), cells))
        for prefix, label in (HISTORICAL_CALCS if annual else {}).items():
            cells = {}
            for col in columns:
                if k := by_calc.get(f"{prefix}_{col[1]}"):
                    amount = presentation.amount(k["value"], k["unit"])
                    cells[col] = _cell("calc:" + k["id"], _level(k.get("figure_inputs", [])), amount)
            rows.append(_row(label, cells))
        heads = (end if annual else f"{binding.PERIODS[kind].capitalize()} {end}" for kind, end in columns)
        head = "".join(f"<th class='n'>{esc(heading)}</th>" for heading in heads)
        return f"<div class='wrap'><table><thead><tr><th>Figure</th>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"

    table = grid([("fiscal_year", y) for y in years])
    if interim := _latest_interim(figs, years[-1]):
        table += "<h4>Latest quarter and year to date</h4>" + grid(interim)
    revisions = dict.fromkeys(
        _restatement(f)
        for f in figs
        if f["period_end"] in years and f.get("confidence_reason", "").startswith(input_confidence.RESTATED)
    )
    if revisions:
        table += f"<details><summary>Restated history</summary><ul>{''.join(revisions)}</ul></details>"
    return table + ("<p class='note'>Figures come from the company's SEC filings; every rate, margin and total is "
                    "calculated from them. Tap a cell to see its passage.</p>")  # fmt: skip


def _latest_interim(figs: list[Row], last_year: str) -> list[tuple[str, str]]:
    """Each latest quarter or year to date after the last fiscal year, preceded by its prior-year comparative."""
    columns, quarter = list[tuple[str, str]](), set[tuple[str, str]]()
    for kind in ("quarter", "year_to_date"):
        rows = [f for f in figs if f["period_type"] == kind and f["metric"] in METRICS]
        end = max((f["period_end"] for f in rows), default="")
        latest = {(end, f.get("period_start") or "") for f in rows if f["period_end"] == end}
        if end > last_year and not latest <= quarter:  # a first-quarter year to date is that quarter
            prior = sorted({f["period_end"] for f in rows if one_year_apart(f["period_end"], end)})
            columns += [(kind, e) for e in [*prior[-1:], end]]
        quarter = latest
    return columns


def _restatement(row: Row) -> str:
    observations = re.findall(r"(\d{4}-\d\d-\d\d) \(([\d-]+)\): ([^;]+)", row["confidence_reason"])
    cik = row.get("authority", {}).get("cik", row.get("issuer", ""))
    history = " → ".join(
        f"{esc(presentation.readable_text(value))} ({presentation.filing({'cik': cik, 'accession': acc, 'filed': day}, {})})"
        for day, acc, value in observations
    )
    name = METRICS.get(row["metric"], row["metric"].replace("_", " "))
    return f"<li>{esc(name)} for {esc(row['period_end'])}. {history or 'The latest eligible filing is shown.'}</li>"


def model_rate_block(val: Row, ev: Row) -> str:
    """Render the company-rate evidence and model comparison."""
    if not (record := val.get("market_rate")):
        return ""
    if record["status"] == "unavailable":
        evidence = presentation.detail(ev, "report:discount_rate", "Rate evidence", record["reason"], [])
        return f"<p class='note'>No discount rate, so no case values. {evidence}</p>"
    names = REPORT_LABELS["rate_labels"]
    rows = []
    for k in val.get("calcs", []):
        if k["id"] in names:
            cell = presentation.cite(["calc:" + k["id"]], presentation.amount(k["value"], k["unit"]), ev)
            rows.append(presentation.analysis_row(names[k["id"]] or k["label"], [cell]))
    price = record["quote"]
    basis = presentation.cite(
        ["market:model_quote", "market:model_treasury", "market:model_beta"], "Market inputs and share basis", ev
    )
    table = presentation.analyst_table(["Input or calculation", "Value"], rows)
    return (f"<h3>Company-specific discount rate</h3>{table}"
            f"<p>Estimated rate for all three cases <strong>{presentation.amount(record['rate']['base'], 'percent')}</strong>. "
            f"Measured on {esc(record['model_date'])} using the {presentation.amount(price['price'], 'usd_per_share')} "
            f"close on {esc(price['date'])} · {presentation.link(price.get('source_url') or price['source'], 'Price source')} · {basis}</p>"
            "<p class='note'>Some filings may have become available after the model date.</p>")  # fmt: skip


def sensitivity_block(val: Row) -> str:
    """Render the base case at other discount rates and long-run growth rates."""
    if not (grid := val.get("sensitivity")) or not grid.get("per_share"):
        return ""

    def headings(values: list[float]) -> list[str]:
        """Label the middle column or row as the base input."""
        names = [presentation.amount(v, "percent") for v in values]
        names[len(names) // 2] += " (base)"
        return names

    rate, growth = (grid[k].replace("_", " ") for k in ("rate", "growth"))
    header = [f"{rate.capitalize()} down, {growth} across", *headings(grid["growths"])]
    rows: list[str] = []
    for title, row in zip(headings(grid["rates"]), grid["per_share"], strict=True):
        cells = ["—" if v is None else fmt(v, "usd_per_share") for v in row]
        if len(rows) == len(grid["rates"]) // 2:
            cells[len(row) // 2] = f"<b>{cells[len(row) // 2]}</b>"
        rows.append(presentation.analysis_row(title, cells))
    floor = REPORT_LABELS["case_tests"]["floor"] if any(0 in row for row in grid["per_share"]) else ""
    return (f"<h3>Model value per share at other rates (base scenario, Estimated)</h3>{presentation.analyst_table(header, rows)}"
            f"<p class='note'>Only these two rates change, and with them any limit on new capital that follows from the discount rate. A dash marks an invalid combination.{floor}</p>")  # fmt: skip


def _model_dates(val: Row) -> str:
    model, anchor = val["valuation_date"], val.get("discount_anchor")
    if anchor and anchor != model:
        return f"discounted to {esc(anchor)}, with net cash of that date · latest balance sheet {esc(model)}"
    return esc(model)


def _return_line(val: Row, price: Row, ref: str, ev: Row) -> str:
    """Set the yearly return the model requires beside the one the close gives if the base case comes true."""
    base = val["scenarios"]["base"]
    bank, words = "common_equity" in base, REPORT_LABELS["return_test"]
    rate, growth = scenario_model.RATES[bank]
    low, high = base["drivers"][growth] + 1.1, 50.0  # just above the smallest gap between the two that has a value
    found, relation = scenario_model.price_match(val, price["price"], rate, low, high)
    if found is None:
        text = words["none"].format(price["date"], relation, words["on"][bank], *(f"{v:.1f}%" for v in (low, high)))
    else:
        inputs = ["calc:value_per_share_base", ref]
        cell = presentation.calculated_cell(
            ev, "calc:grade_return", words["title"], found, "percent", words["how"], inputs
        )
        text = words["found"].format(price["date"], words["on"][bank], cell)
    required = presentation.cite([f"assumption:{rate}"], presentation.amount(base["drivers"][rate], "percent"), ev)
    more = relation.startswith("above") or (found is not None and found < val["market_rate"]["treasury"]["rate"])
    return f"<p>{text} {words['required'].format(required)}{words['more'] if more else ''}</p>"


def market_block(val: Row, grade: Mapping[str, Any], ev: Row) -> str:
    """Compare dated closes at the same base assumptions, reusing the verified model-date solution."""
    base = val.get("scenarios", {}).get("base")
    if not base or grade.get("status") != "graded" or "calc:value_per_share_base" not in ev:
        return ""
    driver, low, high = scenario_model.price_driver(base)
    bank = driver == "return_on_equity"
    title = "Target return on common equity" if bank else "Initial annualized sales growth"
    quotes = []
    latest = grade["inputs"][0]["price"] if grade.get("inputs") else {}
    if scenario_model.comparable_model_quote(val, latest) and latest["date"] == grade.get("price_date"):
        quotes.append(("Valuation grade", latest, presentation.valuation_close(latest, ev), "calc:grade_implied"))
    anchor = val.get("market_relative", {}).get("observation", {})
    ref = "calc:fiscal_close_price"
    if ref in ev and scenario_model.comparable_model_quote(val, anchor) and latest.get("date") != anchor["date"]:
        quotes.append(("Model inputs", anchor, ref, "calc:implied_" + driver))
    rows = []
    for purpose, price, ref, solution in quotes:
        close = presentation.cite([ref], presentation.amount(price["price"], "usd_per_share"), ev)
        if (value := ev.get(solution, {}).get("value")) is None:
            value, relation = scenario_model.price_match(val, price["price"], driver, low, high)
            result = f"Price {relation} from {low:g}% to {high:g}%"
            if value is not None:
                formula = f"Vary only {title.lower()} until the base value matches the close on {price['date']}."
                inputs = ["calc:value_per_share_base", ref]
                presentation.calculated_cell(ev, solution, title, value, "percent", formula, inputs)
        if value is not None:
            result = presentation.cite([solution], presentation.amount(value, "percent"), ev)
            if not bank and abs(value) > REVENUE_GROWTH_CAP:
                result += f" (outside ±{REVENUE_GROWTH_CAP:g}%)"
        rows.append(presentation.analysis_row(price["date"], [close, result], purpose))
    if not rows:
        return ""
    table = presentation.analyst_table(["Close date", "Used for", "Price", title], rows)
    rate = presentation.amount(base["drivers"][driver], "percent")
    path = REPORT_LABELS["price_test"][driver]
    return (f"<div class='price-test'><h3 id='price-check'>What would match the share price?</h3><p>{title} is {rate} in the base case. "
            f"{path}</p>{table}{_return_line(val, quotes[0][1], quotes[0][2], ev)}<p class='note'>Only this input changes. The model uses "
            f"the same financial inputs ({_model_dates(val)}). The model cannot establish a consensus forecast.</p></div>")  # fmt: skip


def shown_rivals(rows: list[Row]) -> list[Row]:
    """The company and each rival with at least one verified measure."""
    measures = ("revenue", "growth", "margin", "pe")
    return [r for i, r in enumerate(rows) if not i or any((r.get(k) or {}).get("cites") for k in measures)]


def rival_block(rows: list[Row], left_out: Sequence[tuple[str, str]] = ()) -> str:
    """The company and its named rivals on the same measures, with who is missing and why."""
    cols = [("revenue", "Revenue, latest year"), ("growth", "Growth"),
            ("margin", rows[0].get("margin_kind", "Operating margin") if rows else ""), ("pe", "P/E, latest close")]  # fmt: skip
    rows = shown_rivals(rows)
    if not rows:
        return ""
    head = "".join(f"<th class='n'>{esc(t)}</th>" for _, t in cols)
    body = ""
    for r in rows:  # a rival's name cites the claim that names it as a rival
        name = esc(r["name"])
        if cites := (r.get("basis") or {}).get("cites"):
            name = f'<button type="button" class="s" data-c="{esc(" ".join(cites))}">{name}</button>'
        year = f"<br><span class='note'>{esc('year to ' + r['year'])}</span>" if r["year"] else ""
        cells = "".join(_text_cell(r.get(k) or {}, numeric=True) for k, _ in cols)
        body += f"<tr><th scope='row'>{name}{year}</th>{cells}</tr>"
    note, why = "", REPORT_LABELS["rival_left_out"]
    care = [(r["name"], said) for r in rows for key, _ in cols for said in (r.get(key) or {}).get("notes", [])]
    for lead, pairs in (
        ("How each rival was identified: ", [(r["name"], r["basis"]["text"]) for r in rows[1:]]),
        ("Read with care: ", care),
        ("Named rivals left out: ", [(name, why[reason]) for name, reason in left_out]),
    ):
        groups: dict[str, list[str]] = {}
        for name, text in pairs:
            groups.setdefault(text, []).append(name)
        if said := "; ".join(f"{', '.join(names)}: {text}" for text, names in groups.items() if not numbers_in(text)):
            note += f"{lead}{esc(said)}. "
    bank = REPORT_LABELS["bank_comparison"] if cols[2][1] == "Net margin" else ""
    return (f"<h3>The company and its named rivals</h3><div class='wrap'><table><thead><tr><th>Company</th>{head}</tr>"
            f"</thead><tbody>{body}</tbody></table></div><p class='note'>{note}Revenue, growth and margin come from "
            f"each company's own annual report. {bank}{REPORT_LABELS['peer_comparison']}</p>")  # fmt: skip


def _bars(points: list[tuple[str, float, str]], title: str, line: bool = False) -> str:
    if len(points) < 2:
        return ""
    w, h, pad = 520, 190, 34
    vals = [v for _, v, _ in points]
    lo, hi = min(0.0, min(vals)), max(0.0, max(vals))
    span = (hi - lo) or 1.0
    step = (w - 2 * pad) / len(points)

    def y(v: float) -> float:
        """Map a chart value to its vertical SVG coordinate."""
        return pad + (hi - v) / span * (h - 2 * pad)

    parts = [f'<line x1="{pad}" x2="{w - pad}" y1="{y(0):.1f}" y2="{y(0):.1f}" stroke="#9aa3ad" class="axis"/>']
    xy = []
    for i, (label, v, disp) in enumerate(points):
        cx = pad + step * (i + 0.5)
        if line:
            xy.append(f"{cx:.1f},{y(v):.1f}")
            parts.append(f'<circle cx="{cx:.1f}" cy="{y(v):.1f}" r="3.5" fill="#1f5fa8"/>')
        else:
            top, bottom = sorted((y(v), y(0)))
            parts.append(f'<rect x="{cx - step * 0.3:.1f}" y="{top:.1f}" width="{step * 0.6:.1f}" '
                         f'height="{max(bottom - top, 1):.1f}" fill="{"#1f5fa8" if v >= 0 else "#b4462f"}" class="{"" if v >= 0 else "neg"}"/>')  # fmt: skip
        parts.append(f'<text x="{cx:.1f}" y="{(y(v) - 6) if v >= 0 else (y(v) + 14):.1f}" text-anchor="middle" '
                     f'font-size="11">{esc(disp)}</text>')  # fmt: skip
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 8}" text-anchor="middle" font-size="11" fill="#5b6575" class="ax">{esc(label)}</text>'
        )
    if line:
        parts.insert(1, f'<polyline points="{" ".join(xy)}" fill="none" stroke="#1f5fa8" stroke-width="2"/>')
    return (
        f"<figure class='chart'><figcaption>{esc(title)}</figcaption><svg viewBox='0 0 {w} {h}' role='img' "
        f"aria-label='{esc(title)}' font-family='system-ui,sans-serif'>{''.join(parts)}</svg></figure>"
    )


def charts(figs: list[Row], calcs: list[Row], bank: bool = False) -> str:
    """Revenue, operating margin and free cash flow over the years available, from kept figures and code."""
    observations = {
        (f["period_end"], f["value"], f.get("period_start"), str(f.get("issuer") or "").lstrip("0"), f.get("currency"))
        for f in figs
        if f["metric"] == "revenue" and f["period_type"] == "fiscal_year" and not f.get("confidence_blocker")
    }
    rev = sorted((end, value) for end, value, *_ in observations)
    by_id = {k["id"]: k for k in calcs}
    if bank:
        rev = sorted((k["id"].rsplit("_", 1)[1], k["value"]) for k in calcs if k["id"].startswith("total_revenue_2"))
    margin = [(e, by_id[f"operating_margin_{e}"]) for e, _ in rev if f"operating_margin_{e}" in by_id]
    fcf = [(e, by_id[f"free_cash_flow_{e}"]) for e, _ in rev if f"free_cash_flow_{e}" in by_id]
    currency = next((f["currency"] for f in figs if f["metric"] == "revenue" and f.get("currency")), "usd")
    got = [_bars([(e[:7], v, fmt(v, currency).replace(" billion", "bn").replace(" million", "m")) for e, v in rev],
                 "Revenue by fiscal year end (from the filings)"),
           _bars([(e[:7], k["value"], presentation.amount(k["value"], k["unit"])) for e, k in margin], "Operating margin by fiscal year end (calculated)",
                 line=True),
           _bars([(e[:7], k["value"], fmt(k["value"], k["unit"]).replace(" billion", "bn").replace(" million", "m"))
                  for e, k in fcf], "Free cash flow by fiscal year end (calculated)")]  # fmt: skip
    return f"<div class='charts'>{''.join(got)}</div>" if any(got) else ""


def _source_title(src: Row, fallback: str) -> str:
    title = src.get("title") or re.sub(r"^https?://|[?#].*", "", presentation.source_url(src.get("url"))) or fallback
    if src.get("bridge_table"):
        return f"{title.partition(': ')[0]} · {'Item 8' if src['form'] == '10-K' else 'Financial statements'}"
    if src.get("kind") == "web":
        title += f" · Published {day}" if (day := src.get("published")) else " · Publication date unavailable"
    if saved := src.get("fetched"):
        title += " · Saved " + str(saved).replace("T", " ", 1).replace("+00:00", " UTC")
    return title


def _panel_evidence(kept: list[Row], sources: Row, c: Row, calcs: list[Row], val: Row, filed: Row | None = None) -> Row:
    ev: Row = {}
    filed = filed or {}
    for ref, x in ({x["id"]: x for x in kept} | filed).items():
        src = sources.get(x["source"], {})
        entry = ev[ref] = {"t": "claim", "text": x.get("text", ""), "passage": x["passage"], "context": "\n".join(t for t in (x.get("near", ""), x.get("context", "")) if t),
                       "title": _source_title(src, src.get("url", "")), "url": presentation.source_url(src.get("url")),
                       "passage_origin": "Filed" if src.get("kind") == "sec" else "Web source",
                       "origin": "Calculated" if x.get("derivation") else "AI judgment",
                       "checker": x.get("checker", ""), "why": x.get("check_reason", "")}  # fmt: skip
        if a := filed.get(ref) or x.get("authority"):
            issuer = x.get("company") or c["name"]
            entry["origin"] = "Filed"
            if x["source"] == scorecard_inputs.SOURCE:
                entry["url"] = filing_index(a) or entry["url"]
            if ref in filed:
                when = f"from {a['start']} to" if a.get("start") else "as of"
                metric = (a.get("metric") or a["basis"]).replace("_", " ")
                entry["text"] = f"{issuer} · {metric.replace('cet1', 'CET1')} {when} {a['end']} · {binding.display(a)}"
                entry["checker"] = "Code, independently rebuilt from the dated filing"
                entry["why"] = a["basis"]
            else:
                entry["text"] = binding.figure_phrase({**a, "period_type": x["period_type"]}, issuer) + "."
            entry["context"] = (
                f"Exact filing value {a['value']!r} {a['unit']}. SEC CIK {a['cik']}. "
                f"Accession {a['accession']}, filed {a['filed']}. " + entry["context"]
            )
            if proof := x.get("reader_verification"):
                entry["origin"] = reader.LABEL
                entry["context"] += " " + reader_attribution(proof)
                entry["locations"] = _reader_locations(x, sources)
    record = val.get("market_rate", {})
    for key, field, amount in (("treasury", "date", "rate"), ("beta", "end", "raw"), ("quote", "date", "price")):
        if record.get("status") == "derived" and (row := record.get(key)):
            ev[f"market:model_{key}"] = dict(t="calc", label=f"{key.capitalize()} observation on {row[field]}",
                display=str(row[amount]), formula=row["source"], inputs=[],
                url=presentation.source_url(row.get("source_url") or row["source"]))  # fmt: skip
    for k in calcs + val.get("calcs", []):  # before the assumptions, which may cite calculations
        ev.update(k.get("market") or {})  # the saved closes behind the price measures
        ev["calc:" + k["id"]] = {"t": "calc", "label": k["label"], "value": k["value"], "display": k["display"], "exact": f"{k['value']!r} {k['unit']}",
                                 "formula": k["formula"], "inputs": k["inputs"]}  # fmt: skip
    for name, a in (val.get("assumptions") or {}).items():
        how = "derived" if a.get("derived") or a.get("cases") else "convention" if a.get("convention") else ""
        ev["assumption:" + name] = {"t": "assumption", "label": name.replace("_", " "), "reason": a["reason"], "how": how,
                                    "values": f"bear {a['lower']!r}%, base {a['base']!r}%, bull {a['upper']!r}%",
                                    "inputs": [e for e in a.get("evidence", []) if e in ev]}  # fmt: skip
    return ev


def _restore_evidence_aliases(score: Row, kept: list[Row], ev: Row) -> None:
    bound = {json.dumps(x["authority"], sort_keys=True): x["id"] for x in kept if x.get("authority")}
    for factor in score.get("factors", []):
        for row in factor.get("inputs", []):
            if row["id"] not in ev and (ref := bound.get(json.dumps(row.get("authority"), sort_keys=True))) in ev:
                ev[row["id"]] = ev[ref]


def _reader_locations(claim: Row, sources: Row) -> list[dict[str, str]]:
    return [
        {
            "url": presentation.source_url(sources[loc["source_id"]]["url"]),
            "where": f"Archived line {loc['row_line'] + 1} ({role}, {loc['value']} {loc['unit']})",
            "text": loc["passage"],
        }
        for role in ("reader", "checker")
        for loc in claim["reader_evidence"][role]["locators"]
    ]


def _judgment_panel(judgments: Row) -> Row:
    panel = {}
    for cid, entry in judgments.items():
        row = entry["record"]
        if entry["kind"] == "grade":
            grade = row.get("grade", {})
            text = presentation.grade_text(grade) + " · " + presentation.grade_stats(grade) if grade else ""
            text = ". ".join(filter(None, (text, row.get("reason"))))
            inputs = row.get("factors") or [
                r["id"] for r in row.get("inputs", []) if isinstance(r, dict) and r.get("id")
            ]
        else:
            value = row.get("per_share")
            text = f"Computed value per common share {value!r} USD" if value is not None else ""
            inputs = list(row.get("assumptions", {}))
        panel[cid] = {"t": "judgment", "label": entry["label"], "text": text, "inputs": inputs}
    return panel


def _assessment(run: Row, ev: Row) -> str:
    c, sources, val, calcs = run["company"], run["sources"], run["valuation"], run["calcs"]
    score: ScorecardView = run["scorecard"]
    lead = presentation.scorecard_block(score, c, sources, ev)
    valuation_grade: Mapping[str, Any] = (score.get("market") or {}).get("valuation", {})
    if val.get("scenarios") and valuation_grade.get("status") != "graded":  # values never stand beside a withheld grade
        val = {**val, "scenarios": {}, "sensitivity": {}, "problems": list(valuation_grade.get("unavailable", []))}
    cases = presentation.case_block(val, ev, valuation_reasons=valuation_grade.get("unavailable", ()))
    if val.get("schema_version"):
        cases += market_block(val, valuation_grade, ev) + model_rate_block(val, ev) + sensitivity_block(val)
    cases += presentation.analyst_tables(val, run["figures"], calcs, ev)
    return f'{lead}<section class="assessment" aria-labelledby="scenarios"><h2 id="scenarios">Bear, base and bull</h2>{cases}</section>'


def _text_cell(cell: Row, *, numeric: bool = False, narrative: bool = False, row_label: bool = False) -> str:
    text = cell.get("text", "")
    if (not numeric and not narrative and numbers_in(text)) or text.strip().lower() == MISSING:
        text = ""  # a number outside a figure column is not shown unchecked
    text = presentation.readable_text(text)
    tag, scope = ("th", " scope='row'") if row_label else ("td", "")
    css = "n" if numeric else ""
    if cell.get("cites") and (text or narrative):
        button = f'<button type="button" class="s" data-c="{esc(" ".join(cell["cites"]))}">{esc(text)}</button>'
        return f'<{tag}{scope} class="{css}">{button}</{tag}>'
    text = text or ("Failed its check" if cell.get("failed") else "—")
    return f"<{tag}{scope} class='{css} note'>{esc(text)}</{tag}>"


def _narrative(run: Row, sections: list[Row]) -> list[str]:
    c, calcs = run["company"], run["calcs"]
    body: list[str] = []
    numbers = count(1)
    quantity = re.compile(REPORT_LABELS["wording_patterns"]["quantity"])

    def prose(rows: list[Row]) -> str:
        """Render checked sentences in their display order with consecutive citations."""
        return "".join(
            f'<span class="s" data-c="{esc(" ".join(row["cites"]))}">'
            f"{esc(presentation.readable_text(row['text']))}<sup>{next(numbers)}</sup></span> "
            for row in rows
        )

    titles = dict(SECTIONS)
    written = {sec["key"]: sec for sec in sections}
    for sec in (written.get(key, {"key": key, "paragraphs": [], "tables": []}) for key in titles):
        body.append(f"<h2 id='{sec['key']}'>{esc(titles[sec['key']])}</h2>")
        start = len(body)
        judg = " class='judg'" if sec["key"] == "outlook" else ""
        headings = set()
        for p in (paragraph for paragraph in sec["paragraphs"] if paragraph["sentences"]):
            if (heading := p.get("heading")) and heading.casefold() not in headings:
                headings.add(heading.casefold())
                body.append(f"<h3 class='sub'>{esc(heading)}</h3>")
            body.append(f"<p{judg}>{prose(p['sentences'])}</p>")
        for t in sec["tables"]:
            columns = zip(*(r["cells"] for r in t["rows"]), strict=False)
            values = [{cell["text"].strip() for cell in col} - {"", MISSING, "-", "—", "N/A"} for col in columns]
            numeric = {i for i, v in enumerate(values) if i and v and all(quantity.fullmatch(x) for x in v)}
            head = "".join(
                f"<th class='{'n' if i in numeric else ''}'>{esc(col)}</th>" for i, col in enumerate(t["columns"])
            )
            rows = "".join("<tr>" + "".join(_text_cell(cell, narrative=True, numeric=i in numeric, row_label=i == 0)
                           for i, cell in enumerate(r["cells"])) + "</tr>" for r in t["rows"])  # fmt: skip
            body.append(
                f"<h3>{esc(t['title'])}</h3><div class='wrap'><table class='narrative-data'><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>"
            )
        if sec["key"] == "competitors":
            body.append(rival_block(run.get("rival_table", []), run.get("left_out", [])))
        if sec["key"] == "financials":
            table = figures_table(run["figures"], calcs, ticker=c.get("ticker", ""))
            body.append("<h3>Key figures</h3>" + charts(run["figures"], calcs, bank_method(c)) + table)
        if meaning := sec.get("meaning", {}).get("sentences"):
            body.append(
                f"<h3 class='mean'>What this means <span class='note'>(judgment)</span></h3>"
                f"<p class='judg'>{prose(meaning)}</p>"
            )
        if not any(body[start:]):
            body.append(f"<p class='note'>{REPORT_LABELS['empty_section']}</p>")
    return body


def research_claims(claims: list[Row]) -> list[Row]:
    """Count the same research claims in the report library and the verification summary."""
    excluded = ("sec_data", "filing_reader", "code", "filing")
    return [x for x in claims if x.get("type") != "figure" and x.get("agent") not in excluded]


def _verification_strip(run: Row) -> str:
    from_agents = research_claims(run["claims"])
    kept = [x for x in from_agents if x["status"] == "kept"]
    checker = " and ".join(sorted({x["checker"] for x in kept if x.get("checker")})) or "none"
    status = {"verified": "Final", "partial": "Partial"}.get(run.get("integrity", ""))
    return (f"Report integrity: {status}. " if status else "") + (
        f"{len(from_agents)} research claims checked, {len(from_agents) - len(kept)} dropped. Checker: {esc(checker)}.")  # fmt: skip


def _report_limits(run: Row) -> list[str]:
    checks = run.get("data_checks") or {}
    limits = [*REPORT_LABELS["report_limits"], f"The filing cutoff is {esc(run['company']['as_of'][:10])}."]
    if run["valuation"].get("schema_version"):
        limits.append(REPORT_LABELS["valuation_limit"])
    if checks and "filled" not in checks:
        limits.append("Structured filing data was not read for this report.")
    limits.extend(text for key, text in REPORT_LABELS["filing_limits"].items() if checks.get(key))
    limits.extend(run.get("open_questions", []))
    score = run.get("scorecard", {})
    letter = score.get("market", {}).get("valuation", {})
    refusals = [r for f in score.get("factors", []) if f["id"] == "growth" for r in f.get("unavailable", [])]
    if run["valuation"].get("scenarios"):  # without values there is nothing to qualify
        hidden = letter.get("status") != "graded"  # the values are hidden with the letter
        reasons = letter.get("unavailable", []) if hidden else []
        limits.extend(map(esc, dict.fromkeys([*reasons, *run["valuation"].get("case_problems", {}).values()])))
        if not hidden and any(reason.startswith(BOUGHT_GROWTH) for reason in refusals):
            limits.append(REPORT_LABELS["bought_growth"])
        if not hidden and run["valuation"].get("method", "").startswith("discounted"):
            limits.append(REPORT_LABELS["range_record"])
    for missing in run.get("missing", []):
        if missing.startswith("a comparison table"):
            limits.append("A verified peer comparison is unavailable.")
        else:  # the cover of a Partial report points here, so a missing valuation range is listed too
            limits.append(f"Unavailable in this report: {esc(missing.removesuffix(' (the agent failed)'))}.")
    return limits


def uncovered_parts(claims: list[Row], figures: list[Row], page: str) -> list[str]:
    """The parts every report owes its reader for which this page cites no checked claim, filed figure or calculation."""
    about = {row["id"]: f"{row.get('question', '')} {row.get('metric', '')}" for row in [*claims, *figures]}
    shown = {ref for refs in re.findall(r'data-c="([^"]*)"', page) for ref in refs.split()}
    subjects = "\n".join(about.get(ref, ref) for ref in shown)
    return [part for part, sign in REPORT_LABELS["covered_by"].items() if not re.search(sign, subjects, re.I)]


def fiscal_year_label(company: Row, sources: Row, figures: list[Row]) -> str:
    """Describe the latest annual period supported by the issuer's own evidence."""
    if annual := scorecard_evidence.latest_fiscal_year(company, sources, figures):
        return f"latest fiscal year ended {annual}"
    month_day = company.get("fiscal_year_end", "")
    return f"fiscal year ends about {month_day[:2]}/{month_day[2:]}" if month_day else "fiscal year end unavailable"


def _grading_method(score: ScorecardView, ev: Row) -> str:
    if score["status"] != "calculated":
        return ""
    text = (
        f"Rubric {score['rubric_version']} · Evidence cutoff {score['cutoff']} · SEC CIK {score['cik']}\n"
        f"Business: {presentation.grade_stats(score['business'])}\n"
        f"Fundamentals: {presentation.grade_stats(score['fundamentals'])}"
    )
    meta = presentation.detail(ev, "report:rubric", "Grading methodology", text, [])
    year = f" · Fiscal year ended {esc(score['fiscal_year_end'])}" if score["fiscal_year_end"] else ""
    return f"<p class='note'>{meta}{year} · Reports in {esc(score['currency'])}</p>"


def _cover_data(score: ScorecardView, val: Row) -> str:
    """Repeat the displayed grades, scenario values and comparable closing price."""
    market: Mapping[str, Any] = score.get("market") or {}
    business = presentation.grade_text(score["business"]) if score["status"] == "calculated" else "Grade withheld"
    grades = (("Business grade", business), ("Valuation", market.get("valuation", {}).get("letter")),
              ("Price trend", market.get("technicals", {}).get("letter")))  # fmt: skip
    cells = []
    for title, grade in grades:
        badge = (f'<span class="badge">{esc(grade)}</span>' if grade and grade != "Grade withheld"
                 else presentation.WITHHELD_MARK + "<small>Grade withheld</small>")  # fmt: skip
        cells.append(f"<div><dt>{title}</dt><dd>{badge}</dd></div>")
    comparison = market.get("valuation", {})
    cases = val.get("scenarios", {}) if comparison.get("status") == "graded" else {}  # never beside a withheld grade
    for case in presentation.SCENARIOS:
        value = presentation.amount(row["per_share"], "usd_per_share") if (row := cases.get(case)) else "—"
        cells.append(f"<div><dt>{presentation.CASE_NAMES[case]}</dt><dd>{esc(value)}</dd></div>")
    price = date = None
    insight = ""
    if cases and comparison.get("value") is not None:
        quote = comparison["inputs"][0]["price"]
        price, date = presentation.amount(quote["price"], "usd_per_share"), quote.get("date")
        gap = price_gap(quote["price"], {presentation.CASE_NAMES[k]: r["per_share"] for k, r in cases.items()})  # fmt: skip
        insight = f'<p class="small"><a href="#valuation-grade">{gap}</a></p>'
    elif trend := market.get("technicals", {}).get("inputs"):  # with no valuation, the price trend's latest close
        price, date = presentation.amount(trend[0]["closing"], "usd_per_share"), trend[0]["end"]
    close = f"<div><dt>Closing price</dt><dd>{esc(price or '—')}{f'<small> on {esc(date)}</small>' if price and date else ''}</dd></div>"  # fmt: skip
    when = f" · {_model_dates(val)}" if cases and val.get("valuation_date") else ""
    return ('<div class="cover-data"><div><dl class="cover-grades">' + "".join(cells[:3])
            + f'</dl>{insight}</div><div class="cover-values"><p class="cover-label">Model value per share{when}</p><dl>' + "".join(cells[3:])
            + f'</dl><dl class="cover-price">{close}</dl></div></div>')  # fmt: skip


def _print_header(name: str, ticker: str, date: str) -> str:
    """Escape the saved metadata for CSS strings inside the report's style element."""
    company, day = (
        re.sub(r'[\x00-\x1f\x7f"\\<]', lambda m: f"\\{ord(m[0]):x} ", s) for s in (f"{name} ({ticker})", date)
    )
    return f'<style>@page{{@top-left{{content:"{company}"}}@top-right{{content:"{day}"}}}}</style>'


def reader_attribution(proof: Row) -> str:
    """Name the models that located a filed figure; a single reader was seconded by the filing's own tag."""
    if len(located := proof.get("located_by", [proof["reader"], proof["checker"]])) == 1:
        return f"Located by {located[0]}, and the filing's own XBRL tag gives the same value."
    return f"Located by {proof['reader']} and independently checked by {proof['checker']}."


def script_json(value: Any) -> str:
    """JSON for an inline script element: with no "<", saved text such as "<!--<script" cannot end it early."""
    text = json.dumps(value, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def build(run: Row) -> str:
    """Render the report HTML and embedded evidence panel from saved run data."""
    c, sources = run["company"], run["sources"]
    kept = [x for x in run["claims"] if x["status"] == "kept"]
    ev = _panel_evidence(kept, sources, c, run["calcs"], run["valuation"], run.get("supplemental_filings"))
    for row in run["figures"]:
        if entry := ev.get(row["id"]):
            results = row.get("cross_checks", [])
            checks = "; ".join(f"{x['name']}: {x['status']}. {x.get('detail', '')}" for x in results)
            basis = row.get("basis") or row.get("authority", {}).get("basis", "")
            entry["confidence"] = level = row.get("confidence", "Standard")
            entry["context"] += f" {level} confidence. {basis}. {checks}"
    _restore_evidence_aliases(run["scorecard"], kept, ev)
    ev.update(_judgment_panel(run.get("judgments", {})))
    lead = _assessment(run, ev)
    methodology = _grading_method(run["scorecard"], ev)
    sections, runs, limits = run["report"]["sections"], run["usage"], _report_limits(run)
    narrative = "".join(_narrative(run, sections))
    if gaps := uncovered_parts(kept, run["figures"], narrative):
        limits.insert(0, REPORT_LABELS["uncovered"].format(parts=", ".join(gaps)))
    src_list = [f"<li>{esc(_source_title(src := sources.get(s, {}), s))}{presentation.link(src.get('url'), 'link', prefix=' · ')}</li>"
                for s in sorted({x["source"] for x in kept})]  # fmt: skip
    name = company_name(c)
    exch = ", ".join(dict.fromkeys(x for x in c.get("exchanges") or [] if x))  # once each, as SEC records list it
    return f"""<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Newsreader:ital,wght@0,400;0,600;1,400&amp;family=Schibsted+Grotesk:wght@400;600;700&amp;display=swap"><title>{esc(name)} ({esc(c["ticker"])}) research report</title>
<style>{CSS}</style><style id="metis-palette">{brand.PALETTE}</style>{_print_header(name, c["ticker"], c["as_of"])}</head><body><main>
<header class="cover"><div class="brandline">{brand.lockup_svg("lockup", "Metis")}
<span class="meta">Research report, {esc(c["as_of"])}</span></div><h1>{esc(name)}</h1>
<p class="meta">{esc(c["ticker"])}{"&nbsp;· " + esc(exch) if exch else ""}&nbsp;· {esc(fiscal_year_label(c, sources, run["figures"]))}</p>
<p class="meta"><b>For information only. Not investment advice.</b></p>
{_cover_data(run["scorecard"], run["valuation"])}</header>
<div class="narrative">
<p class="notice">{REPORT_LABELS["origin_notice"]["agents" if sections else "filings"]} Forecasts and the valuation range depend on assumptions.</p>
{('<p class="note"><strong>Partial report.</strong> ' + esc(run.get("partial_reason", "")) + ' See <a href="#limits">Limits of this report</a>.</p>') if run.get("integrity") == "partial" else ""}
<p class="note tapnote">Select a linked figure or sentence to see its sources and calculations. {REPORT_LABELS["tag_legend"]}</p>
{narrative}
<h2 id="model">Grades and valuation model</h2>{lead}
<h2 id="limits">Limits of this report</h2><ul>{"".join(f"<li>{x}</li>" for x in limits)}</ul>
{('<h2 id="errata">Errata</h2>' + presentation.items(run["errata"])) if run.get("errata") else ""}
<h2 id="appendix">Appendix</h2>{methodology}
<details><summary>Sources of all accepted evidence ({len(src_list)})</summary><ul class="small">{"".join(src_list)}</ul></details>
<p class="small strip">{_verification_strip(run)} {len(runs)} agent runs took {run["wall_minutes"]:.0f} minutes
and cost {cost_label(total_cost(runs))} at list prices.</p>
<p class="note">Informational only; not investment advice. SEC filings from sec.gov.</p>
</div></main><dialog id="panel" class="panel" aria-label="Evidence"></dialog>
<script type="application/json" id="ev">{script_json(ev)}</script><script>{JS}</script></body></html>"""
