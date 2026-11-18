"""Append-only fiscal-year forecasts and like-for-like comparisons to subsequent filings."""

from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import re
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import calc, meaning, sec, structured, verify
from .sec import SecClient

DEFINITIONS = {
    "revenue": "Consolidated reported revenue (USD)",
    "operating_margin": "Reported operating income / reported revenue (%)",
    "fcff": "Operating cash flow - capital spending + interest expense x (1 - income tax expense / pretax income) (USD)",
    "return_on_equity": "Return on average common equity (%), as reported when available, otherwise common earnings / mean opening and closing common equity",
    "common_equity": "Period-end shareholders' equity less preferred equity (USD)",
    "equity_growth": "Change in period-end common equity from the previous year (%)",
}
COMPONENTS = {
    "revenue": ["revenue"],
    "operating_margin": ["operating_income", "revenue"],
    "fcff": ["operating_cash_flow", "capital_expenditures", "interest_expense", "income_tax_expense", "pretax_income"],
    "return_on_equity": ["total_equity", "preferred_equity", "common_income"],
    "common_equity": ["total_equity", "preferred_equity"],
    "equity_growth": ["total_equity", "preferred_equity"],
}


def year_ends(run: Path, years: list[str], count: int) -> list[dt.date]:
    if not years:
        return []
    end = dt.date.fromisoformat(years[-1])
    months = "|".join(calendar.month_name[1:])
    weekdays = "|".join(calendar.day_name)
    pattern = rf"({weekdays}) (?:closest to|nearest to|nearest|nearer) (?:the end of )?({months})(?: (\d{{1,2}}))?"
    for path in sorted((run / "sources/sec").glob("10-K_*_item-*.txt"), reverse=True):
        m = re.search(pattern, path.read_text("utf8"), re.I)
        if m:
            weekday = list(calendar.day_name).index(m[1].capitalize())
            month = list(calendar.month_name).index(m[2].capitalize())

            anchor_day = m[3]

            def nearest(y: int, month: int = month, weekday: int = weekday, day: str | None = anchor_day) -> dt.date:
                base = dt.date(y, month, int(day) if day else calendar.monthrange(y, month)[1])
                return base + dt.timedelta(days=(weekday - base.weekday() + 3) % 7 - 3)

            if nearest(end.year) == end and all(nearest(int(d[:4])).isoformat() == d for d in years):
                return [nearest(y) for y in range(end.year + 1, end.year + count + 1)]
    if len(years) >= 3 and all(d[5:] == years[-1][5:] for d in years):
        return [
            dt.date(y, end.month, min(end.day, calendar.monthrange(y, end.month)[1]))
            for y in range(end.year + 1, end.year + count + 1)
        ]
    return []


def _same_forecast(saved: dict[str, Any], payload: dict[str, Any]) -> bool:
    generated = saved.get("generated", "")[:10]
    if not generated:
        return False
    periods = [p for p in payload["periods"] if p["end"] >= generated]
    expected = {**payload, "periods": periods}
    previous = {k: v for k, v in saved.items() if k not in ("generated", "forecast_id")}
    if previous == expected:
        return True
    if "forecast_id" in saved or not periods:
        return False
    # Early archives omitted the model inputs or its recovery return. Compare every input they did
    # record, and verify every projected amount to floating-point precision.
    old_inputs = previous.pop("forecast_inputs", {})
    new_inputs = expected.pop("forecast_inputs")
    if any(new_inputs.get(k) != v for k, v in old_inputs.items()):
        return False
    old_periods = previous.pop("periods", [])
    expected.pop("periods")
    if previous != expected or len(old_periods) != len(periods):
        return False
    for old, new in zip(old_periods, periods, strict=True):
        if any(old.get(k) != new[k] for k in ("scenario", "start", "end")):
            return False
        values = old["values"]
        if values.keys() != new["values"].keys() or any(
            not math.isclose(values[k], v, rel_tol=1e-15) for k, v in new["values"].items()
        ):
            return False
    return True


def save(
    run: Path, company: dict[str, Any], figs: list[dict[str, Any]], val: dict[str, Any], now: dt.datetime | None = None
) -> Path:
    stamp = now or dt.datetime.now(dt.UTC)
    bank = company.get("playbook") == "banks"
    anchor = "total_equity" if bank else "revenue"
    structured_file = run / structured.ROWS_FILE
    years = (
        json.loads(structured_file.read_text("utf8"))["fiscal_years"]
        if structured_file.exists()
        else sorted({i["period_end"] for i in figs if i["period_type"] == "fiscal_year"})
    )
    last = val.get("fiscal_anchor", years[-1] if years else "")
    years = [y for y in years if y <= last]
    ends = year_ends(run, years, calc.YEARS)
    by_metric = {
        f["metric"]: f
        for f in figs
        if f["period_end"] == last and f["period_type"] in ("fiscal_year", "balance_sheet_date")
    }
    tags = {f["metric"]: f.get("definition", "").split(":")[-1] for f in figs if f.get("definition")}
    tags.update({k: v.get("definition", "").split(":")[-1] for k, v in by_metric.items()})
    measurement = val.get("measurement_date", last)
    fraction = 1.0
    if ends and last and measurement != last:
        first, prior, measured = ends[0], dt.date.fromisoformat(last), dt.date.fromisoformat(measurement)
        fraction = (first - measured).days / (first - prior).days
    records: list[dict[str, Any]] = []
    note = ""
    if not val.get("scenarios") or not ends or anchor not in by_metric or not 0 < fraction <= 1:
        note = "Fiscal calendar, starting figure or valuation unavailable."
    elif bank and "preferred_equity" not in by_metric:
        note = "Opening common equity unavailable."
    else:
        for scenario in calc.SCENARIOS:
            a = {k: v[scenario] for k, v in val["assumptions"].items()}
            if bank:
                common = val["scenarios"][scenario]["common_equity"]
                opening = by_metric["total_equity"]["value"] - abs(by_metric["preferred_equity"]["value"])
                flows = []
                for year in range(len(ends)):
                    common *= (1 + a["long_term_growth"] / 100) ** (fraction if year == 0 else 1)
                    flows.append(
                        dict(
                            common_equity=common,
                            equity_growth=(common / opening - 1) * 100 if opening else None,
                            return_on_equity=a["return_on_equity"],
                        )
                    )
                    if not opening:
                        flows[-1].pop("equity_growth")
                    opening = common
            else:
                inputs = val["forecast_inputs"]
                revenue = inputs["revenue"]
                margin = inputs["margin"] if inputs["margin"] is not None else a["operating_margin"] / 100
                if "recovery_roc" in inputs:
                    a["recovery_roc"] = inputs["recovery_roc"]
                flows = calc.annual_flows(revenue, margin, a, fraction)
            start = dt.date.fromisoformat(last) + dt.timedelta(days=1)
            for end, row in zip(ends, flows, strict=False):
                records.append(dict(scenario=scenario, start=start.isoformat(), end=end.isoformat(), values=row))
                start = end + dt.timedelta(days=1)
    directory = run / "forecasts"
    directory.mkdir(exist_ok=True)
    payload = dict(
        ticker=company["ticker"],
        cik=company["cik"],
        definitions=DEFINITIONS,
        assumptions=val.get("assumptions", {}),
        anchor=last,
        forecast_inputs=val.get("forecast_inputs")
        or {"common_equity": val["scenarios"].get("base", {}).get("common_equity")},
        basis=(
            "Whole fiscal years from the last reported annual result, using the valuation scenario assumptions."
            if fraction == 1
            else f"Full-year run rates projected from {measurement}, applying growth and margin fade for the fraction of a year to the first fiscal close."
        ),
        tags=tags,
        periods=records,
        note=note,
    )
    if fraction != 1:
        payload["measurement_date"] = measurement
    # The run lock serializes writers. Compare at the original generation date even if a fiscal year has
    # ended during the retry. Older records without an ID retain their original filename and timestamp.
    for previous in sorted(directory.glob("*.json")):
        try:
            saved = json.loads(previous.read_text("utf8"))
        except json.JSONDecodeError:
            continue  # an interrupted legacy write
        if isinstance(saved, dict) and _same_forecast(saved, payload):
            return previous
    forecast_id = uuid.uuid4().hex
    payload.update(
        generated=stamp.isoformat(),
        forecast_id=forecast_id,
        periods=[p for p in records if p["end"] >= stamp.date().isoformat()],
    )
    path = directory / f"{stamp:%Y%m%dT%H%M%S%fZ}-{forecast_id}.json"
    verify.write_json(path, payload)
    return path


def _operating_facts(data: dict[str, Any], period: dict[str, Any], generated: str) -> list[dict[str, Any]]:
    """Rebuild a reconciled operating result from the lines in each subsequent filing."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    tags = set(structured.HELPERS)
    for component in ("gross_profit", "operating_income", "pretax_income", "interest_expense"):
        tags.update(structured.TAGS[component])
    for tag in tags:
        usd = data.get("facts", {}).get("us-gaap", {}).get(tag, {}).get("units", {}).get("USD", [])
        for row in usd:
            if (
                row.get("accn")
                and row.get("start") == period["start"]
                and row["end"] == period["end"]
                and row["filed"] > generated
            ):
                key = (row["filed"], row["accn"])
                grouped.setdefault(key, []).append(
                    dict(row, tag=tag, kind="fiscal_year", days=structured._days(row), unit="USD")
                )
    results: list[dict[str, Any]] = []
    for (filed, accession), rows in sorted(grouped.items()):
        matches = [r for r in rows if r["tag"] == "OperatingIncomeLoss"]
        if not matches:
            tag_values: dict[str, set[float]] = {}
            for row in rows:
                tag_values.setdefault(row["tag"], set()).add(row["val"])
            if any(len(values) > 1 for values in tag_values.values()):
                continue
            matches = structured._operating_income(rows)
        results.extend(dict(r, filed=filed, accn=accession) for r in matches)
    return results


def _filing_inputs(
    tags: dict[str, str], data: dict[str, Any], period: dict[str, Any], metric: str, generated: str
) -> Iterator[tuple[tuple[str, str], list[float]]]:
    """Yield complete filings in date order, including opening balances from the same accession."""
    required = []
    for component in COMPONENTS.get(metric, []):
        tag = tags.get(component, "")
        zero_pref = tag == "NoPreferredSharesOutstanding"
        if component == "operating_income" and tag == structured.DERIVED:
            facts = _operating_facts(data, period, generated)
        else:
            concept = "PreferredStockSharesOutstanding" if zero_pref else tag
            facts = (
                data.get("facts", {})
                .get("us-gaap", {})
                .get(concept, {})
                .get("units", {})
                .get("shares" if zero_pref else "USD", [])
            )
        instant = component in ("total_equity", "preferred_equity")
        start = "" if instant else period["start"]
        ends = [period["end"]]
        if instant and metric in ("return_on_equity", "equity_growth"):
            ends.append((dt.date.fromisoformat(period["start"]) - dt.timedelta(days=1)).isoformat())
        for end in ends:
            values: dict[tuple[str, str], set[float]] = {}
            for fact in facts:
                if (
                    fact.get("accn")
                    and fact["filed"] > generated
                    and fact.get("start", "") == start
                    and fact["end"] == end
                ):
                    values.setdefault((fact["filed"], fact["accn"]), set()).add(fact["val"])
            required.append(
                {key: next(iter(v)) for key, v in values.items() if len(v) == 1 and (not zero_pref or v == {0})}
            )

    if required:
        common = set(required[0]).intersection(*required[1:])
        for filing in sorted(common):
            yield filing, [component_values[filing] for component_values in required]


def _actual(metric: str, inputs: list[float]) -> float | None:
    if metric == "revenue":
        return inputs[0]
    if metric == "operating_margin":
        operating_income, revenue = inputs
        return 100 * operating_income / revenue if revenue else None
    if metric == "fcff":
        cash, capital_spending, interest, tax, pretax = inputs
        return cash - capital_spending + interest * (1 - tax / pretax) if pretax > 0 else None
    if metric == "common_equity":
        return inputs[0] - inputs[1]
    if metric in ("equity_growth", "return_on_equity"):
        closing_equity, opening_equity, closing_preferred, opening_preferred = inputs[:4]
        closing, opening = closing_equity - closing_preferred, opening_equity - opening_preferred
        if metric == "equity_growth":
            return 100 * (closing / opening - 1) if opening > 0 else None
        average = (closing + opening) / 2
        return 100 * inputs[4] / average if average > 0 else None
    return None


def compare(
    record: dict[str, Any], data: dict[str, Any], reported: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    if int(data["cik"]) != int(record["cik"]):
        raise ValueError("Issuer differs")
    generated = record["generated"][:10]
    rows = []
    for p in record["periods"]:
        if p["end"] < generated:
            continue
        for metric, predicted in p["values"].items():
            definition = record.get("definitions", {}).get(metric)
            reported_only = (
                metric == "return_on_equity" and definition == "Bank-reported return on average common equity (%)"
            )
            compatible = (metric in DEFINITIONS and definition == DEFINITIONS[metric]) or reported_only
            refs = []
            filed = ""
            actual = None
            if compatible and not reported_only:
                for (date, accession), inputs in _filing_inputs(record["tags"], data, p, metric, generated):
                    actual = _actual(metric, inputs)
                    if actual is not None:
                        filed, refs = date, [accession]
                        break
            if compatible and metric == "return_on_equity":
                for f in sorted(reported or [], key=lambda r: r.get("filed", "")):
                    if (
                        f["metric"] == "reported_roe"
                        and f["period_start"] == p["start"]
                        and f["period_end"] == p["end"]
                        and str(f["issuer"]).lstrip("0") == str(record["cik"]).lstrip("0")
                        and f.get("filed", "") > generated
                        and (not filed or f["filed"] <= filed)
                    ):
                        actual = f["number"]
                        refs = [f["filing"]]
                        break
            rows.append(
                dict(
                    definition=definition,
                    scenario=p["scenario"],
                    start=p["start"],
                    end=p["end"],
                    metric=metric,
                    forecast=predicted,
                    actual=actual,
                    difference=None if actual is None else actual - predicted,
                    filings=refs,
                    status="matched"
                    if actual is not None
                    else "not comparable: no subsequent filing provides a usable same-definition result"
                    if compatible
                    else "not comparable: unsupported measure definition",
                )
            )
    return rows


def compare_file(path: Path, cache: Path) -> list[dict[str, Any]]:
    record = json.loads(path.read_text("utf8"))
    cik = int(record["cik"])
    if all(p["end"] > dt.date.today().isoformat() for p in record["periods"]):
        return compare(record, {"cik": cik})
    client = SecClient(cache)
    raw = client.get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", max_age=0)
    today = dt.date.today().isoformat()
    periods = {
        p["end"]: p
        for p in record["periods"]
        if "return_on_equity" in p["values"] and record["generated"][:10] <= p["end"] <= today
    }
    reported: list[dict[str, Any]] = []
    if periods:
        submissions = client.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", max_age=0)
        filings = sec.recent_filings(submissions)
        for archive in submissions["filings"].get("files", []):
            if archive.get("filingTo", "") > record["generated"][:10]:
                more = client.get_json("https://data.sec.gov/submissions/" + archive["name"])
                filings.extend(sec.recent_filings({"filings": {"recent": more}}))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "sources/sec").mkdir(parents=True)
            period_rows = [
                dict(
                    issuer=str(cik), company="", period_start=p["start"], period_end=p["end"], period_type="fiscal_year"
                )
                for p in periods.values()
            ]
            for filing in filings:
                if (
                    filing.form in ("10-K", "10-K/A")
                    and filing.report_date in periods
                    and filing.filed > record["generated"][:10]
                ):
                    index: list[dict[str, Any]] = []
                    sec._save_filing(client, filing, cik, directory, index, items=("7", "8"))
                    filing_rows = list(period_rows)
                    meaning.reported_returns(directory, filing_rows, [directory / s["id"] for s in index])
                    reported.extend(
                        dict(f, filing=filing.accession) for f in filing_rows if f.get("metric") == "reported_roe"
                    )
    return compare(record, raw, reported)
