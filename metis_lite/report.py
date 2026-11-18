"""Lay out the report as one self-contained HTML file from the saved run files. No AI call."""

from __future__ import annotations

import html
import json
from typing import Any

from . import brand
from .calc import EQUITY_RISK_PREMIUM, MAGNITUDES, METRICS, SCENARIOS, SHARE_PERIOD, fmt, unsupported_drivers
from .writer import SECTIONS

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
.ev blockquote{white-space:pre-line;margin:8px 0;padding:8px 12px;background:var(--soft);border-left:3px solid var(--accent);
font:.92rem/1.5 var(--serif)}.ev blockquote:last-of-type{border-left-color:var(--bronze)}
details{margin:.7em 0}summary{cursor:pointer;font-weight:600;font-size:.95rem}
.chart{margin:1em 0}.chart svg{width:100%;height:auto;max-width:560px}.chart figcaption{font-weight:600;font-size:.85rem;
color:var(--muted)}.chart rect{fill:var(--accent)}.chart rect.neg{fill:var(--neg)}.chart polyline{stroke:var(--accent)}
.chart circle{fill:var(--accent)}.chart text{fill:var(--ink)}.chart text.ax{fill:var(--muted)}.chart line{stroke:var(--line)}
h3.mean{margin-top:1.4em}h3.sub{font:600 1.08rem/1.3 var(--sans);margin:1.7em 0 .3em}h3.sub+p{margin-top:.3em}
@media(min-width:900px){.panel{left:auto;right:20px;bottom:20px;width:460px;border-radius:14px;border:1px solid var(--line);
border-top:3px solid var(--bronze)}}
@media print{:root{--paper:#fff;--bg:#fff;--ink:#000;--muted:#444;--line:#ccc;--soft:#f4f4f4;--accent:#1d3bb8;
--warn-bg:#fff;--warn-line:#999;--warn:#333;color-scheme:light}body{font-size:11pt}main{max-width:none;padding:0}
.panel,.tapnote{display:none!important}.s{border:0;cursor:auto}.s.on{background:none}h2{break-after:avoid}
table,figure,blockquote{break-inside:avoid}a{color:inherit}}
"""
JS = """
const E=JSON.parse(document.getElementById('ev').textContent);const P=document.getElementById('panel');
function esc(t){return String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function item(id,seen){const e=E[id];if(!e||seen.has(id))return '';seen=new Set(seen).add(id);
const sub=()=>e.inputs.map(i=>item(i,seen)).join('');if(e.t==='assumption'){const how=e.how==='derived'?
['worked out by code','How it was worked out']:e.how==='convention'?['a stated convention','What it is']:
['analyst judgment','Reason given by the valuation agent (judgment; only the claims below were checked)'];
return `<div class="ev"><b>Assumption (${how[0]})</b>: ${esc(e.label)}, ${esc(e.values)}<br>${how[1]}: ${esc(e.reason)}`+
(e.inputs.length?sub():e.how?'':'<br><span class="note">None of the claims this reason cites passed the checks.</span>')+'</div>'}if(e.t==='calc'){return `<div class="ev"><b>${e.inputs.length?'Calculation by code':'Market data'}</b>: `+
`${esc(e.label)} = <b>${esc(e.display)}</b><br><span class="note">Formula: ${esc(e.formula)}</span>`+sub()+'</div>'}
let h=`<div class="ev"><b>${esc(e.title)}</b>`+(e.url?` · <a href="${esc(e.url)}" target="_blank" rel="noopener">open source</a>`:'')+
`<br>${esc(e.text)}`;if(e.context)h+=`<blockquote>${esc(e.context)}</blockquote>`;
h+=`<blockquote>${esc(e.passage)}</blockquote><span class="note">Exact passage confirmed in the saved copy by code. `+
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


def esc(t: Any) -> str:
    return html.escape(str(t))


def sentence(s: dict[str, Any], n: int) -> str:
    return f'<span class="s" data-c="{esc(" ".join(s["cites"]))}">{esc(s["text"])}<sup>{n}</sup></span> '


def figures_table(figs: list[dict[str, Any]], calcs: list[dict[str, Any]]) -> str:
    years = sorted({f["period_end"] for f in figs if f["period_type"] == "fiscal_year"})[-3:]
    if not years:
        return "<p class='note'>No headline figures passed the checks.</p>"
    head = "".join(f"<th>Year to {esc(y)}</th>" for y in years)
    rows = []
    for metric, label in METRICS.items():
        cells = []
        for y in years:
            f = next((f for f in figs if f["metric"] == metric and f["period_end"] == y
                      and f["period_type"] == "fiscal_year"), None)  # fmt: skip
            if f:
                unit = "percent" if metric == "reported_roe" else "usd_per_share" if metric == "diluted_eps" else "usd"
                if f.get("currency") and f["currency"] != "USD":
                    unit = f["currency"] + ("/shares" if metric == "diluted_eps" else "")
                value = abs(f["value"]) if metric in MAGNITUDES else f["value"]  # an amount paid or charged
                disp = f"{value / 1e6:,.1f} million" if metric == "diluted_shares" else fmt(value, unit)
                cells.append(f'<td class="n s" data-c="{esc(f["id"])}">{esc(disp)}</td>')
            else:
                cells.append("<td class='n note'>not found</td>")
        if any("data-c" in c for c in cells):
            rows.append(f"<tr><th>{esc(label)}</th>{''.join(cells)}</tr>")
    for prefix, label in (("revenue_growth", "Revenue growth"), ("gross_margin", "Gross margin"),
                          ("operating_margin", "Operating margin"), ("net_margin", "Net margin"),
                          ("fcf_margin", "Free cash flow margin"), ("efficiency_ratio", "Efficiency ratio"),
                          ("ebitda", "EBITDA"), ("interest_cover", "Interest cover"),
                          ("fcf_after_stock_pay", "Free cash flow after stock-based compensation"),
                          ("cash_returned", "Cash returned to shareholders")):  # fmt: skip
        cells = []
        for y in years:
            k = next((k for k in calcs if k["id"] == f"{prefix}_{y}"), None)
            cells.append(f'<td class="n s" data-c="calc:{esc(k["id"])}">{esc(k["display"])}</td>' if k
                         else "<td class='n note'>-</td>")  # fmt: skip
        if any("data-c" in c for c in cells):
            rows.append(f"<tr><th>{label} (code)</th>{''.join(cells)}</tr>")
    table = f"<div class='wrap'><table><tr><th>Figure</th>{head}</tr>{''.join(rows)}</table></div>"
    others = [k for k in calcs if not any(k["id"].startswith(p) for p in ("revenue_growth_2", "gross_margin", "operating_margin",
              "net_margin", "fcf_margin", "efficiency_ratio", "total_revenue", "free_cash_flow", "value_per_share",
              "ebitda_", "interest_cover_", "fcf_after_stock_pay_", "cash_returned_", "risk_free_rate", "equity_beta",
              "cost_of_"))]  # fmt: skip
    extra = "".join(f'<li><span class="s" data-c="calc:{esc(k["id"])}">{esc(k["label"])}: {esc(k["display"])}</span></li>'
                    for k in others)  # fmt: skip
    return table + (f"<ul class='small'>{extra}</ul>" if extra else "") + (
        "<p class='note'>Figures are quoted from the filings, or read by code from the data the company filed with "
        "the SEC in structured form; every rate, margin and total is calculated by code. Tap a cell to see its "
        "passage.</p>")  # fmt: skip


MARKET_ROWS = [("close_price", "Closing share price"), ("market_value", "Market value of the shares"),
               ("enterprise_value", "Enterprise value"), ("price_to_earnings", "Price to earnings, latest fiscal year"),
               ("price_to_earnings_ttm", "Price to earnings, latest twelve months"),
               ("ev_to_ebitda", "Enterprise value to EBITDA"),
               ("ev_to_operating_income", "Enterprise value to operating income"),
               ("ev_to_revenue", "Enterprise value to revenue"), ("free_cash_flow_yield", "Free cash flow yield"),
               ("cash_return_yield", "Cash return yield"), ("price_to_book", "Price to book")]  # fmt: skip
CAPITAL_ROWS = [("risk_free_rate", "Risk-free rate"), ("equity_beta", "Equity beta"),
                ("cost_of_equity", "Cost of equity"), ("cost_of_debt", "Cost of debt before tax"),
                ("cost_of_capital", "Cost of capital")]  # fmt: skip


def capital_block(calcs: list[dict[str, Any]], bank: bool) -> str:
    """How the discount rate was worked out, each step a tap away from its arithmetic."""
    by_id = {k["id"]: k for k in calcs}
    rows = "".join(f'<tr><th>{esc(label)}</th><td class="n s" data-c="calc:{esc(cid)}">{esc(by_id[cid]["display"])}</td>'
                   f"<td class='small note'>{esc(by_id[cid]['formula'])}</td></tr>"
                   for cid, label in CAPITAL_ROWS if cid in by_id and not (bank and cid == "cost_of_capital"))  # fmt: skip
    if "cost_of_equity" not in by_id:
        return ""
    used = "cost of equity" if bank else "cost of capital"
    return ("<h3>Discount rate (worked out by code from market data)</h3><div class='wrap'><table>"
            f"<tr><th>Step</th><th>Value</th><th>How</th></tr>{rows}</table></div>"
            f"<p class='note'>The model discounts at the {used}, rounded to one decimal place. The Treasury yield and "
            f"the share prices behind the beta are market data, not from a filing. The equity risk premium of "
            f"{EQUITY_RISK_PREMIUM:g}% is a stated convention; a different premium gives a different rate.</p>")  # fmt: skip


def sensitivity_block(val: dict[str, Any]) -> str:
    """The base-scenario model value per share at higher and lower discount and long-run growth rates."""
    grid = val.get("sensitivity") or {}
    if not grid.get("per_share"):
        return ""
    base_rate, base_growth = grid["rates"][len(grid["rates"]) // 2], grid["growths"][len(grid["growths"]) // 2]
    head = "".join(f"<th>{g:g}%{' (base)' if g == base_growth else ''}</th>" for g in grid["growths"])
    body = ""
    for rate, row in zip(grid["rates"], grid["per_share"], strict=True):
        cells = "".join(
            "<td class='n note'>-</td>" if v is None else
            f"<td class='n'>{'<b>' if (rate, g) == (base_rate, base_growth) else ''}{fmt(v, 'usd_per_share')}"
            f"{'</b>' if (rate, g) == (base_rate, base_growth) else ''}</td>"
            for g, v in zip(grid["growths"], row, strict=True))  # fmt: skip
        body += f"<tr><th>{rate:g}%{' (base)' if rate == base_rate else ''}</th>{cells}</tr>"
    names = (grid["rate"].replace("_", " "), grid["growth"].replace("_", " "))
    return ("<h3>Model value per share at other rates (base scenario, judgment)</h3><div class='wrap judg'><table>"
            f"<tr><th>{esc(names[0].capitalize())} down, {esc(names[1])} across</th>{head}</tr>{body}</table></div>"
            f"<p class='note'>Every other base assumption is unchanged. The {esc(names[0])} and the {esc(names[1])} "
            "are held at their base values in all three scenarios; this table shows how much the model value "
            "moves with them.</p>")  # fmt: skip


def market_block(val: dict[str, Any], calcs: list[dict[str, Any]]) -> str:
    """The market measures at the latest close and the two cross-checks on the base scenario, each a tap away
    from its arithmetic. Facts and arithmetic only: no view on the price."""
    by_id = {k["id"]: k for k in [*calcs, *val.get("calcs", [])]}

    def row(cid: str, label: str, note: str = "") -> str:
        k = by_id.get(cid)
        if not k:
            return ""
        return (f'<tr><th>{esc(label)}</th><td class="n s" data-c="calc:{esc(cid)}">{esc(k["display"])}</td>'
                f"<td class='small note'>{esc(note or k['label'])}</td></tr>")  # fmt: skip

    market = "".join(row(cid, label) for cid, label in MARKET_ROWS)
    out = ""
    if market:
        out += ("<h3>Market measures at the latest close (calculated by code)</h3><div class='wrap'><table>"
                f"<tr><th>Measure</th><th>Value</th><th>What it is</th></tr>{market}</table></div>"
                "<p class='note'>The closing price is market data from the price source, not from a filing. The "
                "measures set it against the company's own reported figures. They say nothing about whether the "
                "price is high or low.</p>")  # fmt: skip
    check = val.get("fcf_check") or {}
    rows = (row(check.get("model", "calc:")[5:], "Model free cash flow, first forecast year (base)")
            + row(check.get("reported", "calc:")[5:], "Latest historical cash flow to all investors")
            + row("fiscal_close_price", "Closing share price at the model balance sheet date")
            + row("implied_revenue_growth", "Revenue growth the closing price implies")
            + row("implied_return_on_equity", "Return on equity the closing price implies"))  # fmt: skip
    if rows:
        out += (
            "<h3>Cross-checks on the base scenario (judgment)</h3><div class='wrap judg'><table>"
            f"<tr><th>Check</th><th>Value</th><th>What it is</th></tr>{rows}</table></div>"
        )
    if "fiscal_close_price" in by_id:
        out += "<p class='note'>This comparison applies the report's assumptions to the share price at the model balance sheet date. The price row gives the trading date.</p>"
    elif by_id.keys() & {"implied_revenue_growth", "implied_return_on_equity"} or val.get("implied_roc_percent"):
        out += "<p class='note'>This archived comparison uses the report's market close. Its date can differ from the model's fiscal year end.</p>"
    return out


def forecast_comparison(val: dict[str, Any]) -> str:
    parts = []
    start = val.get("starting_figures", {})
    if start.get("fiscal") is not None:
        text = f"{start['measure']} for the fiscal year ended {start['fiscal_end']}: {fmt(start['fiscal'], 'usd')}."
        if start.get("trailing") is not None:
            text += f" Trailing twelve months ended {start['trailing_end']}: {fmt(start['trailing'], 'usd')}."
        parts.append("<p>" + esc(text) + "</p>")
    if val.get("start_note"):
        parts.append("<p>" + esc(val["start_note"]) + "</p>")
    external = val.get("consensus")
    if external is None:
        return "".join(parts)
    parts.append("<h3>Base case and analyst consensus</h3>")
    parts.append(
        "<p>"
        + esc(
            external.get("error")
            or f"Analyst consensus from FMP, retrieved {external['retrieved']}, not verified by Metis."
        )
        + "</p>"
    )
    if external.get("cache_note"):
        parts.append("<p>" + esc(external["cache_note"]) + "</p>")
    base = {r["fiscal_end"]: r for r in val.get("base_comparison", [])}
    estimates = {r["fiscal_end"]: r for r in external.get("rows", [])}

    def cell(v: Any, unit: str) -> str:
        return fmt(v, unit) if v is not None else "Unavailable"

    rows = []
    notes = set()
    for end in external["periods"]:
        b, e = base.get(end, {}), estimates.get(end, {})
        if b.get("eps_basis"):
            notes.add(b["eps_basis"])
        if e.get("provider_end", end) != end:
            notes.add(f"FMP labels the fiscal period ending {end} as {e['provider_end']}.")
        cells = [
            end,
            cell(b.get("revenue"), "usd"),
            cell(e.get("revenue"), "usd"),
            cell(b.get("eps"), "usd_per_share"),
            cell(e.get("eps"), "usd_per_share"),
        ]
        rows.append("<tr>" + "".join("<td>" + esc(v) + "</td>" for v in cells) + "</tr>")
    if rows:
        parts.append(
            "<div class='wrap'><table><tr><th>Fiscal year ending</th><th>Base revenue</th><th>Consensus revenue</th><th>Base EPS</th><th>Consensus EPS</th></tr>"
            + "".join(rows)
            + "</table></div>"
        )
        parts.extend("<p class='small'>" + esc(n) + "</p>" for n in sorted(notes))
    return "".join(parts)


def valuation_block(val: dict[str, Any], price: dict[str, Any] | None = None,
                    calcs: list[dict[str, Any]] | None = None) -> str:  # fmt: skip
    if val.get("research_only"):
        return f"<p><strong>No valuation offered.</strong> {esc(val['research_only'])}</p>"
    banner = ("<p class='notice'>Analyst judgment. The model values below come from assumptions chosen by an AI "
              "agent beside the company's own history (calculated by code), with the reasons shown. Code does the "
              "arithmetic. Other reasonable assumptions give other values. This is not a price target, a rating or "
              "advice.</p>")  # fmt: skip
    banner += forecast_comparison(val)
    p = price or {}
    price_line = (f"<p class='small'>Latest closing share price: <b>{fmt(p['price'], 'usd_per_share')}</b> on "
                  f"{esc(p['date'])} (source: {esc(p['source'])}). Shown for reference only.</p>" if p.get("price")
                  else f"<p class='small'>No share price is shown: {esc(p.get('error', 'no price was fetched'))}.</p>")  # fmt: skip
    if not val.get("scenarios"):
        return (banner + f"<p>Assumptions with no company-specific basis found: {val.get('missing_basis',0)}.</p>" + f"<p class='note'>The valuation was not computed: {esc('; '.join(val.get('problems', [])))}.</p>"
                + price_line + market_block(val, calcs or []))  # fmt: skip
    rows = []
    history = val.get("history") or {}
    for name, a in val["assumptions"].items():
        label = "Stated convention" if a.get("convention") else "Reason given by the valuation agent (judgment)"
        said = esc(label + ": " + a["reason"])
        j = "" if a.get("derived") else f' data-j="{said}"'  # a rate code worked out is not a judgment
        cites = esc(" ".join(f"{c}" for c in a.get("evidence", [])))
        past = history.get(name, [])
        hist_cell = ("; ".join(f'<span class="s" data-c="{esc(h["id"])}">{esc(h["year_end"][:4])}: {esc(h["display"])}</span>'
                               for h in past[-5:]) if past else
                     "<span class='note'>" + ("worked out by code from market data" if a.get("derived") else
                                              "convention" if a.get("convention") else "not available") + "</span>")  # fmt: skip
        cash = sorted((k for k in calcs or [] if k["id"].startswith("cash_conversion_")), key=lambda k: k["id"])
        if name == "reinvestment_rate" and cash:  # what the company in fact kept as cash, beside the assumption
            kept = "; ".join(f'<span class="s" data-c="calc:{esc(k["id"])}">{esc(k["id"][-10:-6])}: {esc(k["display"])}</span>'
                             for k in cash[-5:])  # fmt: skip
            hist_cell = (
                hist_cell if past else ""
            ) + f"<div>Free cash flow as a share of after-tax operating profit: {kept}</div>"
        rows.append(f'<tr><th><span class="s" data-c="{cites}"{j}>{esc(name.replace("_", " "))} (%)</span></th>'
                    f"<td class='small'>{hist_cell}</td>"
                    + "".join(f"<td class='n'>{a[s]:g}</td>" for s in SCENARIOS) + "</tr>")  # fmt: skip
        rows.append(
            "<tr><td colspan='5'>"
            + esc(a["reason"])
            + ("<p>" + esc(a["comparison"]) + "</p>" if a.get("comparison") else "")
            + "<ul>"
            + "".join(
                "<li>" + esc(f) + "</li>" for f in dict.fromkeys([*a.get("facts", []), *a.get("comparison_facts", [])])
            )
            + "</ul></td></tr>"
        )
    per = "".join(f'<td class="n s" data-c="calc:value_per_share_{s}"><b>{fmt(val["scenarios"][s]["per_share"], "usd_per_share")}</b></td>'
                  for s in SCENARIOS)  # fmt: skip
    missing = unsupported_drivers(val["assumptions"])
    range_label = "Model value per share"
    if missing:
        range_label = (
            "Illustrative model value per share"
            f"<div class='small'>Company-specific support is missing for {esc(', '.join(missing))}.</div>"
        )
    sh = val.get("shares") or {}
    basis = (f" It starts from {esc(val['base_period'])}." if val.get("base_period") else "") + (
        f" Equity base: {esc(val['equity_base'])}." if val.get("equity_base") else "") + (
        f" {esc(val['margin_note'])}" if val.get("margin_note") else "") + (
        f" Divided by {sh['value'] / 1e6:,.1f} million diluted shares ({esc(SHARE_PERIOD[sh['period_type']])} "
        f"{esc(sh['period_end'])})." if sh else "")  # fmt: skip
    horizon = val.get("horizon") or ("a perpetual excess-return formula on book equity" if "excess" in val["method"]
                                     else "five forecast years, then a growing perpetuity")  # fmt: skip
    return (banner + f"<p class='small'>Method: {esc(val['method'])}, {esc(horizon)}.{basis}</p><div class='wrap judg'>"
            f"<table><tr><th>Assumption</th><th>Company history (code)</th><th>Lower</th><th>Base</th><th>Upper</th></tr>"
            f"{''.join(rows)}<tr><th>{range_label}</th><td></td>{per}</tr></table></div>{price_line}"
            "<p class='note'>Tap an assumption for its reason and the evidence it cites; tap a year for the calculation.</p>"
            + f"<p>Assumptions with no company-specific basis found: {val.get('missing_basis',0)}.</p><p>{esc(val.get('implied_note',''))}</p><p>{esc(val.get('fcf_note',''))}</p><p>{esc(val.get('recovery_note',''))}</p>" + capital_block(calcs or [], "excess" in val["method"]) + sensitivity_block(val)
            + market_block(val, calcs or []))  # fmt: skip


def rival_block(rows: list[dict[str, Any]]) -> str:
    """The code-built comparison: the company and its named rivals on the same measures."""
    if not rows:
        return ""
    cols = [("basis", "How it is named"), ("sells", "What it sells"), ("revenue", "Revenue, latest year"),
            ("growth", "Revenue growth"), ("margin", rows[0].get("margin_kind", "Operating margin")),
            *([("pe", "Price to earnings")] if any(r.get("pe", {}).get("text") for r in rows) else []),
            ("strategy", "Strategy or latest move")]  # fmt: skip

    def cell(c: dict[str, Any], num: bool) -> str:
        if not c["text"]:
            return "<td class='note'>not found</td>"
        cls = "n s" if num else "s"
        return (
            f'<td class="{cls}" data-c="{esc(" ".join(c["cites"]))}">{esc(c["text"])}</td>'
            if c["cites"]
            else f"<td class='note'>{esc(c['text'])}</td>"
        )

    head = "".join(f"<th>{esc(t)}</th>" for _, t in cols)
    body = "".join(f"<tr><th>{esc(r['name'])}<br><span class='note'>{esc('year to ' + r['year'] if r['year'] else '')}</span></th>"
                   + "".join(cell(r.get(k) or {"text": "", "cites": []}, k in ("revenue", "growth", "margin", "pe")) for k, _ in cols) + "</tr>" for r in rows)  # fmt: skip
    return ("<h3>The company and its named rivals (code-built)</h3><div class='wrap'><table>"
            f"<tr><th>Company</th>{head}</tr>{body}</table></div><p class='note'>Revenue, growth and margin are "
            "calculated by code from each company's own annual report; price to earnings is each company's latest "
            "closing price over its own latest reported diluted earnings per share (for a bank, revenue is net interest income plus "
            "noninterest income and the margin is net income over that revenue). A pay peer is a company named in the proxy "
            "statement for pay comparison, not necessarily a competitor.</p>")  # fmt: skip


def _bars(points: list[tuple[str, float, str]], title: str, unit: str, line: bool = False) -> str:
    """A small inline chart drawn by code: bars (or a line) per year, each labelled with its value."""
    if len(points) < 2:
        return ""
    w, h, pad = 520, 190, 34
    vals = [v for _, v, _ in points]
    lo, hi = min(0.0, min(vals)), max(0.0, max(vals))
    span = (hi - lo) or 1.0
    step = (w - 2 * pad) / len(points)

    def y(v: float) -> float:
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
    rev = sorted(
        (f["period_end"], f["value"]) for f in figs if f["metric"] == "revenue" and f["period_type"] == "fiscal_year"
    )
    by_id = {k["id"]: k for k in calcs}
    if bank:
        rev = sorted((k["id"].rsplit("_", 1)[1], k["value"]) for k in calcs if k["id"].startswith("total_revenue_2"))
    margin = [(e, by_id[f"operating_margin_{e}"]) for e, _ in rev if f"operating_margin_{e}" in by_id]
    fcf = [(e, by_id[f"free_cash_flow_{e}"]) for e, _ in rev if f"free_cash_flow_{e}" in by_id]
    currency = next((f["currency"] for f in figs if f["metric"] == "revenue" and f.get("currency")), "usd")
    out = [_bars([(e[:4], v, fmt(v, currency).replace(" billion", "bn").replace(" million", "m")) for e, v in rev],
                 "Revenue by fiscal year (from the filings)", "usd"),
           _bars([(e[:4], k["value"], k["display"]) for e, k in margin], "Operating margin (calculated by code)", "percent",
                 line=True),
           _bars([(e[:4], k["value"], fmt(k["value"], k["unit"]).replace(" billion", "bn").replace(" million", "m"))
                  for e, k in fcf], "Free cash flow (calculated by code)", "usd")]  # fmt: skip
    got = "".join(out)
    return f"<div class='charts'>{got}</div>" if got else ""


def build(run: dict[str, Any]) -> str:
    c, report, claims, calcs, val = (
        run["company"],
        run["report"],
        run["claims"],
        run["calcs"],
        run["valuation"],
    )
    sources = run["sources"]
    kept = [x for x in claims if x["status"] == "kept"]
    ev: dict[str, Any] = {}
    for x in kept:
        src = sources.get(x["source"], {})
        ev[x["id"]] = {"t": "claim", "text": x["text"], "passage": x["passage"], "context": "\n".join(t for t in (x.get("near", ""), x.get("context", "")) if t),
                       "title": src.get("title") or src.get("url", ""), "url": src.get("url", ""),
                       "checker": x.get("checker", ""), "why": x.get("check_reason", "")}  # fmt: skip
    for k in calcs + val.get("calcs", []):  # before the assumptions, which may cite calculations
        ev["calc:" + k["id"]] = {"t": "calc", "label": k["label"], "display": k["display"],
                                 "formula": k["formula"], "inputs": k["inputs"]}  # fmt: skip
    for name, a in (val.get("assumptions") or {}).items():
        how = "derived" if a.get("derived") else "convention" if a.get("convention") else ""
        ev["assumption:" + name] = {"t": "assumption", "label": name.replace("_", " "), "reason": a["reason"], "how": how,
                                    "values": f"lower {a['lower']:g}%, base {a['base']:g}%, upper {a['upper']:g}%",
                                    "inputs": [e for e in a.get("evidence", []) if e in ev]}  # fmt: skip
    body, n = [], 0
    titles = dict(SECTIONS)
    for sec in report["sections"]:
        body.append(f"<h2 id='{sec['key']}'>{esc(titles[sec['key']])}</h2>")
        judg = " class='judg'" if sec["key"] == "outlook" else ""
        for p in sec["paragraphs"]:
            parts = []
            for s in p["sentences"]:
                n += 1
                parts.append(sentence(s, n))
            if p.get("heading"):
                body.append(f"<h3 class='sub'>{esc(p['heading'])}</h3>")
            body.append(f"<p{judg}>{''.join(parts)}</p>")
        for t in sec["tables"]:
            head = "".join(f"<th>{esc(col)}</th>" for col in t["columns"])
            rows = "".join("<tr>" + "".join(
                f'<td class="s" data-c="{esc(" ".join(cell["cites"]))}">{esc(cell["text"])}</td>' if cell["cites"]
                else f"<td class='note'>{esc(cell['text'])}</td>" for cell in r["cells"]) + "</tr>" for r in t["rows"])  # fmt: skip
            body.append(f"<h3>{esc(t['title'])}</h3><div class='wrap'><table><tr>{head}</tr>{rows}</table></div>")
        if sec["key"] == "competitors":
            body.append(rival_block(run.get("rival_table", [])))
        if sec["key"] == "financials":
            body.append(
                "<h3>Key figures</h3>"
                + charts(run["figures"], calcs, c.get("playbook") == "banks")
                + figures_table(run["figures"], calcs)
            )
        if sec["key"] == "outlook":
            body.append(
                ("<h3>Valuation</h3>" if val.get("research_only") else "<h3>Model value range (judgment)</h3>")
                + valuation_block(val, run.get("price"), calcs)
            )
        meaning = sec.get("meaning", {}).get("sentences", [])
        if meaning:
            parts = []
            for s in meaning:
                n += 1
                parts.append(sentence(s, n))
            body.append(
                f"<h3 class='mean'>What this means <span class='note'>(judgment)</span></h3>"
                f"<p class='judg'>{''.join(parts)}</p>"
            )
    drops: dict[str, int] = {}
    checks = run.get("data_checks") or {}
    from_agents = [x for x in claims if x.get("agent") != "sec_data"]  # the rest were read by code from SEC data
    kept_agents = [x for x in kept if x.get("agent") != "sec_data"]
    for x in claims:
        if x["status"] != "kept":
            key = x.get("reason", "other").split(" (")[0]
            key = "checker found it unsupported or unclear" if key.startswith("checker") else key
            drops[key] = drops.get(key, 0) + 1
    checkers = sorted({x.get("checker", "") for x in kept_agents if x.get("checker")})
    names = {"gpt-6.1-sol": "GPT-6.1 Sol (OpenAI, through Codex)", "gpt-6.2-sol": "GPT-6.2 Sol (OpenAI, through Codex)",
             "claude-sonnet-5-5": "Claude Sonnet 5.5 in a fresh context (fallback)"}  # fmt: skip
    repaired = sum(bool(x.get("repaired")) for x in claims)
    kept_repaired = sum(bool(x.get("repaired")) for x in kept)
    rv = run.get("review") or {}
    checker_text = " and ".join(names.get(k, k) for k in checkers) or "none"
    data_line = (f"Code confirmed {checks['confirmed']} of the {checks['checked']} figures the agents quoted against "
                 f"the data the company filed with the SEC in structured form, and read {checks['filled']} more "
                 "figures from it. " if "checked" in checks else "")  # fmt: skip
    strip = (f"<b>{len(kept_agents)}</b> claims kept of {len(from_agents)} returned by the research agents; "
             f"{len(from_agents) - len(kept_agents)} dropped ("
             + "; ".join(f"{v} {esc(k)}" for k, v in sorted(drops.items(), key=lambda kv: -kv[1])) + "). "
             f"Checker: {esc(checker_text)}. {repaired} rejected claims went back to their agent once; "
             f"{kept_repaired} of them then passed. " + data_line
             + (f"Every written sentence was read by the checker against what it cites: {rv.get('marked', 0)} marked, "
                f"{len(rv.get('rewrites', {}))} rewritten once. " if rv else "The written sentences were not read by the checker. ")
             + f"Writer sentences removed by the checks: {len(run['writer_dropped'])}.")  # fmt: skip
    runs = run["usage"]
    total_cost = sum(r["cost_usd"] for r in runs)
    usage_rows = "".join(f"<tr><td>{esc(r['name'])}</td><td>{esc(r['model'])}</td><td class='n'>{r['seconds'] / 60:.1f} min</td>"
                         f"<td class='n'>${r['cost_usd']:.2f}</td></tr>" for r in runs)  # fmt: skip
    limits = [
        "It rests on public documents and saved web pages only. No one at the company, no customer and no expert was asked.",
        "A checker confirmed that each claim is supported by its passage. Neither the checker nor code confirmed that "
        "a passage is the best or most recent evidence, or that nothing important was missed.",
        "Each written sentence must cite kept claims or calculations, may contain only numbers found in them, and "
        "was read by the checker against what it cites. A report can still combine true claims into a misleading emphasis.",
        "Results-call transcripts are outside the source set. Any analyst estimate is dated separately from the filings.",
        "Forecasts and the valuation are judgment. The assumptions are an agent's choices (the discount rate is worked "
        "out by code where market data was available); their accuracy has not been measured.",
        "The model value is as of the balance sheet date the model starts from, not the report date. It counts debt, "
        "cash, short-term investments and preferred stock; leases, pensions, minority interests and long-term "
        "investments are left out. The share count is the diluted weighted average of a reporting period, not the "
        "shares outstanding today.",
        f"The filing cutoff is {esc(c['as_of'])}. Web sources use the saved copy. External market data carries its own observation date.",
        f"At most 40 words are quoted from any one source that is not an SEC filing; {drops.get('over the 40-word quotation limit', 0)} "
        "claims were dropped to keep that limit.",
    ]  # fmt: skip
    if val.get("research_only"):
        limits = [
            line for line in limits if not line.startswith(("Forecasts and the valuation", "The model value is as of"))
        ]
        limits.append("No per-share valuation is offered. " + esc(val["research_only"]))
    if "checked" in checks:
        if "exact" not in checks:
            unmatched = checks["checked"] - checks["confirmed"] - len(checks.get("differs", []))
            limits.append(
                f"{checks['confirmed']} stand there with the same value, and {unmatched} was not found under the data tags code looks for (legacy check)."
            )
        else:
            limits.append(
                f"Signed exact matches {checks.get('exact', checks['confirmed'])}; opposite-sign matches "
                f"{checks.get('opposite_sign', 0)}; signed within-tolerance matches {checks.get('within_tolerance', 0)}."
            )
        limits += [f"A quoted figure differs from the structured data. {esc(d)}" for d in checks.get("differs", [])]
    elif checks:
        limits.append("The data the company filed with the SEC in structured form was not read for this report, so "
                      "the quoted figures were not set against it.")  # fmt: skip
    if checks.get("derived_operating_income"):
        limits.append("The company's income statement prints no operating income line. Code worked operating income "
                      "out as gross profit less operating expenses, and kept it only because it reconciles to income "
                      "before income taxes through the non-operating lines the company filed.")  # fmt: skip
    if checks.get("tax_signs_fixed"):
        limits.append(f"{checks['tax_signs_fixed']} income tax figures are printed in brackets in the filing. Code read "
                      "them as a tax expense, because income before taxes less the figure equals net income.")  # fmt: skip
    limits += [f"A check by code on the figures: {esc(n)}" for n in checks.get("figure_checks", [])]
    limits += [f"Not available in this report: {esc(m)}." for m in run.get("missing", [])]
    pb = c.get("playbook")
    qtext = ("General questions for any company" + (f", plus the {esc(pb)} sector questions" if pb else
             " (no sector playbook fits this company's industry code)") + f": {run['question_count']} questions in all.")  # fmt: skip
    qlist = "".join(f"<li><b>{esc(q[0])}</b> {esc(q[1])}</li>" for q in run["questions"])
    src_used = sorted({x["source"] for x in kept})
    src_list = "".join(f"<li>{esc(sources.get(s, {}).get('title') or s)}"
                       + (f" · <a href='{esc(sources[s]['url'])}'>link</a>" if sources.get(s, {}).get("url") else "")
                       + "</li>" for s in src_used)  # fmt: skip
    data = json.dumps(ev, ensure_ascii=False).replace("</", "<\\/")
    exch = ", ".join(dict.fromkeys(x for x in c.get("exchanges") or [] if x))  # once each, as SEC records list it
    exch = f"exchange in SEC records: {exch}" if exch else ""
    fy_ends = sorted({s["period"] for s in sources.values() if s.get("form") == "10-K" and s.get("period")}  # the 10-K
                     or {f["period_end"] for f in run["figures"] if f["period_type"] == "fiscal_year"})  # fmt: skip
    fy = (f"latest fiscal year ended {fy_ends[-1]}" if fy_ends
          else f"fiscal year ends about {c['fiscal_year_end'][:2]}/{c['fiscal_year_end'][2:]}")  # fmt: skip
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,600;1,6..72,400&family=Schibsted+Grotesk:wght@400;600;700&display=swap"><title>{esc(c["name"])} ({esc(c["ticker"])}) research report</title>
<style>{CSS}</style></head><body><main>
<div class="brandline">{brand.lockup_svg("lockup", "Metis")}<span>Research report, {esc(c["as_of"])}</span></div><h1>{esc(c["name"])}</h1>
<p class="meta">{esc(c["ticker"])}{" · " + esc(exch) if exch else ""} · {esc(c["sic_description"])} · {esc(fy)}</p>
<div class="notice"><b>For information only. Not investment advice.</b> This report is not a recommendation to buy, sell or hold any
security. It was researched and written by AI agents, and no person reviewed it. Statements can be wrong. Forecasts and the valuation range are judgment.</div>
<div class="strip">{strip}</div>
<p class="note tapnote">Tap or click any sentence to see its source and the exact passage it rests on.</p>
{"".join(body)}
<h2 id="limits">Limits of this report</h2><ul>{"".join(f"<li>{x}</li>" for x in limits)}</ul>
<details><summary>Sources cited ({len(src_used)})</summary><ul class="small">{src_list}</ul></details>
<details><summary>How this report was made: agent runs, time and list-price cost</summary><div class="wrap"><table>
<tr><th>Run</th><th>Model</th><th>Time</th><th>List price</th></tr>{usage_rows}
<tr><th colspan="2">Total</th><td class="n">{run["wall_minutes"]:.0f} min elapsed</td><td class="n">${total_cost:.2f}</td></tr></table></div>
<p class="note">Costs are list-price estimates; the runs used the owner's subscriptions. Claude Code {esc(run.get("claude_version", ""))}; Codex {esc(run.get("codex_version", ""))}.</p></details>
<h2 id="appendix">Appendix</h2>
<details><summary>Questions the research agents were given</summary><p class="small">{qtext}</p><ul class="small">{qlist}</ul></details>
<p class="note">Informational only; not investment advice. SEC filings from sec.gov.</p>
</main><aside id="panel" class="panel" aria-live="polite"></aside>
<script type="application/json" id="ev">{data}</script><script>{JS}</script></body></html>"""
