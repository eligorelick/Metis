"""A claim changes state only because of its own evidence, and no lost answer is recorded as a judgment."""

import json

import pytest
from test_pipeline import make_run

from metis_lite import agents, pipeline, scorecard_evidence, verify
from metis_lite import research as repairs

COMPANY = dict(name="Example", ticker="EXM", cik=1, as_of="2026-11-17")
PUFF = "The firm is admired by customers everywhere and its cheerful staff always say the brand feels warm and bright and friendly to families across every region"
FACT = "The regulator ordered the firm to stop selling its largest product in March and said that the ban will stay until a safety review ends"


def research(run, name, *rows):
    """Save one research agent's claims, given as (id, statement, source, passage)."""
    claims = [dict(id=i, question="G07.02", text=t, source=s, passage=p) for i, t, s, p in rows]
    (run / f"agents/{name}.json").write_text(json.dumps(dict(claims=claims, notes="")), encoding="utf-8")


def page(run, name, text, **meta):
    """Save one web page and its record."""
    (run / f"sources/web/{name}.txt").write_text(text, encoding="utf-8")
    record = dict(id=f"sources/web/{name}.txt", kind="web", url=f"https://news.example/{name}", host="news.example")
    (run / f"sources/web/{name}.json").write_text(json.dumps(record | {"title": "News"} | meta), encoding="utf-8")
    return record["id"]


def check_research(run, monkeypatch, *, repair=None, reject=(), silent=()):
    """Run step 3 with a checker that rejects or skips the given claims, and a repair agent that returns one answer."""
    log = []

    def stage(run_dir, stage_, name, **k):
        """Answer a checker batch or a repair request."""
        ids = [line[1:-1] for line in k["prompt"].splitlines() if line.startswith("[") and line.endswith("]")]
        rows = [
            dict(id=i, verdict="unsupported" if i in reject else "supported", reason="r")
            for i in ids
            if i not in silent
        ]
        output = (repair or dict(claims=[], withdrawn=[])) if stage_ == "research" else dict(verdicts=rows)
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=output, tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    items = pipeline._check_research(run, COMPANY, {}, log.append, None)
    if items is None:
        items = json.loads((run / "claims.json").read_text(encoding="utf-8"))
    return {i["id"]: i for i in items}, "\n".join(log)


def statuses(result):
    """Only the state of each claim."""
    return {key: item["status"] for key, item in result[0].items()}


# Repairs
@pytest.mark.parametrize("name", ["c1", "business.c1"])
def test_a_repair_cannot_change_a_claim_it_was_not_asked_about(tmp_path, monkeypatch, name):
    run = make_run(tmp_path)
    withdrawn = check_research(run, monkeypatch, repair=dict(claims=[], withdrawn=[name, "c2"]))
    assert statuses(withdrawn)["business.c1"] == "kept"


def test_a_repair_cannot_reword_a_claim_it_was_not_asked_about(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    fix = dict(id="c1", question="G01.03", text="The company sells gadgets.", source="s", passage="p", context="")
    items, _ = check_research(run, monkeypatch, repair=dict(claims=[fix], withdrawn=[]))
    assert items["business.c1"]["text"] == "The company sells widgets to retailers."


@pytest.mark.parametrize("name", ["c2", "business.c2"])
def test_an_asked_claim_can_be_repaired_or_withdrawn_with_either_id(tmp_path, monkeypatch, name):
    run = make_run(tmp_path / "withdrawn")
    items, _ = check_research(run, monkeypatch, repair=dict(claims=[], withdrawn=[name]))
    assert "withdrawn" in items["business.c2"]["reason"]
    run = make_run(tmp_path / "repaired")
    text = "The company sells widgets to retailers in North America"
    fix = dict(id=name, question="G01.03", text=text, source="sources/sec/10-K_item-8.txt", passage=text, context="")
    assert statuses(check_research(run, monkeypatch, repair=dict(claims=[fix], withdrawn=[])))["business.c2"] == "kept"


def test_a_reused_id_gets_its_own_number_and_its_own_check(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    text, source = "The company sells widgets to retailers in North America", "sources/sec/10-K_item-8.txt"
    research(run, "business", ("c1", text, source, text), ("c1", "Made up.", source, "The company sells gadgets"),
             ("c1", "The company sells widgets.", source, text))  # fmt: skip
    items, _ = check_research(run, monkeypatch, repair=dict(claims=[], withdrawn=["c1~2"]))
    assert {i: x["status"] for i, x in items.items()} == {
        "business.c1": "kept", "business.c1~2": "dropped", "business.c1~3": "kept"}  # fmt: skip
    assert "withdrawn" in items["business.c1~2"]["reason"]  # the repair reached the claim it was asked about


def test_a_source_that_was_not_saved_goes_back_to_its_agent_once(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    text = "The company sells widgets to retailers in North America"
    research(run, "business", ("c1", text, "https://lost.example/page", text))
    fix = dict(id="c1", question="G01.03", text=text, source="sources/sec/10-K_item-8.txt", passage=text, context="")
    assert statuses(check_research(run, monkeypatch, repair=dict(claims=[fix], withdrawn=[]))) == {
        "business.c1": "kept"
    }


# The quotation allowance of a web page
def test_a_rejected_quotation_frees_its_words_for_a_waiting_claim(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    source = page(run, "abc", f"{PUFF}. {FACT}.")
    research(run, "business", ("c1", PUFF, source, PUFF), ("c2", FACT, source, FACT))
    state = statuses(check_research(run, monkeypatch, reject=("business.c1",)))
    assert state == {"business.c1": "dropped", "business.c2": "kept"}


@pytest.mark.parametrize("layout", ["one-agent", "two-agents", "two-addresses"])
def test_kept_quotations_from_one_page_never_exceed_forty_words(tmp_path, monkeypatch, layout):
    run = make_run(tmp_path)
    text = f"{PUFF}. {FACT}."
    source = other = page(run, "abc", text, sha256="same")
    if layout == "two-addresses":
        other = page(run, "xyz", text, sha256="same")
    first, second = ("c1", PUFF, source, PUFF), ("c2", FACT, other, FACT)
    if layout == "two-agents":
        research(run, "business", first)
        research(run, "risks", second)
    else:
        research(run, "business", first, second)
    assert sorted(statuses(check_research(run, monkeypatch)).values()) == ["dropped", "kept"]


def test_freed_words_are_offered_once_and_never_beyond_the_limit(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    third = "Analysts at the trade body counted nine hundred stores that closed in the spring because the product was gone and customers went elsewhere for it"
    source = page(run, "abc", f"{PUFF}. {FACT}. {third}.")
    research(run, "business", *((f"c{n}", t, source, t) for n, t in enumerate((PUFF, FACT, third), 1)))
    state = statuses(check_research(run, monkeypatch, reject=("business.c1",)))
    assert state == {"business.c1": "dropped", "business.c2": "kept", "business.c3": "dropped"}


# Verdicts
def test_two_different_answers_for_one_claim_never_keep_it(tmp_path, monkeypatch):
    run = make_run(tmp_path)

    def stage(run_dir, stage_, name, **k):
        """Answer every item twice: first a rejection, then an approval."""
        ids = [line[1:-1] for line in k["prompt"].splitlines() if line.startswith("[business.")]
        rows = [dict(id=i, verdict=v, reason="r") for v in ("unsupported", "supported") for i in ids]
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=dict(verdicts=rows), tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    items, _ = verify.verify(run, "Example", lambda _: None)
    assert {i["id"]: i["status"] for i in items}["business.c1"] == "dropped"


def test_claims_waiting_for_a_verdict_are_not_counted_as_dropped(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    items, log = check_research(run, monkeypatch, silent=("business.c1",))
    assert items["business.c1"]["status"] == "passage ok"
    assert "1 kept, 2 dropped, 1 waiting for a verdict" in log


# Headings shown to the checker
def test_the_checker_sees_the_headings_above_every_copy_of_a_repeated_row():
    text = "Three Months Ended | 2026 | 2025\nNet sales | 410 | 395\n" + "Other text.\n" * 70
    text += "Nine Months Ended | 2026 | 2025\nNet sales | 410 | 395\n"
    near = verify.context_for("Net sales | 410 | 395", text)
    assert "Three Months Ended" in near and "Nine Months Ended" in near and "again" in near
    assert "again" not in verify.context_for("Net sales | 410 | 395", text.replace("| 410 | 395\n", "| 411 | 395\n", 1))


def test_a_repair_reaches_a_claim_whose_own_id_begins_with_the_agents_name(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    text, source = "The company sells widgets to retailers in North America", "sources/sec/10-K_item-8.txt"
    research(run, "business", ("business.c1", "Made up.", source, "The company sells gadgets"))
    fix = dict(id="business.c1", question="G01.03", text=text, source=source, passage=text, context="")
    state = statuses(check_research(run, monkeypatch, repair=dict(claims=[fix], withdrawn=[])))
    assert state == {"business.business.c1": "kept"}


def test_a_second_repair_round_leaves_the_claims_of_the_first_alone(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    text, source = "The company sells widgets to retailers in North America", "sources/sec/10-K_item-8.txt"
    fix = dict(id="c2", question="G01.03", text=text, source=source, passage=text, context="")
    answers = iter([dict(claims=[fix], withdrawn=[]), dict(claims=[], withdrawn=["c2", "c3"])])

    def done(_run, _stage, name, **_options):
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=next(answers), tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", done)
    for name in ("c2", "c3"):
        asked = dict(id=f"business.{name}", text="x", source=source, passage="p", reason="r", question="q")
        repairs.repair(run, COMPANY, "business", [asked], lambda _: None)
    items = {i["id"]: i for i in verify.collect(run)}
    assert items["business.c2"].get("repaired") and not items["business.c2"].get("withdrawn")
    assert items["business.c3"]["withdrawn"]


def test_a_saved_repair_changes_only_the_claims_it_lists_as_asked(tmp_path):
    run = make_run(tmp_path)  # repairs saved by earlier versions can hold answers about other claims
    saved = dict(asked=["c2"], claims=[dict(id="c1", text="The company sells gadgets.")], withdrawn=["c2", "c3"])
    (run / "agents/repairs").mkdir(parents=True, exist_ok=True)
    (run / "agents/repairs/business.json").write_text(json.dumps(saved))
    items = {i["id"]: i for i in verify.collect(run)}
    assert not items["business.c1"].get("repaired") and not items["business.c3"].get("withdrawn")
    assert items["business.c2"]["withdrawn"]


def test_freed_words_let_in_a_finding_that_cannot_be_graded_only_as_research(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    source = page(run, "abc", f"{PUFF}. {FACT}.")  # no publication date, so no grade can rest on it
    research(run, "business", ("c1", PUFF, source, PUFF))
    path = run / "agents/business.json"
    finding = dict(
        id="s1", question="scorecard.delivery.adverse", text=FACT, source=source, passage=FACT, score_event="x"
    )
    path.write_text(json.dumps(json.loads(path.read_text()) | {"scorecard_findings": [finding]}))
    items, _ = check_research(run, monkeypatch, reject=("business.c1",))
    assert items["business.s1"]["status"] == "kept" and not items["business.s1"]["question"]
    assert items["business.s1"]["label_reason"] == scorecard_evidence.INELIGIBLE


LABEL = "scorecard.delivery.adverse"


@pytest.mark.parametrize(
    ("answer", "verdict", "text", "label"),
    [
        ("fixed", "supported", PUFF, LABEL),
        ("fixed", "statement only", PUFF, ""),
        ("fixed", "unsupported", FACT, ""),
        ("lost", "supported", FACT, ""),
        ("withdrawn", "supported", FACT, ""),
    ],
)
def test_a_refused_label_goes_back_once_and_the_true_statement_is_never_lost(
    tmp_path, monkeypatch, answer, verdict, text, label
):
    """A payment to an insider left the grades because one refused label had no second try.

    An answer from another passage once replaced the news that CVS would cover Eli Lilly's drug again.
    """
    run, asked = make_run(tmp_path), []
    source = page(run, "abc", f"{PUFF}. {FACT}.", published="2026-01-05")
    finding = dict(id="s1", question=LABEL, text=FACT, source=source, passage=FACT, score_event="x")
    path = run / "agents/business.json"
    path.write_text(json.dumps(dict(claims=[], scorecard_findings=[finding])))
    part = " ".join(PUFF.split()[:9])  # both passages fit the page's allowance
    fix = dict(id="s1", question=LABEL, text=PUFF, source=source, passage=part, context="")
    fix |= dict(passage="Words that the page does not have") if answer == "lost" else {}
    output = dict(claims=[], withdrawn=["s1"]) if answer == "withdrawn" else dict(claims=[fix], withdrawn=[])

    def stage(run_dir, stage_, name, **k):
        """Refuse the label of the first statement, and judge the repaired one as the case says."""
        if stage_ == "research":
            asked.append(k["prompt"])
            return agents.RunResult(name, "m", True, 1.0, 0.1, output=output, tokens={"output_tokens": 5})
        said = verdict if f"Statement: {PUFF}" in k["prompt"] else "statement only"
        ids = [line[1:-1] for line in k["prompt"].splitlines() if line.startswith("[") and line.endswith("]")]
        rows = dict(verdicts=[dict(id=name, verdict="supported" if name.endswith("~first") else said,
                                   reason="It never names the insider.") for name in ids])  # fmt: skip
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=rows, tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    for _ in range(2):  # a second pass over the saved answers changes nothing and asks nothing
        items = pipeline._check_research(run, COMPANY, {}, lambda _: None, None)
        assert {item["status"] for item in items} == {"kept"}
        assert {item["text"]: item["question"] for item in items} == {FACT: "", text: label}
        assert len({item["id"] for item in items}) == len(items) == (2 if text == PUFF else 1)
    (prompt,) = asked
    assert LABEL in prompt and "It never names the insider." in prompt


def test_the_repaired_finding_goes_before_its_first_statement(tmp_path):
    """An accepted grade finding of the Eli Lilly run lost its words to the statement that it had replaced."""
    run = make_run(tmp_path)
    source = page(run, "abc", f"{PUFF}. {FACT}.", published="2026-01-05")
    finding = dict(id="s1", question=LABEL, text=FACT, source=source, passage=FACT, score_event="x")
    (run / "agents/business.json").write_text(json.dumps(dict(claims=[], scorecard_findings=[finding])))
    fix = finding | dict(text=PUFF, passage=PUFF)
    (run / "agents/repairs").mkdir()
    saved = dict(asked=["s1"], true_statements=["s1"], claims=[fix], withdrawn=[])
    (run / "agents/repairs/business.json").write_text(json.dumps(saved))
    research(run, "leadership", ("c1", FACT, source, FACT))
    items, sources = verify.collect(run), verify.load_sources(run)
    assert [item["id"] for item in items] == ["business.s1", "business.s1~first", "leadership.c1"]
    verify.code_check(items[:2], sources, run)
    states = {item["id"]: (item["status"], item["question"], item.get("label_refused", "")) for item in items[:2]}
    assert states == {"business.s1": ("passage ok", LABEL, ""), "business.s1~first": ("dropped", "", LABEL)}


def test_the_words_left_on_a_page_do_not_reopen_a_verdict(tmp_path):
    run = make_run(tmp_path)
    source = page(run, "abc", f"{PUFF}. {FACT}.")
    claim, sources = dict(id="c", text=FACT, source=source, passage=FACT), verify.load_sources(run)
    assert verify._key(claim, sources, "X") == verify._key(claim | {"words_left": 12}, sources, "X")


def test_a_filing_of_another_company_never_becomes_research_on_this_one(tmp_path):
    claim = dict(id="s", question=LABEL, source="rival", status="passage ok")
    sources = {"rival": dict(id="rival", kind="sec", form="10-K", rival="RIV", content="x")}
    scorecard_evidence.bind_claims([claim], COMPANY, sources, {})
    assert claim["status"] == "dropped" and claim["reason"] == scorecard_evidence.INELIGIBLE


@pytest.mark.parametrize(
    ("filed", "excluded", "status", "label"),
    [
        ("2026-01-05", (), "passage ok", LABEL),
        ("", (), "passage ok", ""),
        ("2999-01-05", (), "dropped", LABEL),
        ("2026-01-05", ("0000000001-26-000009",), "dropped", LABEL),
    ],
)
def test_an_opened_filing_of_the_company_counts_by_its_filing_date(tmp_path, filed, excluded, status, label):
    """The 8-K in which Eli Lilly said that it missed its own forecast had no date, so the finding was dropped."""
    run = make_run(tmp_path)
    folder = f"https://www.sec.gov/Archives/edgar/data/{COMPANY['cik']}/000000000126000009"
    source = page(run, "abc", FACT, kind="sec", url=f"{folder}/ex99.htm")
    if filed:
        (run / "sources/sec_dates.json").write_text(json.dumps({"000000000126000009": filed}))
    claim = dict(id="s", question=LABEL, source=source, status="passage ok", passage=FACT, text=FACT)
    company = COMPANY | {"excluded_accessions": excluded}
    sources = verify.load_sources(run)
    scorecard_evidence.bind_claims([claim], company, sources, {})
    assert (claim["status"], claim["question"]) == (status, label)
    # Such a filing can end a matter, and what it reports is carried into later reports like any other filing's.
    if filed:
        finding = scorecard_evidence._open_finding(claim, sources[source], "delivery", [])
        assert scorecard_evidence.eligible_filing(finding, company) == (status == "passage ok")


def test_the_claim_that_names_a_rival_has_the_first_call_on_a_pages_words(tmp_path, monkeypatch):
    """Novo Nordisk left the table of Eli Lilly's rivals because a remark about forecasts came first."""
    run = make_run(tmp_path)
    source = page(run, "abc", f"{PUFF}. {FACT}.")
    research(run, "business", ("c1", PUFF, source, PUFF))
    research(run, "peers", ("R1", FACT, source, FACT))
    (run / "rivals.json").write_text(json.dumps([{"name": "Rival", "named": [{"claim": "peers.R1"}]}]))
    items, _ = check_research(run, monkeypatch)
    assert items["peers.R1"]["status"] == "kept"
    assert items["business.c1"]["reason"] == verify.OVER_LIMIT


def test_a_verdict_that_came_in_the_second_pass_is_final(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    source, own = page(run, "abc", f"{PUFF}. {FACT}."), "sources/sec/10-K_item-8.txt"
    text = "The company sells widgets to retailers in North America"
    research(run, "business", ("c1", PUFF, source, PUFF), ("c2", FACT, source, FACT), ("c3", text, own, text))
    calls = []

    def stage(run_dir, stage_, name, **k):
        ids = [line[1:-1] for line in k["prompt"].splitlines() if line.startswith("[") and line.endswith("]")]
        calls.append(ids)
        rows = [dict(id=i, verdict="unsupported" if i.endswith("c1") else "supported", reason="r")
                for i in ids if i != "business.c3" or len(calls) > 2]  # fmt: skip
        return agents.RunResult(name, "m", True, 1.0, 0.1, output=dict(verdicts=rows), tokens={"output_tokens": 5})

    monkeypatch.setattr(agents, "run_stage", stage)
    items, _ = verify.verify(run, "Example", lambda _: None)
    late = next(i for i in items if i["id"] == "business.c3")
    assert late["status"] == "kept" and "reason" not in late
    calls.clear()
    verify.verify(run, "Example", lambda _: None)
    assert not calls  # the saved verdict is found again


# The lines above a passage
def test_only_copies_of_the_whole_passage_count_as_the_same_text():
    row = "Net sales by region for the three months ended September 30, 2026: "
    passage = row + "North America 410, Europe 200, Asia 100."
    other = row + "Prior-year amounts were restated for the disposal."
    shown = verify.context_for(passage, f"Heading One\n{passage}\n" + "filler\n" * 80 + f"Heading Two\n{other}\n")
    assert "Heading One" in shown and "Heading Two" not in shown and "appears again" not in shown


@pytest.mark.parametrize("copies", [4, 6])
def test_the_checker_is_told_when_further_copies_are_left_out(copies):
    table = "Heading {} Months Ended | 2026 | 2025\nNet sales | 410 | 395\n" + "Other text.\n" * 70
    shown = verify.context_for("Net sales | 410 | 395", "".join(table.format(n) for n in range(copies)))
    assert "Heading 3" in shown and ("more copies" in shown) == (copies > 4)


SEGMENTS = """(In millions)
Year Ended December 31, | 2023 | 2024 | 2025
Upstream
Net sales | $ 62,202 | $ 80,096 | $ 90,757
Operating expenses | 38,000 | 41,000 | 45,000
Operating income | 24,202 | 39,096 | 45,757
Mills
Net sales | 31,000 | 32,000 | 33,000
Operating expenses | 30,000 | 31,000 | 31,500
Operating income | 1,000 | 1,000 | 1,500
Total operating income | 25,202 | 40,096 | 47,257
"""


def test_the_checker_sees_the_segment_name_that_stands_on_its_own_line():
    near = verify.context_for("Operating income | 1,000 | 1,000 | 1,500", SEGMENTS)
    assert "Mills" in near.splitlines() and "Upstream" not in near
    assert "Upstream" in verify.context_for("Operating income | 24,202 | 39,096 | 45,757", SEGMENTS).splitlines()


def test_a_total_row_is_not_shown_under_the_last_segment():
    assert "Mills" not in verify.context_for("Total operating income | 25,202 | 40,096 | 47,257", SEGMENTS)


def test_a_quote_of_a_heading_and_its_row_keeps_its_years_and_units():
    near = verify.context_for("Mills\nNet sales | 31,000 | 32,000 | 33,000", SEGMENTS)
    assert "(In millions)" in near and "2023 | 2024 | 2025" in near


def test_units_stated_once_for_all_notes_are_shown():
    said = "All amounts in the Notes to Consolidated Financial Statements are in millions except per share amounts."
    table = [said, *["Inventories | 1,000 | 1,100"] * 80, "Year | 2024 | 2025", "Net sales | 31,000 | 32,000"]
    assert "are in millions" in verify.context_for("Net sales | 31,000 | 32,000", "\n".join(table))


def test_a_row_of_invisible_characters_is_no_heading():
    assert not verify.heading_row("\u200b | \u200b | \u200b")


def test_words_freed_by_a_second_rejection_let_the_next_quotation_in(tmp_path, monkeypatch):
    quotes = {
        f"business.c{n}": " ".join(f"{word}{n}" for word in ["word"] * size) for n, size in enumerate((25, 30, 17))
    }
    items = [dict(id=key, status="passage ok", source="web/a.txt", passage=text) for key, text in quotes.items()]
    sources = {"web/a.txt": dict(id="web/a.txt", kind="web", url="https://news.example/a")}

    def check(run_dir, rows, *args, **kwargs):
        """Reject the two longer quotations and accept the short one."""
        for row in (row for row in rows if row["status"] == "passage ok"):
            row.update(status="kept" if row["id"].endswith("2") else "dropped", reason="checker")
        return []

    monkeypatch.setattr(verify, "load_sources", lambda run_dir: sources)
    monkeypatch.setattr(verify, "collect", lambda *_: items)
    monkeypatch.setattr(verify, "code_check", lambda rows, src, run_dir: verify.allow_quotations(rows, src))
    monkeypatch.setattr(verify, "run_checker", check)
    kept, _ = verify.verify(tmp_path, "Example")
    assert [row["status"] for row in kept] == ["dropped", "dropped", "kept"]
