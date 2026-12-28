"""Compare saved, checked Lite figures with a filing reference. The reader never sees reference values."""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

from metis_lite import figures, pipeline, scorecard_inputs, verify
from metis_lite import figures as filing_figures
from metis_lite.financial_history import debt_and_leases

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
    "fv.openingBookValue": "total_equity",
    "fv.nonOperatingInvestments": "long_term_investments",
}
BALANCE_CALCS = {
    "totalDebtIncludingLeases.latest": "debt_including_leases",
    "financeLeases.latest": "finance_lease_total",
    "operatingLeases.latest": "operating_lease_total",
}
INVESTMENT_TOTAL_BASES = {"LongTermInvestments", "us-gaap:LongTermInvestments", "nvda:NonMarketableSecurities"}
CASH_SUBTOTAL = "us-gaap:CashCashEquivalentsAndShortTermInvestments"


def next_day(day: str) -> str:
    """Return the ISO date immediately after the supplied ISO day."""
    return (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()


class _AddObservation(Protocol):
    def __call__(
        self, name: str, start: str, end: str, value: float, unit: str, ids: list[str], definition: str
    ) -> None: ...


def _flow_windows(figs: list[dict[str, Any]], metric: str) -> dict[tuple[str, str], dict[str, Any]]:
    annual = figures._series(figs, metric, "fiscal_year")
    ytd = {
        (r["period_start"], r["period_end"]): r
        for r in figs
        if r["metric"] == metric and r["period_type"] == "year_to_date"
    }
    out = {}
    for end, row in annual.items():
        start = row["period_start"]
        if not start:
            continue
        out[start, end] = dict(
            value=abs(row["value"]) if metric in filing_figures.MAGNITUDES else row["value"],
            unit=row["unit"],
            ids=row.get("inputs", [row["id"]]) if metric == "capital_expenditures" else [row["id"]],
            definition=row["definition"],
        )
        for (current_start, later), cur in ytd.items():
            if current_start != next_day(end):
                continue
            prior = [
                r
                for (prior_start, before), r in ytd.items()
                if before < end and prior_start == start and figures.one_year_apart(before, later)
            ]
            if len(prior) != 1:
                continue
            if t := filing_figures.trailing([row, cur, prior[0]], metric):
                out[next_day(prior[0]["period_end"]), later] = dict(
                    value=t["value"], unit=row["unit"], ids=t["ids"], definition=row["definition"]
                )
    return out


def _annual_observations(figs: list[dict[str, Any]], add: _AddObservation, *, bank: bool) -> None:
    for name, metric in {**ANNUAL, **BALANCE}.items():
        eligible = figs
        if name == "fv.nonOperatingInvestments":
            # Equity-method balances are components, including in older saved figures under this metric.
            eligible = [f for f in figs if f["definition"] in INVESTMENT_TOTAL_BASES]
        series = figures._series(eligible, metric, "balance_sheet_date" if name in BALANCE else "fiscal_year")
        if name == "netIncome.fy":
            series.update(
                figures._series(figs, "statement_net_income" if bank else "consolidated_profit", "fiscal_year")
            )
        for end, f in series.items():
            add(
                name,
                f["period_start"],
                end,
                abs(f["value"]) if metric in filing_figures.MAGNITUDES else f["value"],
                f["unit"],
                f.get("inputs", [f["id"]]) if metric == "capital_expenditures" else [f["id"]],
                f["definition"],
            )
    for f in figs:
        if f["metric"] == "diluted_shares" and f["period_type"] in ("quarter", "year_to_date", "fiscal_year"):
            add(
                "fv.dilutedShares", f["period_start"], f["period_end"], f["value"], "shares", [f["id"]], f["definition"]
            )


def _trailing_observations(figs: list[dict[str, Any]], add: _AddObservation, *, bank: bool) -> None:
    for name, metric in {**TRAILING, "fv.startRevenue": "revenue"}.items():
        windows = _flow_windows(figs, metric)
        if name == "netIncome.ttm":
            windows.update(_flow_windows(figs, "statement_net_income" if bank else "consolidated_profit"))
        for (start, end), obs in windows.items():
            add(name, start, end, **obs)
    for name, x, y in [
        ("fcf.ttm", "operating_cash_flow", "capital_expenditures"),
        ("fv.taxRate", "income_tax_expense", "pretax_income"),
    ]:
        first, second = _flow_windows(figs, x), _flow_windows(figs, y)
        if name == "fv.taxRate":
            first.update(_flow_windows(figs, "statement_income_tax_expense"))
        for start, end in first.keys() & second.keys():
            a, b = first[start, end], second[start, end]
            if a["unit"] != b["unit"] or (name == "fv.taxRate" and not b["value"]):
                continue
            value = a["value"] - b["value"] if name == "fcf.ttm" else a["value"] / b["value"] * 100
            add(
                name,
                start,
                end,
                value,
                a["unit"] if name == "fcf.ttm" else "%",
                a["ids"] + b["ids"],
                a["definition"] + " and " + b["definition"],
            )


def _balance_observations(figs: list[dict[str, Any]], byid: dict[str, dict[str, Any]], add: _AddObservation) -> None:
    balances: dict[str, list[dict[str, Any]]] = {}
    for f in figs:
        if f["period_type"] == "balance_sheet_date":
            balances.setdefault(f["period_end"], []).append(f)
    for end, at in balances.items():
        if pref := figures.preferred_at(at, end, verified=True):
            add("fv.preferred", "", end, pref["value"], pref["unit"], [pref["id"]], pref["definition"])
        lease, debt = debt_and_leases(at, end, figures.debt_total(at))
        for name, cid in BALANCE_CALCS.items():
            if cid in lease:
                lease_calc = lease[cid]
                ids = [
                    i
                    for ref in lease_calc.inputs
                    for i in (lease[ref[5:]].inputs if ref.startswith("calc:") else [ref])
                ]
                add(name, "", end, lease_calc.value, byid[ids[0]]["unit"], ids, lease_calc.formula)
        cash = figures.cash_total(at)
        _, cash_subtotals = figures._bridge_rows(
            [f for f in at if (f.get("authority") or {}).get("basis") == CASH_SUBTOTAL], {"cash_investments_total"}
        )
        if filed := figures.same_value(cash_subtotals):
            add(
                "cashAndShortTermInvestments.latest",
                "",
                end,
                filed["value"],
                filed["unit"],
                [filed["id"]],
                CASH_SUBTOTAL,
            )
        elif cash:
            add(
                "cashAndShortTermInvestments.latest",
                "",
                end,
                cash["value"],
                byid[cash["ids"][0]]["unit"],
                cash["ids"],
                cash["formula"],
            )
        if cash:
            add(
                "runway.liquidAssets",
                "",
                end,
                cash["value"],
                byid[cash["ids"][0]]["unit"],
                cash["ids"],
                cash["formula"],
            )
        if cash and debt and (cash["cik"], cash["currency"]) == (debt["cik"], debt["currency"]):
            add(
                "fv.netDebt",
                "",
                end,
                debt["value"] - cash["value"],
                byid[cash["ids"][0]]["unit"],
                debt["ids"] + cash["ids"],
                debt["formula"] + " less " + cash["formula"],
            )


def _annual_fcf(
    figs: list[dict[str, Any]],
    result: dict[str, list[dict[str, Any]]],
    add: _AddObservation,
) -> None:
    ocf = {
        (r["period_start"], r["period_end"]): r
        for r in figures._series(figs, "operating_cash_flow", "fiscal_year").values()
    }
    for f in figures._series(figs, "capital_expenditures", "fiscal_year").values():
        period = f["period_start"], f["period_end"]
        cash_flow = ocf.get(period)
        if (
            cash_flow
            and cash_flow["unit"] == f["unit"]
            and not any((o["start"], o["end"]) == period for o in result.get("fcf.fy", []))
        ):
            add(
                "fcf.fy",
                *period,
                cash_flow["value"] - abs(f["value"]),
                cash_flow["unit"],
                [cash_flow["id"], *f.get("inputs", [f["id"]])],
                "cash from operations less " + f["definition"],
            )


def observations(
    figs: list[dict[str, Any]],
    calcs: list[dict[str, Any]],
    supplement: list[dict[str, Any]] | None = None,
    *,
    bank: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Group checked figures, calculations and optional filing supplements by panel metric."""
    # The report keeps rejected rows for audit. They cannot supply a figure through either path.
    blocked = {r["id"] for r in figs if r.get("confidence_blocker")}
    supplement = [r for r in supplement or [] if r["id"] not in blocked and not r.get("confidence_blocker")]
    raw_figures = [r for r in figs if r["id"] not in blocked]
    # A recovered cash-flow table and the panel supplement can bind the same filing context.
    # Use the filed tag to compare that fiscal amount with tagged prior/interim periods.
    filing_rows = {r["id"]: r for r in supplement}
    figs = [
        other
        if f["id"].startswith("sec_data.table_")
        and (other := filing_rows.get("filing:" + f["id"].removeprefix("sec_data.table_")))
        and all(f.get(k) == other.get(k) for k in ("issuer", "metric", "unit", "value", "period_start", "period_end"))
        else f
        for f in raw_figures
    ]
    comparable_capex = [
        current
        for original, current in zip(raw_figures, figs, strict=True)
        if current is not original and current["metric"] == "capital_expenditures"
    ]
    existing = {
        (f["metric"], f["period_start"], f["period_end"])
        for f in figs
        if f["metric"] != BALANCE["fv.nonOperatingInvestments"] or f["definition"] in INVESTMENT_TOTAL_BASES
    }
    figs = [*figs, *(f for f in supplement if (f["metric"], f["period_start"], f["period_end"]) not in existing)]
    result: dict[str, list[dict[str, Any]]] = {}
    # Supplemental calculations may cite a different bound filing ID for the same metric and period.
    byid = {f["id"]: f for f in [*raw_figures, *supplement, *figs]}

    def add(name: str, start: str, end: str, value: float, unit: str, ids: list[str], definition: str) -> None:
        """Append an observation after checking the input issuer, units and lineage."""
        rows = [byid[i] for i in ids]
        issuers = {str(r.get("issuer", "")).lstrip("0") for r in rows}
        if len(issuers) != 1 or len({r["unit"] for r in rows}) != 1:
            return
        result.setdefault(name, []).append(
            dict(
                start=start,
                end=end,
                value=value,
                unit=unit,
                inputs=[i for r in rows for i in r.get("inputs", [r["id"]])],
                definition=definition,
                metric=name,
                issuer=issuers.pop(),
                currency=rows[0].get("currency")
                or (rows[0]["unit"].split("/")[0] if rows[0]["unit"] != "shares" else ""),
                lineage=[
                    leaf
                    for r in rows
                    for leaf in (
                        r.get("lineage")
                        or [
                            r.get("authority")
                            or r.get("derivation")
                            or {k: r[k] for k in ("source", "filing", "definition") if k in r}
                        ]
                    )
                ],
            )
        )

    figs = scorecard_inputs.with_spending_totals(figs)
    _annual_observations(figs, add, bank=bank)
    _trailing_observations(figs, add, bank=bank)
    for f in supplement:
        if (
            f["metric"]
            in (
                "managed_net_interest_income",
                "net_interest_income",
                "ffo",
                "normalized_ffo",
                "common_income",
            )
            and f["period_type"] == "fiscal_year"
        ):
            byid.setdefault(f["id"], f)
            add(f["metric"], f["period_start"], f["period_end"], f["value"], f["unit"], [f["id"]], f["definition"])
    if comparable_capex:
        cash_flow = [r for r in figs if r["metric"] == "operating_cash_flow"]
        _annual_fcf([*cash_flow, *comparable_capex], result, add)
    for c in calcs:
        if c["id"].startswith("free_cash_flow_") and c["inputs"] and blocked.isdisjoint(c["inputs"]):
            f = byid[c["inputs"][0]]
            add("fcf.fy", f["period_start"], f["period_end"], c["value"], f["unit"], c["inputs"], c["formula"])
    _balance_observations(figs, byid, add)
    for f in supplement:
        if f["metric"] == "current_liquid_assets":
            for name in ("cashAndShortTermInvestments.latest", "runway.liquidAssets"):
                rows = result.get(name, [])
                same = next((o for o in rows if o["end"] == f["period_end"]), None)
                has_market_equity = any(leaf["definition"] == "us-gaap:EquitySecuritiesFvNi" for leaf in f["lineage"])
                if not same or (same["definition"] != CASH_SUBTOTAL and has_market_equity):
                    result[name] = [o for o in rows if o["end"] != f["period_end"]]
                    add(name, "", f["period_end"], f["value"], f["unit"], [f["id"]], f["definition"])
    _annual_fcf(figs, result, add)
    return result


def period(entry: dict[str, Any]) -> tuple[str, str]:
    """Return the start and end dates requested by a reference entry."""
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
    """Return the diagnostic for a reference entry with no observation."""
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
        return "No verified investment total on the requested basis. An equity-method carrying amount alone cannot establish the total."
    if name == "totalDebtIncludingLeases.latest":
        return "Lite requires a nonoverlapping borrowing base and both lease classes at the same date. The available components do not establish that total."
    if name in ("operatingLeases.latest", "financeLeases.latest"):
        return "No verified lease total or complete pair of current and noncurrent liabilities at the latest measurement date."
    return "The dated inputs required for " + name + " were not available under a supported filed definition."


def difference_reason(entry: dict[str, Any], actual: dict[str, Any], by_id: dict[str, Any]) -> str:
    """Explain an observation's difference from its reference using the indexed inputs."""
    inputs = [by_id[i] for i in actual["inputs"] if i in by_id]
    leaves = actual.get("lineage", [])
    tags = sorted({f["definition"] for f in inputs} or {r.get("basis") or r.get("definition", "") for r in leaves})
    points = entry.get("points", [])
    reference_tags = sorted({p["concept"] for p in points})
    if entry.get("notes"):
        return "Lite uses the filed measure. The reference records: " + " ".join(entry["notes"])
    if set(t.removeprefix("us-gaap:") for t in tags) == set(reference_tags):
        return (
            "Different filing observations for the same tag and period. Lite uses "
            + ", ".join(sorted({f["filing"] for f in inputs} or {r["accession"] for r in leaves if r.get("accession")}))
            + "; the reference uses "
            + ", ".join(sorted({p["accn"] for p in points}))
            + "."
        )
    return (
        f"Lite uses {actual['definition']} ({', '.join(tags)}). Reference definition: {entry['formula']} "
        + f"({', '.join(reference_tags)})."
    )


def compare(reference: Path, root: Path, output: Path) -> dict[str, Any]:
    """Compare the saved runs with a reference JSON file, writing and returning the comparison."""
    ref = json.loads(reference.read_text("utf8"))
    rows = []
    for name, case in ref["cases"].items():
        run = root / case["ticker"]
        company = pipeline._read(run / "company.json")
        if not company or (not company.get("refusal") and not (run / "figures.json").exists()):
            raise RuntimeError(f"Incomplete figures run for {case['ticker']}")
        inputs = pipeline._read(run / "figures.json", [])
        by_id = {f["id"]: f for f in inputs}
        observed = observations(
            inputs,
            pipeline._read(run / "calcs.json", []),
            pipeline._read(run / "validation_facts.json", []),
            bank=company.get("playbook") == "banks",
        )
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
