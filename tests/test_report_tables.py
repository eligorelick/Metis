"""Tables in the written report: which rows, headings and amounts survive the code checks and the repair round."""

from __future__ import annotations

import json
from typing import Any

import pytest

from metis_lite import narrative_checks, report, verify, writer, writer_review

SUPPORTED = {"verdict": "supported"}


def evidence(**claims: str) -> dict[str, Any]:
    """Bind one filing claim per keyword, each stating exactly its own passage."""
    rows = [{"id": cid, "text": text, "passage": text, "source": "filing"} for cid, text in claims.items()]
    return writer.evidence(rows, [], {"filing": {"kind": "sec", "content": "\n".join(claims.values())}})


def cell(text: str, *cites: str) -> dict[str, Any]:
    return {"text": text, "cites": list(cites)}


def draft(title: str, columns: list[str], *rows: list[dict[str, Any]]) -> dict[str, Any]:
    table = {"title": title, "columns": columns, "rows": [{"cells": row} for row in rows]}
    return {"sections": [{"key": "business", "paragraphs": [], "meaning": {"sentences": []}, "tables": [table]}]}


def tables(report: dict[str, Any]) -> list[dict[str, Any]]:
    return report["sections"][0]["tables"]


@pytest.mark.parametrize(
    ("filed", "shown"),
    [
        (("$1,412 million", "$1,455 million"), ["$1.412 billion", "$1.455 billion"]),
        (("$812 million", "$1,055 million"), ["$812 million", "$1.055 billion"]),
        (("$81,412 thousand", "$90,118 thousand"), ["$81.412 million", "$90.118 million"]),
    ],
)
def test_a_table_by_year_survives_the_restyling_of_its_amounts(filed: tuple[str, str], shown: list[str]) -> None:
    ev = evidence(w=f"Widget net sales were {filed[0]} in 2024 and {filed[1]} in 2025.")
    made = draft(
        "Net sales by product",
        ["Product", "2024", "2025"],
        [cell("Widget net sales", "w"), *(cell(a, "w") for a in filed)],
    )
    clean, dropped = writer.check_report(made, ev)
    assert dropped == []
    assert [c["text"] for c in tables(clean)[0]["rows"][0]["cells"][1:]] == shown


@pytest.mark.parametrize(
    ("filed", "written", "passes"),
    [
        ("$4,500 million", "$4.5 billion", True),
        ("$4.5 billion", "$4,500 million", True),
        ("$13,000,000,000", "$13 billion", True),
        ("\u20ac3,430 million", "\u20ac3.43 billion", True),
        ("$4,500 million", "$4.6 billion", False),
        ("$4,500 million", "\u20ac4.5 billion", False),
        ("$4,500 million", "4.5%", False),
        ("$4,512 million", "$4.5 billion", False),
        ("$4,500 thousand", "$4.5 billion", False),
        ("C$4,500 million", "$4.5 billion", False),
        ("A$4,500 million", "$4.5 billion", False),
        ("HK$4,500 million", "$4.5 billion", False),
        ("NT$4,500 million", "$4.5 billion", False),
        ("$4,500 million", "C$4.5 billion", False),
        ("NT$4,500 million", "NT$4.5 billion", True),
        ("US$4,500 million", "$4.5 billion", True),
        *((f"{other} $4,500 million", "$4.5 billion", False) for other in ("CAD", "MXN", "C", "Canadian", "HK")),
        ("$4,500 million (Canadian dollars)", "$4.5 billion", False),
        ("a $4,500 million", "a $4.5 billion", True),
        ("C$4.5 billion", "$4.5 billion", False),
        ("EUR 4,500 million", "$4.5 billion", False),
        ("RMB4,500 million", "$4,500 million", False),
        ("$4.5 billion", "EUR 4.5 billion", False),
        ("$4.5 billion", "CAD 4.5 billion", False),
        ("C$4,500 million", "CAD 4.5 billion", True),
        ("EUR 4,500 million", "EUR 4.5 billion", True),
        ("EUR 4,500 million", "€4.5 billion", True),
        ("USD 4,500 million", "$4.5 billion", True),
        ("CAD $4.5 billion", "$4.5 billion", False),
        ("HK$4,500 million", "$4,500 million", False),
        ("\u20ac4.5 billion", "$4.5 billion", False),
        ("US$4.5 billion", "$4.5 billion", True),
        ("4.5 billion of notes, or $4.5 billion", "$4.5 billion", True),
    ],
)
def test_an_amount_may_be_restated_in_another_scale_but_not_changed(filed: str, written: str, passes: bool) -> None:
    ev = evidence(a=f"Backlog was {filed} at year end.")
    assert (narrative_checks.check_sentence(cell(f"Backlog was {written} at year end.", "a"), ev) == "") is passes


@pytest.mark.parametrize(
    ("filed", "written"),
    [
        ("-$4,500 million", "$4.5 billion"),
        ("$4,500 million", "-$4.5 billion"),
        ("\u2212$4,500 million", "$4.5 billion"),
        ("($4,500 million)", "$4.5 billion"),
        ("minus $4,500 million", "$4.5 billion"),
        ("negative $4,500 million", "$4.5 billion"),
    ],
)
def test_an_amount_restated_in_another_scale_keeps_its_sign(filed: str, written: str) -> None:
    ev = evidence(a=f"Operating income was {filed} in the year.")
    assert narrative_checks.check_sentence(cell(f"Operating income was {written} in the year.", "a"), ev)


@pytest.mark.parametrize(
    ("filed", "written", "passes"),
    [
        ("$81,412 thousand", "$81,412 million", False),
        ("$81,412 thousand", "$81,412", False),
        ("$81,412 thousand", "81,412 million dollars", False),
        ("$12.5 million", "$12.50 billion", False),
        ("$12.50 million", "$12.5 billion", False),
        ("340 thousand units", "340 million units", False),
        ("$4.5 billion", "4.5%", False),
        ("$81,412 thousand", "$81,412 thousand", True),
        ("$81,412 thousand", "$81.412 million", True),
        ("$10 million to $12 million", "$10 to $12 million", True),
        ("$4.5 billion, up 4.5%", "4.5%", True),
        ("$81,412", "$81,412 million", True),  # a table prints its scale above the row; the checker binds it
    ],
)
def test_digits_that_match_only_at_another_scale_are_refused(filed: str, written: str, passes: bool) -> None:
    ev = evidence(a=f"Backlog was {filed} at year end.")
    for text in (written, f"Backlog was {written} at year end."):  # a table cell, then a sentence
        assert (narrative_checks.check_sentence(cell(text, "a"), ev) == "") is passes


def test_a_typed_figure_is_still_copied_as_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    """A figure with a typed sign and period has one permitted wording, which a cited passage cannot widen."""
    monkeypatch.setattr(narrative_checks, "_displays", lambda item: ["-$4,500 million"])
    ev = evidence(a="Operating income was $4,500 million in the year.")
    assert narrative_checks.check_sentence(cell("Operating income was $4.5 billion in the year.", "a"), ev)


def test_a_product_name_with_a_digit_may_head_a_table_but_a_measure_may_not() -> None:
    ev = evidence(g="GLP-1 medicine sales were $812 million in 2025, up 47%, and M365 seats were 340 in 2025. We cut "
                    "5000 US jobs, stores rose to 3400, and level 35% of sales came from Level 3 customers.",
                  h="Net sales of $812M, up 47 PERCENT. Vehicle Deliveries 340. Deliveries 340 in the year.")  # fmt: skip
    row = [cell("Medicine sales", "g", "h"), cell("$812 million", "g")]
    assert tables(writer.check_report(draft("GLP-1 medicine sales", ["Measure", "2025"], row), ev)[0])
    seats = [cell("Seats", "g"), cell("340", "g")]
    assert tables(writer.check_report(draft("Cloud seats", ["Measure", "M365"], seats), ev)[0])
    assert tables(writer.check_report(draft("Level 3 customers", ["Measure", "2025"], row), ev)[0])
    for title in ("Sales grew 47%", "Sales of $812 million", "340 deliveries", "GLP-2 medicine sales", "Up 47", "To 340",
                  "Cut 5000 US jobs", "Level 35 customers", "Net sales of $812M", "Sales up 47 PERCENT",
                  "Deliveries 340"):  # fmt: skip
        clean, dropped = writer.check_report(draft(title, ["Measure", "2025"], row), ev)
        assert tables(clean) == [] and dropped[0]["reason"] == "table a number in a table heading"


def test_a_refused_heading_is_repaired_instead_of_the_cells_under_it() -> None:
    ev = evidence(g="Medicine sales were $812 million in 2025, up 47%.")
    made = draft("Sales grew 47%", ["Measure", "2025"], [cell("Medicine sales", "g"), cell("$812 million", "g")])
    clean, dropped = writer.check_report(made, ev, review={"verdicts": {}})
    targets = writer.repair_targets(made, clean, ev, {"verdicts": {}}, dropped)
    (target,) = [t for t in targets if t["path"][:1] == ["tables"]]
    assert target["original"] == "Sales grew 47%" and "number in a table heading" in target["reason"]
    for answer in (
        {"heading": "", "sentences": [cell("Medicine sales")]},
        {"heading": "Medicine sales", "sentences": []},
    ):
        patched, _ = writer.apply_repairs(made, clean, targets, {target["id"]: answer})
        assert tables(patched)[0]["title"] == "Medicine sales"
        assert tables(writer.check_report(patched, ev)[0])


RESULTS = "Next results release"
RELEASE = "The company released its fourth quarter 2025 results on February 5, 2026."


@pytest.mark.parametrize("earlier", [cell("February 5, 2026", "r"), cell(writer.MISSING)])
def test_the_required_results_row_stays_without_an_announced_date(earlier: dict[str, Any]) -> None:
    ev = evidence(r=RELEASE, m="The annual meeting is on May 20, 2026.")
    made = draft(
        "Dated events", ["Event", "Date", "Same quarter a year earlier"],
        [cell(RESULTS, *earlier["cites"]), cell(writer.MISSING), earlier],
        [cell("Annual meeting", "m"), cell("May 20, 2026", "m"), cell(writer.MISSING)],
    )  # fmt: skip
    first, _ = writer.check_report(made, ev)
    # The instructions dictate this label. It claims nothing, so nobody is asked to judge it.
    jobs = writer.bound_review_jobs(first, ev, {}, "digest", "rules")
    assert not [job for job in jobs if f'cell (table "Dated events", row "{RESULTS}", column "Event")' in job["block"]]
    review = {"verdicts": {job["unit"]: SUPPORTED for job in jobs}}
    clean, dropped = writer.check_report(made, ev, review=review)
    assert [row["cells"][0]["text"] for row in tables(clean)[0]["rows"]] == [RESULTS, "Annual meeting"]
    assert dropped == []


def test_a_fixed_row_label_keeps_no_citation_that_does_not_exist() -> None:
    ev = evidence(r="Example Co released results on October 29, 2026.")
    made = draft("Dated events", ["Event", "Date"], [cell(RESULTS, "zz99"), cell("October 29, 2026", "r")])
    clean, _ = writer.check_report(made, ev)
    assert tables(clean)[0]["rows"][0]["cells"][0]["cites"] == ["r"]


def test_a_refused_row_label_is_repaired_and_its_supported_cells_are_left_alone(tmp_path, monkeypatch) -> None:
    company = {"name": "Fixture Co", "ticker": "FIX", "as_of": "2026-11-26"}
    passage = "The notes of $812 million mature on May 20, 2027."
    claim = {"id": "n", "agent": "risks", "text": passage, "passage": passage, "source": "filing"}
    made = draft("Dated events", ["Event", "Date", "Amount"],
                 [cell("Notes redemption", "n"), cell("May 20, 2027", "n"), cell("$812 million", "n")])  # fmt: skip
    verify.write_json(tmp_path / "writer.json", made)
    asked: list[dict[str, Any]] = []

    def request(_run: Any, targets: list[dict[str, Any]], *_args: Any) -> dict[str, Any]:
        asked.extend(t for t in targets if t["path"][:1] == ["tables"])
        return {t["id"]: {"heading": "", "sentences": [cell("Notes maturity", "n")]} for t in asked}

    def judge(
        _run: Any, jobs: list[dict[str, str]], _rules: str, _header: str, cache: dict[str, Any], *_a: Any, tag: str
    ):
        for job in jobs:
            refused = job["block"].splitlines()[1].endswith(': "Notes redemption"')
            cache[job["key"]] = {"verdict": "unsupported", "reason": "The notes mature."} if refused else SUPPORTED

    monkeypatch.setattr(writer, "request_repairs", request)
    monkeypatch.setattr(verify, "judge", judge)
    source = {"filing": {"kind": "sec", "content": passage}}
    assert writer_review.review(tmp_path, company, [claim], [], {}, source, [], lambda _: None, lambda _: None)
    assert [(t["path"][-1], t["original"]["text"]) for t in asked] == [(0, "Notes redemption")]
    assert "The notes mature." in asked[0]["reason"]
    review = json.loads((tmp_path / "writer_review.json").read_bytes())
    clean, _ = writer.check_report(review["repaired_draft"], writer.evidence([claim], [], source), review=review)
    (row,) = tables(clean)[0]["rows"]
    assert [c["text"] for c in row["cells"]] == ["Notes maturity", "May 20, 2027", "$812 million"]


@pytest.mark.parametrize(
    ("amounts", "title", "column"),
    [
        (("$14.781 billion", "$6.175 million"), "Revenue by region", "2025"),
        (("$14,781", "$6,175"), "Revenue by region (US dollars in millions)", "2025 (in millions)"),
        (("$14.781 billion", "$6,175"), "Revenue by region (US dollars in millions)", "2025 (in millions)"),
        (("$14,781", "not disclosed"), "Revenue by region (US dollars in millions)", "2025 (in millions)"),
        (("$14,781 to $15,000", "$6,175"), "Revenue by region (US dollars in millions)", "2025 (in millions)"),
    ],
)
def test_a_heading_in_millions_goes_when_the_amounts_name_their_own_scale(amounts, title, column) -> None:
    """Eli Lilly's sales by region stood under "in millions" as $14.781 billion."""
    rows = [
        {"cells": [cell(region), cell(amount, "w")]} for region, amount in zip(("U.S.", "Europe"), amounts, strict=True)
    ]
    table = {
        "title": "Revenue by region (US dollars in millions)",
        "columns": ["Region", "2025 (in millions)"],
        "rows": rows,
    }
    page = report._narrative_table(table)
    assert f"<h3>{title}</h3>" in page and f">{column}</th>" in page
    # A share beside the amounts names its own unit, but not theirs.
    shares = {**table, "columns": [*table["columns"], "Share"]}
    shares["rows"] = [{"cells": [*row["cells"], cell("12%", "w")]} for row in rows]
    assert f"<h3>{title}</h3>" in report._narrative_table(shares)


@pytest.mark.parametrize("note", ["(in millions, as of June 30, 2026)", "(in millions, constant currency)"])
def test_a_note_that_says_more_than_the_scale_stays(note) -> None:
    rows = [{"cells": [cell("Debt"), cell("$14.781 billion", "w")]}]
    page = report._narrative_table({"title": f"Debt {note}", "columns": ["Line", f"Amount {note}"], "rows": rows})
    assert page.count(note) == 2


def test_the_first_column_follows_the_amounts_beside_it() -> None:
    def table(name: str, amount: str) -> str:
        rows = [{"cells": [cell(name), cell(amount, "w")]}]
        return report._narrative_table({"title": "Sales (in millions)", "columns": ["(in millions)", "2025"], "rows": rows})  # fmt: skip

    assert "in millions" not in table("U.S.", "$14.781 billion")
    assert table("U.S.", "$14,781").count("(in millions)") == 2
    assert table("$14,781", "12%").count("(in millions)") == 2  # the only sign of what the first amount means


@pytest.mark.parametrize("note", ["(in millions of US dollars)", "(dollars in millions, except per share)"])
def test_a_longer_note_on_the_scale_goes_too(note) -> None:
    rows = [{"cells": [cell("U.S."), cell("$14.781 billion", "w")]}]
    page = report._narrative_table({"title": f"Revenue {note}", "columns": ["Region", "2025"], "rows": rows})
    assert "<h3>Revenue</h3>" in page
