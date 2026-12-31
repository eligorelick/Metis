"""Lay out how the values per share were worked out: the discount rate, other rates and the price they are set beside."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import report_presentation as presentation
from . import scenario_model
from .assumptions import REVENUE_GROWTH_CAP
from .figures import Row, fmt
from .reference_data import REPORT_LABELS
from .report_presentation import esc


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
            f"<p class='note'>Only these two rates change, and with them what follows from the discount rate: any limit on new capital or, for a bank, the return on equity in the long run. A dash marks an invalid combination.{floor}</p>")  # fmt: skip


def model_dates(val: Row) -> str:
    """Name the day the values are discounted to and the balance sheet they use."""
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
    held = {"long_run_roe": base["drivers"][rate]} if bank else {}  # keeps the payments of the base case
    found, relation = scenario_model.price_match(val, price["price"], rate, low, high, **held)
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
            f"the same financial inputs ({model_dates(val)}). The model cannot establish a consensus forecast.</p></div>")  # fmt: skip
