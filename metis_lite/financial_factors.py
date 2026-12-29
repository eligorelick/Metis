"""Measure the scorecard's filed financial factors from comparable issuer observations."""

from __future__ import annotations

import re
from contextlib import suppress
from itertools import pairwise
from math import prod

from . import captive_finance, figures, input_confidence, scorecard_inputs
from .figures import Row, cik
from .filing_inputs import COVER_SHARES
from .financial_history import BRIDGE_BALANCES, dated_balance, primary_revenue, revenue_pair
from .reference_data import SCORECARD_RUBRIC
from .scorecard_evidence import SENTENCE_BOUNDARY, own_sources, statement_sections
from .scorecard_inputs import FULL_FISCAL_YEAR_DAYS, period_days
from .scorecard_inputs import finite_number as _number
from .scorecard_inputs import iso_day as _date
from .scorecard_inputs import perimeter as _perimeter

# Stores resell goods at thin margins, so they get their own scale, by the first two digits of the industry code.
STORE_MARGINS: dict[str, Row] = SCORECARD_RUBRIC["store_margin_scales"]
LIABILITIES = r"(?:current )?liabilities(?:(?:,| and) .*)?:?", r"total liabilities"  # the heading and the total
FINANCING = (
    r".*\bfinancing activities.*|financing",
    r"(?:net|total|cash)\b.*financing activities.*|financing activities",
)
PAYOUT_LINES: dict[str, tuple[str, str]] = SCORECARD_RUBRIC["payout_lines"]
ASSETS = r"(?:current )?assets(?:(?:,| and) .*)?:?", r"total assets"
LIQUID = re.compile(SCORECARD_RUBRIC["cash_and_investments"], re.I)
OTHERS_MONEY = re.compile(SCORECARD_RUBRIC["others_money"], re.I)
NOTES: dict[str, str] = SCORECARD_RUBRIC["factor_notes"]
ANNUAL_FORMS = {"10-K", "20-F", "40-F"}
BOUGHT_GROWTH = NOTES["purchases"].partition("{")[0]  # opens the reason when growth may have been bought
WRITTEN_AMOUNT = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)\s+(thousand|million|billion)\b", re.I)
PAID_IN_SHARES = re.compile(r"\b(?:all-stock|exchange ratio|issu\w+ [^.;]{0,60}\b(?:shares|stock|units))\b", re.I)
# What a sentence must say to speak for every deal of its year, and what shows that it speaks only for some.
EVERY_DEAL_SMALL = (
    r"\b(?:acquisitions|business combinations|acquired businesses)\b",
    r"\b(?:not|no|none|neither|nor)\b[^.;]{0,120}\b(?:material|significant)\b|\b(?:immaterial|insignificant)\b",
    r"\b(?:results|revenues?|sales|earnings|financial statements)\b",
)
SOME_DEALS = re.compile(r"\b(?:other|certain|some|several|remaining|additional|except\w*|excluding|aside)\b", re.I)


class Unavailable(ValueError):
    """A required input is missing, incompatible, or outside its economic domain."""


def _same_period_amount(row: Row, other: Row) -> bool:
    return row.get("period_start", "") == other.get("period_start", "") and figures._agrees([row], [other])


class Facts:
    """Point-in-time financial observations indexed for the sector scorecard."""

    def __init__(self, company: Row, rows: list[Row], dates: list[str], sources: Row) -> None:
        self.company, self.sources = company, sources
        self.currency = company.get("reporting_currency", "USD")
        self.cik = cik(company["cik"])
        self.rows = [r for r in rows if self.eligible(r, company)]
        self.comparatives = [
            r
            for r in rows
            if input_confidence.revenue_comparative(r) and self.eligible({**r, "confidence_blocker": None}, company)
        ]
        self.years = scorecard_inputs.period_metrics(self.rows)
        self.balances = scorecard_inputs.period_metrics(self.rows, "balance_sheet_date")
        classes = {name for r in rows for name in r.get("share_classes", ())}
        classes |= {input_confidence._authority(r).get("security_class") or "common" for r in rows}
        self.one_class = classes <= {"common"}  # no filing names a second class
        self.annual = sorted(day for day in set(dates).union(self.years) if day <= company["as_of"][:10])
        balance_metrics = {"total_assets", "cash_and_equivalents", "long_term_debt_total", "total_equity"}
        self.financial_end = max(
            (day for day, metrics in self.balances.items() if balance_metrics.intersection(metrics)),
            default=self.annual[-1] if self.annual else "",
        )
        self.used: dict[str, Row] = {}
        self.notes: list[str] = []
        self.positives: list[str] = []
        self.negatives: list[str] = []
        self.alternate_label = ""
        self.valuation: Row = {}
        self.other_method = ""  # why margins, cash flow and leverage cannot be graded for this type of company
        self.balance_estimated = False
        self.balance_range = (0.0, 0.0)

    def eligible(self, row: Row, company: Row) -> bool:
        """Check whether a financial row can be used for this company and cutoff."""
        return (
            _number(row.get("value"))
            and row.get("confidence_blocker") in (None, input_confidence.CONFLICT, input_confidence.SCALE_CONFLICT)
            and row.get("currency") in ("", self.currency)
            and row.get("unit") in (self.currency, "shares", "percent", "ratio")
            and not input_confidence.authority_error(row, company)
        )

    def use(self, rows: list[Row]) -> None:
        """Record the source rows used by the current factor."""
        self.used.update((r["id"], r) for r in rows)
        for row in rows:
            reason = row.get("confidence_reason", "")
            if reason.startswith(input_confidence.RESTATED) and reason not in self.notes:
                self.notes.append(reason)
            if (reason := row.get("confidence_blocker")) and not input_confidence.revenue_comparative(row):
                raise Unavailable(f"Conflicting or unsupported {row['metric']} for {row['period_end']}: {reason}")

    def consolidated(self, metric: str, end: str = "", annual: bool = True, basis: str = "") -> list[Row]:
        """Return unsegmented, class-neutral rows on the requested measurement basis."""
        periods = self.years if annual else self.balances
        rows = [r for day in ([end] if end else periods) for r in periods.get(day, {}).get(metric, [])]
        rows = [r for r in rows if scorecard_inputs.consolidated(r) and (not basis or self.scope(r)[0] == basis)]
        filed = [r for r in rows if r["id"].startswith("sec_data.primary_")] if end else []
        return filed or rows

    def pick(self, metric: str, end: str, annual: bool) -> Row:
        """Select and record the authoritative observation for a metric and period."""
        rows = self.consolidated(metric, end, annual)
        self.use(rows)
        if not rows:
            raise Unavailable(f"No eligible {metric} for {end or 'the measurement date'}.")
        tagged = [r for r in rows if self.scope(r)[0] != metric] or rows  # a reader's confirming row has no tag
        selected = min(tagged, key=lambda r: (figures._precision(r), r.get("authority", {}).get("filed", ""), r["id"]))
        if len({self.scope(r) for r in tagged}) > 1 or any(not _same_period_amount(selected, r) for r in rows):
            raise Unavailable(f"Conflicting {metric} scope or amount for {end}.")
        return selected

    @staticmethod
    def scope(row: Row) -> tuple[str, str]:
        """Return the consolidation and share-class identifiers of a financial row."""
        return row.get("authority", {}).get("basis", row.get("derivation", {}).get("formula", "")), row["unit"]

    def series(self, metric: str, ends: list[str], annual: bool = True) -> list[float]:
        """Return the recorded metric values for the requested periods."""
        return [r["value"] for r in self.series_rows(metric, ends, annual)]

    def series_rows(self, metric: str, ends: list[str], annual: bool = True) -> list[Row]:
        """Select a comparable series of metric rows for the requested periods."""
        selected = [self.pick(metric, e, annual) for e in ends]
        if len({self.scope(r) for r in selected}) != 1:
            raise Unavailable(f"{metric} changes accounting basis.")
        if annual:
            self.match_periods(ends, selected)
        return selected

    def latest(self, rows: list[Row], metric: str, end: str) -> Row:
        """Use the latest eligible filing for one concept, preserving unresolved conflicts."""
        if not rows:
            raise Unavailable(f"No eligible {metric} for {end}.")
        filed = max(_filed(r) for r in rows)
        peers = [r for r in rows if _filed(r) == filed or r.get("confidence_blocker")]
        self.use([r for r in peers if r.get("confidence_blocker")])
        best = min(peers, key=lambda r: (self.scope(r)[0] == r["metric"], *figures.selection_rank(r)))  # tagged first
        if any(not _same_period_amount(best, r) for r in peers) or len({_perimeter(r) for r in peers}) > 1:
            self.use(peers)
            raise Unavailable(f"Conflicting {metric} scope or amount for {end}.")
        self.use([best])
        return best

    def comparable_revenue(self, ends: list[str], minimum: int | None = None, perimeter: str = "") -> list[Row]:
        """Use each fiscal year's filed primary revenue concept and retain gaps in the series."""
        chosen = [self.latest(peers, "revenue", end) for end in ends if (peers := primary_revenue(
            [r for r in self.consolidated("revenue", end) if not perimeter or _perimeter(r) == perimeter]))]  # fmt: skip
        needed = len(ends) if minimum is None else minimum
        if len(chosen) < needed:
            raise Unavailable(f"Need {needed} filed fiscal years of consolidated revenue.")
        if len({_perimeter(r) for r in chosen}) > 1:
            raise Unavailable("Conflicting revenue business perimeter across fiscal years.")
        self.match_periods([r["period_end"] for r in chosen], chosen, check_anchors=False)
        return chosen

    def revenue_cagr(self, rows: list[Row]) -> float:
        """Annualize comparable revenue, chaining filed pairs across multi-period recasts."""
        ends = [r["period_end"] for r in rows]
        values = [r["value"] for r in rows]
        revised = {r["period_end"] for r in self.comparatives} & set(ends)
        if rows[0]["metric"] == "revenue" and len(revised) > 1:
            candidates = self.consolidated("revenue") + self.comparatives
            ratios = []
            for old, new in pairwise(rows):
                pair = revenue_pair(candidates, old, new)
                if not pair or pair[0]["value"] <= 0 or pair[1]["value"] < 0:
                    raise Unavailable("Revenue restatements need comparable filed fiscal-year pairs.")
                self.use(list(pair))
                ratios.append(pair[1]["value"] / pair[0]["value"])
            values = [1, prod(ratios)]
        days = [period_days(r["period_start"], r["period_end"]) for r in rows]
        if set(days) == {364, 371} and days[0] != days[-1]:
            endpoint = 0 if days[0] == 371 else -1
            values[endpoint] *= 52 / 53
            self.notes.append(NOTES["fifty_three_weeks"].format(end=rows[endpoint]["period_end"]))
        if values[0] <= 0 or values[-1] < 0:
            raise Unavailable("Revenue CAGR requires positive opening revenue and nonnegative ending revenue.")
        return _annual_change(values[0], values[-1], self.elapsed(ends))

    def elapsed(self, ends: list[str]) -> float:
        """Use elapsed calendar time if a reported transition separates full fiscal years."""
        days = (_date(ends[-1]) - _date(ends[0])).days
        return 3 if 3 * 350 <= days <= 3 * 378 else days / 365.2425

    def transition(self, previous: str, end: str) -> bool:
        """Return whether a filed stub bridges the two fiscal years and record its dates."""
        starts = {r["period_start"] for peers in self.years.get(end, {}).values() for r in peers}
        for row in self.rows:
            if (
                row["period_type"] == "part_year"
                and row.get("period_start")
                and not row.get("confidence_blocker")
                and (_date(row["period_start"]) - _date(previous)).days == 1
                and 0 < (_date(row["period_end"]) - _date(row["period_start"])).days < 349
                and any((_date(start) - _date(row["period_end"])).days == 1 for start in starts)
            ):
                note = f"Full-year observations exclude the filed transition period {row['period_start']} to {row['period_end']}."
                if note not in self.notes:
                    self.notes.append(note)
                return True
        return False

    def match_periods(self, ends: list[str], rows: list[Row], *, check_anchors: bool = True) -> None:
        """Check that the selected financial rows match the requested fiscal periods."""
        for end, row in zip(ends, rows, strict=True):
            start = row.get("period_start")
            if not start or period_days(start, end) not in FULL_FISCAL_YEAR_DAYS:
                raise Unavailable(f"Unmatched fiscal-year duration ending {end}.")
            year = self.years.get(end, {})
            spans = {
                r.get("period_start")
                for metric in ("revenue", "net_interest_income", "net_income", "common_income")
                for r in year.get(metric, [])
            }
            if check_anchors and spans and spans != {start}:
                raise Unavailable(f"Conflicting fiscal-year start dates for {end}.")
            previous = max((e for e in self.annual if e < end), default="")
            if previous and (_date(start) - _date(previous)).days != 1 and not self.transition(previous, end):
                raise Unavailable(f"Fiscal-year gap or overlap before {end}.")

    def dates(self, count: int) -> list[str]:
        """Return the requested number of completed fiscal year ends."""
        ends = self.annual[-count:]
        if len(ends) != count or any(
            (_date(b) - _date(a)).days not in FULL_FISCAL_YEAR_DAYS and not self.transition(a, b)
            for a, b in pairwise(ends)
        ):
            raise Unavailable(f"Need {count} consecutive filed fiscal year ends.")
        return ends

    def cash(self, ends: list[str], revenue: list[Row] | None = None) -> float:
        """Sum cash generation from complete years, retaining the original spending sign."""
        sales = {r["period_end"]: r for r in revenue or []}
        total = 0.0
        for day in ends:
            flow = self.latest(self.consolidated("operating_cash_flow", day), "operating cash flow", day)
            purchases = self.capex(day)
            if not purchases:
                raise Unavailable(f"No eligible filed capital spending or zero for {day}.")
            self.match_periods([day], [flow], check_anchors=False)
            _match_flows([flow, *purchases, *([sales[day]] if day in sales else [])])
            total += flow["value"] - sum(abs(r["value"]) for r in purchases)
        return total

    def paid_out(self, metric: str, years: list[str]) -> float:
        """Sum dividends or buybacks. A year without an amount is zero only if its whole filed statement prints none."""
        name, words = PAYOUT_LINES[metric]
        filed = [day for day in years if self.consolidated(metric, day)]
        for day in sorted(set(years).difference(filed), reverse=True):
            statements = [rows for s in own_sources(self.company, self.sources, annual=True).values()
                          if s["period"] == day for rows, _ in statement_sections(s["content"], *FINANCING)]  # fmt: skip
            if not statements or any(re.search(words, label, re.I) for rows in statements for label, _ in rows):
                raise Unavailable(NOTES["payout_unread"].format(name=name, end=day))
        return sum(abs(v) for v in self.series(metric, filed)) if filed else 0

    def capex(self, end: str) -> list[Row]:
        """Use an inclusive filed total or distinct productive-asset purchases."""
        groups = scorecard_inputs.spending_groups(self.consolidated("capital_expenditures", end))
        return [self.latest(rows, "capital spending", end) for rows in groups]

    def revenue_growth(self) -> float:
        """Measure CAGR across the latest four filed revenue observations."""
        ends = [day for day in self.annual if self.consolidated("revenue", day)][-4:]
        revenue = self.comparable_revenue(ends, minimum=4)
        if ends != self.annual[-4:]:
            self.alternate_label = f"Revenue CAGR ({ends[0]} to {ends[-1]}, annualized)"
        return self.revenue_cagr(revenue)

    def cash_generation(self) -> float:
        """Measure free cash flow margin from the latest three complete annual observations."""
        years, total, sales = [], 0.0, 0.0
        for day in reversed(self.annual):
            used, notes = self.used.copy(), self.notes.copy()
            try:
                flow = self.latest(self.consolidated("operating_cash_flow", day), "operating cash flow", day)
                [revenue] = self.comparable_revenue([day], perimeter=_perimeter(flow))
                cash = self.cash([day], [revenue])
            except Unavailable:
                self.used, self.notes = used, notes
                continue
            years.append(day)
            total, sales = total + cash, sales + revenue["value"]
            if len(years) == 3:
                if years[::-1] != self.annual[-3:]:
                    self.alternate_label = f"Free cash flow margin (fiscal years ended {', '.join(years[::-1])})"
                self.used = {key: self.used[key] for key in sorted(self.used, key=lambda k: self.used[k]["period_end"])}
                return _ratio(total, sales)
        raise Unavailable("Need three filed fiscal years with revenue, cash flow and spending on one perimeter.")

    def board_allocations(self, ends: list[str]) -> float:
        """Sum board-approved common dividends and executed common buybacks for the selected years."""
        paid = {
            r["period_end"] for r in self.consolidated("dividends_paid", basis="us-gaap:PaymentsOfDividendsCommonStock")
        }
        if missing_paid := [end for end in ends if end not in paid]:
            self.notes.append("Common cash dividends paid are unavailable for " + ", ".join(missing_paid) + ".")
        dividends = self.series_rows("common_cash_dividends_declared", ends)
        if any(self.scope(r)[0] != "us-gaap:DividendsCommonStockCash" for r in dividends):
            raise Unavailable("The board allocation measure requires filed common cash dividends declared.")
        buybacks = self.series_rows("share_repurchases", ends)
        if any(self.scope(r)[0] != "us-gaap:PaymentsForRepurchaseOfCommonStock" for r in buybacks):
            raise Unavailable("The board allocation measure requires completed common buybacks.")
        return sum(abs(r["value"]) for r in dividends + buybacks)

    def filed_lines(self, heading: str, total: str, metric: str, end: str) -> list[tuple[str, float]]:
        """Return the lines of the newest filed statement section that adds up to this company's figure for its total."""
        amount = self.latest(self.consolidated(metric, end, False), metric.replace("_", " "), end)["value"]
        filings = sorted(own_sources(self.company, self.sources).values(), key=lambda s: s["filed"], reverse=True)
        for rows, totals in (found for s in filings for found in statement_sections(s["content"], heading, total)):
            for unit in (1, 1e3, 1e6):
                for column, printed in enumerate(totals):
                    if abs(printed * unit - amount) <= unit:
                        return [(label, amounts[column] * unit) for label, amounts in rows]
        raise Unavailable(NOTES["section_unread"].format(name=metric.replace("_", " ")))

    def burn_cap(self, end: str) -> float | None:
        """Limit the balance sheet grade of a company with operating losses and cash burn by the years its cash lasts."""
        with suppress(Unavailable):
            years = self.dates(3)
            operating = sum(self.latest(self.consolidated("operating_income", day), "operating income", day)["value"]
                            for day in years)  # fmt: skip
            burn = -self.cash(years) / 3
            if operating < 0 < burn:
                left = (
                    sum(v for name, v in self.filed_lines(*ASSETS, "total_assets", end) if LIQUID.search(name)) / burn
                )
                self.notes.append(NOTES["cash_burn"].format(years=left, end=end))
                return 35 + 15 * left if left < 2 else None  # D below one year, C below two
        self.used, self.notes = {}, []  # the rule does not apply, so its figures are no evidence for the grade
        return None

    def net_debt(self, assets: Row) -> float:
        """Use the dated inputs of the equity bridge for the net financial debt measure."""
        end = assets["period_end"]
        bridge = self.valuation.get("equity_bridge") or {}
        liquid = BRIDGE_BALANCES[-1]  # filed noncurrent marketable securities count as liquid investments when filed
        required = {"cash and current liquid investments", "carrying borrowings"}
        claims = bridge.get("claims", {}) if bridge.get("period_end") == end else {}
        balances = [(name, sign, claims.get(name) or dated_balance(self.rows, metric, name, end, self.sources))
                    for metric, name, sign in (*BRIDGE_BALANCES[:5], liquid)]  # fmt: skip
        if missing := [name for name, _, claim in balances if name in required and claim["value"] is None]:
            # Name every missing balance, so one fix doesn't uncover the next.
            raise Unavailable(f"Filed {' and '.join(missing)} could not be established at {end}.")
        net, low, high = 0.0, 0.0, 0.0
        for name, sign, claim in balances:
            if name == liquid[1] and claim["value"] is None:
                continue
            self.use([r for r in self.rows if r["id"] in claim["inputs"]])
            if note := claim.get("evidence"):
                self.notes.append(note)
            if name == "finance leases" and claim["value"] is None:
                claim = dict(value=0, low=0, high=float("inf"), state="bounded")
                self.notes.append(NOTES["lease_floor"])
            if name in required | {"finance leases", liquid[1]}:
                net -= sign * claim["value"]
                a, b = sorted((-sign * claim.get("low", 0), -sign * claim.get("high", 0)))
                low, high = low + a, high + b
                self.balance_estimated |= claim["state"] in {"estimated", "bounded"}
        self.balance_range = (_ratio(net + low, assets["value"]), _ratio(net + high, assets["value"]))
        return net

    def leverage(self, end: str) -> tuple[float, float]:
        """Return net debt and the corresponding asset base at the given date."""
        latest = max((r["period_end"] for r in self.rows if r["metric"] == captive_finance.SCOPE), default="")
        if latest and (scope := self.pick(captive_finance.SCOPE, latest, False))["value"] == 1:
            message = "Same-period external industrial debt, liquidity and assets for captive finance could not be reconciled."
            if scope["period_end"] != end:
                raise Unavailable(message)
            try:
                debt, liquidity, assets = (self.pick(m, end, False) for m in
                                           (captive_finance.DEBT, captive_finance.LIQUIDITY, captive_finance.ASSETS))  # fmt: skip
            except Unavailable as exc:
                if str(exc).startswith("Conflicting "):
                    raise
                raise Unavailable(message) from exc
            if len({r["authority"]["accession"] for r in (scope, debt, liquidity, assets)}) != 1:
                raise Unavailable(message)
            self.notes.append(NOTES["industrial_debt"])
            return debt["value"] - liquidity["value"], assets["value"]
        assets = self.latest(self.consolidated("total_assets", end, False), "total assets", end)
        return self.net_debt(assets), assets["value"]

    def share_change(self, ends: list[str], splits: list[Row]) -> float:
        """Use economically comparable period-end shares or one annual EPS table."""
        if len(ends) < 4:
            return self.diluted_change()
        first, last = ends[0], ends[-1]
        metrics = {"common_shares_outstanding", "economic_common_shares", "diluted_eps"}
        rows = [r for r in self.rows if r["metric"] in metrics and first <= r["period_end"] <= last]
        a, b = (figures.common_shares(rows, day) for day in (first, last))
        if a and b and self.one_class:  # a count without a label is the single common class
            a["classes"] = b["classes"] = ["common"]
        if not a or not b or any(a.get(k) != b.get(k) for k in ("classes", "equal_eps_classes", "class_ratios")):
            return self.diluted_change()
        chosen = [r for r in rows if r["id"] in a["ids"] + b["ids"]]
        opening, closing = a["value"], b["value"]
        covers = [(r["period_end"], r["value"]) for r in self.rows if self.scope(r)[0] == COVER_SHARES]
        _, next_cover = min((cover for cover in covers if cover[0] > last), default=("", closing))
        # "1.8 billion" can be 50 million off, and shares issued include treasury shares, which a cover page leaves out.
        scaled = [r["value"] for r in chosen if input_confidence._authority(r).get("scale", "units") != "units"]
        if self.one_class and (min(map(_digits, scaled), default=50) < 50 or closing > 1.1 * next_cover):
            return self.diluted_change()
        split_days = {
            r["period_end"] for r in self.rows if r["metric"] == "share_split" and first < r["period_end"] <= last
        }
        before = max((_filed(r) for r in chosen if r["id"] in a["ids"]), default="")
        if len(split_days) == 1 and set(b["classes"]) <= {"common"} and before < (day := next(iter(split_days))):
            event = self.pick("share_split", day, False)
            if event["value"] <= 1:
                raise Unavailable("The filed split multiplier is invalid.")
            self.notes.append(f"Restated {opening:g} opening shares by {event['value']:g} for the filed {day} split.")
            opening *= event["value"]
        elif split_days or not all(_split_before(first, split["passage"]) for split in splits):
            return self.diluted_change()
        if not 0.75 <= closing / opening <= 1.5:
            return self.diluted_change()
        self.use(chosen)
        return _annual_change(opening, closing, self.elapsed(ends))

    def largest(self, metric: str, end: str, annual: bool = True) -> float:
        """Return the largest amount filed for a purchase measure, or zero, and record its row."""
        best = max(self.consolidated(metric, end, annual), key=lambda r: r["value"], default=None)
        if not best or best["value"] <= 0:
            return 0
        self.used[best["id"]] = best
        return best["value"]

    def purchases(self, ends: list[str]) -> dict[str, float]:
        """Return what each year's filings show was paid for businesses: cash and shares, or goodwill when larger."""
        paid, held = {}, None
        for end in ends:
            price = self.largest("acquisition_payments", end) + self.largest("acquisition_shares", end)
            goodwill = self.largest("goodwill", end, annual=False)
            rise = goodwill - held if goodwill and held is not None else 0
            paid[end], held = max(price, self.largest("goodwill_acquired", end), rise), goodwill
        return paid

    def diluted_change(self) -> float:
        """Use the oldest and newest full-year diluted counts in the latest annual report."""
        annuals = [
            r
            for r in self.rows
            if r["period_type"] == "fiscal_year" and scorecard_inputs.filing_form(r, self.sources) in ANNUAL_FORMS
        ]
        if not annuals:
            raise Unavailable("The latest annual report's diluted share counts are unavailable.")
        filing = max(annuals, key=lambda r: (r["period_end"], _filed(r), _accession(r)))
        rows = [r for r in self.consolidated("diluted_shares") if _accession(r) == _accession(filing)]
        ends = sorted({r["period_end"] for r in rows})
        if len(ends) < 3 or ends[-1] != filing["period_end"]:
            raise Unavailable("Diluted shares require at least two annual intervals in the latest annual report.")
        selected = [self.latest([r for r in rows if r["period_end"] == day], "diluted shares", day) for day in ends]
        self.match_periods(ends, selected, check_anchors=False)
        opening, closing = selected[0]["value"], selected[-1]["value"]
        if min(r["value"] for r in selected) <= 0 or len({self.scope(r)[0].split(":")[-1] for r in selected}) > 1:
            raise Unavailable("Diluted share counts require a comparable positive split- and class-adjusted basis.")
        span = len(ends) - 1
        self.alternate_label = f"Annualized diluted weighted-average share change ({span} annual intervals)"
        self.notes.append(f"Uses EPS share counts from {ends[0]} to {ends[-1]} in one annual report.")
        return _annual_change(opening, closing, span)


def _split_before(day: str, passage: str) -> bool:
    """Say whether a passage tells of a completed split, and every year it names had ended by a day."""
    years = re.findall(r"\b20\d\d\b", passage) if re.search(r"\b(?:effected|completed|effective)\b", passage) else []
    return bool(years) and f"{max(years)}-12-31" <= day


def _digits(count: float) -> int:
    """The digits a rounded count was filed with: 18 for 1.8 billion, where rounding can hide up to half of one."""
    return int(f"{count:.0f}".rstrip("0") or 0)


def _filed(row: Row) -> str:
    return input_confidence._authority(row).get("filed", "")


def _accession(row: Row) -> str:
    return input_confidence._authority(row).get("accession", "").replace("-", "")


def _match_flows(rows: list[Row]) -> None:
    if len({(r["period_start"], r["unit"], _perimeter(r)) for r in rows}) != 1:
        raise Unavailable("Conflicting scope, period or units among the filed annual inputs.")


def _annual_change(opening: float, closing: float, years: float) -> float:
    return 100 * ((closing / opening) ** (1 / years) - 1)


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        raise Unavailable("The measurement requires a positive denominator.")
    return 100 * numerator / denominator


def _sales(f: Facts, end: str, bank: bool) -> float:
    if bank:
        return f.series("net_interest_income", [end])[0] + f.series("noninterest_income", [end])[0]
    return f.comparable_revenue([end])[0]["value"]


def growth_without_purchases(f: Facts, growth: float, findings: list[Row], bank: bool) -> tuple[float, float]:
    """Return what was paid for businesses, in percent of revenue, and growth had each dollar bought one of revenue."""
    ends = f.annual[-4:]
    period = {id(row): f.sources[row["source"]].get("period", "") for row in findings}
    settled = {period[id(row)] for row in findings
               if scorecard_inputs.filing_form({"authority": row}, f.sources) in ANNUAL_FORMS and _every_deal_small(row["passage"])}  # fmt: skip
    deals = [row for row in findings if period[id(row)] not in settled]
    paid = sum(amount for end, amount in f.purchases(ends).items() if end not in settled)
    in_shares = any(PAID_IN_SHARES.search(row["passage"]) for row in deals)
    if deals and (not paid or in_shares and not any(f.largest("acquisition_shares", end) for end in ends)):
        prices = [max((float(n.replace(",", "")) * figures.SCALES[unit.lower() + "s"]
                       for n, unit in WRITTEN_AMOUNT.findall(row["passage"])), default=0) for row in deals]  # fmt: skip
        if not all(prices):
            raise Unavailable(NOTES["unsized_purchase"])
        paid = max(paid, sum(prices))
    if not paid:
        return 0, growth
    share = _ratio(paid, _sales(f, ends[-1], bank))
    years = f.elapsed(ends)
    kept = (1 + growth / 100) ** years * max(0, 1 - share / 100)
    return share, 100 * (kept ** (1 / years) - 1)


def _every_deal_small(passage: str) -> bool:
    """Say whether one sentence says plainly that all of a year's acquisitions had no material effect on results."""
    return any(all(re.search(words, sentence, re.I) for words in EVERY_DEAL_SMALL) and not SOME_DEALS.search(sentence)
               for sentence in SENTENCE_BOUNDARY.split(passage))  # fmt: skip


def _operating_profitability(facts: Facts) -> float:
    """Pool three fiscal years, so that one unusual year does not decide the letter."""
    ends = facts.dates(3)
    revenue = facts.comparable_revenue(ends)
    operating = [
        facts.latest(facts.consolidated("operating_income", end), "operating income", end) for end in reversed(ends)
    ][::-1]  # newest first, so that a missing line is named at its latest year
    for pair in zip(operating, revenue, strict=True):
        _match_flows([*pair])
    value = _ratio(sum(r["value"] for r in operating), sum(r["value"] for r in revenue))
    last = _ratio(operating[-1]["value"], revenue[-1]["value"])
    facts.notes.append(NOTES["latest_margin"].format(end=ends[-1], margin=last))
    facts.alternate_label = f"Operating margin (fiscal years ended {', '.join(ends)})"
    return value


def others_money(f: Facts) -> str:
    """Say why a fee business cannot be graded like other companies, or "" when it holds little of others' money."""
    try:
        lines = f.filed_lines(*LIABILITIES, "total_liabilities", f.financial_end)
        assets = f.latest(f.consolidated("total_assets", f.financial_end, False), "total assets", f.financial_end)
    except Unavailable:
        return NOTES["section_unread"].format(name="total liabilities") + NOTES["others_money_unknown"]
    held = [(amount, label) for label, amount in lines if OTHERS_MONEY.search(label)]
    if _ratio(sum(amount for amount, _ in held), assets["value"]) <= SCORECARD_RUBRIC["others_money_limit"]:
        return ""
    amount, label = max(held)
    return NOTES["others_money"].format(label=label, amount=figures.fmt(amount, f.currency))


def margin_scale(facts: Facts, general: tuple[float, ...]) -> tuple[float, ...]:
    """Return the scale for a store's margin or the general one, and name it. The store averages are of January 2026."""
    store = STORE_MARGINS.get(str(facts.company.get("sic", ""))[:2]) if facts.company["as_of"] >= "2026-02-01" else None
    facts.notes.append(NOTES["store_scale" if store else "general_scale"].format(**store or {}, start=general[2]))
    return tuple(store["knots"]) if store else general


def _measure(key: str, bank: bool, f: Facts, features: Row) -> tuple[float, float | None]:
    cap = None
    if key == "growth":
        if bank:
            ends = f.dates(4)
            income = f.series("net_interest_income", ends)
            if min(income) <= 0:
                raise Unavailable("CAGR requires a positive, comparable series.")
            return _annual_change(income[0], income[-1], f.elapsed(ends)), cap
        return f.revenue_growth(), cap
    if key == "profitability" and not bank:
        return _operating_profitability(f), cap
    if key == "profitability":
        latest = f.dates(1)
        start, stop = f.dates(2)
        asset_balances = f.series("total_assets", [start, stop], False)
        nii, fees, costs = (
            f.series(m, latest)[0] for m in ("net_interest_income", "noninterest_income", "noninterest_expense")
        )
        return _ratio(nii + fees - abs(costs), sum(asset_balances) / 2), cap
    if key == "cash_generation":
        return f.cash_generation(), cap
    if key == "credit_quality":
        ends = f.dates(4)
        loans = f.series("gross_loans", ends, False)
        losses = f.series("net_chargeoffs", ends[1:])
        if min(loans) <= 0:
            raise Unavailable("Average loans require positive, comparable balances.")
        if min(losses) < 0:
            f.notes.append("Net recoveries count as zero losses in their year.")
        try:
            past, present = f.series("past_due_loans", ends[-2:], False)
            opening_allowance, closing_allowance = f.series("loan_allowance", ends[-2:], False)
            if present > past > 0 and closing_allowance / present < opening_allowance / past:
                f.negatives.append("Delinquencies rose while allowance coverage fell.")
        except Unavailable:
            f.notes.append("Delinquency and allowance trend could not be reconciled.")
        return _ratio(sum(max(0, loss) for loss in losses), sum((a + b) / 2 for a, b in pairwise(loans))), cap
    if key == "balance_sheet":
        end = f.financial_end
        if not bank:
            cap = f.burn_cap(end)
            net, assets = f.leverage(end)
            return _ratio(net, assets), cap
        actual, minimum = (f.pick(metric, end, False) for metric in ("cet1_ratio", "cet1_minimum"))
        approach = actual.get("regulatory_approach")
        if not approach or approach != minimum.get("regulatory_approach"):
            raise Unavailable("Same-date binding CET1 approach and buffered requirement are unavailable.")
        if features.get("capital_loss"):  # without a ratio that reflects the losses, the factor is capped
            cap, note = 50, "Disclosed unrealized losses are not reflected in the regulatory capital ratio."
            with suppress(Unavailable):
                stressed = f.pick("cet1_stressed_ratio", end, False)
                if stressed.get("regulatory_approach") == approach:
                    actual, cap = stressed, None
                    note = "A separately reconciled stress ratio reflects disclosed capital losses."
            f.negatives.append(note)
        f.notes.append("Binding capital approach: " + approach)
        return actual["value"] - minimum["value"], cap
    if bank:
        ends = f.dates(3)
        allocated = f.board_allocations(ends)
        income_total = sum(f.series("common_income", ends))
        if income_total <= 0 and allocated > 0:
            f.negatives.append("Common dividend declarations or buybacks continued with cumulative common losses.")
            return 140.0, 0
        if allocated and income_total > 0 and allocated / income_total >= 0.55:
            f.notes.append(NOTES["bank_payout"])
        return _ratio(allocated, income_total), cap
    ends = f.dates(4) if len(f.annual) >= 4 else []
    change = f.share_change(ends, features.get("split", []))
    return change, _buyback_cap(f, f.dates(2 if f.alternate_label else 3)) if change < 0 else cap


def _buyback_cap(f: Facts, years: list[str]) -> float | None:
    """Cap the credit for a falling share count by how much of the dividends and buybacks free cash flow paid for."""
    try:
        if f.other_method:
            raise Unavailable(f.other_method)
        paid = sum(f.paid_out(metric, years) for metric in PAYOUT_LINES)
        if not paid:
            raise Unavailable(NOTES["nothing_paid"])
        cover = _ratio(f.cash(years), paid)
    except Unavailable as exc:
        f.notes.append(NOTES["no_buyback_credit"].format(reason=exc))
        return 50
    if cover >= 100:
        return None
    f.notes.append(NOTES["buyback_cover"].format(cover=max(0, int(cover))))
    return max(50, 50 + 3 * (cover - 90))  # full credit at 100%, none above a C at 90% or less
