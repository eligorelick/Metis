"""What a report says beside a grade or a value that rests on incomplete or unusual evidence."""

import ast
import importlib
import string
from pathlib import Path

import pytest
from test_price_checks import evidence, model

from metis_lite import report, report_presentation, scenario_drivers, scenario_model, scorecard
from metis_lite.assumptions import LONG_RUN


def business(*scores):
    """A grade over equally weighted parts, where None is a part without evidence."""
    return scorecard._summary([dict(weight=10, score=score, confidence="Standard") for score in scores])


def test_a_letter_with_missing_parts_says_how_far_they_could_move_it():
    full, thin = business(80, 80, 80, 0), business(80, 80, 80, None)
    assert (full["letter"], thin["letter"]) == ("C", "A")  # losing the weak part raised the letter
    assert "letter would be C" in scorecard.letter_range(thin) and "full points A" in scorecard.letter_range(thin)
    assert scorecard.letter_range(full) == ""


def test_missing_parts_that_could_not_change_the_letter_are_not_mentioned():
    assert scorecard.letter_range(business(*[95] * 19, None)) == ""
    assert scorecard.letter_range(business(None, None)) == ""


def test_a_withheld_business_grade_has_no_letter_range():
    withheld = {**business(80, 80, None, None), "letter": None, "status": "withheld"}
    assert withheld["score"] and scorecard.letter_range(withheld) == ""


@pytest.mark.parametrize(
    ("close", "bear", "said"),
    [
        (98, 80, "A price 5% higher would give C."),
        (90, 80, ""),
        (192, 80, ""),
        (103, 80, "A price 5% lower would give B."),
        (100, 97, "A price 5% lower would give A. A price 5% higher would give C."),
    ],
    ids=["below-base", "in-the-middle", "far-above", "above-base", "narrow-range"],
)
def test_a_valuation_letter_says_when_a_small_price_move_would_change_it(close, bear, said):
    assert scorecard.letter_near(dict(price=dict(price=close), bear=bear, per_share=100, bull=130)) == said


@pytest.mark.parametrize(("tax", "shown"), [(2.0, True), (20.9, True), (21.0, False), (24.0, False)])
def test_a_tax_rate_below_the_federal_rate_is_tested_at_the_federal_rate(tax, shown):
    val = model()
    for case in val["scenarios"].values():
        case["drivers"]["tax_rate"] = tax
    row = val["scenarios"]["base"]
    row["per_share"] = scenario_model.case_price(val, "base")
    ev = evidence()
    page = report_presentation.case_block(val, ev)
    assert ("calc:taxed_base" in ev) == shown and page.count("U.S. federal rate of 21%") == shown  # once, base only
    if shown:
        a = row["drivers"]
        fair = scenario_drivers.competitive_capital(a["operating_margin"], 21, a["discount_rate"])
        rules = {"tax_rate": 21, LONG_RUN: min(a[LONG_RUN], fair)}  # new capital still earns at least its cost
        assert ev["calc:taxed_base"]["value"] == pytest.approx(scenario_model.case_price(val, "base", **rules))
        assert ev["calc:taxed_base"]["value"] < row["per_share"]
    assert "calc:competitive_base" in ev  # the other check still appears


@pytest.mark.parametrize("bought", [True, False])
@pytest.mark.parametrize("graded", [True, False])
def test_a_forecast_of_bought_growth_says_so_beside_visible_values(bought, graded):
    valuation = dict(schema_version="m7", scenarios={"base": {}}, method="discounted cash flow to the firm")
    letter = dict(status="graded" if graded else "unavailable", bought_growth=bought)
    run = dict(company=dict(as_of="2026-12-02"), valuation=valuation,
               scorecard=dict(status="calculated", factors=[], market=dict(valuation=letter)))  # fmt: skip
    assert any("acquired sales" in line for line in report._report_limits(run)) == (bought and graded)


@pytest.mark.parametrize(("lowest", "graded"), [(-6.0, True), (-6.0, False), (2.0, True)])
def test_a_forecast_of_falling_sales_says_that_sold_businesses_count(lowest, graded):
    valuation = dict(schema_version="m7", scenarios={"base": {}}, method="discounted cash flow to the firm",
                     assumptions=dict(revenue_growth=dict(lower=lowest)))  # fmt: skip
    run = dict(company=dict(as_of="2026-12-02"), valuation=valuation,
               scorecard=dict(status="calculated", factors=[], market=dict(valuation=dict(status="graded" if graded else "unavailable"))))  # fmt: skip
    assert any("If it sold a business" in line for line in report._report_limits(run)) == (lowest < 0 and graded)


@pytest.mark.parametrize(
    ("method", "letter", "shown"),
    [("discounted cash flow to the firm", "graded", True), ("discounted cash flow to the firm", "unavailable", False),
     ("residual income on opening common equity", "graded", False)],
)  # fmt: skip
def test_the_limits_give_the_measured_record_of_the_cases_beside_visible_values(method, letter, shown):
    run = dict(company=dict(as_of="2026-12-02"), valuation=dict(schema_version="m7", scenarios={"base": {}}, method=method),
               scorecard=dict(status="calculated", factors=[], market=dict(valuation=dict(status=letter))))  # fmt: skip
    record = [line for line in report._report_limits(run) if "44%, 40% and 37%" in line]
    assert bool(record) == shown and all("not the value per share" in line for line in record)
    assert all("outside" in line and "more than half" in line for line in record)


@pytest.mark.parametrize("valuation", [{}, dict(schema_version="m4", scenarios={}, research_only="A utility.")])
def test_a_report_without_values_does_not_warn_that_its_values_are_too_high(valuation):
    run = dict(company=dict(as_of="2026-12-02"), valuation=valuation,
               scorecard=dict(status="calculated", factors=[], market=dict(valuation=dict(
                   status="unavailable", unavailable=["No values."], bought_growth=True))))  # fmt: skip
    limits = report._report_limits(run)
    assert not any("acquired sales" in line for line in limits) and "No values." not in limits
    assert not any("Scenario values" in line for line in limits)
    run["scorecard"]["market"]["valuation"] = {}  # an older scorecard without a valuation letter
    assert not any("acquired sales" in line for line in report._report_limits(run))


def _message(node):
    """The text of a constant or formatted message, with a sample date in place of each value."""
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "2025-12-31" for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def test_every_reason_the_code_gives_for_a_blank_grade_reaches_the_reader():
    """A rule that withholds a grade must not be reported as missing information."""
    generic = report_presentation._plain_reason(["No reader wording exists for this."], grade=False)
    limits = report_presentation._LABELS["method_limits"].values()
    reasons = [scenario_model.OUT_OF_ORDER, scenario_model.UNPAID_SPENDING, *limits]
    for module in Path(scorecard.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            named = isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("Unavailable", "MarketError")
            reasons += [text for text in map(_message, node.args[:1]) if text] if named else []
    assert len(reasons) > 40
    assert [r for r in reasons if report_presentation._plain_reason([r], grade=False) == generic] == []
    for limit in limits:  # a method limit is shown as written, in the valuation and beside its grade
        assert report_presentation._plain_reason([limit]) == limit


def test_a_missing_outer_case_is_listed_beside_visible_values():
    why = "Bear case unavailable. The operating margin leaves no positive terminal cash flow."
    run = dict(company=dict(as_of="2026-12-02"), scorecard=dict(market=dict(valuation=dict(status="graded"))),
               valuation=dict(schema_version="m4", scenarios={"base": {}}, case_problems=dict(lower=why)))  # fmt: skip
    assert report._report_limits(run).count(why) == 1
    run["scorecard"]["market"]["valuation"] = dict(status="unavailable", unavailable=["No rate.", why])
    assert report._report_limits(run).count(why) == 1


def test_every_saved_message_is_filled_with_the_names_it_uses():
    """The type checker sees a wrong name in an f-string, but not in a message kept in a data file."""
    checked = []
    for path in sorted(Path(report.__file__).parent.glob("*.py")):
        names = vars(importlib.import_module(f"metis_lite.{path.stem}")) if path.stem != "__main__" else {}
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "format"):
                continue
            if not isinstance(call.func.value, ast.Subscript) or any(k.arg is None for k in call.keywords):
                continue
            try:
                template = eval(ast.unparse(call.func.value), dict(names))
            except NameError:  # the key is known only when the code runs
                continue
            fields = [name for _, name, _, _ in string.Formatter().parse(template) if name is not None]
            given = {str(n) for n in range(len(call.args))} | {k.arg for k in call.keywords}
            assert set(fields) <= given, f"{path.name}:{call.lineno}"
            checked.append(template)
    assert len(checked) >= 20
