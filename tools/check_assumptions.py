"""Replay the 45 original M3 driver slots from SEC filings at the frozen cutoff."""

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from metis_lite import binding, market, pipeline, scenario_drivers, sec, structured, verify  # noqa: E402
from tools import figures_run  # noqa: E402

CUTOFF = "2026-11-17T23:59:59-05:00"
COHORT = {
    "ADBE": 796343,
    "AMGN": 318154,
    "CFR": 39263,
    "COST": 909832,
    "LNN": 836157,
    "NKE": 320187,
    "OLLI": 1639300,
    "UNP": 100885,
}
DCF = ("revenue_growth", "operating_margin", "tax_rate", "reinvestment_rate", "discount_rate", "terminal_growth")
BANK = ("return_on_equity", "cost_of_equity", "long_term_growth")
RECOVERED = {"COST": ("revenue_growth", "tax_rate", "reinvestment_rate"), "UNP": ("tax_rate",)}


def verify_costco_growth(run, company, figures, sources, valuation, authorities):
    growth = valuation["assumptions"]["revenue_growth"]
    start = valuation["assumptions"]["starting_growth"]
    annual = [
        ("2021-08-30", "2022-08-28", 226_954, 52),
        ("2022-08-29", "2023-09-03", 242_290, 53),
        ("2023-09-04", "2024-09-01", 254_453, 52),
        ("2024-09-02", "2025-08-31", 275_235, 52),
        ("2025-09-01", "2026-08-30", 303_154, 52),
    ]
    for obs, previous, current in zip(growth["observations"], annual[:-1], annual[1:], strict=True):
        expected = 100 * ((current[2] / current[3]) / (previous[2] / previous[3]) - 1)
        if not math.isclose(obs["value"], expected) or ("per week" in obs["formula"]) != (previous[3] != current[3]):
            raise RuntimeError(f"COST {current[1]}: incorrect revenue growth or normalization basis")
        for period, ref, (begin, end, millions, weeks) in zip(
            obs["periods"], obs["inputs"], (previous, current), strict=True
        ):
            filing = authorities[ref]
            if (
                period != dict(start=begin, end=end, days=7 * weeks)
                or (filing["start"], filing["end"], filing["unit"], filing["value"])
                != (begin, end, "USD", millions * 10**6)
                or filing["filed"] > company["as_of"]
            ):
                raise RuntimeError(f"COST {end}: inconsistent revenue amount, period or filing cutoff")
    latest = growth["observations"][-1]
    accession = "0000909832-26-000093"
    if start["observations"] != [latest] or any(
        authorities[ref]["accession"] != accession
        or authorities[ref]["filed"] != "2026-10-07"
        or authorities[ref]["basis"] != "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
        for ref in latest["inputs"]
    ):
        raise RuntimeError("COST: starting growth lacks exact same-filing revenue authority")
    for out_of_scope in ({**company, "as_of": "2026-10-06"}, {**company, "excluded_accessions": [accession]}):
        eligible = scenario_drivers.eligible(figures, out_of_scope, sources)
        remaining = scenario_drivers.observations(eligible, valuation["fiscal_anchor"], False)["revenue_growth"]
        if any(obs["end"] == latest["end"] or set(obs["inputs"]) & set(latest["inputs"]) for obs in remaining):
            raise RuntimeError("COST: out-of-cutoff or excluded filing contributed to revenue growth")

    forecast = json.loads((run / valuation["forecast_record"]).read_bytes())
    calcs = {calc["id"]: calc for calc in valuation["calcs"]}
    required_lineage = set(growth["evidence"]) | set(latest["inputs"])
    revenue = valuation["forecast_inputs"]["revenue"]
    if revenue != annual[-1][2] * 10**6 or revenue != forecast["forecast_inputs"]["revenue"]:
        raise RuntimeError("COST: forecast requires the unmodified filed annual revenue base")
    for case in ("lower", "base", "upper"):
        scenario = valuation["scenarios"][case]
        calc = calcs[f"value_per_share_{case}"]
        row = scenario["rows"][0]
        first_growth = start[case] + (growth[case] - start[case]) / 5
        if (
            not required_lineage <= set(calc["inputs"])
            or not required_lineage <= authorities.keys()
            or any(
                calc["model"]["parameters"][name] != valuation["assumptions"][name]["cases"][case]
                or forecast["assumptions"][name]["cases"][case] != valuation["assumptions"][name]["cases"][case]
                or scenario["drivers"][name] != valuation["assumptions"][name][case]
                for name in ("revenue_growth", "starting_growth")
            )
            or not math.isclose(row["growth"], first_growth)
            or not math.isclose(row["revenue"], revenue * (1 + first_growth / 100))
            or [r["forecast_row"] for r in forecast["periods"] if r["scenario"] == case] != scenario["rows"][:-1]
        ):
            raise RuntimeError(f"COST {case}: forecast does not reproduce the scenario growth or lineage")


def verify_recovered(ticker, run, company, figures, sources, valuation):
    if ticker not in RECOVERED:
        return
    assumptions = valuation["assumptions"]
    authorities = binding.authorities(figures, sources, company)
    for name in RECOVERED[ticker]:
        driver = assumptions[name]
        if any(row["source_type"] != "company" or not row["inputs"] for row in driver["cases"].values()):
            raise RuntimeError(f"{ticker} {name}: all three cases require company inputs")
        if len(driver["observations"]) < 3 or not set(driver["evidence"]) <= authorities.keys():
            raise RuntimeError(f"{ticker} {name}: insufficient typed filing evidence")
    if ticker == "UNP":
        if "accrual effective tax proxy" not in assumptions["tax_rate"]["reason"]:
            raise RuntimeError("UNP: the accrual tax proxy needs an explicit basis")
        return

    verify_costco_growth(run, company, figures, sources, valuation, authorities)

    # A missing term or a conflicting start must remove that fiscal year from the reinvestment history.
    name = "reinvestment_rate"
    eligible = scenario_drivers.eligible(figures, company, sources)
    affected = next(row for row in eligible if row["metric"] == "operating_capital_change")
    later_start = dt.date.fromisoformat(affected["authority"]["start"]) + dt.timedelta(days=1)
    conflict = {
        **affected,
        "id": "conflicting-start",
        "authority": {**affected["authority"], "start": later_start.isoformat()},
    }
    for rows in ([row for row in eligible if row is not affected], [*eligible, conflict]):
        history = scenario_drivers.observations(rows, valuation["fiscal_anchor"], False, company)
        if any(obs["end"] == affected["period_end"] for obs in history.get(name, [])):
            raise RuntimeError(f"{ticker} {name}: accepted an incomplete or conflicting cash-flow period")


def replay(checkout: Path, output: Path) -> dict:
    cache = checkout / "cache/sec"

    def cached(client, url, max_age=None, expect_json=False):
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        path = client.cache_dir / key
        if not path.is_file():
            raise FileNotFoundError(f"SEC replay cache miss for {url} at {path}")
        return path.read_bytes()

    results = {}
    with (
        patch.object(sec, "ENV_FILE", checkout / ".env"),
        patch.object(sec.SecClient, "get", cached),
        patch.object(pipeline, "ROOT", checkout),
        patch.object(market, "scorecard_price", return_value={"error": "Filing-only replay"}),
    ):
        output.mkdir(parents=True, exist_ok=True)
        for ticker, cik in COHORT.items():
            run = output / ticker
            case = dict(ticker=ticker, cik=cik, cutoffAt=CUTOFF)
            company = figures_run.sources_at(case, run, cache)
            structured.download(
                cik,
                company["name"],
                company["as_of"],
                run,
                cache,
                exclude=set(company.get("excluded_accessions", [])),
            )
            items: list[dict] = []
            figures, history, _ = pipeline.financial_figures(run, company, items, lambda _: None)
            sources = verify.load_sources(run)
            valuation = pipeline.estimate(run, company, figures, history, [], sources)
            if not valuation or not valuation["assumptions"]:
                raise RuntimeError(f"{ticker}: production estimate did not produce driver assumptions")
            verify_recovered(ticker, run, company, figures, sources, valuation)
            verify.write_json(run / "valuation.json", valuation)
            verify.write_json(run / "company.json", company)
            fields = BANK if ticker == "CFR" else DCF
            results[ticker] = {
                "drivers": {name: valuation["assumptions"].get(name) for name in fields},
                "per_share": {case: row["per_share"] for case, row in valuation["scenarios"].items()},
                "valuation_problems": valuation["problems"],
            }
    return results


def is_default(driver: dict | None) -> bool:
    """A driver without evidence, or one set by long-run policy."""
    return driver is None or any(row["source_type"] == "default" for row in driver["cases"].values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT, help="Checkout holding the shared SEC cache and contact")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/check-assumptions", help="Replay output directory")
    args = parser.parse_args()
    results = replay(args.checkout.resolve(), args.output.resolve())
    verify.write_json(args.output / "original-drivers.json", results)
    slots = [driver for result in results.values() for driver in result["drivers"].values()]
    defaults = sum(map(is_default, slots))
    for ticker, result in results.items():
        print(ticker, ", ".join(name for name, driver in result["drivers"].items() if is_default(driver)))
    print(f"{defaults}/{len(slots)} default slots (acceptance: at most 22 of 45)")
    return int(len(slots) != 45 or defaults > 22)


if __name__ == "__main__":
    raise SystemExit(main())
