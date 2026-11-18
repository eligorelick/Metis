"""Historical financial calculations and peer comparisons."""

from __future__ import annotations

from typing import Any

from .figures import (
    METRICS,
    TRAILING_FORMULA,
    Calc,
    _latest,
    _series,
    cash_total,
    debt_total,
    fmt,
    one_year_apart,
    preferred_at,
    trailing,
)


def _trailing_calcs(figs: list[dict[str, Any]], bank: bool) -> list[Calc]:
    """The latest twelve months, where the quarterly report gives a period after the latest fiscal year."""
    out: list[Calc] = []
    names = [("net_income", "Net income", "usd"), ("diluted_eps", "Diluted earnings per share", "usd_per_share")]
    if not bank:
        names = [("revenue", "Revenue", "usd"), ("operating_income", "Operating income", "usd"), *names]
    got = {m: t for m, _, _ in names if (t := trailing(figs, m))}
    for metric, name, unit in names:
        t = got.get(metric)
        if t:
            out.append(Calc(f"ttm_{metric}", f"{name}, twelve months to {t['period_end']}", t["value"], unit,
                            TRAILING_FORMULA + (" (the periods' earnings per share added as reported)"
                                                if metric == "diluted_eps" else ""), t["ids"]))  # fmt: skip
    if bank:
        return out
    rev, op = got.get("revenue"), got.get("operating_income")
    if rev and op and rev["value"] > 0 and rev["period_end"] == op["period_end"]:
        out.append(Calc("ttm_operating_margin", f"Operating margin, twelve months to {rev['period_end']}",
                        op["value"] / rev["value"] * 100, "percent", "operating income / revenue, each for the "
                        "latest twelve months", ["calc:ttm_operating_income", "calc:ttm_revenue"]))  # fmt: skip
    ocf, capex = trailing(figs, "operating_cash_flow"), trailing(figs, "capital_expenditures")
    if ocf and capex and ocf["period_end"] == capex["period_end"]:
        out.append(Calc("ttm_free_cash_flow", f"Free cash flow, twelve months to {ocf['period_end']}",
                        ocf["value"] - capex["value"], "usd", "cash from operations - capital spending, each: "
                        + TRAILING_FORMULA, ocf["ids"] + capex["ids"]))  # fmt: skip
    da = trailing(figs, "depreciation_amortization")
    if op and da and op["period_end"] == da["period_end"]:
        out.append(Calc("ttm_ebitda", "EBITDA (operating income before depreciation and amortization), twelve "
                        f"months to {op['period_end']}", op["value"] + da["value"], "usd",
                        "operating income + depreciation and amortization, each: " + TRAILING_FORMULA,
                        ["calc:ttm_operating_income", *da["ids"]]))  # fmt: skip
    return out


def figure_checks(figs: list[dict[str, Any]], bank: bool) -> list[str]:
    """Plain checks by code that the verified figures agree with each other. Each returned line names something
    a reader should look at; an empty list means every check that could be made passed."""
    notes: list[str] = []
    fy = {m: _series(figs, m, "fiscal_year") for m in METRICS}
    for end, ni in sorted(fy["net_income"].items()):
        sh, eps = fy["diluted_shares"].get(end), fy["diluted_eps"].get(end)
        if sh and eps and sh["value"] > 0 and eps["value"]:
            implied = ni["value"] / sh["value"]
            if abs(implied - eps["value"]) > max(0.06 * abs(eps["value"]), 0.02):
                eps_unit = eps.get("unit", "usd_per_share")
                eps_unit = "usd_per_share" if eps_unit == "USD/shares" else eps_unit
                notes.append(f"Net income divided by diluted shares for the year to {end} is "
                             f"{fmt(implied, eps_unit)}, but the diluted earnings per share figure is "
                             f"{fmt(eps['value'], eps_unit)}; one of the three figures may be in the wrong "
                             "units or belong to another line.")  # fmt: skip
    for end, pre in sorted(fy["pretax_income"].items()):
        tax = fy["income_tax_expense"].get(end)
        if tax and pre["value"] > 0 and not -5 <= tax["value"] / pre["value"] * 100 <= 60:
            notes.append(f"The effective tax rate for the year to {end} works out at "
                         f"{tax['value'] / pre['value'] * 100:.1f}%, outside the usual range; the tax line may be "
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
        for end, rev in sorted(fy["revenue"].items()):
            gross, op = fy["gross_profit"].get(end), fy["operating_income"].get(end)
            if gross and gross["value"] > rev["value"] > 0:
                notes.append(f"Gross profit is larger than revenue for the year to {end}.")
            if gross and op and op["value"] > gross["value"]:
                notes.append(f"Operating income is larger than gross profit for the year to {end}.")
    return notes


def lease_balances(figs: list[dict[str, Any]], end: str) -> list[Calc]:
    at = {f["metric"]: f for f in figs if f["period_end"] == end and f["period_type"] == "balance_sheet_date"}
    out = []
    for kind in ("finance", "operating"):
        name = kind + "_lease_total"
        total = at.get(name)
        parts = [at.get(kind + "_lease_current"), at.get(kind + "_lease_noncurrent")]
        rows = [total] if total else [p for p in parts if p]
        if total or len(rows) == 2:
            out.append(
                Calc(
                    name,
                    f"{kind.title()} lease liabilities at {end}",
                    sum(r["value"] for r in rows),
                    "usd",
                    "filed total" if total else "current plus noncurrent lease liabilities",
                    [r["id"] for r in rows],
                )
            )
    # Present a combined figure only with a reconciled borrowing base and separately identified leases.
    debt = debt_total(list(at.values()))
    short = at.get("short_borrowings")
    if debt and short and len(out) == 2:
        used = [f for f in at.values() if f["id"] in debt["ids"]]
        tags = {f.get("definition", "").split(":")[-1] for f in used}
        if tags == {"LongTermDebtCurrent", "LongTermDebtNoncurrent"} or (
            tags == {"LongTermDebt"} and len(used) == 1 and used[0]["metric"] == "long_term_debt_total"
        ):
            out.append(
                Calc(
                    "debt_including_leases",
                    f"Borrowings and lease liabilities at {end}",
                    debt["value"] + short["value"] + sum(c.value for c in out),
                    "usd",
                    "short-term borrowings + long-term borrowings including current maturities + finance and operating lease liabilities",
                    [*debt["ids"], short["id"], *(i for c in out for i in c.inputs)],
                )
            )
    return out


def history(figs: list[dict[str, Any]], bank: bool) -> list[Calc]:
    """Growth, margins and ratios from verified figures. Every calculation names its inputs."""
    out: list[Calc] = []
    fy = {m: _series(figs, m, "fiscal_year") for m in METRICS}
    rev = {} if bank else dict(fy["revenue"])
    if bank:  # a bank's revenue is net interest income plus noninterest income
        for end, nii in fy["net_interest_income"].items():
            non = fy["noninterest_income"].get(end)
            if non:
                out.append(Calc(f"total_revenue_{end}", f"Total revenue, year to {end}", nii["value"] + non["value"],
                                "usd", "net interest income + noninterest income", [nii["id"], non["id"]]))  # fmt: skip
                rev[end] = {"id": "calc:" + out[-1].id, "value": out[-1].value}  # cited as a calculation
    ends = sorted(rev)
    for prev, cur in zip(ends, ends[1:], strict=False):
        if rev[prev]["value"] and one_year_apart(prev, cur):  # consecutive fiscal years only
            g = (rev[cur]["value"] / rev[prev]["value"] - 1) * 100
            out.append(Calc(f"revenue_growth_{cur}", f"Revenue growth, year to {cur}", g, "percent",
                            "revenue this year / revenue prior year - 1", [rev[cur]["id"], rev[prev]["id"]]))  # fmt: skip
    for end in ends:
        r = rev[end]
        if not r["value"]:
            continue
        for metric, name in (("gross_profit", "Gross margin"), ("operating_income", "Operating margin"),
                             ("net_income", "Net margin")):  # fmt: skip
            f = fy[metric].get(end)
            if f:
                out.append(Calc(f"{metric.split('_')[0]}_margin_{end}", f"{name}, year to {end}",
                                f["value"] / r["value"] * 100, "percent", f"{metric.replace('_', ' ')} / revenue",
                                [f["id"], r["id"]]))  # fmt: skip
        ocf, capex = fy["operating_cash_flow"].get(end), fy["capital_expenditures"].get(end)
        if ocf and capex and not bank:  # a bank's operating cash flow moves with its balance sheet
            fcf = ocf["value"] - abs(capex["value"])
            out.append(Calc(f"free_cash_flow_{end}", f"Free cash flow, year to {end}", fcf, "usd",
                            "cash from operations - capital spending", [ocf["id"], capex["id"]]))  # fmt: skip
            out.append(Calc(f"fcf_margin_{end}", f"Free cash flow margin, year to {end}", fcf / r["value"] * 100,
                            "percent", "free cash flow / revenue", [ocf["id"], capex["id"], r["id"]]))  # fmt: skip
        if bank:
            b_exp, b_nii, b_non = (
                fy[m].get(end) for m in ("noninterest_expense", "net_interest_income", "noninterest_income")
            )
            if b_exp and b_nii and b_non:
                out.append(Calc(f"efficiency_ratio_{end}", f"Efficiency ratio, year to {end}",
                                b_exp["value"] / (b_nii["value"] + b_non["value"]) * 100, "percent",
                                "noninterest expense / (net interest income + noninterest income)",
                                [b_exp["id"], b_nii["id"], b_non["id"]]))  # fmt: skip
    ytd = _series(figs, "revenue", "year_to_date")
    if not bank and len(ytd) >= 2:
        cur_end, prev_end = sorted(ytd)[-1], sorted(ytd)[-2]
        ycur, yprev = ytd[cur_end], ytd[prev_end]
        if yprev["value"] and one_year_apart(prev_end, cur_end):
            out.append(Calc(f"revenue_growth_ytd_{cur_end}", f"Revenue growth, year to date to {cur_end}",
                            (ycur["value"] / yprev["value"] - 1) * 100, "percent",
                            "year-to-date revenue / same period a year earlier - 1", [ycur["id"], yprev["id"]]))  # fmt: skip
    if latest_balance := max((f["period_end"] for f in figs if f["period_type"] == "balance_sheet_date"), default=""):
        out += lease_balances(figs, latest_balance)
    cash, debt = cash_total(figs), debt_total(figs)
    if cash:
        out.append(Calc("cash_total", f"Cash at {cash['period_end']}", cash["value"], "usd", cash["what"], cash["ids"]))
    if debt:
        out.append(Calc("debt_total", f"Debt at {debt['period_end']}", debt["value"], "usd", debt["what"], debt["ids"]))
    if cash and debt and cash["period_end"] == debt["period_end"]:  # one balance sheet date only
        out.append(Calc("net_debt", f"Net debt at {debt['period_end']}",
                        debt["value"] - cash["value"], "usd", f"({debt['what']}) - ({cash['what']})",
                        debt["ids"] + cash["ids"]))  # fmt: skip
    equity = _series(figs, "total_equity", "balance_sheet_date")
    for end, ni in sorted(fy["net_income"].items()):  # same date only: a year's profit over equity at that year end
        eq = equity.get(end)
        if bank:
            reported = fy["reported_roe"].get(end)
            if reported:
                out.append(
                    Calc(
                        f"return_on_equity_{end}",
                        f"Reported return on average common equity, year to {end}",
                        reported["value"],
                        "percent",
                        "reported by the bank",
                        [reported["id"]],
                    )
                )
            else:
                income = fy["common_income"].get(end)
                prior = next((d for d in equity if d < end and one_year_apart(d, end)), None)
                old_pref = preferred_at(figs, prior or "")
                pref = preferred_at(figs, end)
                if eq and prior and income and pref and old_pref:
                    average = (eq["value"] + equity[prior]["value"] - pref["value"] - old_pref["value"]) / 2
                    if average > 0:
                        out.append(
                            Calc(
                                f"return_on_equity_{end}",
                                f"Calculated return on average common equity, year to {end}",
                                100 * income["value"] / average,
                                "percent",
                                "common earnings / mean opening and closing common equity",
                                [income["id"], eq["id"], equity[prior]["id"], pref["id"], old_pref["id"]],
                            )
                        )
        elif eq and eq["value"]:
            out.append(Calc(f"return_on_equity_{end}", f"Return on equity, year to {end}", ni["value"] / eq["value"] * 100,
                            "percent", "net income / shareholders' equity at the same year end", [ni["id"], eq["id"]]))  # fmt: skip
    year_ends = sorted(e for e in equity if e in fy["net_income"] or e in rev)
    for prev, cur in zip(year_ends, year_ends[1:], strict=False):
        if bank:
            opening, closing = preferred_at(figs, prev), preferred_at(figs, cur)
            if opening and closing and one_year_apart(prev, cur):
                start_common = equity[prev]["value"] - opening["value"]
                if start_common > 0:
                    out.append(
                        Calc(
                            f"equity_growth_{cur}",
                            f"Common equity growth, year to {cur}",
                            100 * ((equity[cur]["value"] - closing["value"]) / start_common - 1),
                            "percent",
                            "closing common equity / opening common equity - 1",
                            [equity[cur]["id"], closing["id"], equity[prev]["id"], opening["id"]],
                        )
                    )
        elif equity[prev]["value"] > 0 and one_year_apart(prev, cur):
            out.append(Calc(f"equity_growth_{cur}", f"Growth in shareholders' equity, year to {cur}",
                            (equity[cur]["value"] / equity[prev]["value"] - 1) * 100, "percent",
                            "equity at this year end / equity a year earlier - 1", [equity[cur]["id"], equity[prev]["id"]]))  # fmt: skip
    for end in ends:
        pre, tax = fy["pretax_income"].get(end), fy["income_tax_expense"].get(end)
        if pre and tax and pre["value"] > 0:
            out.append(Calc(f"tax_rate_{end}", f"Effective tax rate, year to {end}", tax["value"] / pre["value"] * 100,
                            "percent", "provision for income taxes / income before income taxes", [tax["id"], pre["id"]]))  # fmt: skip
        op, capex, da = (
            fy[m].get(end) for m in ("operating_income", "capital_expenditures", "depreciation_amortization")
        )
        ocf = fy["operating_cash_flow"].get(end)
        interest = fy["interest_expense"].get(end)
        if interest and ocf and capex and pre and tax and pre["value"] > 0 and not bank:
            after_tax_factor = 1 - tax["value"] / pre["value"]
            fcff = ocf["value"] - abs(capex["value"]) + interest["value"] * after_tax_factor
            out.append(
                Calc(
                    f"fcff_{end}",
                    f"Cash flow to all investors, year to {end}",
                    fcff,
                    "usd",
                    "cash from operations - capital spending + interest expense x (1 - effective tax rate)",
                    [ocf["id"], capex["id"], interest["id"], tax["id"], pre["id"]],
                )
            )
            if op and op["value"] * after_tax_factor > 0:
                out.append(
                    Calc(
                        f"cash_conversion_{end}",
                        f"Cash flow to all investors / after-tax operating profit, year to {end}",
                        100 * fcff / (op["value"] * after_tax_factor),
                        "percent",
                        "FCFF / after-tax operating profit",
                        ["calc:" + out[-1].id, op["id"], tax["id"], pre["id"]],
                    )
                )
                out.append(
                    Calc(
                        f"reinvestment_rate_{end}",
                        f"Implied net reinvestment, year to {end}",
                        100 - out[-1].value,
                        "percent",
                        "one minus cash flow to all investors / after-tax operating profit",
                        ["calc:" + out[-1].id],
                    )
                )
        if op and da and not bank:
            out.append(Calc(f"ebitda_{end}", "EBITDA (operating income before depreciation and amortization), year "
                            f"to {end}", op["value"] + abs(da["value"]), "usd",
                            "operating income + depreciation and amortization", [op["id"], da["id"]]))  # fmt: skip
        interest = fy["interest_expense"].get(end)
        if op and interest and interest["value"] and not bank:
            out.append(Calc(f"interest_cover_{end}", f"Interest cover, year to {end}",
                            op["value"] / abs(interest["value"]), "multiple", "operating income / interest expense",
                            [op["id"], interest["id"]]))  # fmt: skip
        stock_pay = fy["stock_based_compensation"].get(end)
        if ocf and capex and stock_pay and not bank:
            out.append(Calc(f"fcf_after_stock_pay_{end}", f"Free cash flow after stock-based compensation, year to {end}",
                            ocf["value"] - abs(capex["value"]) - abs(stock_pay["value"]), "usd",
                            "cash from operations - capital spending - stock-based compensation (a cost paid in "
                            "shares, which cash from operations leaves out)", [ocf["id"], capex["id"], stock_pay["id"]]))  # fmt: skip
        paid = [f for f in (fy["dividends_paid"].get(end), fy["share_repurchases"].get(end)) if f]
        if paid:
            what = " + ".join(METRICS[f["metric"]].lower() for f in paid)
            if len(paid) == 1:
                other = "share_repurchases" if paid[0]["metric"] == "dividends_paid" else "dividends_paid"
                what += f" (no {METRICS[other].lower()} line was found for this year)"
            out.append(Calc(f"cash_returned_{end}", f"Cash returned to shareholders, year to {end}",
                            sum(abs(f["value"]) for f in paid), "usd", what, [f["id"] for f in paid]))  # fmt: skip
    out += _trailing_calcs(figs, bank)
    if cash and debt and cash["period_end"] == debt["period_end"] and not bank:
        ttm = next((k for k in out if k.id == "ttm_ebitda" and k.label.endswith(debt["period_end"])), None)
        year = next((k for k in reversed(out) if k.id == f"ebitda_{ends[-1]}"), None) if ends else None
        ebitda = ttm or year
        if ebitda and ebitda.value > 0:
            period = f"the twelve months to {debt['period_end']}" if ttm else f"the year to {ends[-1]}"
            out.append(Calc("net_debt_to_ebitda", f"Net debt at {debt['period_end']} over EBITDA for {period}",
                            (debt["value"] - cash["value"]) / ebitda.value, "multiple", "net debt / EBITDA",
                            ["calc:net_debt", "calc:" + ebitda.id]))  # fmt: skip
    loans, deps = _latest(figs, "total_loans"), _latest(figs, "total_deposits")
    if loans and deps and deps["value"] and loans["period_end"] == deps["period_end"]:
        out.append(Calc("loans_to_deposits", "Loans to deposits", loans["value"] / deps["value"] * 100, "percent",
                        "total loans / total deposits", [loans["id"], deps["id"]]))  # fmt: skip
    return out


HISTORY_FOR = {"revenue_growth": "revenue_growth_", "operating_margin": "operating_margin_", "tax_rate": "tax_rate_",
               "reinvestment_rate": "reinvestment_rate_", "return_on_equity": "return_on_equity_",
               "long_term_growth": "equity_growth_"}  # fmt: skip
CONVENTIONS = {"discount_rate": "Stated convention: a cost of capital in the range commonly used for large US companies. "
                                "It is not derived from this company's evidence.",
               "cost_of_equity": "Stated convention: a required return on equity in the range commonly used for large "
                                 "US banks. It is not derived from this company's evidence.",
               "terminal_growth": "Stated convention: long-run growth after year ten, at or below long-run growth of "
                                  "the economy. It is not derived from this company's evidence."}  # fmt: skip


CASH_RECORD = "cash_conversion_"  # shown to the valuation agent beside the reinvestment rate


def series(calcs: list[dict[str, Any]], prefix: str) -> list[dict[str, Any]]:
    rows = sorted((k for k in calcs if k["id"].startswith(prefix) and k["id"][len(prefix):][:2] in ("19", "20")),
                  key=lambda k: k["id"])  # fmt: skip
    return [{"id": "calc:" + k["id"], "year_end": k["id"][len(prefix) :], "display": k["display"]} for k in rows]


def assumption_history(calcs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """For each assumption, the company's own figures for the years available (calculations by code)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for name, prefix in HISTORY_FOR.items():
        rows = sorted((k for k in calcs if k["id"].startswith(prefix) and k["id"][len(prefix):][:2] in ("19", "20")),
                      key=lambda k: k["id"])  # fmt: skip
        if rows:
            out[name] = [{"id": "calc:" + k["id"], "year_end": k["id"][len(prefix):], "display": k["display"]}
                         for k in rows]  # fmt: skip
    return out


def rival_calcs(figs: list[dict[str, Any]]) -> list[Calc]:
    """Each rival's latest revenue, revenue growth and margin, from its own verified figures. A bank's revenue is
    net interest income plus noninterest income and its margin is net income over that revenue."""
    out: list[Calc] = []
    for t in sorted({f["company"] for f in figs if f.get("company")}):
        mine = [f for f in figs if f.get("company") == t]
        rev, op = _series(mine, "revenue", "fiscal_year"), _series(mine, "operating_income", "fiscal_year")
        margin, kind = "operating_margin", "operating"
        nii, non = (
            _series(mine, "net_interest_income", "fiscal_year"),
            _series(mine, "noninterest_income", "fiscal_year"),
        )
        if nii and non:  # a bank: revenue is built per year from its two parts
            rev = {e: {"currency":nii[e].get("currency","USD"),"value": nii[e]["value"] + non[e]["value"], "id": "", "ids": [nii[e]["id"], non[e]["id"]]}
                   for e in nii if e in non and nii[e].get("currency")==non[e].get("currency")}  # fmt: skip
            op, margin, kind = _series(mine, "net_income", "fiscal_year"), "net_margin", "net"
        if not rev:
            continue

        def ids(e: str, rev: dict[str, dict[str, Any]] = rev) -> list[str]:
            return list(rev[e].get("ids") or [rev[e]["id"]])

        cur = max(rev)
        out.append(Calc(f"rival_{t}_revenue_{cur}", f"{t} revenue, year to {cur}", rev[cur]["value"], "usd" if rev[cur].get("currency","USD") in ("","USD") else rev[cur]["currency"],
                        "net interest income + noninterest income" if kind == "net" else "as reported", ids(cur)))  # fmt: skip
        prev = max((e for e in rev if e < cur), default=None)
        if prev and rev[prev]["value"] and one_year_apart(prev, cur):
            out.append(Calc(f"rival_{t}_revenue_growth_{cur}", f"{t} revenue growth, year to {cur}",
                            (rev[cur]["value"] / rev[prev]["value"] - 1) * 100, "percent",
                            "revenue this year / revenue prior year - 1", ids(cur) + ids(prev)))  # fmt: skip
        if cur in op and rev[cur]["value"] and op[cur].get("currency", "USD") == rev[cur].get("currency", "USD"):
            what = "net income" if kind == "net" else "operating income"
            out.append(Calc(f"rival_{t}_{margin}_{cur}", f"{t} {kind} margin, year to {cur}",
                            op[cur]["value"] / rev[cur]["value"] * 100, "percent", f"{what} / revenue",
                            [op[cur]["id"], *ids(cur)]))  # fmt: skip
    return out
