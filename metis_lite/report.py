"""Lay out the report as one self-contained HTML file from the saved run files. No AI call."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from datetime import date
from itertools import count
from typing import Any

from . import binding, brand, input_confidence, reader, scenario_model, scorecard_evidence
from . import report_presentation as presentation
from .agents import cost_label, total_cost
from .figures import METRICS, common_shares, fmt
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
.cover-data dl{display:grid;grid-template-columns:subgrid;margin:0}.cover-grades{grid-column:span 3}.cover-values{grid-column:span 4}
.cover-data{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:12px 16px;margin:0;padding:16px;
background:var(--surface);border-top:2px solid var(--accent);font-variant-numeric:tabular-nums lining-nums}
.cover-data dt{color:var(--muted);font-weight:600;font-size:.8em}.cover-data dd{margin:.35em 0 0;font-weight:600}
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
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:.6em 0;font:.875rem/1.45 var(--sans)}
table,.chart,.case-value{font-variant-numeric:tabular-nums lining-nums}
th,td{border-bottom:1px solid var(--line);padding:.5em .65em;text-align:left;vertical-align:top}
th{font-weight:600}thead th{color:var(--muted);font-size:.9em;border-bottom-color:var(--rule)}
.n,.analyst thead th:nth-child(n+3){text-align:right}td.n,.analyst tbody th{white-space:nowrap}.n .origin,.narrative td.n{white-space:normal}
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
.assessment{overflow-wrap:anywhere}.cards{display:grid;gap:0 24px;grid-template-columns:repeat(2,minmax(0,1fr))}
.card{padding:.75em 0;border-top:1px solid var(--line);min-width:0}.card h3{margin:0 0 .5em}.card p{margin:.5em 0}
.cases{grid-template-columns:repeat(3,minmax(0,1fr));gap:0 16px}.cases .card{border:0}.cases h3{text-transform:uppercase;border-bottom:1px solid var(--rule);padding-bottom:.45em}
.case-value{display:block;text-align:right;font-size:1.15em;font-weight:600}
@media(min-width:900px){.panel{left:auto;right:20px;bottom:20px;width:460px;border:1px solid var(--rule)}}
@media screen and (max-width:680px), print and (max-width:760px){.cover-data{grid-template-columns:repeat(4,minmax(0,1fr))}.cover-values{grid-column:1/-1}.cards,.cases{grid-template-columns:1fr}}
@media screen and (max-width:480px){.cover-data .cover-grades{grid-column:1/-1;grid-template-columns:repeat(3,minmax(0,1fr))}
.cover-data .cover-values{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:12px}}
@page{size:auto;margin:18mm 16mm;font:9pt 'Schibsted Grotesk',system-ui,sans-serif;color:#575a5e;
@bottom-right{content:'Page ' counter(page) ' of ' counter(pages)}}
@media print{
:root,:root[data-theme]{color-scheme:light}body{font-size:11pt}main{max-width:none;padding:0}
.cover-data{column-gap:8px;print-color-adjust:exact}
.panel,.tapnote{display:none!important}.s,.s:not(:has(sup)),.s sup{text-decoration:none;cursor:auto}
h2,h3,h4,summary,figcaption,thead{break-after:avoid}tr,figure,blockquote,.cover-data,.assumption{break-inside:avoid}
.cards,.cases{display:block}.wrap{overflow:visible}
table{table-layout:fixed;font-size:8pt}thead{display:table-header-group}
th,td,td.n,.analyst tbody th{white-space:normal;overflow-wrap:anywhere;padding:4px}
details::details-content{content-visibility:visible}
}
"""
JS = """
const E=JSON.parse(document.getElementById('ev').textContent);const P=document.getElementById('panel');
function esc(t){return String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function item(id,seen){const e=E[id];if(!e||seen.has(id))return '';seen=new Set(seen).add(id);
const source=e.url?` · <a href="${esc(e.url)}" target="_blank" rel="noopener">open source</a>`:'';
const sub=()=>e.inputs.map(i=>item(i,seen)).join('');if(e.t==='assumption'){const how=e.how==='derived'?
['worked out by code','How it was worked out']:e.how==='convention'?['a stated convention','What it is']:
['analyst judgment','Reason given by the valuation agent (judgment; only the claims below were checked)'];
return `<div class="ev"><b>Assumption (${how[0]})</b>: ${esc(e.label)}, ${esc(e.values)}<br>${how[1]}: ${esc(e.reason)}`+
(e.inputs.length?sub():e.how?'':'<br><span class="note">None of the claims this reason cites passed the checks.</span>')+'</div>'}if(e.t==='calc'){return `<div class="ev"><b>${e.inputs.length?'Calculated':'Market data'}</b>: `+
`${esc(e.label)} = <b>${esc(e.display)}</b>`+(e.exact?`<br>Exact value: ${esc(e.exact)}`:'')+
`<br><span class="note">Formula: ${esc(e.formula)}</span>${source}`+sub()+'</div>'}
if(e.t==='judgment')return `<div class="ev"><b>${esc(e.label)}</b><div class="detail">${esc(e.text)}</div>`+sub()+'</div>';
let h=`<div class="ev"><b>${esc(e.origin)} ? ${esc(e.title)}</b>${source}<br>${esc(e.text)}`;
if(e.context)h+=`<blockquote>${esc(e.context)}</blockquote>`;
h+=(e.locations||[]).map(x=>`<p><a href="${esc(x.url)}" target="_blank" rel="noopener">Filing passage</a> · ${esc(x.where)}</p><blockquote>${esc(x.text)}</blockquote>`).join('');
h+=`<blockquote><b>${esc(e.passage_origin)}</b> ${esc(e.passage)}</blockquote><span class="note">Exact passage confirmed in the saved copy by code. `+
`Checked as supported by ${esc(e.checker)}${e.why?': '+esc(e.why):''}.</span></div>`;return h}
function show(s){document.querySelectorAll('.on').forEach(x=>x.classList.remove('on'));s.classList.add('on');
const ids=s.dataset.c.split(' ').filter(Boolean);P.innerHTML='<button class="x" aria-label="Close">Close</button>'+
(s.dataset.j?'<p><b>Analyst judgment.</b> '+esc(s.dataset.j)+'</p>':'')+
(ids.length?ids.map(i=>item(i,new Set())).join(''):'<p>No source: this cell records that nothing was found.</p>');
const x=P.querySelector('.x');x.onclick=()=>P.close();P.onclose=()=>{P.classList.remove('open');s.classList.remove('on');s.focus()};
P.showModal();P.classList.add('open')}
P.onkeydown=ev=>{if(ev.key!=='Tab')return;const stops=P.querySelectorAll('button,a[href]');
const first=stops[0],last=stops[stops.length-1];if(document.activeElement===(ev.shiftKey?first:last)){
ev.preventDefault();(ev.shiftKey?last:first).focus()}};
document.querySelectorAll('[data-c]').forEach(s=>{s.onclick=()=>show(s);if(s.tagName==='BUTTON')return;
s.tabIndex=0;s.setAttribute('role','button');s.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();s.click()}}});
"""


HISTORICAL_CALCS = {
    "revenue_growth": "Revenue growth",
    "gross_margin": "Gross margin",
    "operating_margin": "Operating margin",
    "net_margin": "Net margin",
    "fcf_margin": "Free cash flow margin",
    "efficiency_ratio": "Efficiency ratio",
    "ebitda": "EBITDA",
    "interest_cover": "Interest cover",
    "fcf_after_stock_pay": "Free cash flow after stock-based compensation",
    "cash_returned": "Cash returned to shareholders",
}


def figures_table(figs: list[dict[str, Any]], calcs: list[dict[str, Any]], *, ticker: str = "") -> str:
    """Render filing figures and their historical calculations in an annual table and a latest interim table."""
    # Several filed components share the working-capital metric in one period, so no single cell can show it.
    figs = [f for f in figs if not f.get("confidence_blocker") and f["metric"] != "operating_capital_change"]
    years = sorted({f["period_end"] for f in figs if f["period_type"] == "fiscal_year"})[-5:]
    if not years:
        return "<p class='note'>No headline figures passed the checks.</p>"
    listings = [entry for f in figs for entry in f.get("common_listings", [])]
    listed = listed_classes(ticker.upper().replace(".", "-"), listings)
    multi = any(len(f.get("share_classes", [])) > 1 for f in figs)
    by_period: dict[tuple[str, str, str], dict[str, Any]] = {}
    for figure in figs:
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

        def _row(title: str, cells: dict[tuple[str, str], str], missing: str) -> str:
            values = "".join(cells.get(col, f"<td class='n note'>{missing}</td>") for col in columns)
            return f"<tr><th>{title}</th>{values}</tr>" if cells else ""

        rows = []
        for metric, label in METRICS.items():
            cells = {}
            point = metric == "common_shares_outstanding"
            for col in columns:
                if metric == "common_shares_outstanding":
                    if col[0] != "year_to_date" and (shares := common_shares(figs, col[1])):
                        amount = fmt(shares["value"], "shares")
                        cells[col] = _cell(" ".join(shares["ids"]), _level(shares["ids"]), amount)
                elif f := by_period.get((metric, *col)):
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
                    cells[col] = _cell(f["id"], origin, amount)
            if point and cells:  # a balance has no year-to-date value
                cells |= {col: "<td class='n note'>-</td>" for col in columns if col[0] == "year_to_date"}
            basis = f" <span class='small'>({'as of date shown' if point else 'year ended'})</span>"
            rows.append(_row(esc(label) + (basis if annual or point else ""), cells, "Not shown"))
        for prefix, label in (HISTORICAL_CALCS if annual else {}).items():
            cells = {}
            for col in columns:
                if k := by_calc.get(f"{prefix}_{col[1]}"):
                    amount = presentation.amount(k["value"], k["unit"])
                    cells[col] = _cell("calc:" + k["id"], _level(k.get("figure_inputs", [])), amount)
            rows.append(_row(label, cells, "-"))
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
    shown = ("revenue_growth_2" if prefix == "revenue_growth" else prefix + "_" for prefix in HISTORICAL_CALCS)
    omit = (*shown, "total_revenue", "free_cash_flow", "value_per_share", "risk_free_rate", "equity_beta", "cost_of_", "price_")  # fmt: skip
    extra = "".join(
        f'<li><span class="s" data-c="calc:{esc(k["id"])}">{presentation.label(_level(k.get("figure_inputs", [])))}'
        f"{esc(k['label'])}: {esc(presentation.amount(k['value'], k['unit']))}</span></li>"
        for k in calcs
        if not k["id"].startswith(omit)
    )
    return table + (f"<ul class='small'>{extra}</ul>" if extra else "") + (
        "<p class='note'>Figures are quoted from the filings, or read by code from the data the company filed with "
        "the SEC in structured form; every rate, margin and total is calculated by code. Tap a cell to see its "
        "passage.</p>")  # fmt: skip


def _latest_interim(figs: list[dict[str, Any]], last_year: str) -> list[tuple[str, str]]:
    """Each latest quarter or year to date after the last fiscal year, preceded by its prior-year comparative."""
    columns, quarter = list[tuple[str, str]](), set[tuple[str, str]]()
    for kind in ("quarter", "year_to_date"):
        rows = [f for f in figs if f["period_type"] == kind and f["metric"] in METRICS]
        end = max((f["period_end"] for f in rows), default="")
        latest = {(end, f.get("period_start") or "") for f in rows if f["period_end"] == end}
        if end > last_year and not latest <= quarter:  # a first-quarter year to date is that quarter
            ends = sorted({f["period_end"] for f in rows})
            prior = [e for e in ends if 350 <= (date.fromisoformat(end) - date.fromisoformat(e)).days <= 380]
            columns += [(kind, e) for e in [*prior[-1:], end]]
        quarter = latest
    return columns


def _restatement(row: dict[str, Any]) -> str:
    observations = re.findall(r"(\d{4}-\d\d-\d\d) \(([\d-]+)\): ([^;]+)", row["confidence_reason"])
    cik = row.get("authority", {}).get("cik", row.get("issuer", ""))
    history = " → ".join(
        f"{esc(presentation.readable_text(value))} ({presentation.filing({'cik': cik, 'accession': acc, 'filed': day}, {})})"
        for day, acc, value in observations
    )
    name = METRICS.get(row["metric"], row["metric"].replace("_", " "))
    return f"<li>{esc(name)} for {esc(row['period_end'])}. {history or 'The latest eligible filing is shown.'}</li>"


def _calculation_cells(k: dict[str, Any], heading: str) -> str:
    value = presentation.amount(k["value"], k["unit"])
    return f'<tr><th>{esc(heading)}</th><td class="n"><button type="button" class="s" data-c="calc:{esc(k["id"])}">{esc(value)}</button></td></tr>'


def model_rate_block(val: dict[str, Any], ev: dict[str, Any]) -> str:
    """Render the company-rate evidence and model comparison."""
    if not (record := val.get("market_rate")):
        return ""
    if record["status"] == "unavailable":
        evidence = presentation.detail(ev, "report:discount_rate", "Rate evidence", record["reason"], [])
        return f"<p class='note'>The model uses a 10% illustrative rate. {evidence}</p>"

    names = {
        "model_market_equity": "Market value of common equity",
        "risk_free_rate": "Ten-year Treasury yield",
        "equity_beta": "",
        "cost_of_equity": "Cost of equity",
        "cost_of_debt": "Cost of debt",
        "cost_of_capital": "Weighted cost of capital",
    }
    rows = "".join(
        _calculation_cells(row, names[row["id"]] or row["label"]) for row in val.get("calcs", []) if row["id"] in names
    )
    price = record["quote"]
    basis = presentation.cite(
        ["market:model_quote", "market:model_treasury", "market:model_beta"], "Market inputs and share basis", ev
    )
    return (
        "<h3>Company-specific discount rate</h3><div class='wrap'><table><thead>"
        f"<tr><th>Input or calculation</th><th class='n'>Value</th></tr></thead><tbody>{rows}</tbody></table></div>"
        f"<p>Estimated scenario rate <strong>{presentation.amount(record['rate']['base'], 'percent')}</strong> in all three cases. "
        f"Discount date {esc(record['model_date'])}. Closing price "
        f"{presentation.amount(price['price'], 'usd_per_share')} on {esc(price['date'])} · "
        f"{presentation.link(price.get('source_url') or price['source'], 'Price source')} · {basis}</p>"
        "<p class='note'>Some filings used in the model may have become available after the discount date.</p>"
    )


def sensitivity_block(val: dict[str, Any]) -> str:
    """The base-scenario model value per share at higher and lower discount and long-run growth rates."""
    grid = val.get("sensitivity") or {}
    if not grid.get("per_share"):
        return ""
    base_rate, base_growth = grid["rates"][len(grid["rates"]) // 2], grid["growths"][len(grid["growths"]) // 2]
    head = "".join(
        f"<th class='n'>{presentation.amount(g, 'percent')}{' (base)' if g == base_growth else ''}</th>"
        for g in grid["growths"]
    )
    body = ""
    for rate, row in zip(grid["rates"], grid["per_share"], strict=True):
        cells = "".join(
            "<td class='n note'>-</td>" if v is None else
            f"<td class='n'>{'<b>' if (rate, g) == (base_rate, base_growth) else ''}{fmt(v, 'usd_per_share')}"
            f"{'</b>' if (rate, g) == (base_rate, base_growth) else ''}</td>"
            for g, v in zip(grid["growths"], row, strict=True))  # fmt: skip
        body += f"<tr><th class='n'>{presentation.amount(rate, 'percent')}{' (base)' if rate == base_rate else ''}</th>{cells}</tr>"
    names = (grid["rate"].replace("_", " "), grid["growth"].replace("_", " "))
    floor = " A shortfall after senior claims gives common equity a value of $0." if any(
        0 in row for row in grid["per_share"]) else ""  # fmt: skip
    return ("<h3>Model value per share at other rates (base scenario, Estimated)</h3><div class='wrap'><table><thead>"
            f"<tr><th>{esc(names[0].capitalize())} down, {esc(names[1])} across</th>{head}</tr></thead><tbody>{body}</tbody></table></div>"
            f"<p class='note'>Every other base assumption is unchanged. The {esc(names[0])} and the {esc(names[1])} "
            "are held at their base values in all three scenarios. The table shows how much the model value "
            f"moves with them.{floor}</p>")  # fmt: skip


def market_block(val: dict[str, Any], calcs: list[dict[str, Any]]) -> str:
    """Render the dated market measures and cross-checks with their arithmetic citations."""
    by_id = {k["id"]: k for k in [*calcs, *val.get("calcs", [])]}
    checks = (
        ("fiscal_close_price", "Comparable close for the model balance sheet date"),
        ("implied_revenue_growth", "Revenue growth the closing price implies"),
        ("implied_return_on_equity", "Return on equity the closing price implies"),
    )
    rows = "".join(_calculation_cells(k, name) for cid, name in checks if (k := by_id.get(cid)))
    out = (
        "<h3>Cross-checks on the base scenario (judgment)</h3><div class='wrap'><table><thead>"
        f"<tr><th>Check</th><th class='n'>Value</th></tr></thead><tbody>{rows}</tbody></table></div>" if rows else ""
    )  # fmt: skip
    if "fiscal_close_price" in by_id:
        out += "<p class='note'>This comparison applies the report's assumptions to the share price at the model balance sheet date. The price row gives the trading date.</p>"
    return out


def rival_block(rows: list[dict[str, Any]]) -> str:
    """The code-built comparison: the company and its named rivals on the same measures."""
    if not rows:
        return ""
    cols = [("basis", "How it is named"), ("sells", "What it sells"), ("revenue", "Revenue, latest year"),
            ("growth", "Revenue growth"), ("margin", rows[0].get("margin_kind", "Operating margin")),
            ("strategy", "Strategy or latest move")]  # fmt: skip
    cols.append(("pe", "P/E, latest close"))
    numeric = {"revenue", "growth", "margin", "pe"}
    head = "".join(f"<th class='{'n' if k in numeric else ''}'>{esc(t)}</th>" for k, t in cols)
    body = "".join(f"<tr><th>{esc(r['name'])}<br><span class='note'>{esc('year to ' + r['year'] if r['year'] else '')}</span></th>"
                   + "".join(_text_cell(r.get(k) or {}, numeric=k in numeric) for k, _ in cols) + "</tr>" for r in rows)  # fmt: skip
    return ("<h3>The company and its named rivals (code-built)</h3><div class='wrap'><table><thead>"
            f"<tr><th>Company</th>{head}</tr></thead><tbody>{body}</tbody></table></div><p class='note'>Revenue, growth and margin are "
            "drawn from each company's own annual report. For a bank, revenue is net interest income plus noninterest income "
            "and margin is net income divided by that revenue. Pay peers are named in the proxy statement for pay comparison. P/E is the last close by the cutoff ÷ the latest fiscal year's diluted earnings per share; a dash means it is unavailable.</p>")  # fmt: skip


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
                         f'height="{max(bottom - top, 1):.1f}" fill="{"#1f5fa8" if v >= 0 else "#b4462f"}"{"" if v >= 0 else " class=neg"}/>')  # fmt: skip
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


def charts(figs: list[dict[str, Any]], calcs: list[dict[str, Any]], bank: bool = False) -> str:
    """Revenue, operating margin and free cash flow over the years available, from kept figures and code."""
    observations = {
        (f["period_end"], f["value"], f.get("period_start"), f.get("issuer"), f.get("currency"))
        for f in figs
        if f["metric"] == "revenue" and f["period_type"] == "fiscal_year"
    }
    rev = sorted((end, value) for end, value, *_ in observations)
    by_id = {k["id"]: k for k in calcs}
    if bank:
        rev = sorted((k["id"].rsplit("_", 1)[1], k["value"]) for k in calcs if k["id"].startswith("total_revenue_2"))
    margin = [(e, by_id[f"operating_margin_{e}"]) for e, _ in rev if f"operating_margin_{e}" in by_id]
    fcf = [(e, by_id[f"free_cash_flow_{e}"]) for e, _ in rev if f"free_cash_flow_{e}" in by_id]
    currency = next((f["currency"] for f in figs if f["metric"] == "revenue" and f.get("currency")), "usd")
    out = [_bars([(e[:4], v, fmt(v, currency).replace(" billion", "bn").replace(" million", "m")) for e, v in rev],
                 "Revenue by fiscal year (from the filings)"),
           _bars([(e[:4], k["value"], presentation.amount(k["value"], k["unit"])) for e, k in margin], "Operating margin (calculated by code)",
                 line=True),
           _bars([(e[:4], k["value"], fmt(k["value"], k["unit"]).replace(" billion", "bn").replace(" million", "m"))
                  for e, k in fcf], "Free cash flow (calculated by code)")]  # fmt: skip
    got = "".join(out)
    return f"<div class='charts'>{got}</div>" if got else ""


def _source_title(src: dict[str, Any], fallback: str) -> str:
    title = src.get("title") or re.sub(r"^https?://|[?#].*", "", presentation.source_url(src.get("url"))) or fallback
    if src.get("bridge_table"):
        return f"{title.partition(': ')[0]} · {'Item 8' if src['form'] == '10-K' else 'Financial statements'}"
    if src.get("url") == "https://www.secform4.com/insider-trading/2087546.htm":
        return "SEC Form 4 for William Richard Wilcox, filed 2026-10-14"
    return title


def _panel_evidence(
    kept: list[dict[str, Any]],
    sources: dict[str, Any],
    c: dict[str, Any],
    calcs: list[dict[str, Any]],
    val: dict[str, Any],
) -> dict[str, Any]:
    ev: dict[str, Any] = {}
    bridge = scenario_model.bridge_authorities(val)
    for ref, x in ({x["id"]: x for x in kept} | bridge).items():
        src = sources.get(x["source"], {})
        entry = ev[ref] = {"t": "claim", "text": x.get("text", ""), "passage": x["passage"], "context": "\n".join(t for t in (x.get("near", ""), x.get("context", "")) if t),
                       "title": _source_title(src, src.get("url", "")), "url": presentation.source_url(src.get("url")),
                       "passage_origin": "Filed" if src.get("kind") == "sec" else "Web source",
                       "origin": "Calculated" if x.get("derivation") else "AI judgment",
                       "checker": x.get("checker", ""), "why": x.get("check_reason", "")}  # fmt: skip
        if a := bridge.get(ref) or x.get("authority"):
            issuer = x.get("company") or c["name"]
            entry["origin"] = "Filed"
            if ref in bridge:
                entry["text"] = f"{issuer} {a['basis']} as of {a['end']} was {binding.display(a)}."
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
                entry["context"] += f" Located by {proof['reader']} and independently checked by {proof['checker']}."
                entry["locations"] = _reader_locations(x, sources)
    for key, field, amount in (("treasury", "date", "rate"), ("beta", "end", "raw"), ("quote", "date", "price")):
        record = val.get("market_rate", {})
        if record.get("status") == "derived" and (row := record.get(key)):
            ev[f"market:model_{key}"] = dict(
                t="calc",
                label=f"{key.capitalize()} observation on {row[field]}",
                display=str(row[amount]),
                formula=row["source"],
                url=presentation.source_url(row.get("source_url") or row["source"]),
                inputs=[],
            )
    for k in calcs + val.get("calcs", []):  # before the assumptions, which may cite calculations
        ev.update(k.get("market") or {})  # the saved closes behind the price measures
        ev["calc:" + k["id"]] = {"t": "calc", "label": k["label"], "display": k["display"], "exact": f"{k['value']!r} {k['unit']}",
                                 "formula": k["formula"], "inputs": k["inputs"]}  # fmt: skip
    for name, a in (val.get("assumptions") or {}).items():
        how = "derived" if a.get("derived") else "convention" if a.get("convention") else ""
        defaults = sorted({spec["default"] for spec in a.get("cases", {}).values() if spec.get("default")})
        reason = a["reason"] + (" Model defaults: " + ", ".join(defaults) + "." if defaults else "")
        ev["assumption:" + name] = {"t": "assumption", "label": name.replace("_", " "), "reason": reason, "how": how,
                                    "values": f"bear {a['lower']!r}%, base {a['base']!r}%, bull {a['upper']!r}%",
                                    "inputs": [e for e in a.get("evidence", []) if e in ev]}  # fmt: skip
    return ev


def _restore_evidence_aliases(score: dict[str, Any], kept: list[dict[str, Any]], ev: dict[str, Any]) -> None:
    bound = {json.dumps(x["authority"], sort_keys=True): x["id"] for x in kept if x.get("authority")}
    for factor in score.get("factors", []):
        for row in factor.get("inputs", []):
            if row["id"] not in ev and (ref := bound.get(json.dumps(row.get("authority"), sort_keys=True))) in ev:
                ev[row["id"]] = ev[ref]


def _reader_locations(claim: dict[str, Any], sources: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "url": presentation.source_url(sources[loc["source_id"]]["url"]),
            "where": f"Archived line {loc['row_line'] + 1} ({role}, {loc['value']} {loc['unit']})",
            "text": loc["passage"],
        }
        for role in ("reader", "checker")
        for loc in claim["reader_evidence"][role]["locators"]
    ]


def _judgment_panel(judgments: dict[str, Any]) -> dict[str, Any]:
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


def _assessment(run: dict[str, Any], ev: dict[str, Any]) -> str:
    c, sources, val, calcs = run["company"], run["sources"], run["valuation"], run["calcs"]
    score: ScorecardView = run["scorecard"]
    lead = presentation.scorecard_block(score, c, sources, ev)
    valuation_grade: Mapping[str, Any] = (score.get("market") or {}).get("valuation", {})
    cases = presentation.case_block(val, ev, valuation_reasons=valuation_grade.get("unavailable", ()))
    if val.get("schema_version"):
        implied_note = f"<p>{esc(val['implied_note'])}</p>" if val.get("implied_note") else ""
        cases += model_rate_block(val, ev) + sensitivity_block(val) + market_block(val, calcs) + implied_note
    cases += presentation.analyst_tables(val, run["figures"], calcs, ev)
    return f'{lead}<section class="assessment" aria-labelledby="scenarios"><h2 id="scenarios">Bear, base and bull</h2>{cases}</section>'


def _text_cell(cell: dict[str, Any], *, numeric: bool = False, narrative: bool = False, row_label: bool = False) -> str:
    text = cell.get("text", "")
    if not numeric and not narrative and numbers_in(text):
        text = "see cited evidence" if cell.get("cites") else ""
    text = presentation.readable_text(text)
    tag, scope = ("th", " scope='row'") if row_label else ("td", "")
    css = "n" if numeric else ""
    if cell.get("cites") and (text or narrative):
        refs = esc(" ".join(cell["cites"]))
        origin = presentation.label("AI judgment") if narrative else ""
        return (f'<{tag}{scope} class="{css}"><button type="button" class="s" data-c="{refs}">'
                f'{origin}{esc(text)}</button></{tag}>')  # fmt: skip
    text = "Unverified in this report" if narrative and text == MISSING else text
    return f"<{tag}{scope} class='{css} note'>{esc(text if narrative else text or 'not found')}</{tag}>"


def _narrative(run: dict[str, Any], sections: list[dict[str, Any]]) -> list[str]:
    c, calcs = run["company"], run["calcs"]
    body: list[str] = []
    numbers = count(1)
    quantity = re.compile(r"\(?[+−-]?(?:[A-Z]{3} )?[$€£¥]?\d[\d,.]*(?: ?[%x×kKmMbBtT]|"
                          r" (?:thousand|million|billion|trillion|bps|percentage points|shares))?\)?")  # fmt: skip

    def prose(rows: list[dict[str, Any]]) -> str:
        """Render checked sentences in their display order with consecutive citations."""
        return "".join(
            f'<span class="s" data-c="{esc(" ".join(row["cites"]))}">{presentation.label("AI judgment")}'
            f"{esc(presentation.readable_text(row['text']))}<sup>{next(numbers)}</sup></span> "
            for row in rows
        )

    titles = dict(SECTIONS)
    if not sections:
        keys = ["financials", "outlook"]
        if len(run.get("rival_table", [])) > 1:
            keys.insert(0, "competitors")
        sections = [{"key": key, "paragraphs": [], "tables": []} for key in keys]
    for sec in sections:
        body.append(f"<h2 id='{sec['key']}'>{esc(titles[sec['key']])}</h2>")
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
            body.append(rival_block(run.get("rival_table", [])))
        if sec["key"] == "financials":
            body.append(
                "<h3>Key figures</h3>"
                + charts(run["figures"], calcs, c.get("playbook") == "banks")
                + figures_table(run["figures"], calcs, ticker=c.get("ticker", ""))
            )
        if meaning := sec.get("meaning", {}).get("sentences"):
            body.append(
                f"<h3 class='mean'>What this means <span class='note'>(judgment)</span></h3>"
                f"<p class='judg'>{prose(meaning)}</p>"
            )
    return body


def _verification_strip(run: dict[str, Any]) -> str:
    checks = run.get("data_checks") or {}
    from_agents = [x for x in run["claims"] if x.get("agent") not in {"sec_data", "filing_reader", "code"}]
    kept_agents = [x for x in from_agents if x["status"] == "kept"]
    reasons = (x.get("reason", "other").split(" (")[0] for x in from_agents if x["status"] != "kept")
    drops = Counter("checker found it unsupported or unclear" if r.startswith("checker") else r for r in reasons)
    checker_text = " and ".join(sorted({x["checker"] for x in kept_agents if x.get("checker")})) or "none"
    status = {"verified": "Final", "partial": "Partial"}.get(run.get("integrity", ""))
    filled = checks.get("filled")
    data_line = f"Code added {filled} financial figures from SEC structured filings. " if filled is not None else ""
    data_line += "".join(f"A check by code on the figures: {esc(n.rstrip('.'))}. " for n in checks.get("figure_checks", []))  # fmt: skip
    drop_counts = "; ".join(f"{n} {esc(reason)}" for reason, n in drops.most_common())
    if rv := run.get("review"):
        data_line += f"The checker recorded {len(rv.get('verdicts', {}))} sentence and cell verdicts. "
    return (
        (f"Report integrity: {status}. " if status else "")
        + f"<b>{len(kept_agents)}</b> claims kept of {len(from_agents)} returned by the research agents; "
        f"{len(from_agents) - len(kept_agents)} dropped ({drop_counts}). Checker: {esc(checker_text)}. {data_line}"
    )


def _report_limits(run: dict[str, Any]) -> list[str]:
    checks = run.get("data_checks") or {}
    limits = [
        "The report relies on public documents and archived web pages. It includes no interviews.",
        "The cited sources support the published figures and claims. They may omit more recent or more relevant evidence.",
        "Results-call transcripts are outside the source set. Market observations carry separate dates.",
        f"The filing cutoff is {esc(run['company']['as_of'][:10])}.",
    ]  # fmt: skip
    if run["valuation"].get("schema_version"):
        limits.append(
            "Scenario values use dated common shares and the recorded common-equity or enterprise bridge. "
            "Code selects the assumptions from comparable evidence and stated defaults."
        )
    if checks and "filled" not in checks:
        limits.append("Structured filing data was not read for this report.")
    if checks.get("derived_operating_income"):
        limits.append("The company's income statement prints no operating income line. Code worked operating income "
                      "out from gross profit and the filed operating lines, and kept it only because it reconciles to income "
                      "before income taxes through the non-operating lines the company filed.")  # fmt: skip
    if checks.get("tax_signs_fixed"):
        limits.append("Income tax shown in brackets was treated as an expense where it reconciles to filed net income.")
    for missing in run.get("missing", []):
        if missing.startswith("a comparison table"):
            limits.append("A verified peer comparison is unavailable.")
        elif not missing.startswith("the valuation range"):
            limits.append(f"Unavailable in this report: {esc(missing.removesuffix(' (the agent failed)'))}.")
    return limits


def fiscal_year_label(company: dict[str, Any], sources: dict[str, Any], figures: list[dict[str, Any]]) -> str:
    """Describe the latest annual period supported by the issuer's own evidence."""
    if annual := scorecard_evidence.latest_fiscal_year(company, sources, figures):
        return f"latest fiscal year ended {annual}"
    month_day = company.get("fiscal_year_end", "")
    return f"fiscal year ends about {month_day[:2]}/{month_day[2:]}" if month_day else "fiscal year end unavailable"


def _grading_method(score: ScorecardView, ev: dict[str, Any]) -> str:
    if score["status"] != "calculated":
        return ""
    meta = presentation.detail(
        ev,
        "report:rubric",
        "Grading methodology",
        f"Rubric {score['rubric_version']} · Evidence cutoff {score['cutoff']} · SEC CIK {score['cik']}\n"
        f"Business: {presentation.grade_stats(score['business'])}\n"
        f"Fundamentals: {presentation.grade_stats(score['fundamentals'])}",
        [],
    )
    year = f" · Fiscal year ended {esc(score['fiscal_year_end'])}" if score["fiscal_year_end"] else ""
    return f"<p class='note'>{meta}{year} · Reports in {esc(score['currency'])}</p>"


def _cover_data(score: ScorecardView, val: dict[str, Any], calcs: list[dict[str, Any]]) -> str:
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
    cases = val.get("scenarios", {}) if not val.get("research_only") else {}
    for case in presentation.SCENARIOS:
        value = presentation.amount(row["per_share"], "usd_per_share") if (row := cases.get(case)) else "—"
        cells.append(f"<div><dt>{presentation.CASE_NAMES[case]}</dt><dd>{esc(value)}</dd></div>")
    comparison = market.get("valuation", {})
    price = date = None
    if cases and comparison.get("status") == "graded" and comparison.get("value") is not None:
        price, date = presentation.amount((quote := comparison["inputs"][0]["price"])["price"], "usd_per_share"), quote.get("date")  # fmt: skip
    elif cases and val.get("schema_version"):
        price = next((presentation.amount(row["value"], row["unit"]) for row in reversed([*calcs, *val.get("calcs", [])])
                      if row["id"] == "fiscal_close_price"), None)  # fmt: skip
        date = (val.get("market_relative") or val.get("market_rate", {}).get("quote") or {}).get("date")
    cells.append(f"<div><dt>Closing price</dt><dd>{esc(price or '—')}{f'<small> on {esc(date)}</small>' if price and date else ''}</dd></div>")  # fmt: skip
    return ('<div class="cover-data"><dl class="cover-grades">' + "".join(cells[:3])
            + '</dl><dl class="cover-values">' + "".join(cells[3:]) + "</dl></div>")  # fmt: skip


def _print_header(name: str, ticker: str, date: str) -> str:
    """Escape the saved metadata for CSS strings inside the report's style element."""
    company, day = (
        re.sub(r'[\x00-\x1f\x7f"\\<]', lambda m: f"\\{ord(m[0]):x} ", s) for s in (f"{name} ({ticker})", date)
    )
    return f'<style>@page{{@top-left{{content:"{company}"}}@top-right{{content:"{day}"}}}}</style>'


def build(run: dict[str, Any]) -> str:
    """Render the report HTML and embedded evidence panel from saved run data."""
    c, sources = run["company"], run["sources"]
    kept = [x for x in run["claims"] if x["status"] == "kept"]
    ev = _panel_evidence(kept, sources, c, run["calcs"], run["valuation"])
    for row in run["figures"]:
        if row["id"] in ev:
            checks = "; ".join(
                f"{x['name']}: {x['status']}. {x.get('detail', '')}" for x in row.get("cross_checks", [])
            )
            basis = row.get("basis") or row.get("authority", {}).get("basis", "")
            ev[row["id"]]["confidence"] = row.get("confidence", "Standard")
            ev[row["id"]]["context"] += f" {row.get('confidence', 'Standard')} confidence. {basis}. {checks}"
    _restore_evidence_aliases(run["scorecard"], kept, ev)
    ev.update(_judgment_panel(run.get("judgments", {})))
    lead = _assessment(run, ev)
    methodology = _grading_method(run["scorecard"], ev)
    sections = run["report"]["sections"]
    removed = run.get("removed_sentences", 0)
    runs = run["usage"]
    cost = cost_label(total_cost(runs))
    usage_rows = "".join(f"<tr><td>{esc(r['name'])}</td><td>{esc(r['model'])}</td><td class='n'>{r['seconds'] / 60:.1f} min</td>"
                         f"<td class='n'>{cost_label(r.get('cost_usd'))}</td></tr>" for r in runs)  # fmt: skip
    limits = _report_limits(run)
    pb = c.get("playbook")
    qtext = ("General questions for any company" + (f", plus the {esc(pb)} sector questions" if pb else
             " (no sector playbook fits this company's industry code)") + f": {run['question_count']} questions in all.")  # fmt: skip
    qlist = "".join(f"<li><b>{esc(q[0])}</b> {esc(q[1])}</li>" for q in run["questions"])
    src_list = []
    for s in sorted({x["source"] for x in kept}):
        src = sources.get(s, {})
        link = presentation.link(src.get("url"), "link", prefix=" · ")
        src_list.append(f"<li>{esc(_source_title(src, s))}{link}</li>")
    data = json.dumps(ev, ensure_ascii=False).replace("</", "<\\/")
    name = company_name(c)
    exch = ", ".join(dict.fromkeys(x for x in c.get("exchanges") or [] if x))  # once each, as SEC records list it
    fy = fiscal_year_label(c, sources, run["figures"])
    narrative_notice = (
        "It was researched and written by AI agents, and no person reviewed it. Statements can be wrong."
        if sections
        else "This report contains filing figures and code-calculated results."
    )
    return f"""<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Newsreader:ital,wght@0,400;0,600;1,400&amp;family=Schibsted+Grotesk:wght@400;600;700&amp;display=swap"><title>{esc(name)} ({esc(c["ticker"])}) research report</title>
<style>{CSS}</style><style id="metis-palette">{brand.PALETTE}</style>{_print_header(name, c["ticker"], c["as_of"])}</head><body><main>
<header class="cover"><div class="brandline">{brand.lockup_svg("lockup", "Metis")}
<span class="meta">Research report, {esc(c["as_of"])}</span></div><h1>{esc(name)}</h1>
<p class="meta">{esc(c["ticker"])}{"&nbsp;· " + esc(exch) if exch else ""}&nbsp;· {esc(fy)}</p>
<p class="meta"><b>For information only. Not investment advice.</b></p>
{_cover_data(run["scorecard"], run["valuation"], run["calcs"])}</header>
{lead}
<div class="narrative">
<p class="notice">{narrative_notice} Forecasts and the valuation range depend on assumptions.</p>
{('<p class="note">This report is Partial. See the limits below.</p>' if run.get("integrity") == "partial" else "")}
<p class="note tapnote">Select a linked figure or sentence to see its sources and calculations.</p>
{"".join(_narrative(run, sections))}
<h2 id="limits">Limits of this report</h2><ul>{"".join(f"<li>{x}</li>" for x in limits)}</ul>
{('<h2 id="errata">Errata</h2>' + presentation.items(run["errata"])) if run.get("errata") else ""}
<h2 id="appendix">Appendix</h2>{methodology}<p>Checking removed {removed} drafted {"sentence" if removed == 1 else "sentences"}.</p>
<details><summary>Sources cited ({len(src_list)})</summary><ul class="small">{"".join(src_list)}</ul></details>
<details><summary>Verification record</summary><div class="strip">{_verification_strip(run)}</div></details>
<details><summary>How this report was made: agent runs, time and list-price cost</summary><div class="wrap"><table><thead>
<tr><th>Run</th><th>Model</th><th class="n">Time</th><th class="n">List price</th></tr></thead><tbody>{usage_rows}
<tr><th colspan="2">Total</th><td class="n">{run["wall_minutes"]:.0f} min elapsed</td><td class="n">{cost}</td></tr></tbody></table></div>
<p class="note">Costs use list prices.</p></details>
<details><summary>Questions the research agents were given</summary><p class="small">{qtext}</p><ul class="small">{qlist}</ul></details>
<p class="note">Informational only; not investment advice. SEC filings from sec.gov.</p>
</div></main><dialog id="panel" class="panel" aria-label="Evidence"></dialog>
<script type="application/json" id="ev">{data}</script><script>{JS}</script></body></html>"""
