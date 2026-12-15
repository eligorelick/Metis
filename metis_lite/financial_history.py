"""Historical financial calculations and peer comparisons."""

from __future__ import annotations

from collections import defaultdict
from operator import itemgetter
from typing import cast

from . import figures, scorecard_inputs
from .figures import METRICS, TRAILING_FORMULA, BridgeTotal, Calc, Row, _scope, _series, one_year_apart, trailing
from .input_confidence import SUPERSEDED, standard_balance
from .reference_data import FILING_REFERENCE, REPORT_LABELS
from .same_date_claims import claim_bound, finance_lease_bound, finance_lease_scope, presentation_evidence
from .xbrl_facts import fiscal_year_to_date

AnnualSeries = dict[str, dict[str, Row]]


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


def _trailing_diluted_eps(figs: list[Row]) -> Calc | None:
    income, shares = (figures.trailing_parts(figs, metric) for metric in ("diluted_common_income", "diluted_shares"))
    if not income or not shares:
        return None
    periods = [(f.get("period_start"), f["period_end"], _scope(f)[0]) for f in shares]
    if periods != [(f.get("period_start"), f["period_end"], _scope(f)[0]) for f in income]:
        return None
    # A filing presents weighted shares on one split basis. Separate filings need a basis reconciliation.
    accessions = {(f.get("authority") or {}).get("accession") for f in shares}
    if len(accessions) != 1 or not all(accessions) or any(not start or not issuer for start, _, issuer in periods):
        return None
    fiscal, current, prior = (scorecard_inputs.period_days(str(start), end) for start, end, _ in periods)
    days = fiscal + current - prior
    full, new, old = (f["value"] for f in income)
    if (
        not 350 <= days <= 380
        or not 0 < min(prior, current) <= max(prior, current) < fiscal
        or min(new, old, full - old) <= 0
        or any(f["value"] <= 0 for f in shares)
    ):
        return None
    annual_days, current_days, prior_days = (
        row["value"] * span for row, span in zip(shares, (fiscal, current, prior), strict=True)
    )
    weighted = (annual_days + current_days - prior_days) / days
    if annual_days <= prior_days:
        return None
    end = periods[1][1]
    return Calc("ttm_diluted_eps", f"Diluted earnings per share, twelve months to {end}", (full + new - old) / weighted,
                "usd_per_share", "trailing diluted common earnings / day-weighted diluted shares on one filed split basis",
                [f["id"] for f in [*income, *shares]])  # fmt: skip


def _trailing_calcs(figs: list[Row], bank: bool) -> list[Calc]:
    """The latest twelve months, where the quarterly report gives a period after the latest fiscal year."""
    out: list[Calc] = []
    metrics = ("net_income",) if bank else ("revenue", "operating_income", "net_income")
    got = {m: t for m in metrics if (t := trailing(figs, m))}
    for metric, actual in got.items():
        title = f"{METRICS[metric]}, twelve months to {actual['period_end']}"
        out.append(Calc(f"ttm_{metric}", title, actual["value"], "usd", TRAILING_FORMULA, actual["ids"]))
    if eps := _trailing_diluted_eps(figs):
        out.append(eps)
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
            notes.append(
                f"The combined common share count at {end} is withheld. The filing needs dated counts and, for each outstanding class, diluted EPS that is equal or keeps one fixed whole-number ratio in every period it prints."
            )
    for end, ni in sorted((fy["net_income"] | fy["diluted_common_income"]).items()):
        numerator_label = METRICS["diluted_common_income"] if end in fy["diluted_common_income"] else "Net income"
        sh, eps = fy["diluted_shares"].get(end), fy["diluted_eps"].get(end)
        if (
            sh
            and eps
            and sh["value"] > 0
            and len({(f.get("period_start"), _scope(f)[0]) for f in (ni, sh, eps)}) == 1
            and _scope(ni)[1] == _scope(eps)[1]
        ):
            implied = ni["value"] / sh["value"]
            if abs(implied - eps["value"]) > max(0.06 * abs(eps["value"]), 0.02):
                eps_unit = eps.get("unit", "usd_per_share")
                eps_unit = "usd_per_share" if eps_unit == "USD/shares" else eps_unit
                notes.append(f"{numerator_label} divided by diluted shares for the year to {end} is "
                             f"{figures.fmt(implied, eps_unit)}, but the diluted earnings per share figure is "
                             f"{figures.fmt(eps['value'], eps_unit)}; one of the three figures may be in the wrong "
                             "units or belong to another line.")  # fmt: skip
    for end, pre in sorted(fy["pretax_income"].items()):
        tax = fy["income_tax_expense"].get(end)
        if tax and pre["value"] > 0 and not -5 <= tax["value"] / pre["value"] * 100 <= 60:
            notes.append(f"The effective tax rate for the year to {end} works out at "
                         f"{figures.rounded(tax['value'] / pre['value'] * 100, 1, grouping=False)}%, outside the usual range; the tax line may be "
                         "a benefit, or may be printed with the opposite sign.")  # fmt: skip
    for metric in ("revenue", "diluted_shares", "net_interest_income"):
        ends = sorted(fy[metric])
        for prev, cur in zip(ends, ends[1:], strict=False):
            a, b = fy[metric][prev]["value"], fy[metric][cur]["value"]
            if a > 0 and b > 0 and one_year_apart(prev, cur) and not 0.2 <= b / a <= 5:
                notes.append(f"{METRICS[metric]} changes more than fivefold between the years to {prev} and {cur}; "
                             "the two figures may be in different units"
                             + (", or the shares may have been split." if metric == "diluted_shares" else "."))  # fmt: skip
    if not bank:
        for end, interest in sorted(fy["interest_expense"].items()):
            if interest["value"] < 0:
                notes.append(
                    f"The company had net interest income for the year to {end}, so interest cover is not meaningful."
                )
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
    scope, inputs = finance_lease_scope(rows, groups, filing)
    if scope == "unknown":
        return None
    ids = debt["ids"] + (finance.inputs if scope == "outside debt" else inputs)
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
        if kind == "finance" and adjusted and (candidates or finance_lease_bound(at)):
            selected = [f for f in at if f["id"] in adjusted["ids"]]
            if not candidates and finance_lease_scope(selected, {}, filing)[0] == "within debt":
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
    if face is None:
        return dict(state="unresolved", value=None, inputs=[])
    if not latest or latest.get("state") in ("bounded", "included", "unresolved") or latest["value"] > face:
        return dict(state="bounded", value=0, upper=face, low=0, high=face, inputs=[],
                    evidence=f"{name.capitalize()} at {end} has a filed upper bound of {figures.fmt(face, 'usd')}.")  # fmt: skip
    value, day = latest["value"], latest["period_end"]
    return {**latest, "state": "estimated", "confidence": "Estimated", "upper": max(value, face - value),
            "low": -value, "high": face - value,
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
        if partial[0]["metric"] == "finance_lease_noncurrent" and (current := claim_bound(rows, "Current finance lease")) is not None:  # fmt: skip
            face = min(face, floor + current) if face is not None else floor + current
        receipt = dict(period_end=end, inputs=[partial[0]["id"]], evidence=f"Separately filed finance leases are at least {figures.fmt(floor, 'usd')} at {end}.")  # fmt: skip
        if face is None or face < floor:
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
    scope, inputs = finance_lease_scope(carried, terms, filing)
    if scope == "within debt":
        return dict(value=0, inputs=inputs, period_end=end, state="included",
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
    """Return peers of the primary consolidated revenue line in one fiscal year."""
    order = (*scorecard_inputs.REVENUE_TOTALS, "RevenueFromContractWithCustomerExcludingAssessedTax")

    def rank(row: Row) -> tuple[int, str]:
        """Prefer the filed revenue totals over component tags."""
        tag = (row.get("authority") or {}).get("basis", "").split(":")[-1]
        return (order.index(tag) if tag in order else len(order), tag)

    best = min(map(rank, rows), default=None)
    return [r for r in rows if rank(r) == best]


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
    return None if revised else (earlier, later)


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
            label = f"Revenue growth, year to {cur}"
            days = () if bank else [(r.get("period_start") or r["period_end"], r["period_end"]) for r in pair]
            if {scorecard_inputs.period_days(*span) for span in days} == {364, 371}:
                label += ", comparing a 53-week year with a 52-week year"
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
        ocf, capex = fy["operating_cash_flow"].get(end), fy["capital_expenditures"].get(end)
        if ocf and capex and not bank:
            fcf = ocf["value"] - abs(capex["value"])
            inputs = [ocf["id"], *capex["inputs"]]
            out.append(_annual("free_cash_flow", end, fcf, *inputs))
            out.append(_annual("fcf_margin", end, fcf / r["value"] * 100, *inputs, r["id"]))
        if bank and (expense := fy["noninterest_expense"].get(end)):
            ratio = expense["value"] / r["value"] * 100
            out.append(_annual("efficiency_ratio", end, ratio, expense["id"], *r["inputs"]))
    ytd = _series([r for r in figs if not r.get("confidence_blocker") and r["period_type"] == "year_to_date"
                   and fiscal_year_to_date(r.get("period_start") or (r.get("authority") or {}).get("start", ""),
                                           r["period_end"], rev)], "revenue", "year_to_date")  # fmt: skip
    if not bank and len(ytd) >= 2:
        prev_end, cur_end = sorted(ytd)[-2:]
        ycur, yprev = ytd[cur_end], ytd[prev_end]
        if yprev["value"] and one_year_apart(prev_end, cur_end):
            out.append(Calc(f"revenue_growth_ytd_{cur_end}", f"Revenue growth, year to date to {cur_end}",
                            (ycur["value"] / yprev["value"] - 1) * 100, "percent",
                            "year-to-date revenue / same period a year earlier - 1", [ycur["id"], yprev["id"]]))  # fmt: skip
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
    for end, ni in sorted(fy["net_income"].items()):
        eq = equity.get(end)
        if bank and (reported := fy["reported_roe"].get(end)):
            out.append(_annual("reported_roe", end, reported["value"], reported["id"]))
        elif bank and eq and (income := fy["common_income"].get(end)):
            prior = next((book for d, book in equity.items() if d < end and one_year_apart(d, end)), None)
            if prior:
                average = (eq["value"] + prior["value"]) / 2
                total, pref = eq["inputs"]
                old_total, old_pref = prior["inputs"]
                refs = [income["id"], total, old_total, pref, old_pref]
                out.append(_annual("bank_roe", end, 100 * income["value"] / average, *refs))
        elif not bank and eq and eq["value"] > 0:
            out.append(_annual("return_on_equity", end, ni["value"] / eq["value"] * 100, ni["id"], *eq["inputs"]))
    year_ends = [d for d in equity if d in fy["net_income"] or d in rev]
    for prev, cur in zip(year_ends, year_ends[1:], strict=False):
        opening, closing = equity[prev], equity[cur]
        if one_year_apart(prev, cur) and opening["value"] > 0:
            value = 100 * (closing["value"] / opening["value"] - 1)
            key = "common_equity_growth" if bank else "equity_growth"
            out.append(_annual(key, cur, value, *closing["inputs"], *opening["inputs"]))


def _annual_cash_and_profit(fy: AnnualSeries, ends: list[str], bank: bool, out: list[Calc]) -> None:
    for end in ends:
        pre, tax = fy["pretax_income"].get(end), fy["income_tax_expense"].get(end)
        if pre and tax and pre["value"] > 0:
            out.append(_annual("tax_rate", end, tax["value"] / pre["value"] * 100, tax["id"], pre["id"]))
        op, da = fy["operating_income"].get(end), fy["depreciation_amortization"].get(end)
        ocf, capex = fy["operating_cash_flow"].get(end), fy["capital_expenditures"].get(end)
        interest = fy["interest_expense"].get(end)
        if interest and ocf and capex and pre and tax and pre["value"] > 0 and not bank:
            after_tax = 1 - tax["value"] / pre["value"]
            fcff = ocf["value"] - abs(capex["value"]) + interest["value"] * after_tax
            inputs = [ocf["id"], *capex["inputs"], interest["id"], tax["id"], pre["id"]]
            out.append(_annual("fcff", end, fcff, *inputs))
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
        pay = fy["stock_based_compensation"].get(end)
        if ocf and capex and pay and not bank:
            cash = ocf["value"] - abs(capex["value"]) - abs(pay["value"])
            out.append(_annual("fcf_after_stock_pay", end, cash, ocf["id"], *capex["inputs"], pay["id"]))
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
    ends = sorted(rev)
    net = _balance_history(usable, out)
    _equity_history(usable, fy, rev, bank, out)
    _annual_cash_and_profit(fy, ends, bank, out)
    out += _trailing_calcs(usable, bank)
    _leverage_and_deposits(net, ends, bank, out)
    currencies = {f["currency"] for f in usable if f.get("currency")}
    if len(currencies) == 1 and (currency := next(iter(currencies))) != "USD":
        for row in out:
            if row.unit in ("usd", "usd_per_share"):
                row.unit = currency if row.unit == "usd" else currency + "/shares"
                row.display = figures.fmt(row.value, row.unit)
    return out


def rival_calcs(figs: list[Row]) -> list[Calc]:
    """Return each rival's latest revenue, revenue growth and margin from its verified figures."""
    out: list[Calc] = []
    for t in sorted({f["company"] for f in figs if f.get("company")}):
        mine = [f for f in figs if f.get("company") == t]
        fy = _annual_series(mine)
        rev, op = fy["revenue"], fy["operating_income"]
        margin, kind = "operating_margin", "operating"
        nii, non = fy["net_interest_income"], fy["noninterest_income"]
        if nii and non:  # a bank: revenue is built per year from its two parts
            rev = {e: {"currency":nii[e].get("currency","USD"),"value": nii[e]["value"] + non[e]["value"], "id": "", "ids": [nii[e]["id"], non[e]["id"]]}
                   for e in nii if e in non and nii[e].get("currency")==non[e].get("currency")}  # fmt: skip
            op, margin, kind = fy["net_income"], "net_margin", "net"
        if not rev:
            continue

        def ids(e: str, rev: dict[str, Row] = rev) -> list[str]:
            """Return the figure IDs behind the rival revenue for the supplied date."""
            return list(rev[e].get("ids") or [rev[e]["id"]])

        cur = max(rev)
        out.append(Calc(f"rival_{t}_revenue_{cur}", f"{t} revenue, year to {cur}", rev[cur]["value"], "usd" if rev[cur].get("currency","USD") in ("","USD") else rev[cur]["currency"],
                        "net interest income + noninterest income" if kind == "net" else "as reported", ids(cur)))  # fmt: skip
        prev = max((e for e in rev if e < cur), default=None)
        if prev and rev[prev]["value"] and one_year_apart(prev, cur) and _scope(rev[prev]) == _scope(rev[cur]):
            out.append(Calc(f"rival_{t}_revenue_growth_{cur}", f"{t} revenue growth, year to {cur}",
                            (rev[cur]["value"] / rev[prev]["value"] - 1) * 100, "percent",
                            "revenue this year / revenue prior year - 1", ids(cur) + ids(prev)))  # fmt: skip
        if cur in op and rev[cur]["value"] and op[cur].get("currency", "USD") == rev[cur].get("currency", "USD"):
            what = "net income" if kind == "net" else "operating income"
            out.append(Calc(f"rival_{t}_{margin}_{cur}", f"{t} {kind} margin, year to {cur}",
                            op[cur]["value"] / rev[cur]["value"] * 100, "percent", f"{what} / revenue",
                            [op[cur]["id"], *ids(cur)]))  # fmt: skip
    return out
