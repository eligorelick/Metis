"""Replay the six development scorecards from saved SEC inputs without writing to a run."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from metis_lite import scorecard, scorecard_evidence, scorecard_inputs, structured, verify, xbrl_facts

DEVELOPMENT = ("COST", "EXPE", "JPM", "NVDA", "O", "TSM")


def replay_inputs(run: Path, sec_cache: Path | None = None) -> tuple[dict, list, list, dict]:
    company = json.loads((run / "company.json").read_bytes())
    sources = verify.load_sources(run)
    rows = json.loads((run / "figures.json").read_bytes()) + scorecard_inputs.saved_inputs(run, sources)
    if sec_cache:
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{company['cik']:010d}.json"
        raw = json.loads((sec_cache / hashlib.sha256(url.encode()).hexdigest()[:32]).read_bytes())
        for namespace in raw["facts"].values():
            for fact in namespace.values():
                for unit, values in fact["units"].items():
                    fact["units"][unit] = [
                        value for value in values if value.get("accn") not in company.get("excluded_accessions", [])
                    ]
        data = xbrl_facts.extract(raw, company["as_of"], company["reporting_currency"])
        extra = [*data["rows"], *data["scorecard_revisions"]]
        have = {(r["metric"], r["period_end"]) for r in rows}
        revisions = {r["row_id"] for r in data["scorecard_revisions"]}
        excerpt = structured.render(company["name"], data, company["as_of"])
        rows += [
            r
            for r in scorecard_inputs.typed_rows(extra, set(excerpt.splitlines()))
            if (r["metric"], r["period_end"]) not in have
            or r["id"] in revisions
            or r["definition"] in scorecard_inputs.CAPITAL_TAGS
        ]
    calcs = json.loads((run / "calcs.json").read_bytes())
    return company, rows, calcs, sources


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("--sec-cache", type=Path, help="Replay the current feature extractor from cached SEC facts.")
    parser.add_argument(
        "--research-inventory", type=Path, help="Audit the complete saved COST and JPM research sources."
    )
    args = parser.parse_args()
    if args.research_inventory:
        for ticker in ("COST", "JPM"):
            run = args.research_inventory / ticker
            company = json.loads((run / "company.json").read_bytes())
            sources = verify.load_sources(run)
            inventory = scorecard_evidence.checklist(company, sources)
            print(f"{ticker} full checklist as of {company['as_of']}, {len(sources)} saved sources")
            for slot, state in inventory.items():
                print(
                    f"  {slot}: {len(state['candidates'])} open candidates, {len(state['searches'])} searched sources"
                )
                print("    gaps: " + (", ".join(state["inventory_gaps"]) or "none"))
                for candidate in state["candidates"]:
                    refs = [f"{s['source']}:{s['line']}" for s in candidate["sightings"]]
                    print(f"    {candidate['rule']} {candidate['id']} at " + ", ".join(refs))
    for ticker in DEVELOPMENT:
        run = args.runs / ticker
        company, rows, calcs, sources = replay_inputs(run, args.sec_cache)
        result = scorecard.build(company, rows, calcs, sources=sources)
        print(ticker, result["as_of"], result["route"], result["business"]["observed_weight"])
        for entry in result["factors"][:5]:
            detail = f"{entry['value']:.3f} -> {entry['score']:.3f}" if entry["score"] is not None else entry["reason"]
            print(f"  {entry['id']}: {detail}")


if __name__ == "__main__":
    main()
