"""Print grade coverage and test for a valuation floor in saved development reports."""

import argparse
import json
from pathlib import Path
from typing import Any


def letter(grade: dict[str, Any]) -> str:
    return grade.get("letter") or "withheld"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path, help="One saved development report per issuer.")
    args = parser.parse_args()
    letters: list[str] = []
    strong: list[str] = []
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
        if valuation.get("value") is not None:
            if rate_text == "unavailable":
                raise ValueError(f"{ticker} received a market valuation grade without a company rate")
            ratio = f"{valuation['value']:.3f}"
            letters.append(grade)
            if fund["coverage"] == 100 and fund.get("letter") in {"A", "B"}:
                strong.append(grade)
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
    for label, values in (("All measured issuers", letters), ("Fully observed A or B fundamentals", strong)):
        print(f"{label}: {len(values)} measured; {values.count('F')} graded F.")
    if len(strong) < 2:
        print("Too few strong companies with an observed price and value to test for a floor.")
        return 1
    return int(all(grade == "F" for grade in strong))


if __name__ == "__main__":
    raise SystemExit(main())
