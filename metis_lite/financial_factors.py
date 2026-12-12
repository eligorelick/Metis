"""Measure the scorecard's filed financial factors from comparable issuer observations."""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import date
from math import prod
from typing import Any

from . import captive_finance, figures, input_confidence, scorecard_inputs
from .financial_history import BRIDGE_BALANCES, dated_balance, primary_revenue, revenue_pair
from .reference_data import SCORECARD_RUBRIC
from .scorecard_inputs import FULL_FISCAL_YEAR_DAYS, period_days
from .scorecard_inputs import finite_number as _number
from .scorecard_inputs import perimeter as _perimeter

# January 2026 NYU Stern US cohorts, unadjusted operating margin.
SECTOR_NORMS = {
    sic: (row["label"], row["count"], row["margin"])
    for sic, row in SCORECARD_RUBRIC["operating_margin_cohorts"].items()
}
MARGIN_SOURCE = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/margin.html"
ANNUAL_FORMS = {"10-K", "20-F", "40-F"}
ACQUIRED_AMOUNT = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)\s+(thousand|million|billion)\b", re.I)
ACQUISITION_MATERIALITY = 5.0  # Percent of the latest fiscal year's revenue, as for valuation inputs.


class Unavailable(ValueError):
    """A required input is missing, incompatible, or outside its economic domain."""


def _date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("a date is required")
    return date.fromisoformat(value)


def _same_period_amount(row: dict[str, Any], other: dict[str, Any]) -> bool:
    return row.get("period_start", "") == other.get("period_start", "") and figures._agrees([row], [other])


class Facts:
    """Point-in-time financial observations indexed for the sector scorecard."""

    def __init__(
        self, company: dict[str, Any], rows: list[dict[str, Any]], dates: list[str], sources: dict[str, Any]
    ) -> None:
        self.sources = sources
        self.currency = company.get("reporting_currency", "USD")
        self.cik = str(company["cik"]).lstrip("0")
        self.rows = [r for r in rows if self.eligible(r, company)]
        self.comparatives = [
            r
            for r in rows
            if input_confidence.revenue_comparative(r) and self.eligible({**r, "confidence_blocker": None}, company)
        ]
        self.years = scorecard_inputs.period_metrics(self.rows)
        self.balances = scorecard_inputs.period_metrics(self.rows, "balance_sheet_date")
        self.annual = sorted(day for day in set(dates).union(self.years) if day <= company["as_of"][:10])
        balance_metrics = {"total_assets", "cash_and_equivalents", "long_term_debt_total", "total_equity"}
        self.financial_end = max(
            (day for day, metrics in self.balances.items() if balance_metrics.intersection(metrics)),
            default=self.annual[-1] if self.annual else "",
        )
        self.used: dict[str, dict[str, Any]] = {}
        self.notes: list[str] = []
        self.positives: list[str] = []
        self.negatives: list[str] = []
        self.alternate_label = ""
        self.valuation: dict[str, Any] = {}
        self.balance_estimated = False
        self.balance_range = (0.0, 0.0)

    def eligible(self, row: dict[str, Any], company: dict[str, Any]) -> bool:
        """Check whether a financial row can be used for this company and cutoff."""
        return (
            _number(row.get("value"))
            and row.get("confidence_blocker") in (None, input_confidence.CONFLICT, input_confidence.SCALE_CONFLICT)
            and row.get("currency") in ("", self.currency)
            and row.get("unit") in (self.currency, "shares", "percent", "ratio")
            and not input_confidence.authority_error(row, company)
        )

    def use(self, rows: list[dict[str, Any]]) -> None:
        """Record the source rows used by the current factor."""
        self.used.update((r["id"], r) for r in rows)
        for row in rows:
            reason = row.get("confidence_reason", "")
            if reason.startswith(input_confidence.RESTATED) and reason not in self.notes:
                self.notes.append(reason)
            if (reason := row.get("confidence_blocker")) and not input_confidence.revenue_comparative(row):
                raise Unavailable(f"Conflicting or unsupported {row['metric']} for {row['period_end']}: {reason}")

    def consolidated(self, metric: str, end: str = "", annual: bool = True, basis: str = "") -> list[dict[str, Any]]:
        """Return unsegmented, class-neutral rows on the requested measurement basis."""
        kind = "fiscal_year" if annual else "balance_sheet_date"
        if end:
            rows = (self.years if annual else self.balances).get(end, {}).get(metric, [])
        else:
            rows = [r for r in self.rows if r["metric"] == metric and r["period_type"] == kind]
        rows = [r for r in rows if scorecard_inputs.consolidated(r) and (not basis or self.scope(r)[0] == basis)]
        filed = [r for r in rows if r["id"].startswith("sec_data.primary_")] if end else []
        return filed or rows

    def pick(self, metric: str, end: str, annual: bool) -> dict[str, Any]:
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
    def scope(row: dict[str, Any]) -> tuple[str, str]:
        """Return the consolidation and share-class identifiers of a financial row."""
        return row.get("authority", {}).get("basis", row.get("derivation", {}).get("formula", "")), row["unit"]

    def series(self, metric: str, ends: list[str], annual: bool = True) -> list[float]:
        """Return the recorded metric values for the requested periods."""
        return [r["value"] for r in self.series_rows(metric, ends, annual)]

    def series_rows(self, metric: str, ends: list[str], annual: bool = True) -> list[dict[str, Any]]:
        """Select a comparable series of metric rows for the requested periods."""
        selected = [self.pick(metric, e, annual) for e in ends]
        if len({self.scope(r) for r in selected}) != 1:
            raise Unavailable(f"{metric} changes accounting basis.")
        if annual:
            self.match_periods(ends, selected)
        return selected

    def latest(self, rows: list[dict[str, Any]], metric: str, end: str) -> dict[str, Any]:
        """Use the latest eligible filing for one concept, preserving unresolved conflicts."""
        if not rows:
            raise Unavailable(f"No eligible {metric} for {end}.")
        filed = max(_filed(r) for r in rows)
        peers = [r for r in rows if _filed(r) == filed or r.get("confidence_blocker")]
        self.use([r for r in peers if r.get("confidence_blocker")])
        best = min(peers, key=figures.selection_rank)
        if any(not _same_period_amount(best, r) for r in peers) or len({_perimeter(r) for r in peers}) > 1:
            self.use(peers)
            raise Unavailable(f"Conflicting {metric} scope or amount for {end}.")
        self.use([best])
        return best

    def comparable_revenue(
        self, ends: list[str], minimum: int | None = None, perimeter: str = ""
    ) -> list[dict[str, Any]]:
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

    def revenue_cagr(self, rows: list[dict[str, Any]]) -> float:
        """Annualize comparable revenue, chaining filed pairs across multi-period recasts."""
        ends = [r["period_end"] for r in rows]
        values = [r["value"] for r in rows]
        revised = {r["period_end"] for r in self.comparatives} & set(ends)
        if rows[0]["metric"] == "revenue" and len(revised) > 1:
            candidates = self.consolidated("revenue") + self.comparatives
            ratios = []
            for old, new in zip(rows, rows[1:], strict=False):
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
            self.notes.append(
                f"Compared revenue on a 52-week basis over three fiscal years. Multiplied the filed 53-week "
                f"revenue for {rows[endpoint]['period_end']} by 52/53. The other endpoint spans 52 weeks."
            )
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

    def match_periods(self, ends: list[str], rows: list[dict[str, Any]], *, check_anchors: bool = True) -> None:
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
            for a, b in zip(ends, ends[1:], strict=False)
        ):
            raise Unavailable(f"Need {count} consecutive filed fiscal year ends.")
        return ends

    def cash(self, ends: list[str], revenue: list[dict[str, Any]] | None = None) -> float:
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

    def capex(self, end: str) -> list[dict[str, Any]]:
        """Use an inclusive filed total or distinct productive-asset purchases."""
        tags: dict[str, list[dict[str, Any]]] = {}
        rows = self.consolidated("capital_expenditures", end)
        if filed := any(r["id"].startswith("sec_data.primary_") for r in rows):
            accession = _accession(max(rows, key=_filed))
            rows = [r for r in rows if _accession(r) == accession]
        for row in rows:
            tag = _tag(row).replace("PaymentsToAcquirePropertyAndEquipment", "PaymentsToAcquirePropertyPlantAndEquipment")  # fmt: skip
            if filed and tag != "PaymentsToAcquireProductiveAssets":
                tag = row["context"]
            tags.setdefault(tag, []).append(row)
        if total := tags.get("PaymentsToAcquireProductiveAssets"):
            return [self.latest(total, "total capital spending", end)]
        if filed:
            return [self.latest(peers, "capital spending", end) for peers in tags.values()]
        components = [
            self.latest(tags[tag], "capital spending", end)
            for group in scorecard_inputs.CAPEX_COMPONENTS
            if (tag := next((t for t in group if t in tags), ""))
        ]
        primary = tags.get("capital_expenditures") or tags.get("Purchases of property and equipment in investing cash flows")  # fmt: skip
        return components or ([self.latest(primary, "capital spending", end)] if primary else [])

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

    def net_debt(self, assets: dict[str, Any]) -> float:
        """Use the dated inputs of the equity bridge for the net financial debt measure."""
        end = assets["period_end"]
        bridge = self.valuation.get("equity_bridge") or {}
        liquid = BRIDGE_BALANCES[-1]  # filed noncurrent marketable securities count as liquid investments when filed
        names = {"cash and current liquid investments", "carrying borrowings", "finance leases", liquid[1]}
        claims = bridge.get("claims", {}) if bridge.get("period_end") == end else {}
        balances = [(name, sign, claims.get(name) or dated_balance(self.rows, metric, name, end, self.sources))
                    for metric, name, sign in (*BRIDGE_BALANCES[:5], liquid)]  # fmt: skip
        missing = [name for name, _, claim in balances
                   if name in names - {"finance leases", liquid[1]} and claim["value"] is None]  # fmt: skip
        net, low, high = 0.0, 0.0, 0.0
        for name, sign, claim in balances if not missing else []:
            if name == liquid[1] and claim["value"] is None:
                continue
            self.use([r for r in self.rows if r["id"] in claim["inputs"]])
            if note := claim.get("evidence"):
                self.notes.append(note)
            if name == "finance leases" and claim["value"] is None:
                claim = dict(value=0, low=0, high=float("inf"), state="bounded")
                self.notes.append(
                    "The displayed net debt ratio is a lower bound because additional finance leases may be owed."
                )
            if name in names:
                net -= sign * claim["value"]
                a, b = sorted((-sign * claim.get("low", 0), -sign * claim.get("high", 0)))
                low, high = low + a, high + b
                self.balance_estimated |= claim["state"] in {"estimated", "bounded"}
        if missing:  # name every missing balance, so one fix doesn't uncover the next
            raise Unavailable(f"Filed {' and '.join(missing)} could not be established at {end}.")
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
            self.notes.append(
                "Uses external industrial debt and industrial cash and liquid investments. "
                "Assets equal consolidated assets less gross captive-finance assets. "
                "All net consolidation adjustments are assigned to industrial assets."
            )
            return debt["value"] - liquidity["value"], assets["value"]
        assets = self.latest(self.consolidated("total_assets", end, False), "total assets", end)
        return self.net_debt(assets), assets["value"]

    def share_change(self, ends: list[str], split_flag: bool) -> float:
        """Use economically comparable period-end shares or one annual EPS table."""
        if len(ends) < 4:
            return self.diluted_change()
        first, last = ends[0], ends[-1]
        metrics = {"common_shares_outstanding", "economic_common_shares", "diluted_eps"}
        rows = [r for r in self.rows if r["metric"] in metrics and r["period_end"] in (first, last)]
        a, b = (figures.common_shares(rows, day) for day in (first, last))
        if (not a or not b or a["classes"] != b["classes"] or a.get("equal_eps_classes") != b.get("equal_eps_classes")
                or a.get("class_ratios") != b.get("class_ratios")):  # fmt: skip
            return self.diluted_change()
        chosen = [r for r in rows if r["id"] in a["ids"] + b["ids"]]
        opening, closing = a["value"], b["value"]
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
        elif split_days or split_flag:
            return self.diluted_change()
        if not 0.75 <= closing / opening <= 1.5:
            return self.diluted_change()
        self.use(chosen)
        return _annual_change(opening, closing, self.elapsed(ends))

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
        if min(r["value"] for r in selected) <= 0 or len({_tag(r) for r in selected}) > 1:
            raise Unavailable("Diluted share counts require a comparable positive split- and class-adjusted basis.")
        span = len(ends) - 1
        self.alternate_label = f"Annualized diluted weighted-average share change ({span} annual intervals)"
        self.notes.append(f"Uses EPS share counts from {ends[0]} to {ends[-1]} in one annual report.")
        return _annual_change(opening, closing, span)


def _filed(row: dict[str, Any]) -> str:
    return input_confidence._authority(row).get("filed", "")


def _accession(row: dict[str, Any]) -> str:
    return input_confidence._authority(row).get("accession", "").replace("-", "")


def _tag(row: dict[str, Any]) -> str:
    return Facts.scope(row)[0].split(":")[-1]


def _match_flows(rows: list[dict[str, Any]]) -> None:
    if len({(r["period_start"], r["unit"], _perimeter(r)) for r in rows}) != 1:
        raise Unavailable("Conflicting scope, period or units among the filed annual inputs.")


def _annual_change(opening: float, closing: float, years: float) -> float:
    return 100 * ((closing / opening) ** (1 / years) - 1)


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        raise Unavailable("The measurement requires a positive denominator.")
    return 100 * numerator / denominator


def _material_acquisition(f: Facts, findings: list[dict[str, Any]]) -> bool:
    """Compare the largest dollar amount in each checked acquisition passage with the latest annual revenue."""
    end, acquired = f.dates(1)[0], 0.0
    for finding in findings:
        if not (amounts := ACQUIRED_AMOUNT.findall(finding["passage"])):
            return True  # An unquantified effect cannot be shown to be small.
        acquired += max(float(n.replace(",", "")) * figures.SCALES[unit.lower() + "s"] for n, unit in amounts)
    share = _ratio(acquired, f.comparable_revenue([end])[0]["value"])
    if share < ACQUISITION_MATERIALITY:
        f.notes.append(f"Growth uses reported revenue. The filed acquisition amounts are {share:.1f}% of revenue for "
                       f"the fiscal year ended {end}, below the {ACQUISITION_MATERIALITY:g}% materiality threshold.")  # fmt: skip
    return share >= ACQUISITION_MATERIALITY


def _operating_profitability(
    company: dict[str, Any], facts: Facts
) -> tuple[float, str, tuple[float, ...], dict[str, Any]]:
    end = facts.dates(1)[0]
    revenue = facts.comparable_revenue([end])[0]
    operating = facts.latest(facts.consolidated("operating_income", end), "operating income", end)
    _match_flows([operating, revenue])
    value = _ratio(operating["value"], revenue["value"])
    details: dict[str, Any] = {"method": "reported_operating_margin", "period_end": end}
    cohort = SECTOR_NORMS.get(str(company.get("sic", "")))
    if not cohort or company["as_of"][:10] < "2026-02-01":
        return value, "Reported operating margin (general anchors)", (-10, 0, 8, 18, 55), details
    sector, count, m = cohort
    details.update(
        method="operating_margin",
        sector=sector,
        cohort_size=count,
        benchmark_vintage="2026-01",
        benchmark_url=MARGIN_SOURCE,
        benchmark_field="Pre-tax Unadjusted Operating Margin",
        benchmark_percent=m,
    )
    anchors = (-max(5, m / 2), 0, m, m + max(2, m / 4), m + max(5, 0.75 * m))
    return value, "Sector-normalized operating margin", anchors, details


def _measure(key: str, bank: bool, f: Facts, features: dict[str, Any]) -> tuple[float, float | None]:
    cap = None
    if key == "growth":
        if bank:
            ends = f.dates(4)
            income = f.series("net_interest_income", ends)
            if min(income) <= 0:
                raise Unavailable("CAGR requires a positive, comparable series.")
            return _annual_change(income[0], income[-1], f.elapsed(ends)), cap
        if features.get("acquisition") and _material_acquisition(f, features["acquisition"]):
            raise Unavailable("Material acquisition affects comparability; comparable organic revenue is unavailable.")
        return f.revenue_growth(), cap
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
        return _ratio(
            sum(max(0, loss) for loss in losses), sum((a + b) / 2 for a, b in zip(loans, loans[1:], strict=False))
        ), cap
    if key == "balance_sheet":
        end = f.financial_end
        if not bank:
            net, assets = f.leverage(end)
            return _ratio(net, assets), None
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
            f.notes.append(
                "Consult the separate binding CET1 requirement and buffer before interpreting payout capacity."
            )
        return _ratio(allocated, income_total), cap
    ends = f.dates(4) if len(f.annual) >= 4 else []
    change = f.share_change(ends, bool(features.get("split")))
    if change < 0:
        cap = 50
        with suppress(Unavailable):
            years = f.dates(2 if f.alternate_label else 3)
            lines = ("dividends_paid", "share_repurchases")  # a line the company never files is a payment not made
            paid = sum(abs(v) for m in lines if f.consolidated(m) for v in f.series(m, years))
            if paid > 0 and f.cash(years) >= paid:  # the filed free cash flow covered dividends and buybacks
                cap = None
        if cap is not None:
            f.notes.append("Buybacks earn no extra credit: free cash flow was not shown to cover them and dividends.")
    return change, cap
