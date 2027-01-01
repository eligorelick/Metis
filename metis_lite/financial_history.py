"""Historical financial calculations and peer comparisons."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from operator import itemgetter
from typing import cast

from . import figures, operating_profit, scorecard_inputs
from .assumptions import LEASE_GROWTH, LEASE_RECORD_DAYS
from .figures import METRICS, TRAILING_FORMULA, BridgeTotal, Calc, Row, _scope, _series, one_year_apart, trailing
from .input_confidence import SUPERSEDED, standard_balance
from .reference_data import FILING_REFERENCE, REPORT_LABELS
from .same_date_claims import claim_bound, finance_lease_scope, presentation_evidence
from .xbrl_facts import TAGS, fiscal_year_to_date

AnnualSeries = dict[str, dict[str, Row]]
CHECKS: dict[str, str] = REPORT_LABELS["figure_checks"]


def _annual(key: str, end: str, value: float, *inputs: str) -> Calc:
    spec = REPORT_LABELS["annual_measures"][key]
    cid, label = spec.get("id", key), spec["label"]
    return Calc(f"{cid}_{end}", f"{label}, year to {end}", value, spec["unit"], spec["formula"], list(inputs))


def _annual_series(figs: list[Row]) -> AnnualSeries:
    """Index the first fiscal-year observation for each metric and ending date."""
    series: AnnualSeries = defaultdict(dict)
    for row in figs:
        if row["period_type"] == "fiscal_year" and not (
            row["metric"] == "diluted_eps" and (row.get("authority") or {}).get("security_class")
        ):
            series[row["metric"]].setdefault(row["period_end"], row)
    return series


def _own_income(fy: AnnualSeries) -> dict[str, Row]:
    """Net income by year: the common shareholders' part where the filed line includes the profit of other owners."""
    whole = [end for end, r in fy["net_income"].items() if (r.get("definition") or "").endswith("ProfitLoss")]
    return fy["net_income"] | {end: r for end, r in fy["common_income"].items() if end in whole}


def _trailing_calcs(figs: list[Row], bank: bool) -> list[Calc]:
    """The latest twelve months, where the quarterly report gives a period after the latest fiscal year."""
    out: list[Calc] = []
    metrics = ("net_income",) if bank else ("revenue", "operating_income", "net_income")
    got = {m: t for m in metrics if (t := trailing(figs, m))}
    for metric, actual in got.items():
        title = f"{METRICS[metric]}, twelve months to {actual['period_end']}"
        out.append(Calc(f"ttm_{metric}", title, actual["value"], "usd", TRAILING_FORMULA, actual["ids"]))
    if bank:
        return out
    rev, op = got.get("revenue"), got.get("operating_income")
    if rev and op and rev["value"] > 0 and rev["basis"] == op["basis"]:
        out.append(Calc("ttm_operating_margin", f"Operating margin, twelve months to {rev['period_end']}",
                        op["value"] / rev["value"] * 100, "percent", "operating income / revenue, each for the "
                        "latest twelve months", ["calc:ttm_operating_income", "calc:ttm_revenue"]))  # fmt: skip
    ocf, capex = trailing(figs, "operating_cash_flow"), trailing(figs, "capital_expenditures")
    if ocf and capex and ocf["basis"] == capex["basis"]:
        out.append(Calc("ttm_free_cash_flow", f"Free cash flow, twelve months to {ocf['period_end']}",
                        ocf["value"] - capex["value"], "usd", "cash from operations - capital spending, each: "
                        + TRAILING_FORMULA, ocf["ids"] + capex["ids"]))  # fmt: skip
    da = trailing(figs, "depreciation_amortization")
    if op and da and op["basis"] == da["basis"]:
        out.append(Calc("ttm_ebitda", "EBITDA (operating income before depreciation and amortization), twelve "
                        f"months to {op['period_end']}", op["value"] + da["value"], "usd",
                        "operating income + depreciation and amortization, each: " + TRAILING_FORMULA,
                        ["calc:ttm_operating_income", *da["ids"]]))  # fmt: skip
    return out


def figure_checks(figs: list[Row], bank: bool) -> list[str]:
    """Return warnings about inconsistencies among the verified figures."""
    figs = [r for r in figs if not r.get("confidence_blocker")]
    notes: list[str] = []
    fy = _annual_series(figs)
    dates = {r["period_end"] for r in figs if r["metric"] == "common_shares_outstanding"
             and len(r.get("share_classes", [])) > 1 and r["period_end"] in fy["revenue"]}  # fmt: skip
    for end in sorted(dates):
        if not figures.common_shares(figs, end):
            notes.append(CHECKS["share_classes"].format(end=end))
    for end, eps in sorted(fy["diluted_eps"].items()):
        filed, sh = eps["value"], fy["diluted_shares"].get(end)
        implied = {}
        exact = end in fy["diluted_common_income"]  # else one of the two broader lines has to fit
        for metric in ("diluted_common_income",) if exact else ("net_income", "common_income"):
            ni = fy[metric].get(end)
            if not ni or not sh or sh["value"] <= 0 or _scope(ni)[1] != _scope(eps)[1]:
                continue
            if len({(f.get("period_start"), _scope(f)[0]) for f in (ni, sh, eps)}) == 1:
                implied[metric] = ni["value"] / sh["value"]
        if implied and all(abs(value - filed) > max(0.06 * abs(filed), 0.02) for value in implied.values()):
            metric, value = implied.popitem()
            shown, printed = (figures.fmt(v, eps.get("unit", "usd_per_share")) for v in (value, filed))
            notes.append(CHECKS["per_share"].format(income=METRICS[metric], end=end, implied=shown, filed=printed))
    for end, pre in sorted(fy["pretax_income"].items()):
        tax = fy["income_tax_expense"].get(end)
        if tax and pre["value"] > 0 and not -5 <= tax["value"] / pre["value"] * 100 <= 60:
            rate = figures.rounded(tax["value"] / pre["value"] * 100, 1, grouping=False)
            notes.append(CHECKS["tax_rate"].format(end=end, rate=rate))
    for metric in ("revenue", "diluted_shares", "net_interest_income"):
        ends = sorted(fy[metric])
        for prev, cur in zip(ends, ends[1:], strict=False):
            a, b = fy[metric][prev]["value"], fy[metric][cur]["value"]
            if a > 0 and b > 0 and one_year_apart(prev, cur) and not 0.2 <= b / a <= 5:
                split = ", or the shares may have been split" if metric == "diluted_shares" else ""
                notes.append(CHECKS["fivefold"].format(measure=METRICS[metric], first=prev, last=cur, split=split))
    if not bank:
        for end, interest in sorted(fy["interest_expense"].items()):
            if interest["value"] < 0:
                notes.append(CHECKS["negative_interest"].format(end=end))
        for end, rev in sorted(fy["revenue"].items()):
            gross, op = fy["gross_profit"].get(end), fy["operating_income"].get(end)
            if gross and gross["value"] > rev["value"] > 0:
                notes.append(f"Gross profit is larger than revenue for the year to {end}.")
            if gross and op and op["value"] > gross["value"]:
                notes.append(f"Operating income is larger than gross profit for the year to {end}.")
    return notes


def _lease_groups(rows: list[Row]) -> dict[str, Row]:
    """Select amounts by precision but retain placement evidence from every agreeing disclosure."""
    groups = figures.reconciled_groups(rows) or {}
    placement = {tuple(p) for row in rows for p in row.get("lease_placement", [])}
    return {key: dict(row, lease_placement=placement) for key, row in groups.items()}


def _lease_adjustment(debt: BridgeTotal, rows: list[Row], groups: dict[str, Row], finance: Calc, filing: str) -> BridgeTotal | None:  # fmt: skip
    scope = finance_lease_scope(rows, groups, filing)
    if scope == "unknown":
        return None
    ids = debt["ids"] + (finance.inputs if scope == "outside debt" else [])
    basis = debt["formula"] + (" + separately carried finance lease liabilities" if scope == "outside debt"
                              else " (includes finance lease liabilities)")  # fmt: skip
    return {**debt, "value": debt["value"] + (finance.value if scope == "outside debt" else 0),
            "ids": ids, "inputs": ids, "what": basis, "formula": basis}  # fmt: skip


def debt_and_leases(
    figs: list[Row], end: str, debt: BridgeTotal | None, *, filing: str = ""
) -> tuple[dict[str, Calc], BridgeTotal | None]:
    """Reconcile leases and their overlap with the supplied debt on the same balance sheet."""
    at = [f for f in figs if f["period_end"] == end and f["period_type"] == "balance_sheet_date"]
    adjusted = debt if debt and debt["period_end"] == end else None
    leases = {}
    for kind in ("finance", "operating"):
        name = kind + "_lease_total"
        candidates = [f for f in at if f["metric"].startswith(kind + "_lease_")]
        scopes = {_scope(f) for f in candidates}
        groups = _lease_groups(candidates) if len(scopes) == 1 and all(f["value"] >= 0 for f in candidates) else {}
        rows = figures._reconcile(groups, name, kind + "_lease_current", kind + "_lease_noncurrent")
        if rows:
            leases[name] = Calc(
                name,
                f"{kind.title()} lease liabilities at {end}",
                sum(r["value"] for r in rows),
                "usd",
                "filed total" if len(rows) == 1 else "current plus noncurrent lease liabilities",
                [r["id"] for r in rows],
            )
        if kind == "finance" and adjusted and (candidates or claim_bound(at, "Finance leases")):
            selected = [f for f in at if f["id"] in adjusted["ids"]]
            if not candidates and finance_lease_scope(selected, {}, filing) == "within debt":
                continue
            if not rows or scopes != {(adjusted["cik"], adjusted["currency"])}:
                adjusted = None
            elif leases[name].value:
                adjusted = _lease_adjustment(adjusted, selected, groups, leases[name], filing)
    operating = leases.get("operating_lease_total")
    if adjusted and operating and "finance_lease_total" in leases:
        scope = (adjusted["cik"], adjusted["currency"])
        if all(_scope(f) == scope for f in at if f["id"] in operating.inputs):
            leases["debt_including_leases"] = Calc(
                "debt_including_leases",
                f"Borrowings and lease liabilities at {end}",
                adjusted["value"] + operating.value,
                "usd",
                adjusted["formula"] + " + operating lease liabilities",
                [*adjusted["ids"], "calc:" + operating.id],
            )
    return leases, adjusted


BRIDGE_BALANCES = tuple((row["metric"], row["label"], row["sign"]) for row in FILING_REFERENCE["bridge_balances"])


def dated_balance(rows: list[Row], metric: str, name: str, end: str, sources: Row | None = None) -> Row:
    """Use the latest established balance, bounding a stale estimate by observed changes."""
    periods: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        if row["period_type"] == "balance_sheet_date" and row["period_end"] <= end:
            periods[row["period_end"]].append(row)
    current = periods[end]
    latest = next((balance for day in sorted(periods, reverse=True)
                   if (balance := _balance_at(periods[day], metric, day, sources or {}))), None)  # fmt: skip
    if latest and latest["period_end"] == end:
        proof = next((p for r in current if r["id"] in latest["inputs"] and (p := presentation_evidence(r))), "")
        state = latest.get("state") or ("measured" if latest["value"] else "established_zero")
        return {**latest, "state": state, "evidence": latest.get("evidence") or proof}
    face = claim_bound(current, name.capitalize())
    if latest and metric == "finance_lease_total" and not latest.get("state"):  # a whole amount, not only a part
        assets = standard_balance(current, "total_assets", end)
        age = date.fromisoformat(end) - date.fromisoformat(latest["period_end"])
        most = 2 * latest["value"] + (assets["value"] if assets else 0) * LEASE_GROWTH
        own = max((r["value"] for r in current if r["metric"].startswith("finance_lease")), default=0)
        if assets and age.days < LEASE_RECORD_DAYS and own <= most:  # own: this report's leases, in part or in doubt
            face = most if face is None else min(most, face)
    if face is None:
        return dict(state="unresolved", value=None, inputs=[])
    if not latest or latest.get("state") in ("bounded", "included", "unresolved") or latest["value"] > face:
        return dict(state="bounded", value=0, upper=face, low=0, high=face, inputs=[],
                    evidence=f"{name.capitalize()} at {end} has a filed upper bound of {figures.fmt(face, 'usd')}.")  # fmt: skip
    value, day, rise = latest["value"], latest["period_end"], face - latest["value"]
    return {**latest, "state": "estimated", "confidence": "Estimated", "upper": max(value, rise),
            "low": -value, "high": rise,
            "evidence": f"{name.capitalize()} at {end} uses {figures.fmt(value, 'usd')} filed at {day}."}  # fmt: skip


def _balance_at(rows: list[Row], metric: str, end: str, sources: Row) -> Row | None:
    """Prefer complete filed carrying amounts and reconcile only disjoint lease adjustments."""
    primary = {"debt": "statement_debt", "cash": "statement_cash"}.get(metric, metric)
    backed = [r for r in rows if r["metric"] == primary and r["id"].startswith("sec_data.bridge_")]
    amount = standard_balance(backed, primary, end)
    if metric != "finance_lease_total":
        return amount or standard_balance(rows, metric, end)
    partial = [r for r in rows if r["metric"] in {"finance_lease_current", "finance_lease_noncurrent"}
               and r["id"].startswith("sec_data.bridge_") and not r.get("confidence_blocker")]  # fmt: skip
    if len(partial) == 1:
        floor = partial[0]["value"]
        face = claim_bound(rows, "Finance leases")
        receipt = dict(period_end=end, inputs=[partial[0]["id"]], evidence=f"Separately filed finance leases are at least {figures.fmt(floor, 'usd')} at {end}.")  # fmt: skip
        if face is None or face < floor:
            places = {place for place, _ in partial[0].get("lease_placement", [])}
            if places == {"outside debt"} and face is None:
                receipt["minimum"] = floor
            return dict(receipt, state="unresolved", value=None)
        return dict(receipt, state="estimated", value=floor, upper=face-floor, low=0, high=face-floor,
                    confidence="Estimated", basis="filed finance lease component")  # fmt: skip
    debt = _balance_at(rows, "debt", end, sources)
    carried = [r for r in rows if debt and r["id"] in debt["inputs"]]
    accessions = {r["authority"]["accession"].replace("-", "") for r in carried}
    filing = "\n".join(source.get("content", "") for source in sources.values()
                       if source.get("accession", "").replace("-", "") in accessions
                       and (source.get("period") or end) == end)  # fmt: skip
    filed = [r for r in rows if r.get("authority") and r.get("confidence") in ("Standard", "Verified")
             and not r.get("confidence_blocker")]  # fmt: skip
    leases, adjusted = debt_and_leases(filed, end, cast(BridgeTotal | None, debt), filing=filing)
    terms = _lease_groups([r for r in filed if r["metric"].startswith("finance_lease_")])
    if finance_lease_scope(carried, terms, filing) == "within debt":
        return dict(value=0, inputs=[], period_end=end, state="included",
                    evidence=f"The carrying borrowings at {end} include finance leases.")  # fmt: skip
    if not (lease := leases.get(metric)):
        return None
    if debt and adjusted is None and lease.value:
        return dict(state="bounded", value=0, upper=lease.value, low=0, high=lease.value, inputs=lease.inputs,
                    period_end=end, evidence=f"Finance lease placement at {end} is unresolved.")  # fmt: skip
    value = adjusted["value"] - debt["value"] if adjusted and debt else lease.value
    if amount and value == amount["value"]:
        return amount
    return dict(value=value, inputs=lease.inputs, period_end=end, confidence="Standard", basis=lease.formula)


def primary_revenue(rows: list[Row]) -> list[Row]:
    """Return peers of the primary consolidated revenue line in one fiscal year, a total before a component."""
    tags = [(row.get("authority") or {}).get("basis", "").removeprefix("us-gaap:") for row in rows]
    best = next((tag for tag in TAGS["revenue"] if tag in tags), min(tags, default=""))
    return [row for row, tag in zip(rows, tags, strict=True) if tag == best]


def revenue_pair(rows: list[Row], earlier: Row, later: Row) -> tuple[Row, Row] | None:
    """Prefer the newest filing that reports both fiscal years on one revenue concept."""
    ends = earlier["period_end"], later["period_end"]
    filings: dict[tuple[str, str, str, str], dict[str, list[Row]]] = defaultdict(lambda: defaultdict(list))
    revised = False
    for row in rows:
        a, end = row.get("authority") or {}, row["period_end"]
        if (
            row["metric"] == "revenue"
            and row["period_type"] == "fiscal_year"
            and end in ends
            and row.get("confidence_blocker") in (None, SUPERSEDED)
            and a.get("accession")
            and _scope(row) == _scope(later)
            and scorecard_inputs.consolidated(row)
        ):
            key = a["filed"], a["accession"], a["basis"], scorecard_inputs.perimeter(row)
            filings[key][end].append(row)
            revised |= row.get("confidence_blocker") == SUPERSEDED
    basis = (later.get("authority") or {}).get("basis")
    for key in sorted(filings, key=lambda k: (k[0], k[1], k[2] == basis, k[2], k[3]), reverse=True):
        periods = filings[key]
        if (old := figures.same_value(periods[ends[0]])) and (new := figures.same_value(periods[ends[1]])):
            if (
                not revised
                and key[2] != (earlier.get("authority") or {}).get("basis")
                and not figures.same_value([old, earlier])
            ):
                return None
            return old, new
    if revised:
        return None
    # The earlier year may be filed under both concepts for one amount; use the later year's.
    twins = [r for key, periods in filings.items() if key[2:] == (basis, scorecard_inputs.perimeter(later))
             for r in periods[ends[0]] if r["value"] == earlier["value"]]  # fmt: skip
    return min(twins, key=lambda r: (r["id"] != earlier["id"], *figures.selection_rank(r)), default=earlier), later


def _growth_label(label: str, *years: Row) -> str:
    days = {scorecard_inputs.period_days(r.get("period_start") or r["period_end"], r["period_end"]) for r in years}
    return label + ", comparing a 53-week year with a 52-week year" * (days == {364, 371})


def _revenue_history(figs: list[Row], fy: AnnualSeries, bank: bool, out: list[Calc]) -> dict[str, Row]:
    rev = {} if bank else fy["revenue"]
    if bank:  # a bank's revenue is net interest income plus noninterest income
        for end, nii in fy["net_interest_income"].items():
            if non := fy["noninterest_income"].get(end):
                out.append(_annual("total_revenue", end, nii["value"] + non["value"], nii["id"], non["id"]))
                rev[end] = {"id": "calc:" + out[-1].id, "value": out[-1].value, "inputs": out[-1].inputs}
    ends = sorted(rev)
    for prev, cur in zip(ends, ends[1:], strict=False):
        pair = (rev[prev], rev[cur]) if bank else revenue_pair(figs, rev[prev], rev[cur])
        if pair and pair[0]["value"] and one_year_apart(prev, cur):
            old, new = pair
            growth = (new["value"] / old["value"] - 1) * 100
            label = _growth_label(f"Revenue growth, year to {cur}", *(() if bank else pair))
            formula = "revenue this year / revenue prior year - 1"
            out.append(Calc(f"revenue_growth_{cur}", label, growth, "percent", formula, [new["id"], old["id"]]))
    for end in ends:
        r = rev[end]
        if not r["value"]:
            continue
        for metric in ("gross_profit", "operating_income", "net_income"):
            if f := fy[metric].get(end):
                key = metric.partition("_")[0] + "_margin"
                out.append(_annual(key, end, f["value"] / r["value"] * 100, f["id"], r["id"]))
        if bank and (expense := fy["noninterest_expense"].get(end)):
            ratio = expense["value"] / r["value"] * 100
            out.append(_annual("efficiency_ratio", end, ratio, expense["id"], *r["inputs"]))
    ytd = _series([r for r in figs if not r.get("confidence_blocker") and r["period_type"] == "year_to_date"
                   and fiscal_year_to_date(r.get("period_start") or (r.get("authority") or {}).get("start", ""),
                                           r["period_end"], rev)], "revenue", "year_to_date")  # fmt: skip
    end = max(ytd, default="")
    before = next((r for day, r in ytd.items() if one_year_apart(day, end)), None)
    if not bank and before and before["value"] and end > ends[-1]:
        out.append(Calc(f"revenue_growth_ytd_{end}", f"Revenue growth, year to date to {end}",
                        (ytd[end]["value"] / before["value"] - 1) * 100, "percent",
                        "year-to-date revenue / same period a year earlier - 1", [ytd[end]["id"], before["id"]]))  # fmt: skip
    return rev


def _balance_history(figs: list[Row], out: list[Calc]) -> tuple[str, Calc] | None:
    latest = max((f["period_end"] for f in figs if f["period_type"] == "balance_sheet_date"), default="")
    cash, debt = figures.cash_total(figs), figures.debt_total(figs)
    leases, adjusted = debt_and_leases(figs, latest, debt)
    out.extend(leases.values())
    if cash:
        label = f"Cash and current liquid investments at {cash['period_end']}"
        out.append(Calc("cash_total", label, cash["value"], "usd", cash["what"], cash["ids"]))
    if debt:
        out.append(Calc("debt_total", f"Debt at {debt['period_end']}", debt["value"], "usd", debt["what"], debt["ids"]))
        if debt["period_end"] != latest:
            _, adjusted = debt_and_leases(figs, debt["period_end"], debt)
    scope = itemgetter("period_end", "cik", "currency")
    if cash and adjusted and scope(cash) == scope(adjusted):
        end = adjusted["period_end"]  # filed noncurrent marketable securities are liquid investments too
        balances = [f for f in figs if f["metric"] == "statement_marketable_debt" and f["period_end"] == end]
        held = figures.same_value(balances)
        if balances and (not held or _scope(held) != (cash["cik"], cash["currency"]) or held["value"] < 0):
            return None
        net = Calc(
            "net_debt",
            f"Net debt at {end}",
            adjusted["value"] - cash["value"] - (held["value"] if held else 0),
            "usd",
            f"({adjusted['what']}) - ({cash['what']})" + (" - noncurrent marketable securities" if held else ""),
            adjusted["ids"] + cash["ids"] + ([held["id"]] if held else []),
        )
        out.append(net)
        return adjusted["period_end"], net
    return None


def _equity_history(figs: list[Row], fy: AnnualSeries, rev: dict[str, Row], bank: bool, out: list[Calc]) -> None:
    dates = {r["period_end"] for r in figs if r["metric"] == "total_equity"}
    equity = {d: book for d in sorted(dates) if (book := figures.book_equity(figs, d, common=bank, series=True))}
    preferred = {r["period_end"] for r in figs if r["metric"] in ("preferred_equity", "statement_preferred")}
    for end, ni in sorted(_own_income(fy).items()):
        eq, common = equity.get(end), fy["common_income"].get(end)
        if not bank and common and common["value"] == ni["value"] and end in preferred:  # after preferred dividends
            eq = figures.book_equity(figs, end, common=True, series=True)
        if bank and eq and (income := fy["common_income"].get(end)):
            prior = next((book for d, book in equity.items() if d < end and one_year_apart(d, end)), None)
            if prior:
                average, refs = (eq["value"] + prior["value"]) / 2, [*eq["inputs"], *prior["inputs"]]
                out.append(_annual("bank_roe", end, 100 * income["value"] / average, income["id"], *refs))
        elif not bank and eq and eq["value"] > 0:
            out.append(_annual("return_on_equity", end, ni["value"] / eq["value"] * 100, ni["id"], *eq["inputs"]))
    year_ends = [d for d in equity if d in fy["net_income"] or d in rev]
    for prev, cur in zip(year_ends, year_ends[1:], strict=False):
        opening, closing = equity[prev], equity[cur]
        if one_year_apart(prev, cur) and opening["value"] > 0:
            value = 100 * (closing["value"] / opening["value"] - 1)
            key = "common_equity_growth" if bank else "equity_growth"
            out.append(_annual(key, cur, value, *closing["inputs"], *opening["inputs"]))


def _cash_and_profit(fy: AnnualSeries, rev: dict[str, Row], ends: list[str], bank: bool, out: list[Calc]) -> None:
    for end in ends:
        pre, tax = fy["pretax_income"].get(end), fy["income_tax_expense"].get(end)
        if pre and tax and pre["value"] > 0:
            out.append(_annual("tax_rate", end, tax["value"] / pre["value"] * 100, tax["id"], pre["id"]))
        op, da = fy["operating_income"].get(end), fy["depreciation_amortization"].get(end)
        ocf, capex = fy["operating_cash_flow"].get(end), fy["capital_expenditures"].get(end)
        interest, pay = fy["interest_expense"].get(end), fy["stock_based_compensation"].get(end)
        free = None
        if ocf and capex and not bank:
            free = _annual("free_cash_flow", end, ocf["value"] - abs(capex["value"]), ocf["id"], *capex["inputs"])
            out.append(free)
            if sales := rev.get(end, {}).get("value"):
                out.append(_annual("fcf_margin", end, free.value / sales * 100, *free.inputs, rev[end]["id"]))
        if free and interest and interest["value"] >= 0 and pre and tax and pre["value"] > 0:
            after_tax = 1 - tax["value"] / pre["value"]
            fcff = free.value + interest["value"] * after_tax
            out.append(_annual("fcff", end, fcff, *free.inputs, interest["id"], tax["id"], pre["id"]))
            if op and (profit := op["value"] * after_tax) > 0:
                conversion = 100 * fcff / profit
                refs = [f"calc:fcff_{end}", op["id"], tax["id"], pre["id"]]
                out.append(_annual("cash_conversion", end, conversion, *refs))
                out.append(_annual("reinvestment_rate", end, 100 - conversion, f"calc:cash_conversion_{end}"))
        if op and da and not bank:
            out.append(_annual("ebitda", end, op["value"] + abs(da["value"]), op["id"], da["id"]))
        if op and interest and interest["value"] > 0 and not bank:
            cover = op["value"] / interest["value"]
            out.append(_annual("interest_cover", end, cover, op["id"], interest["id"]))
        if free and pay:
            out.append(_annual("fcf_after_stock_pay", end, free.value - pay["value"], *free.inputs, pay["id"]))
        dividends, buybacks = fy["dividends_paid"].get(end), fy["share_repurchases"].get(end)
        if dividends and buybacks:
            cash = abs(dividends["value"]) + abs(buybacks["value"])
            out.append(_annual("cash_returned", end, cash, dividends["id"], buybacks["id"]))


def _leverage_and_deposits(net_debt: tuple[str, Calc] | None, ends: list[str], bank: bool, out: list[Calc]) -> None:
    if net_debt and not bank:
        end, net = net_debt
        ttm = next((k for k in out if k.id == "ttm_ebitda" and k.label.endswith(end)), None)
        year = next((k for k in reversed(out) if k.id == f"ebitda_{ends[-1]}"), None) if ends else None
        ebitda = ttm or year
        if ebitda and ebitda.value > 0:
            period = f"the twelve months to {end}" if ttm else f"the year to {ends[-1]}"
            out.append(Calc("net_debt_to_ebitda", f"Net debt at {end} over EBITDA for {period}",
                            net.value / ebitda.value, "multiple", "net debt / EBITDA",
                            ["calc:net_debt", "calc:" + ebitda.id]))  # fmt: skip


def history(figs: list[Row], bank: bool) -> list[Calc]:
    """Return growth, margins and ratios with input IDs from verified company figures."""
    out: list[Calc] = []
    usable = scorecard_inputs.with_spending_totals([r for r in figs if not r.get("confidence_blocker")])
    fy = _annual_series(usable)
    rev = _revenue_history(figs, fy, bank, out)
    ends = sorted({end for rows in fy.values() for end in rows})
    net = _balance_history(usable, out)
    _equity_history(usable, fy, rev, bank, out)
    _cash_and_profit(fy, rev, ends, bank, out)
    out += _trailing_calcs(usable, bank)
    _leverage_and_deposits(net, ends, bank, out)
    currencies = {f["currency"] for f in usable if f.get("currency")}
    if len(currencies) == 1 and (currency := next(iter(currencies))) != "USD":
        for row in out:
            if row.unit in ("usd", "usd_per_share"):
                row.unit = currency if row.unit == "usd" else currency + "/shares"
                row.display = figures.fmt(row.value, row.unit)
    return out


def rival_calcs(figs: list[Row], bank: bool = False) -> list[Calc]:
    """Return each rival's latest revenue, growth and margin. Beside a bank every margin is a net margin."""
    out: list[Calc] = []
    for t in sorted({f["company"] for f in figs if f.get("company")}):
        mine = [f for f in figs if f.get("company") == t]
        fy = _annual_series(mine)
        rev, nii, non = fy["revenue"], fy["net_interest_income"], fy["noninterest_income"]
        lender = bool(nii and non)  # a bank: revenue is built per year from its two parts
        op, kind = (fy["net_income"], "net") if bank or lender else (fy["operating_income"], "operating")
        if lender:
            rev = {e: {**nii[e], "value": nii[e]["value"] + non[e]["value"], "ids": [nii[e]["id"], non[e]["id"]]}
                   for e in nii if e in non and nii[e].get("currency")==non[e].get("currency")}  # fmt: skip
        if not rev:
            continue
        ids = {end: row.get("ids") or [row["id"]] for end, row in rev.items()}
        cur = max(rev)
        currency = rev[cur].get("currency", "USD")
        label = f"{t} revenue{' as filed' if bank and not lender else ''}, year to {cur}"
        formula = "net interest income + noninterest income" if lender else "as reported"
        out.append(Calc(f"rival_{t}_revenue_{cur}", label, rev[cur]["value"], "usd" if currency in ("", "USD") else currency,
                        formula, ids[cur]))  # fmt: skip
        prev = max((e for e in rev if e < cur), default=None)
        if prev and rev[prev]["value"] and one_year_apart(prev, cur) and _scope(rev[prev]) == _scope(rev[cur]):
            label = _growth_label(f"{t} revenue growth, year to {cur}", rev[prev], rev[cur])
            out.append(Calc(f"rival_{t}_revenue_growth_{cur}", label,
                            (rev[cur]["value"] / rev[prev]["value"] - 1) * 100, "percent",
                            "revenue this year / revenue prior year - 1", ids[cur] + ids[prev]))  # fmt: skip
        profit = op.get(cur)
        settled = profit and abs(operating_profit.unexplained(profit)) <= abs(profit["value"]) / 10  # as for the values
        if (
            profit
            and settled
            and rev[cur]["value"]
            and profit.get("currency", "USD") == rev[cur].get("currency", "USD")
        ):
            out.append(Calc(f"rival_{t}_{kind}_margin_{cur}", f"{t} {kind} margin, year to {cur}",
                            profit["value"] / rev[cur]["value"] * 100, "percent", f"{kind} income / revenue",
                            [profit["id"], *ids[cur]]))  # fmt: skip
    return out
