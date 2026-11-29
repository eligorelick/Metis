"""Lay out the report as one self-contained HTML file from the saved run files. No AI call."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from itertools import count
from typing import Any

from . import binding, brand, input_confidence, reader, scenario_model, scorecard_evidence
from . import report_presentation as presentation
from .agents import cost_label, total_cost
from .figures import METRICS, common_shares, fmt
from .report_presentation import esc as esc
from .scorecard_types import ScorecardView
from .share_reconciliation import listed_classes
from .text import numbers_in
from .writer import MISSING, SECTIONS

CSS = """
:root{--paper:#f6f2e9;--bg:#fffdf8;--ink:#181b19;--muted:#5e605a;--line:#e4ddcf;--soft:#f6f2e9;--accent:#785b32;
--bronze:#a68557;--mark:#ede1cb;--mark-ink:#181b19;--neg:#9b3d26;--warn-bg:#f6f2e9;--warn-line:#cdc3b0;--warn:#5e4520;
--sans:'Schibsted Grotesk',system-ui,sans-serif;--serif:'Newsreader',Georgia,serif;color-scheme:light}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--paper:#181b19;--bg:#1e221f;--ink:#f6f2e9;
--muted:#aca89d;--line:#2e332f;--soft:#232825;--accent:#cfaf7d;--bronze:#a68557;--mark:#3a3326;--mark-ink:#f6f2e9;
--neg:#e8a08a;--warn-bg:#232825;--warn-line:#3d433e;--warn:#e3cfa6;color-scheme:dark}}
:root[data-theme=dark]{--paper:#181b19;--bg:#1e221f;--ink:#f6f2e9;--muted:#aca89d;--line:#2e332f;--soft:#232825;
--accent:#cfaf7d;--bronze:#a68557;--mark:#3a3326;--mark-ink:#f6f2e9;--neg:#e8a08a;--warn-bg:#232825;--warn-line:#3d433e;
--warn:#e3cfa6;color-scheme:dark}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:18px/1.62 var(--serif);-webkit-font-smoothing:antialiased}
main{max-width:46rem;margin:0 auto;padding:24px 20px 140px}
h1{font:500 clamp(2rem,4.5vw,2.7rem)/1.08 var(--serif);letter-spacing:-.02em;margin:.4em 0 .2em}
h2{font:500 1.6rem/1.2 var(--serif);letter-spacing:-.015em;margin:2.4em 0 .6em;padding-top:.8em;
border-top:1px solid var(--ink);scroll-margin-top:12px}h3{font:600 1.02rem/1.3 var(--sans);margin:1.6em 0 .4em}
.meta,.small,table,.panel,.strip,.note,figcaption,summary{font-family:var(--sans)}.meta{color:var(--muted);font-size:.9rem}
.brandline{display:flex;align-items:center;gap:10px;color:var(--ink);margin:4px 0 18px}.brandline svg{height:22px;width:auto}
.brandline span{font:500 .85rem var(--sans);color:var(--muted)}
.notice{background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn);padding:12px 14px;border-radius:10px;
font:.9rem/1.5 var(--sans);margin:16px 0}.strip{background:var(--soft);border-radius:10px;padding:12px 14px;
font-size:.88rem;line-height:1.55}.s{cursor:pointer;border-bottom:1px dotted color-mix(in srgb,var(--accent) 55%,transparent);
transition:background-color .15s}.s:hover{background:color-mix(in srgb,var(--mark) 40%,transparent)}
.s.on{background:var(--mark);color:var(--mark-ink);border-bottom-color:var(--bronze)}
.s:focus-visible{outline:2px solid var(--bronze);outline-offset:2px;border-radius:2px}
sup{font:700 .6rem var(--sans);color:var(--accent);margin-left:1px}.s.on sup{color:var(--accent)}
.judg{border-left:3px solid var(--bronze);padding-left:12px}.note{font-size:.84rem;color:var(--muted);line-height:1.5}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.84rem;margin:.9em 0;line-height:1.45}
th,td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{font-weight:600;color:var(--muted)}tr:first-child th{color:var(--ink);border-bottom:2px solid var(--ink)}
td.n{text-align:right;white-space:nowrap}a{color:var(--accent)}
.panel{position:fixed;left:0;right:0;bottom:0;max-height:62vh;overflow:auto;background:var(--bg);color:var(--ink);
border-top:3px solid var(--bronze);box-shadow:0 -10px 40px rgba(10,16,28,.22);padding:16px 18px 22px;display:none;
font-size:.9rem;line-height:1.5}.panel.open{display:block}.panel .x{float:right;border:1px solid var(--line);
background:var(--soft);color:var(--ink);border-radius:999px;padding:5px 14px;font:600 .85rem var(--sans);cursor:pointer}
.panel .x:focus-visible{outline:2px solid var(--bronze);outline-offset:2px}.ev{border-top:1px solid var(--line);padding:10px 0}
.ev .detail,.ev blockquote{white-space:pre-line}.ev blockquote{margin:8px 0;padding:8px 12px;background:var(--soft);border-left:3px solid var(--accent);
font:.92rem/1.5 var(--serif)}.ev blockquote:last-of-type{border-left-color:var(--bronze)}
details{margin:.7em 0}summary{cursor:pointer;font-weight:600;font-size:.95rem}
.chart{margin:1em 0}.chart svg{width:100%;height:auto;max-width:560px}.chart figcaption{font-weight:600;font-size:.85rem;
color:var(--muted)}.chart rect{fill:var(--accent)}.chart rect.neg{fill:var(--neg)}.chart polyline{stroke:var(--accent)}
.chart circle{fill:var(--accent)}.chart text{fill:var(--ink)}.chart text.ax{fill:var(--muted)}.chart line{stroke:var(--line)}
h3.mean{margin-top:1.4em}h3.sub{font:600 1.08rem/1.3 var(--sans);margin:1.7em 0 .3em}h3.sub+p{margin-top:.3em}
@media(min-width:900px){.panel{left:auto;right:20px;bottom:20px;width:460px;border-radius:14px;border:1px solid var(--line);
border-top:3px solid var(--bronze)}}
.assessment{margin:2rem 0;font-family:var(--sans);font-size:.92rem;line-height:1.5;overflow-wrap:anywhere}
.assessment h2{margin-top:1.4rem}.assessment h3{margin:.25rem 0 .5rem}
.assessment h4{margin:1rem 0 .35rem}.assessment p{margin:.5rem 0}
.assessment ul{padding-left:1.25rem;margin:.5rem 0}.assessment li{margin:.35rem 0}
.assessment .grade{border-block:1px solid var(--line);padding:1rem 0;margin:1rem 0}
.grade strong{font:600 clamp(1.7rem,5vw,2.9rem)/1.1 var(--serif);display:block;color:var(--accent)}
.grade span{display:block;margin-top:.35rem;color:var(--muted)}
.assessment .cards{display:grid;gap:.8rem;grid-template-columns:repeat(2,minmax(0,1fr))}
.assessment .card{padding:1rem;border:1px solid var(--line);min-width:0;overflow-wrap:anywhere}
.assessment .cases{grid-template-columns:repeat(3,minmax(0,1fr))}
.assessment .case-value{display:block;font:600 1.75rem var(--serif);color:var(--accent)}
.case-value .s{display:inline-block}.analyst td.n{font-variant-numeric:tabular-nums}
.analyst .forecast{background:var(--soft)}.analyst th[scope=row]{border-bottom:1px solid var(--line)}
.ev{overflow-wrap:anywhere}
.origin{font:600 .73rem var(--sans);color:var(--accent);margin-right:.35em}
.assessment summary{font-weight:600;cursor:pointer;margin-top:.65rem}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
@media(min-width:900px){main{max-width:62rem}.narrative{max-width:46rem}}
@media(max-width:600px){.assessment .cards,.assessment .cases{grid-template-columns:minmax(0,1fr)}}
@media print{
:root{--paper:#fff;--bg:#fff;--ink:#000;--muted:#444;--line:#ccc;--soft:#f4f4f4;--accent:#1d3bb8;
--warn-bg:#fff;--warn-line:#999;--warn:#333;color-scheme:light}body{font-size:11pt}main{max-width:none;padding:0}
.panel,.tapnote{display:none!important}.s{border:0;cursor:auto}.s.on{background:none}h2{break-after:avoid}
figure,blockquote{break-inside:avoid}a{color:inherit}
.assessment{font-size:9pt}.assessment .cards,.assessment .cases{display:block}
.assessment .card{margin:.4rem 0}.assessment h3,.assessment h4{break-after:avoid}
.wrap{overflow:visible}
table{table-layout:fixed;font-size:8pt;break-inside:auto}
th,td,td.n{white-space:normal;overflow-wrap:anywhere;padding:4px}
tr{break-inside:avoid}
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
P.classList.add('open');const x=P.querySelector('.x');x.onclick=()=>{P.classList.remove('open');s.classList.remove('on');s.focus()};x.focus()}
document.addEventListener('click',ev=>{const s=ev.target.closest('[data-c]');if(s)show(s)});
document.addEventListener('keydown',ev=>{const s=ev.target.closest&&ev.target.closest('[data-c]');
if(s&&(ev.key==='Enter'||ev.key===' ')){ev.preventDefault();show(s)}if(ev.key==='Escape'&&P.classList.contains('open'))P.querySelector('.x').click()});
document.querySelectorAll('[data-c]').forEach(s=>{s.tabIndex=0;s.setAttribute('role','button')});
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
    """Render filing figures and their historical calculations in a table."""
    figs = [f for f in figs if not f.get("confidence_blocker")]
    years = sorted({f["period_end"] for f in figs if f["period_type"] == "fiscal_year"})[-3:]
    if not years:
        return "<p class='note'>No headline figures passed the checks.</p>"
    head = "".join(f"<th>{esc(y)}</th>" for y in years)
    listings = [entry for f in figs for entry in f.get("common_listings", [])]
    listed = listed_classes(ticker.upper().replace(".", "-"), listings)
    multi = any(len(f.get("share_classes", [])) > 1 for f in figs)
    by_period: dict[tuple[str, str], dict[str, Any]] = {}
    for figure in figs:
        if figure["period_type"] in ("fiscal_year", "balance_sheet_date"):
            key = figure["metric"], figure["period_end"]
            previous = by_period.setdefault(key, figure)
            if key[0] == "diluted_eps" and figure is not previous:
                security, prior = ((f.get("authority") or {}).get("security_class") for f in (figure, previous))
                if (listed == {security} and security != prior) or (security and not prior):
                    by_period[key] = figure
    by_calc = {k["id"]: k for k in calcs}
    levels = {f["id"]: f.get("confidence", "Standard") for f in figs}

    def level(ids: list[str]) -> str:
        """Return the weakest financial confidence among the displayed cell inputs."""
        return input_confidence.weakest(levels.get(i, "Estimated") for i in ids)

    def cell(ref: str, origin: str, amount: str) -> str:
        """Render one historical amount with its confidence and evidence citations."""
        return f'<td class="n s" data-c="{esc(ref)}">{presentation.label(origin)}{esc(amount)}</td>'

    def row(title: str, cells: dict[str, str], missing: str) -> str:
        """Place the dated observations in year order and label missing cells."""
        values = "".join(cells.get(y, f"<td class='n note'>{missing}</td>") for y in years)
        return f"<tr><th>{title}</th>{values}</tr>" if cells else ""

    rows = []
    for metric, label in METRICS.items():
        cells = {}
        point = metric == "common_shares_outstanding"
        for year in years:
            if metric == "common_shares_outstanding":
                if shares := common_shares(figs, year):
                    amount = fmt(shares["value"], "shares")
                    cells[year] = cell(" ".join(shares["ids"]), level(shares["ids"]), amount)
            elif f := by_period.get((metric, year)):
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
                cells[year] = cell(f["id"], origin, amount)
        basis = "as of date shown" if point else "year ended"
        rows.append(row(f"{esc(label)} <span class='small'>({basis})</span>", cells, "Not shown"))
    for prefix, label in HISTORICAL_CALCS.items():
        cells = {
            y: cell("calc:" + k["id"], level(k.get("figure_inputs", [])), presentation.amount(k["value"], k["unit"]))
            for y in years
            if (k := by_calc.get(f"{prefix}_{y}"))
        }
        rows.append(row(label, cells, "-"))
    table = f"<div class='wrap'><table><tr><th>Figure</th>{head}</tr>{''.join(rows)}</table></div>"
    revisions = dict.fromkeys(
        _restatement(f)
        for f in figs
        if f["period_end"] in years and f.get("confidence_reason", "").startswith(input_confidence.RESTATED)
    )
    if revisions:
        table += f"<details><summary>Restated history</summary><ul>{''.join(revisions)}</ul></details>"
    omit = tuple("revenue_growth_2" if prefix == "revenue_growth" else prefix + "_" for prefix in HISTORICAL_CALCS) + (
        "total_revenue",
        "free_cash_flow",
        "value_per_share",
        "risk_free_rate",
        "equity_beta",
        "cost_of_",
    )
    extra = "".join(
        f'<li><span class="s" data-c="calc:{esc(k["id"])}">{presentation.label(level(k.get("figure_inputs", [])))}'
        f"{esc(k['label'])}: {esc(presentation.amount(k['value'], k['unit']))}</span></li>"
        for k in calcs
        if not k["id"].startswith(omit)
    )
    return table + (f"<ul class='small'>{extra}</ul>" if extra else "") + (
        "<p class='note'>Figures are quoted from the filings, or read by code from the data the company filed with "
        "the SEC in structured form; every rate, margin and total is calculated by code. Tap a cell to see its "
        "passage.</p>")  # fmt: skip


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
    return f'<tr><th>{esc(heading)}</th><td class="n s" data-c="calc:{esc(k["id"])}">{esc(value)}</td></tr>'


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
        "<h3>Company-specific discount rate</h3><div class='wrap'><table>"
        f"<tr><th>Input or calculation</th><th>Value</th></tr>{rows}</table></div>"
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
        f"<th>{presentation.amount(g, 'percent')}{' (base)' if g == base_growth else ''}</th>" for g in grid["growths"]
    )
    body = ""
    for rate, row in zip(grid["rates"], grid["per_share"], strict=True):
        cells = "".join(
            "<td class='n note'>-</td>" if v is None else
            f"<td class='n'>{'<b>' if (rate, g) == (base_rate, base_growth) else ''}{fmt(v, 'usd_per_share')}"
            f"{'</b>' if (rate, g) == (base_rate, base_growth) else ''}</td>"
            for g, v in zip(grid["growths"], row, strict=True))  # fmt: skip
        body += (
            f"<tr><th>{presentation.amount(rate, 'percent')}{' (base)' if rate == base_rate else ''}</th>{cells}</tr>"
        )
    names = (grid["rate"].replace("_", " "), grid["growth"].replace("_", " "))
    floor = " A shortfall after senior claims gives common equity a value of $0." if any(
        0 in row for row in grid["per_share"]) else ""  # fmt: skip
    return ("<h3>Model value per share at other rates (base scenario, Estimated)</h3><div class='wrap judg'><table>"
            f"<tr><th>{esc(names[0].capitalize())} down, {esc(names[1])} across</th>{head}</tr>{body}</table></div>"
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
        "<h3>Cross-checks on the base scenario (judgment)</h3><div class='wrap judg'><table>"
        f"<tr><th>Check</th><th>Value</th></tr>{rows}</table></div>" if rows else ""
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

    head = "".join(f"<th>{esc(t)}</th>" for _, t in cols)
    body = "".join(f"<tr><th>{esc(r['name'])}<br><span class='note'>{esc('year to ' + r['year'] if r['year'] else '')}</span></th>"
                   + "".join(_text_cell(r.get(k) or {}, numeric=k in ("revenue", "growth", "margin", "pe")) for k, _ in cols) + "</tr>" for r in rows)  # fmt: skip
    return ("<h3>The company and its named rivals (code-built)</h3><div class='wrap'><table>"
            f"<tr><th>Company</th>{head}</tr>{body}</table></div><p class='note'>Revenue, growth and margin are "
            "drawn from each company's own annual report. For a bank, revenue is net interest income plus noninterest income "
            "and margin is net income divided by that revenue. Pay peers are named in the proxy statement for pay comparison.</p>")  # fmt: skip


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
    title = src.get("title") or fallback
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


def _text_cell(cell: dict[str, Any], *, numeric: bool = False, narrative: bool = False) -> str:
    text = cell.get("text", "")
    if not numeric and not narrative and numbers_in(text):
        text = "see cited evidence" if cell.get("cites") else ""
    text = presentation.readable_text(text)
    if cell.get("cites") and (text or narrative):
        refs = esc(" ".join(cell["cites"]))
        origin = presentation.label("AI judgment") if narrative else ""
        return f'<td class="{"n s" if numeric else "s"}" data-c="{refs}">{origin}{esc(text)}</td>'
    if narrative and text == MISSING:
        text = "Unverified in this report"
    return f"<td class='note'>{esc(text if narrative else text or 'not found')}</td>"


def _narrative(run: dict[str, Any], sections: list[dict[str, Any]]) -> list[str]:
    c, calcs = run["company"], run["calcs"]
    body: list[str] = []
    numbers = count(1)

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
            head = "".join(f"<th>{esc(col)}</th>" for col in t["columns"])
            rows = "".join(
                "<tr>" + "".join(_text_cell(cell, narrative=True) for cell in r["cells"]) + "</tr>" for r in t["rows"]
            )
            body.append(f"<h3>{esc(t['title'])}</h3><div class='wrap'><table><tr>{head}</tr>{rows}</table></div>")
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
    data_line += "".join(f"A check by code on the figures: {esc(note)} " for note in checks.get("figure_checks", []))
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
                      "out as gross profit less operating expenses, and kept it only because it reconciles to income "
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
    exch = ", ".join(dict.fromkeys(x for x in c.get("exchanges") or [] if x))  # once each, as SEC records list it
    exch = f"exchange in SEC records: {exch}" if exch else ""
    fy = fiscal_year_label(c, sources, run["figures"])
    narrative_notice = (
        "It was researched and written by AI agents, and no person reviewed it. Statements can be wrong."
        if sections
        else "This report contains filing figures and code-calculated results."
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,600;1,6..72,400&family=Schibsted+Grotesk:wght@400;600;700&display=swap"><title>{esc(c["name"])} ({esc(c["ticker"])}) research report</title>
<style>{CSS}</style></head><body><main>
<div class="brandline">{brand.lockup_svg("lockup", "Metis")}<span>Research report, {esc(c["as_of"])}</span></div><h1>{esc(c["name"])}</h1>
<p class="meta">{esc(c["ticker"])}{" · " + esc(exch) if exch else ""} · {esc(c["sic_description"])} · {esc(fy)}</p>
<p class="meta"><b>For information only. Not investment advice.</b></p>
{("<h2>Errata</h2>" + presentation.items(run["errata"])) if run.get("errata") else ""}
{lead}
<div class="narrative">
<p class="notice">{narrative_notice} Forecasts and the valuation range depend on assumptions.</p>
{('<p class="note">This report is Partial. See the limits below.</p>' if run.get("integrity") == "partial" else "")}
<p class="note tapnote">Select a linked figure or sentence to see its sources and calculations.</p>
{"".join(_narrative(run, sections))}
<h2 id="limits">Limits of this report</h2><ul>{"".join(f"<li>{x}</li>" for x in limits)}</ul>
<h2 id="appendix">Appendix</h2><p>Checking removed {removed} drafted {"sentence" if removed == 1 else "sentences"}.</p>
<details><summary>Sources cited ({len(src_list)})</summary><ul class="small">{"".join(src_list)}</ul></details>
<details><summary>Verification record</summary><div class="strip">{_verification_strip(run)}</div></details>
<details><summary>How this report was made: agent runs, time and list-price cost</summary><div class="wrap"><table>
<tr><th>Run</th><th>Model</th><th>Time</th><th>List price</th></tr>{usage_rows}
<tr><th colspan="2">Total</th><td class="n">{run["wall_minutes"]:.0f} min elapsed</td><td class="n">{cost}</td></tr></table></div>
<p class="note">Costs use list prices.</p></details>
<details><summary>Questions the research agents were given</summary><p class="small">{qtext}</p><ul class="small">{qlist}</ul></details>
<p class="note">Informational only; not investment advice. SEC filings from sec.gov.</p>
</div></main><aside id="panel" class="panel" aria-live="polite"></aside>
<script type="application/json" id="ev">{data}</script><script>{JS}</script></body></html>"""
