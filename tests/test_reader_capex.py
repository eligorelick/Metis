"""Offline statement-reader votes on filed cash-flow rows."""

from pathlib import Path

import pytest

from metis_lite import financial_factors, reader, reader_provider, reader_statements, run_settings

CAPEX = "capital_expenditures"
DISPOSALS = "asset_disposal_proceeds"
MARTEN_ROWS = ("Revenue equipment additions", "Buildings and land, office equipment and other additions")
MARTEN_SALES = tuple(
    f"Proceeds from {asset} dispositions"
    for asset in (
        "revenue equipment",
        "buildings and land, office equipment and other",
    )
)
# SEC source accessions for the reader-inventory excerpts in tests/fixtures.
FILINGS = {
    "mrtn-20260930": (799167, "0001437749-26-035386", "2026-11-06", "thousands"),
    "mrtn-20251231": (799167, "0001437749-26-005971", "2026-02-27", "thousands"),
    "mrtn-20231231": (799167, "0001437749-24-005794", "2024-02-28", "thousands"),
    "cost-20260830": (909832, "0000909832-26-000093", "2026-10-07", "millions"),
    "chrw-20201231": (1043277, "0001043277-21-000009", "2021-02-19", "thousands"),
    "nke-20260531": (320187, "0000320187-26-000088", "2026-07-15", "millions"),
    "boot-20260328": (1610250, "0001104659-26-061346", "2026-05-14", "thousands"),
}


def review(filing, start, end, votes, *, tagged=False, supplement="", replacement=None):
    cik, accession, filed, scale = FILINGS[filing]
    path = Path(__file__).parent / "fixtures" / f"reader-capex-{filing}.txt"
    content = path.read_text(encoding="utf-8") + supplement
    if replacement:
        content = content.replace(*replacement)
    kind = "fiscal_year" if end[5:] in {"12-31", "08-30", "05-31"} or filing.startswith("boot") else "year_to_date"
    metrics = {m for role in votes for m in role}
    requests = [reader_statements._request({"cik": cik}, m, "USD", kind, start, end) for m in sorted(metrics)]
    packet = dict(source_id="filing", requests=requests, sections=reader_statements.sections(content, False))
    batch = reader_provider._Batch(packet, run_settings.reader_default())
    responses = {q["id"]: [] for q in requests}
    src = dict(accession=accession, filed=filed, cik=cik, content=content)
    for role, selections in zip(reader_provider.ROLES, votes, strict=True):
        rows = []
        for q in requests:
            for quote, value in selections.get(q["metric"], ()) or [("", "")]:
                rows.append(
                    dict(
                        request_id=q["id"],
                        status="located" if quote else "missing",
                        start=start,
                        end=end,
                        quote=quote,
                        value=str(value),
                        scale=scale if quote else "",
                    )
                )
        parsed = batch.answers(role, {"answers": rows}, None)
        for row, proof in parsed:
            responses[row["request_id"]].append((row, proof))
    if tagged:
        quote = "Additions to property and equipment"
        line = next(i for i, text in enumerate(content.splitlines()) if text.startswith(quote + " |"))
        fact = dict(
            tag="us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
            cik=cik,
            dimensions={},
            value="6435000000",
            text="6,435",
            scale=6,
            unit="USD",
            start=start,
            end=end,
        )
        src["cell_contexts"] = {f"{line}:3": [fact]}
    decisions, claims = reader._review(packet, src, responses, {})
    return {d["metric"]: d for d in decisions}, {c["metric"]: c for c in claims.values()}


def test_nike_reopens_the_fy2024_purchase_row():
    votes = {CAPEX: [("Additions to property, plant and equipment", -812)]}
    _, claims = review("nke-20260531", "2023-06-01", "2024-05-31", [votes, votes])
    assert claims[CAPEX]["number"] == 812_000_000


def test_cash_flow_admits_two_matching_amounts_without_an_investing_heading():
    old = "Cash provided (used) by investing activities:"
    votes = {CAPEX: [("Additions to property, plant and equipment", -812)]}
    _, claims = review("nke-20260531", "2023-06-01", "2024-05-31", [votes, votes], replacement=(old, ""))
    assert claims[CAPEX]["number"] == 812_000_000


@pytest.mark.parametrize(
    "file_date,end,purchases,disposals,total,proceeds",
    [
        ("20260930", "2026-09-30", (-64655, -1330), (43385, 1634), 65985, 45019),
        ("20260930", "2025-09-30", (-121725, -3337), (89372, 0), 125062, 89372),
        ("20251231", "2025-12-31", (-141631, -2922), (101676, 52), 144553, 101728),
        ("20251231", "2024-12-31", (-227838, -5392), (81057, 84), 233230, 81141),
        ("20251231", "2023-12-31", (-231943, -8614), (68009, 53), 240557, 68062),
        ("20231231", "2022-12-31", (-162556, -14067), (41695, 8), 176623, 41703),
    ],
)
def test_marten_sums_each_purchase_and_tracks_disposals_separately(
    file_date, end, purchases, disposals, total, proceeds
):
    selected = {
        CAPEX: list(zip(MARTEN_ROWS, purchases, strict=True)),
        DISPOSALS: list(zip(MARTEN_SALES, disposals, strict=True)),
    }
    checker = {metric: list(reversed(rows)) for metric, rows in selected.items()}
    decisions, claims = review("mrtn-" + file_date, end[:4] + "-01-01", end, [selected, checker])
    assert claims[CAPEX]["number"] == total * 1000
    assert claims[DISPOSALS]["number"] == proceeds * 1000
    proof = claims[CAPEX]["reader_evidence"]
    assert all(label in proof["formula"] for label in MARTEN_ROWS)
    assert len(proof["reader"]["locators"]) == len(MARTEN_ROWS)
    assert decisions[CAPEX]["status"] == "accepted"


def test_costco_single_purchase_row_can_use_its_inline_tag_when_one_reader_abstains():
    decisions, claims = review(
        "cost-20260830",
        "2025-09-01",
        "2026-08-30",
        [
            {CAPEX: [("Additions to property and equipment", -6435)]},
            {CAPEX: []},
        ],
        tagged=True,
    )
    assert claims[CAPEX]["number"] == 6_435_000_000
    assert decisions[CAPEX]["status"] == "accepted"


def test_ch_robinson_adds_fixed_asset_purchases_and_capitalized_software():
    votes = {
        CAPEX: [("Purchases of property and equipment", -23133), ("Purchases and development of software", -30876)]
    }
    _, claims = review("chrw-20201231", "2020-01-01", "2020-12-31", [votes, votes])
    assert claims[CAPEX]["number"] == 54_009_000


@pytest.mark.parametrize(
    "filing,start,end,metric,base,extra,number,replacement",
    [
        # BOOT 10-K, 0001104659-26-061346, investing rows 1319–1320.
        ("boot-20260328", "2023-04-02", "2024-03-30", CAPEX, ("Purchases of property and equipment", -118782),
         "Purchases of intangible assets", 118_782_000, None),
        # MRTN 10-Q, 0001437749-26-035386, investing rows 201–203, comparative column.
        ("mrtn-20260930", "2025-01-01", "2025-09-30", DISPOSALS, (MARTEN_SALES[0], 89372),
         MARTEN_SALES[1], 89_372_000, None),
        # CHRW 10-K, 0001043277-21-000009, software purchases. Substitute printed 0 for the regression.
        ("chrw-20201231", "2020-01-01", "2020-12-31", CAPEX, ("Purchases of property and equipment", -23133),
         "Purchases and development of software", 23_133_000, ("(30,876)", "0")),
    ],
    ids=["BOOT", "MRTN", "CHRW"],
)  # fmt: skip
def test_verified_zero_with_one_vote_does_not_withhold_total(
    filing, start, end, metric, base, extra, number, replacement
):
    votes = [{metric: [base, (extra, 0)]}, {metric: [base]}]
    _, claims = review(filing, start, end, votes, replacement=replacement)
    assert claims[metric]["number"] == number
    assert extra not in claims[metric]["definition"]


def test_a_dash_in_other_boot_column_cannot_discard_nonzero_purchases():
    metric = CAPEX
    base = ("Purchases of property and equipment", -178561)
    votes = [{metric: [base, ("Purchases of intangible assets", 0)]}, {metric: [base]}]
    _, claims = review("boot-20260328", "2025-03-30", "2026-03-28", votes)
    assert metric not in claims


def test_marten_factor_uses_gross_purchases_without_deducting_disposals():
    votes = {
        "operating_cash_flow": [("Net cash provided by operating activities", 93488)],
        CAPEX: list(zip(MARTEN_ROWS, [-141631, -2922], strict=True)),
        DISPOSALS: list(zip(MARTEN_SALES, [101676, 52], strict=True)),
    }
    _, claims = review("mrtn-20251231", "2025-01-01", "2025-12-31", [votes, votes])
    rows = [{**row, "value": row["number"]} for row in claims.values()]
    facts = financial_factors.Facts({"cik": 799167, "as_of": "2026-11-26"}, rows, ["2025-12-31"], {})
    assert facts.cash(["2025-12-31"]) == -51_065_000


def test_uses_a_single_reported_net_purchase_row():
    old = "Additions to property and equipment"
    label = old + ", net of disposals"
    votes = {CAPEX: [(label, -6435)]}
    _, claims = review("cost-20260830", "2025-09-01", "2026-08-30", [votes, votes], replacement=(old, label))
    assert claims[CAPEX]["number"] == 6_435_000_000


@pytest.mark.parametrize("other_vote", [[], [(MARTEN_ROWS[1], -3337)]])
def test_marten_withholds_total_if_a_nonzero_component_is_unconfirmed(other_vote):
    first = {CAPEX: [(MARTEN_ROWS[0], -64655), (MARTEN_ROWS[1], -1330)]}
    second = {CAPEX: [(MARTEN_ROWS[0], -64655), *other_vote]}
    decisions, claims = review("mrtn-20260930", "2026-01-01", "2026-09-30", [first, second])
    assert CAPEX not in claims
    assert MARTEN_ROWS[1] in decisions[CAPEX]["reason"]
    sources = reader.ReaderSources({}, [], list(decisions.values()))
    baseline = dict(metric=CAPEX, period_type="year_to_date", period_end="2026-09-30")
    assert reader.primary_rows([baseline], sources) == []


def test_separate_intangibles_do_not_inflate_productive_asset_purchases():
    # 0001193125-24-099840, 2022 investing cash flows, NT$ millions.
    rows = [("Property, plant and equipment", "-1082672.1"), ("Intangible assets", "-6954.3")]
    q = reader_statements._request({"cik": 1046179}, CAPEX, "TWD", "fiscal_year", "2022-01-01", "2022-12-31")
    content = "In millions\nProperty, plant and equipment | (1,082,672.1)\nIntangible assets | (6,954.3)"
    src = dict(accession="0001193125-24-099840", filed="2024-04-18", cik=1046179, content=content)
    packet = dict(source_id="filing", requests=[q], sections=[content])
    batch = reader_provider._Batch(packet, run_settings.reader_default())
    votes = [
        dict(
            request_id=q["id"], status="located", start=q["start"], end=q["end"], quote=label, value=v, scale="millions"
        )
        for label, v in rows
    ]
    answers = [answer for role in reader_provider.ROLES for answer in batch.answers(role, {"answers": votes}, None)]
    _, claims = reader._review(packet, src, {q["id"]: answers}, {})
    assert claims[q["id"]]["number"] == 1_082_672_100_000
    assert len(claims[q["id"]]["reader_evidence"]["reader"]["locators"]) == 1
