"""Compare saved, checked Lite figures with a filing reference. The reader never sees reference values."""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from . import calc, figures, pipeline, verify

ANNUAL = {
    "revenue.fy": "revenue",
    "operatingIncome.fy": "operating_income",
    "netIncome.fy": "net_income",
    "epsDiluted.fy": "diluted_eps",
    "dilutedShares.fy": "diluted_shares",
    "capex.fy": "capital_expenditures",
    "fv.ffo.depreciationAmortization": "depreciation_amortization",
    "fv.ffo.gainsOnSale": "property_sale_gains",
    "fv.ffo.impairments": "property_impairment",
    "fv.ffo.netIncome": "net_income",
    "fv.ffo.shares": "diluted_shares",
}
TRAILING = {
    "operatingIncome.ttm": "operating_income",
    "netIncome.ttm": "net_income",
    "operatingCashFlow.ttm": "operating_cash_flow",
    "capex.ttm": "capital_expenditures",
    "fv.incomeAvailableToCommon": "common_income",
}
BALANCE = {
    "fv.minorityInterest": "minority_interest",
    "fv.preferred": "preferred_equity",
    "fv.openingBookValue": "total_equity",
    "fv.nonOperatingInvestments": "long_term_investments",
}
BALANCE_CALCS = {
    "totalDebtIncludingLeases.latest": "debt_including_leases",
    "financeLeases.latest": "finance_lease_total",
    "operatingLeases.latest": "operating_lease_total",
    "fv.netDebt": "net_debt",
    "cashAndShortTermInvestments.latest": "cash_total",
    "runway.liquidAssets": "cash_total",
}


def next_day(day: str) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()


def observations(figs: list[dict[str, Any]], calcs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    byid = {f["id"]: f for f in figs}
    bycalc = {c["id"]: c for c in calcs}

    def add(name: str, start: str, end: str, value: float, unit: str, ids: list[str], definition: str) -> None:
        result.setdefault(name, []).append(
            dict(start=start, end=end, value=value, unit=unit, inputs=ids, definition=definition)
        )

    def flow(metric: str) -> dict[str, Any] | None:
        series = figures._series(figs, metric, "fiscal_year")
        if not series:
            return None
        annual = series[max(series)]
        t = calc.trailing(figs, metric)
        if t:
            prior = byid[t["ids"][2]]
            return dict(
                start=next_day(prior["period_end"]),
                end=t["period_end"],
                value=t["value"],
                unit=annual["unit"],
                ids=t["ids"],
                definition=annual["definition"],
            )
        return dict(
            start=annual["period_start"],
            end=annual["period_end"],
            value=abs(annual["value"]) if metric in calc.MAGNITUDES else annual["value"],
            unit=annual["unit"],
            ids=[annual["id"]],
            definition=annual["definition"],
        )

    for name, metric in {**ANNUAL, **BALANCE}.items():
        series = figures._series(figs, metric, "balance_sheet_date" if name in BALANCE else "fiscal_year")
        if name == "netIncome.fy":
            series.update(figures._series(figs, "consolidated_profit", "fiscal_year"))
        for end, f in series.items():
            add(
                name,
                f["period_start"],
                end,
                abs(f["value"]) if metric in calc.MAGNITUDES else f["value"],
                f["unit"],
                [f["id"]],
                f["definition"],
            )
    for f in figs:
        if f["metric"] == "diluted_shares" and f["period_type"] in calc.PERIOD_RANK:
            add(
                "fv.dilutedShares", f["period_start"], f["period_end"], f["value"], "shares", [f["id"]], f["definition"]
            )
    for name, metric in TRAILING.items():
        obs = flow(metric)
        consolidated = flow("consolidated_profit") if name == "netIncome.ttm" else None
        if consolidated and (not obs or consolidated["end"] >= obs["end"]):
            obs = consolidated
        if obs:
            add(name, **obs)
    if t := flow("revenue"):
        add("fv.startRevenue", **t)
    for name, x, y in [
        ("fcf.ttm", "operating_cash_flow", "capital_expenditures"),
        ("fv.taxRate", "income_tax_expense", "pretax_income"),
    ]:
        a, b = flow(x), flow(y)
        if a and b and all(a[k] == b[k] for k in ("start", "end", "unit")) and (name == "fcf.ttm" or b["value"]):
            value = a["value"] - abs(b["value"]) if name == "fcf.ttm" else a["value"] / b["value"] * 100
            add(
                name,
                a["start"],
                a["end"],
                value,
                a["unit"] if name == "fcf.ttm" else "%",
                a["ids"] + b["ids"],
                a["definition"] + " and " + b["definition"],
            )
    for c in calcs:
        if c["id"].startswith("free_cash_flow_") and c["inputs"]:
            f = byid[c["inputs"][0]]
            add("fcf.fy", f["period_start"], f["period_end"], c["value"], f["unit"], c["inputs"], c["formula"])
    for name, cid in BALANCE_CALCS.items():
        result_calc = bycalc.get(cid)
        if result_calc and result_calc["inputs"]:
            c = result_calc
            leaves = c.get("figure_inputs") or c["inputs"]
            rows = [byid[i] for i in leaves if i in byid]
            if rows and len({r["period_end"] for r in rows}) == 1:
                add(name, "", rows[0]["period_end"], c["value"], rows[0]["unit"], leaves, c["formula"])
    return result


def period(entry: dict[str, Any]) -> tuple[str, str]:
    spec = entry.get("period") or ""
    points = entry.get("points", [])
    if ".." in spec:
        a, b = spec.split(":", 1)[1].split("..")
        return a, b
    end = spec.rsplit(":", 1)[-1].lstrip("@")
    if spec.startswith("@"):
        return "", end
    if spec.startswith("TTM-TO:"):
        prior = next((p["end"] for p in points if "prior-year" in p["role"]), None)
        if prior:
            return next_day(prior), end
    starts = {p["start"] for p in points if p.get("end") == end and p.get("start")}
    return (starts.pop() if len(starts) == 1 else ""), end


def missing_reason(entry: dict[str, Any]) -> str:
    name = entry["figure"]
    tags = {p["concept"] for p in entry.get("points", [])}
    if entry.get("unresolved"):
        return "Lite has no verified output for this measure. Reference limitation: " + entry["unresolved"]
    if entry.get("value") == 0 and not tags:
        return "The reference treats a line not presented as zero. Lite requires a filed balance or affirmative evidence of zero outstanding."
    if name.startswith(("capex.", "fcf.")):
        return (
            "The reference uses "
            + ", ".join(sorted(tags))
            + ". Lite requires a comparable capital spending line for the whole period; software development or a partial property category alone does not establish total capital spending."
        )
    if name == "fv.nonOperatingInvestments":
        return (
            "Lite reports the filed long-term investments total. The reference aggregates or uses these separate investment tags: "
            + ", ".join(sorted(tags))
            + "."
        )
    if name == "totalDebtIncludingLeases.latest":
        return "Lite requires a nonoverlapping borrowing base and both lease classes at the same date. The available components do not establish that total."
    if name in ("operatingLeases.latest", "financeLeases.latest"):
        return "No verified lease total or complete pair of current and noncurrent liabilities at the latest measurement date."
    return "The dated inputs required for " + name + " were not available under a supported filed definition."


def difference_reason(entry: dict[str, Any], actual: dict[str, Any], by_id: dict[str, Any]) -> str:
    inputs = [by_id[i] for i in actual["inputs"] if i in by_id]
    tags = sorted({f["definition"] for f in inputs})
    points = entry.get("points", [])
    reference_tags = sorted({p["concept"] for p in points})
    if entry.get("notes"):
        return "Lite uses the filed measure. The reference records: " + " ".join(entry["notes"])
    if set(t.removeprefix("us-gaap:") for t in tags) == set(reference_tags):
        return (
            "Different filing observations for the same tag and period. Lite uses "
            + ", ".join(sorted({f["filing"] for f in inputs}))
            + "; the reference uses "
            + ", ".join(sorted({p["accn"] for p in points}))
            + "."
        )
    return (
        f"Lite uses {actual['definition']} ({', '.join(tags)}). Reference definition: {entry['formula']} "
        + f"({', '.join(reference_tags)})."
    )


def compare(reference: Path, root: Path, output: Path) -> dict[str, Any]:
    ref = json.loads(reference.read_text("utf8"))
    rows = []
    for name, case in ref["cases"].items():
        run = root / case["ticker"]
        company = pipeline._read(run / "company.json")
        if not company or (not company.get("refusal") and not (run / "figures.json").exists()):
            raise RuntimeError(f"Incomplete figures run for {case['ticker']}")
        inputs = pipeline._read(run / "figures.json", [])
        by_id = {f["id"]: f for f in inputs}
        observed = observations(inputs, pipeline._read(run / "calcs.json", []))
        for e in (x for x in ref["entries"] if x["case"] == name):
            figure = e["figure"]
            actual = observed.get(figure, [])
            start, end = period(e)
            same = next(
                (o for o in actual if o["end"] == end and (o["start"] == start or ("value" not in e and not start))),
                None,
            )
            wanted = e.get("unit")
            unit = (
                e.get("currency")
                if wanted == "currency"
                else (e.get("currency") or "") + "/shares"
                if wanted == "currency/share"
                else wanted
            )
            reason = ""
            if company.get("refusal"):
                status, reason = "not covered", company["refusal"]
            elif not actual:
                status = "not produced"
                reason = missing_reason(e)
            elif not same:
                status = "different period"
                reason = "Available periods: " + ", ".join(sorted({f"{o['start']}..{o['end']}" for o in actual}))
            elif e.get("value") is None:
                status, reason = "no established reference", e["unresolved"]
            elif same["unit"] != unit:
                status, reason = "differs", f"Lite unit {same['unit']}; reference unit {unit}."
            elif math.isclose(same["value"], e["value"], rel_tol=1e-9, abs_tol=1e-8):
                status = "match"
            else:
                status, reason = "differs", difference_reason(e, same, by_id)
            rows.append(
                dict(
                    ticker=case["ticker"],
                    figure=figure,
                    period=e.get("period"),
                    start=start,
                    end=end,
                    expected=e.get("value"),
                    reference_note=e.get("unresolved") or e.get("formula"),
                    reference_tags=sorted({p["concept"] for p in e.get("points", [])}),
                    lite=same,
                    status=status,
                    reason=reason,
                )
            )
    result = {
        "counts": dict(Counter(r["status"] for r in rows)),
        "numeric_reference_counts": dict(Counter(r["status"] for r in rows if r["expected"] is not None)),
        "entries": rows,
    }
    verify.write_json(output, result)
    return result
