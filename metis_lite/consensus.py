"""Dated FMP estimates aligned to Lite's fiscal calendar. Estimates are external judgments."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any

from . import market, verify
from .figures import trailing

LABEL = "Analyst consensus from FMP, not verified by Metis"


def read(run: Path, ticker: str, ends: list[dt.date], fiscal_revenue: float | None) -> dict[str, Any]:
    from .pipeline import _read

    dates = [d.isoformat() for d in ends[:2]]
    observation = dt.datetime.now(dt.UTC).date().isoformat()
    path = run / "consensus.json"
    old = _read(path, {})
    if old.get("periods") == dates and old.get("rows") and not old.get("error"):
        if not market.api_key():
            return {
                **old,
                "cache_note": "No new consensus was fetched because FMP_API_KEY is absent. The table uses the saved snapshot.",
            }
        return old
    result: dict[str, Any] = {"label": LABEL, "retrieved": observation, "periods": dates, "rows": []}
    try:
        if not market.api_key():
            result["error"] = "No analyst consensus was fetched because FMP_API_KEY is absent."
        elif not dates:
            result["error"] = "No consensus period could be aligned to a verified fiscal calendar."
        else:
            symbol = ticker.upper().replace(".", "-")
            data = market._get("analyst-estimates", symbol=symbol, period="annual", page="0", limit="10")
            prior = fiscal_revenue
            for end in ends[:2]:
                matches = [
                    r
                    for r in data
                    if r.get("symbol") == symbol and abs((dt.date.fromisoformat(r["date"]) - end).days) <= 7
                ]
                row: dict[str, Any] = {"fiscal_end": end.isoformat()}
                if len(matches) == 1:
                    r = matches[0]
                    row["provider_end"] = r["date"]
                    for metric, field, count in (
                        ("revenue", "revenueAvg", "numAnalystsRevenue"),
                        ("eps", "epsAvg", "numAnalystsEps"),
                        ("ebit", "ebitAvg", None),
                    ):
                        n = r.get(field)
                        if isinstance(n, int | float) and math.isfinite(n) and (not count or r.get(count, 1) > 0):
                            row[metric] = n
                    if prior and prior > 0 and "revenue" in row:
                        row["revenue_growth_pct"] = round(100 * (row["revenue"] / prior - 1), 2)
                    if row.get("revenue") and "ebit" in row:
                        row["ebit_margin_pct"] = round(100 * row["ebit"] / row["revenue"], 2)
                prior = row.get("revenue")
                result["rows"].append(row)
    except Exception as exc:
        result["error"] = f"No analyst consensus was fetched ({type(exc).__name__})."
    verify.write_json(path, result)
    return result


def base_comparison(
    figs: list[dict[str, Any]], val: dict[str, Any], periods: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """EPS bridge holds the verified non-operating expense and common-income adjustment fixed."""
    end = val["measurement_date"]

    def amount(metric: str) -> float | None:
        t = trailing(figs, metric)
        if t and t["period_end"] == end:
            return float(t["value"])
        return next(
            (
                float(f["value"])
                for f in figs
                if f["metric"] == metric and f["period_type"] == "fiscal_year" and f["period_end"] == end
            ),
            None,
        )

    shares = val["shares"]["value"]
    a = val["assumptions"]
    op, pre, net, common = (amount(k) for k in ("operating_income", "pretax_income", "net_income", "common_income"))
    out = []
    for p in (x for x in periods if x["scenario"] == "base"):
        v = p["values"]
        row: dict[str, Any] = {"fiscal_end": p["end"], "revenue": v.get("revenue")}
        if "common_equity" in v and "equity_growth" in v and v["equity_growth"] != -100:
            opening = v["common_equity"] / (1 + v["equity_growth"] / 100)
            row["eps"] = (opening + v["common_equity"]) / 2 * v["return_on_equity"] / 100 / shares
            row["eps_basis"] = (
                "Forecast return on average common equity, divided by the verified diluted share count held fixed."
            )
        elif "revenue" in v and None not in (op, pre, net, common):
            assert op is not None and pre is not None and net is not None and common is not None
            income = (v["revenue"] * v["operating_margin"] / 100 - (op - pre)) * (1 - a["tax_rate"]["base"] / 100)
            row["eps"] = (income - (net - common)) / shares
            row["eps_basis"] = (
                "Illustrative EPS holds the starting period's non-operating expense, deduction from net income to common earnings, and diluted shares constant."
            )
        elif (
            "revenue" in v
            and op is not None
            and (eps := amount("diluted_eps")) is not None
            and val["shares"]["period_end"] == end
        ):
            # Project the change in operating earnings on the filed diluted EPS base; no ADR or currency conversion.
            change = v["revenue"] * v["operating_margin"] / 100 - op
            row["eps"] = eps + change * (1 - a["tax_rate"]["base"] / 100) / shares
            row["eps_basis"] = (
                "Illustrative EPS adds the after-tax change in operating profit to starting diluted EPS on a constant share count. Other earnings components are held fixed. Consensus EPS may use adjustments."
            )
        else:
            row["eps_basis"] = (
                "The cash-flow model does not establish common earnings per share with the available filing inputs."
            )
        out.append(row)
        if len(out) == 2:
            break
    return out
