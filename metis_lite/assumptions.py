"""Valuation assumption bounds, scenario ordering and validation."""

from __future__ import annotations

from typing import Any

SCENARIOS = ("lower", "base", "upper")
DCF_ASSUMPTIONS = {
    "revenue_growth": (-30, 60), "operating_margin": (-50, 80), "tax_rate": (0, 50),
    "reinvestment_rate": (0, 100), "discount_rate": (4, 20), "terminal_growth": (-2, 4),
}  # fmt: skip
BANK_ASSUMPTIONS = {"return_on_equity": (-20, 40), "cost_of_equity": (5, 20), "long_term_growth": (-3, 5)}
YEARS = 10  # forecast years
STEADY = 5  # years at the assumed growth before it fades to the long-run rate
# Assumptions where a higher number lowers the model value; the lower scenario takes their highest value.
HIGHER_IS_WORSE = {"tax_rate", "reinvestment_rate", "discount_rate", "cost_of_equity"}
# Rates that are not a view on the business: one value in all three scenarios, varied in the sensitivity table.
HELD = {"discount_rate", "terminal_growth", "cost_of_equity"}


def check_assumptions(assumptions: list[dict[str, Any]], bank: bool) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Keep assumptions that are complete and inside their bounds; return problems found."""
    allowed = BANK_ASSUMPTIONS if bank else DCF_ASSUMPTIONS
    found = {a["name"]: a for a in assumptions if a.get("name") in allowed}
    problems = [f"missing assumption: {n}" for n in allowed if n not in found]
    for name, a in found.items():  # "lower" always means the less favourable case, whatever order was given
        vals = [a.get(s) for s in SCENARIOS]
        if all(isinstance(v, int | float) for v in vals):
            lo, mid, hi = sorted(vals)  # type: ignore[type-var]
            worst, best = (hi, lo) if name in HIGHER_IS_WORSE else (lo, hi)
            if name in HELD:  # a rate, not a view on the business: the base value in every scenario
                worst = best = mid
            found[name] = {**a, "lower": worst, "base": mid, "upper": best}
    g = found.get("long_term_growth")
    if bank and g and all(isinstance(g.get(s), int | float) for s in SCENARIOS):
        lo, mid, hi = sorted(g[s] for s in SCENARIOS)
        pick = {"base": mid}
        for s, favourable in (("lower", False), ("upper", True)):  # each scenario with its own return and cost
            roe, coe = (found.get(n, {}).get(s) for n in ("return_on_equity", "cost_of_equity"))
            growth_helps = isinstance(roe, int | float) and isinstance(coe, int | float) and roe * (1 + coe / 200) > coe
            pick[s] = hi if growth_helps == favourable else lo  # growth destroys value when return < cost
        found["long_term_growth"] = {**g, **pick}
    for name, a in found.items():
        lo, hi = allowed[name]
        for s in SCENARIOS:
            v = a.get(s)
            if not isinstance(v, int | float) or not lo <= v <= hi:
                problems.append(f"{name} {s} value {v} is outside {lo} to {hi}")
    return found, problems
