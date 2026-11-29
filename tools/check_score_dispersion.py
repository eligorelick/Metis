"""Replay profitability and business bounds on the eight already-seen development issuers."""

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from metis_lite import scorecard
from tools.check_scorecard_dev import replay_inputs

DEVELOPMENT = ("COST", "JPM", "O", "NVDA", "EXPE", "TSM", "RIVN", "CAT")
PRIOR_PROFIT_GRADES = dict(zip(DEVELOPMENT, ("D", "B", "W", "A", "C", "A", "F", "B"), strict=True))
LEGACY_MARGIN_KNOTS = (-10, 0, 8, 18, 55)
MIN_OBSERVED = 10


def ceiling_ok(scores: list[float]) -> bool:
    """Historical 25-name v0.2 gate, kept for reproducing those rubric tests."""
    return len(scores) >= MIN_OBSERVED and 5 * scores.count(100) < len(scores)


def old_margin(facts: scorecard.Facts) -> str:
    try:
        latest = facts.dates(1)
        value = scorecard._ratio(facts.series("operating_income", latest)[0], facts.series("revenue", latest)[0])
    except scorecard.Unavailable as exc:
        return f"Unavailable ({exc})"
    return f"{value:.3f}% ({scorecard.interpolate(value, LEGACY_MARGIN_KNOTS):.3f} points)"


def label(grade: dict) -> str:
    if bands := grade.get("band_range"):
        return grade.get("letter") or "–".join(bands)
    return grade.get("letter") or ("Conflict" if grade.get("status") == "conflict" else "W")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, help="Directory containing the original six validation-dev archives.")
    parser.add_argument("--additional-runs", type=Path, required=True, help="Directory containing CAT and RIVN.")
    parser.add_argument("--sec-cache", type=Path, required=True, help="Saved SEC Company Facts cache.")
    args = parser.parse_args()
    observations: dict[str, list[tuple[float, str]]] = {}

    print("| Issuer | Cutoff | Prior operating margin | Prior profit | Current profitability signal | Profit |")
    print("| --- | --- | --- | --- | --- | --- |")
    cards = {}
    for ticker in DEVELOPMENT:
        root = args.additional_runs if ticker in ("RIVN", "CAT") else args.runs
        company, rows, calcs, sources = replay_inputs(root / ticker, args.sec_cache)
        card = scorecard.build(company, rows, calcs, sources=sources)
        cards[ticker] = card
        entry = next(factor for factor in card["factors"] if factor["id"] == "profitability")
        previous = old_margin(scorecard.Facts(company, rows, [])) if card["route"] == "general" else "—"
        grade = label(entry["grade"])
        if entry["score"] is None:
            signal = entry["reason"]
        else:
            measurement = entry.get("measurement", {})
            sector = f" · {measurement['sector']} ({measurement['benchmark_percent']:.2f}% norm)" if measurement else ""
            signal = f"{entry['label']} {entry['value']:.3f}%{sector} ({entry['score']:.3f} points)"
            method = measurement.get("method", "bank profitability")
            observations.setdefault(method, []).append((entry["score"], grade))
        print(f"| {ticker} | {card['as_of']} | {previous} | {PRIOR_PROFIT_GRADES[ticker]} | {signal} | {grade} |")
        if ticker == "COST":
            print(f"<!-- Costco measurement {entry.get('measurement', {})} -->")

    print(
        "\n| Issuer | Fundamentals | Growth | Profit | Cash / credit | Balance sheet | Allocation | Moat | "
        "Leadership | Valuation | Technicals | Composite | Observed | Bounds |"
    )
    print("| --- " + "| --- " * 12 + "|")
    for ticker, card in cards.items():
        business = card["business"]
        grades = [label(card["fundamentals"]), *(label(f["grade"]) for f in card["factors"])]
        grades += [label(card["market"][key]) for key in ("valuation", "technicals")]
        bounds = f"{business['lower']:.3f}–{business['upper']:.3f}" if business["band_range"] else business["reason"]
        print("| " + " | ".join([ticker, *grades, label(business), f"{business['coverage']:g}%", bounds]) + " |")

    for method, samples in observations.items():
        scores = [score for score, _ in samples]
        grades = Counter(grade for _, grade in samples)
        print(
            f"\n{method}: {len(scores)} observations, {min(scores):.3f}–{max(scores):.3f} points, "
            f"{scores.count(100)} ceilings, {dict(sorted(grades.items()))}."
        )
    general = [
        score for method, samples in observations.items() if method != "bank profitability" for score, _ in samples
    ]
    if len(general) != 6 or len(set(general)) < 4:
        raise SystemExit(
            "Expected six observed operating-company profitability grades and at least four distinct scores."
        )


if __name__ == "__main__":
    main()
