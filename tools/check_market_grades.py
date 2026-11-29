"""Print grade coverage and test for a valuation floor in saved development reports."""

import argparse
import json
from pathlib import Path
from typing import Any


def letter(grade: dict[str, Any]) -> str:
    bounds = grade.get("band_range")
    return grade.get("letter") or ("–".join(dict.fromkeys(bounds)) if bounds else "withheld")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path, help="One saved development report per issuer.")
    args = parser.parse_args()
    scores: list[float] = []
    strong: list[float] = []
    issuers: set[str] = set()
    print("| Company | Fundamentals | Coverage | Model date | Company rate | Price / base | Valuation | Technicals |")
    print("| --- | --- | ---: | --- | ---: | ---: | --- | --- |")
    for run in args.runs:
        score = json.loads((run / "scorecard.json").read_bytes())
        val = json.loads((run / "valuation.json").read_bytes())
        ticker = score["ticker"]
        if ticker in issuers:
            parser.error(f"More than one report for {ticker}")
        issuers.add(ticker)
        fund = score["fundamentals"]
        valuation, technical = (score["market"][k] for k in ("valuation", "technicals"))
        rate = val.get("assumptions", {}).get("discount_rate") or val.get("assumptions", {}).get("cost_of_equity") or {}
        rate_case = rate.get("cases", {}).get("base", {})
        rate_text = "unavailable"
        if rate_case and rate_case["source_type"] != "default":
            rate_text = f"{rate_case['value']:.2f}%"
        ratio = "—"
        grade = valuation.get("letter") or "withheld"
        if valuation.get("score") is not None:
            if rate_text == "unavailable":
                raise ValueError(f"{ticker} received a market valuation grade without a company rate")
            ratio = f"{valuation['value']:.3f}"
            grade += f" ({valuation['score']:.2f})"
            scores.append(valuation["score"])
            if fund["coverage"] == 100 and fund.get("letter") in {"A", "B"}:
                strong.append(valuation["score"])
        cells = (
            ticker,
            letter(fund),
            f"{fund['coverage']:.1f}%",
            val.get("valuation_date") or "—",
            rate_text,
            ratio,
            grade,
            technical.get("letter") or "withheld",
        )
        print("| " + " | ".join(cells) + " |")
    for label, values in (("All measured issuers", scores), ("Fully observed A or B fundamentals", strong)):
        print(f"{label}: {len(values)} measured; {sum(s <= 10 for s in values)} scored 10/100 or less.")
        if values:
            print(f"Observed scores ranged from {min(values):.2f} to {max(values):.2f}.")
    if len(strong) < 2:
        print("Too few strong companies with an observed price and value to test for a floor.")
        return 1
    return int(max(strong) <= 10)


if __name__ == "__main__":
    raise SystemExit(main())
