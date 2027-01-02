"""Depreciation, the change in operating capital and profit before tax, worked out from filed statements that add up."""

from __future__ import annotations

import json

import pytest

from metis_lite import binding, reader_statements, structured, verify, xbrl_facts
from metis_lite.text import html_to_text

COMPANY = {"cik": 1, "as_of": "2026-03-01"}
ACCESSION = "0000000001-26-000001"
RECEIVABLES, INVENTORIES, PAYABLES = (
    f"IncreaseDecreaseIn{name}" for name in ("AccountsReceivable", "Inventories", "AccountsPayable")
)
DEPRECIATION, CAPITAL, PRETAX = "depreciation_amortization", "working_capital_investment", "pretax_income"
LEASE, COMMISSION = "OperatingLeaseRightOfUseAssetAmortizationExpense", "CapitalizedContractCostAmortization"


@pytest.fixture(autouse=True)
def sec_contact(monkeypatch):
    """The saved SEC files are read through the client, which asks for a contact even when it stays offline."""
    monkeypatch.setenv("EDGAR_CONTACT", "Example Tester tester@example.com")


def cash_cell(label, tag, value, year=2025, *, months=12, member=""):
    """Print one tagged amount as a statement does: money paid out stands in brackets."""
    tag = tag if ":" in tag else f"us-gaap:{tag}"
    context = f"y{year}" + (f"m{months}" if months != 12 else "") + member
    fact = f'<nonFraction name="{tag}" contextRef="{context}" unitRef="usd" scale="6" decimals="-6">{abs(value)}</nonFraction>'
    return f"<tr><td>{label}</td><td>{'(' + fact + ')' if value < 0 else fact}</td></tr>"


def filed(folder, body, *, form="10-K", months=12):
    """Run a saved inline statement through extraction, filing validation and citation binding."""
    contexts = "".join(
        f'<context id="y{n}{f"m{m}" if m != 12 else ""}{member}"><entity><identifier>1</identifier>'
        + (f'<segment><explicitMember dimension="x:Axis">x:{member}</explicitMember></segment>' if member else "")
        + f"</entity><startDate>{n}-01-01</startDate><endDate>{n}-{'12-31' if m == 12 else '09-30'}</endDate></context>"
        for n in (2025, 2024, 2023) for m in (12, 9) for member in ("", "Related")
    )  # fmt: skip
    source = dict(id="sources/sec/annual.txt", kind="sec", form=form, accession=ACCESSION, period="2025-12-31",
                  url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/annual.htm", filed="2026-02-12")  # fmt: skip
    sales = cash_cell("Sales", "Revenues", 15629) + (
        cash_cell("Sales", "Revenues", 900, months=months) if months != 12 else ""
    )
    xml = f'<html>{contexts}<unit id="usd"><measure>USD</measure></unit><table>{sales}</table>{body}</html>'
    (folder / "sources/sec").mkdir(parents=True)
    (folder / "sources/sec_index.json").write_text(json.dumps([source]), encoding="utf-8")
    (folder / source["id"]).write_text(html_to_text(xml), encoding="utf-8")
    structured.cache_path(folder, source["url"]).write_text(xml, encoding="utf-8")
    structured.cache_path(folder, structured.COMPANY_FACTS.format(1)).write_text('{"cik": 1, "facts": {}}')
    assert structured.download(1, "Example", "2026-03-01", folder, folder)
    items = []
    structured.apply(folder, items, False)
    return items, verify.load_sources(folder)


def cash_statement(folder, above, changes=(), *, heading="Changes in assets and liabilities:", notes="", investing="",
                   short=0, **where):  # fmt: skip
    """File a cash flow statement whose lines add up to its total, unless `short` says by how much they do not."""
    lines = [("Net income", "NetIncomeLoss", 1000), *above, *changes]
    total = sum(line[2] for line in lines if "total" not in line[0].lower()) + short
    where = {"months": 12, **where}

    def printed(rows):
        return "".join(cash_cell(*row[:3], months=where["months"], member=(*row, "")[3]) for row in rows)

    body = f"""<table>{printed(lines[: -len(changes) or None])}<tr><td>{heading}</td></tr>{printed(changes)}
    {printed([("Net cash provided by operating activities", "NetCashProvidedByUsedInOperatingActivities", total)])}
    {investing}
    {printed([("Net cash used in investing activities", "NetCashProvidedByUsedInInvestingActivities", -1243)])}
    </table><table>{notes}</table>"""
    return filed(folder, body, **where)


def amounts(items, sources, metric, period="fiscal_year"):
    """Return the figures, in millions, that the filing proves."""
    rows = [f for f in items if f["metric"] == metric and f["period_type"] == period]
    bound = binding.authorities(rows, sources, COMPANY)
    assert len(bound) == len(rows)
    return [round(a["value"] / 1e6) for a in bound.values()]


def _investing_rows(folder, lines, *, dollars=False):
    from metis_lite import pipeline, same_date_claims

    body = ""
    for label, tag, *values in lines:
        cells = ""
        for year, amount in zip((2025, 2024, 2023), values, strict=False):
            cell = cash_cell(label, tag, amount, year)
            if amount < 0 and tag.startswith("NetCash"):
                cell = cell.replace("<nonFraction ", '<nonFraction sign="-" ')
            cells += cell.partition("</td>")[2].removesuffix("</tr>")
        body += f"<tr><td>{label}</td>{cells}</tr>"
    if dollars:
        body = body.replace('scale="6" decimals="-6"', 'scale="0" decimals="0"')
    items, _ = filed(folder, f"<table>{body}</table>")
    company = dict(COMPANY, reporting_currency="USD")
    same_date_claims.apply_report(folder, folder, company, items)
    sources = verify.load_sources(folder)
    return pipeline._assess_figures(folder, company, items, sources), sources


def test_equipment_payments_net_of_commissioning_sales(tmp_path):
    from metis_lite import financial_history, input_confidence

    # Cheniere FY25 10-K 0000003570-26-000005, consolidated cash flows, millions.
    rows, sources = _investing_rows(
        tmp_path,
        [
            ("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities", 5539, 5394, 8418),
            (
                "Property, plant and equipment, net of proceeds from commissioning sales of LNG of $174 million, "
                "zero and zero, respectively",
                "PaymentsToAcquirePropertyPlantAndEquipment",
                -3078,
                -2238,
                -2121,
            ),
            ("Investments in equity method investments", "PaymentsToAcquireEquityMethodInvestments", -2, -12, -61),
            ("Other, net", "PaymentsForProceedsFromOtherInvestingActivities", 68, -29, -20),
            (
                "Net cash used in investing activities",
                "NetCashProvidedByUsedInInvestingActivities",
                -3012,
                -2279,
                -2202,
            ),
        ],
    )
    # Solve for equipment spending from the investing subtotal and the other two lines.
    spending = {2025: 3012 - 2 + 68, 2024: 2279 - 12 - 29, 2023: 2202 - 61 - 20}
    for figures in (rows, input_confidence.assess(rows, COMPANY, sources=sources)):
        payments = [r for r in figures if r["metric"] == "capital_expenditures"]
        assert not any(r.get("confidence_blocker") for r in payments)
        assert {int(r["period_end"][:4]): r["value"] / 1e6 for r in payments} == spending
        flows = {c.id: c.value for c in financial_history.history(figures, bank=False)}
        assert flows["free_cash_flow_2025-12-31"] == (5539 - spending[2025]) * 1e6
    # A second reading of the same column at gross cost would genuinely disagree.
    current = [r for r in payments if r["period_end"] == "2025-12-31"]
    assert len(current) == 2
    gross = (spending[2025] + 174) * 1e6
    other = next(r for r in current if not r["id"].startswith("sec_data.primary_"))
    other.update(value=gross, number=gross, authority=dict(other["authority"], value=gross))
    checked = input_confidence.assess(current, COMPANY, sources=sources)
    assert all(r.get("confidence_blocker") == input_confidence.CONFLICT for r in checked)


@pytest.mark.parametrize("subtotal, blocked", [(-529_723, True), (-640_277, False)])
def test_equipment_direction_requires_a_reconciled_investing_section(tmp_path, subtotal, blocked):
    from metis_lite import financial_history, input_confidence

    # Medinotec FY24 10-K 0001663577-24-000168 F-6, comparative column. The second case prints
    # the same amount without brackets but the subtotal subtracts it as spending.
    rows, sources = _investing_rows(
        tmp_path,
        [
            ("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities", 14_242, -490_549),
            (
                "Payments to acquire property, plant, and equipment",
                "PaymentsToAcquirePropertyPlantAndEquipment",
                -2255,
                55_277,
            ),
            ("Cash received from note receivable", "ProceedsOfOtherLoansAndLeasesHeldForInvestment", 12_380, -585_000),
            ("Investing cash flow", "NetCashProvidedByUsedInInvestingActivities", 10_125, subtotal),
        ],
        dollars=True,
    )
    for figures in (rows, input_confidence.assess(rows, COMPANY, sources=sources)):
        payments = [r for r in figures if r["metric"] == "capital_expenditures" and r["period_end"] == "2024-12-31"]
        assert [r["value"] for r in payments] == [55_277]
        assert all(bool(r.get("confidence_blocker")) == blocked for r in payments)
        flows = {c.id: c.value for c in financial_history.history(figures, bank=False)}
        assert flows["free_cash_flow_2025-12-31"] == 14_242 - 2255
        assert flows.get("free_cash_flow_2024-12-31") == (None if blocked else -490_549 - 55_277)

    # The same figure can also be read without a tag in two annual statements.
    payment = payments[0]
    copies = []
    for accession, day in ((ACCESSION, "2026-02-12"), ("0000000001-25-000001", "2025-02-12")):
        authority = dict(payment["authority"], accession=accession, filed=day)
        primary = dict(payment, id="sec_data.primary_" + accession, authority=authority)
        reader = dict(primary, id="reader:" + accession, reader_verification=True)
        reader.pop("is_inflow", None)
        reader["authority"] = dict(authority, basis="capital_expenditures")
        copies.extend((primary, reader))
    for order in (copies, copies[::-1]):
        checked = input_confidence.assess(order, COMPANY)
        assert all(bool(r.get("confidence_blocker")) == blocked for r in checked)


def test_reconciled_inflow_preserves_an_equal_purchase_on_another_line(tmp_path):
    from metis_lite import financial_history

    rows, _ = _investing_rows(
        tmp_path,
        [
            ("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities", 100, 100),
            ("Equipment", "PaymentsToAcquirePropertyPlantAndEquipment", -8, 10),
            ("Software", "PaymentsToAcquireSoftware", -6, -10),
            ("Other investments", "PaymentsToAcquireInvestments", -3, -3),
            ("Investing cash flow", "NetCashProvidedByUsedInInvestingActivities", -17, -3),
        ],
    )
    flows = {c.id: c.value for c in financial_history.history(rows, bank=False)}
    assert flows["free_cash_flow_2024-12-31"] == (100 - 10) * 1e6
    assert flows["free_cash_flow_2025-12-31"] == (100 - 8 - 6) * 1e6


@pytest.mark.parametrize("property_cost", [6, 8])
def test_issuer_equipment_tags_keep_equal_purchases_separate(tmp_path, property_cost):
    from metis_lite import financial_history, input_confidence

    prefix = "abc:PaymentsToAcquirePropertyPlantAndEquipmentFor"
    rows, sources = _investing_rows(
        tmp_path,
        [
            ("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities", 100, 100),
            ("Manufacturing equipment", prefix + "Manufacturing", -8, 10),
            ("Real estate", prefix + "RealEstate", -property_cost, -10),
            ("Software", "PaymentsToAcquireSoftware", -4, -4),
            ("Other investments", "PaymentsToAcquireInvestments", -3, -3),
            ("Investing cash flow", "NetCashProvidedByUsedInInvestingActivities", -15 - property_cost, -7),
        ],
    )
    for figures in (rows, input_confidence.assess(rows, COMPANY, sources=sources)):
        flows = {c.id: c.value for c in financial_history.history(figures, bank=False)}
        # The 2024 inflow offsets the property purchase in investing cash, but only purchases reduce free cash flow.
        assert flows["free_cash_flow_2024-12-31"] == (100 - 10 - 4) * 1e6
        assert flows["free_cash_flow_2025-12-31"] == (100 - 8 - property_cost - 4) * 1e6
        blocked = [r for r in figures if r.get("confidence_blocker") and r["metric"] == "capital_expenditures"]
        assert len(blocked) == 1 and "Manufacturing equipment" in blocked[0]["context"]


def _payment_rows(folder, label, tag, amount):
    from metis_lite import pipeline, same_date_claims

    cell = cash_cell(label, tag, amount).replace("<nonFraction ", '<nonFraction sign="-" ')
    operating = cash_cell("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities", 14_242)
    receipt = cash_cell("Cash received from note receivable", "ProceedsFromNotesReceivable", 12_380)
    investing = cash_cell("Investing cash flow", "NetCashProvidedByUsedInInvestingActivities", 10_125)
    purchase = tag == "PaymentsToAcquirePropertyPlantAndEquipment"
    lines = operating + (cell if purchase else "") + receipt + investing + ("" if purchase else cell)
    body = "<table>" + lines.replace('scale="6" decimals="-6"', 'scale="0" decimals="0"') + "</table>"
    items, _ = filed(folder, body)
    company = dict(COMPANY, reporting_currency="USD")
    same_date_claims.apply_report(folder, folder, company, items)
    sources = verify.load_sources(folder)
    bound = binding.authorities(items, sources, company)
    rows = pipeline._assess_figures(folder, company, items, sources)
    return rows, bound, sources


@pytest.mark.parametrize(
    "label,tag,metric",
    [
        (
            "Payments to acquire property, plant, and equipment",
            "PaymentsToAcquirePropertyPlantAndEquipment",
            "capital_expenditures",
        ),
        ("Dividends paid", "PaymentsOfDividendsCommonStock", "dividends_paid"),
        ("Repurchases of common stock", "PaymentsForRepurchaseOfCommonStock", "share_repurchases"),
    ],
)
def test_filed_payment_keeps_signed_source_and_one_amount_on_replay(tmp_path, label, tag, metric):
    from metis_lite import financial_history, input_confidence, scenario_drivers, scorecard_inputs

    # FY24 cash flows, 10-K 0001663577-25-000171 p. F-6. Receipt 12,380 less purchase 2,255 = 10,125.
    rows, bound, sources = _payment_rows(tmp_path, label, tag, -(12_380 - 10_125))
    payments = [r for r in rows if r["metric"] == metric]
    assert len(payments) == 2
    assert not any(r.get("confidence_blocker") for r in payments)
    assert all(bound[r["id"]]["value"] == -2255 and r["value"] == 2255 for r in payments)
    assert all(r["sign_convention"] == "magnitude" for r in payments)
    assert scenario_drivers._same_period(payments)["value"] == 2255
    if metric == "capital_expenditures":
        assert [r["value"] for r in scorecard_inputs.with_spending_totals(payments)] == [2255]
        replay = input_confidence.assess([r for r in rows if r["id"] in bound], COMPANY, sources=sources)
        for observations in (rows, replay):
            history = financial_history.history(observations, bank=False)
            assert [c.value for c in history if c.id.startswith("free_cash_flow_")] == [14_242 - 2255]


CHANGES = [("Receivables", RECEIVABLES, 20), ("Inventories", INVENTORIES, -30), ("Accounts payable", PAYABLES, -15)]
PLAIN = [("Depreciation and amortization", "DepreciationAndAmortization", 50)]


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([("Depreciation", "Depreciation", 1237), ("Amortization", "AmortizationOfIntangibleAssets", 110)], [1347]),
        # Nucor's amortization and Microsoft's whole line carry tags that the plain reading does not know.
        ([("Depreciation", "Depreciation", 827), ("Amortization", "AdjustmentForAmortization", 235)], [1062]),
        ([("Depreciation, amortization, and other", "msft:DepreciationAmortizationAndOther", 14460)], [14460]),
        ([("Depreciation, depletion and accretion expense", "aesi:DepreciationDepletionAndAccretionExpense", 165),
          ("Amortization expense of acquired intangible assets", "aesi:AmortizationExpenseOfAcquiredIntangibleAssets", 24)],
         [189]),
        # General Electric's "Depreciation and amortization" leaves out the amortization printed below it.
        ([("Depreciation and amortization", "DepreciationDepletionAndAmortization", 863),
          ("Amortization of intangible assets", "AmortizationOfIntangibleAssets", 357)], [1220]),
        ([("Depreciation", "Depreciation", 90), ("Amortization", "AmortizationOfIntangibleAssets", 10),
          ("Total depreciation and amortization", "DepreciationAndAmortization", 100)], [100]),
        ([("Depreciation and amortization", "DepreciationAndAmortization", 1350)], [1350]),
        ([("Depreciation", "Depreciation", 1237)], [1237]),
        ([("Depreciation and amortization", "Depreciation", 1240)], [1240]),
        # Accretion of a discount is no expense, and a line that also holds impairments is not depreciation alone.
        ([("Depreciation", "Depreciation", 800), ("Other amortization", "AdjustmentForAmortization", -120)], [800]),
        ([("Depreciation and impairment", "x:DepreciationAndImpairmentOfProperty", 700)], []),
        # MasTec tags its amortization line as a cost of sales.
        ([("Depreciation", "Depreciation", 434),
          ("Amortization of intangible assets", "CostOfGoodsAndServicesSoldAmortization", 169)], [603]),
        # Kyndryl prints a lease cost that is called depreciation; it stands apart.
        ([("Depreciation", "Depreciation", 60), ("Depreciation of right-of-use assets", LEASE, 30),
          ("Amortization", "AmortizationOfIntangibleAssets", 10)], [70]),
        ([("Depreciation of property and equipment", "x:WearOfPlant", 60), ("Amortization", "AmortizationOfIntangibleAssets", 10)], [70]),
        ([*PLAIN, ("Unrealized depreciation of investments", "x:UnrealizedDepreciationOfInvestments", 500)], [50]),
    ],
)  # fmt: skip
def test_depreciation_is_every_such_line_of_a_statement_that_adds_up(tmp_path, lines, expected):
    items, sources = cash_statement(tmp_path, lines, CHANGES)
    assert amounts(items, sources, DEPRECIATION) == expected


def test_part_of_depreciation_filed_elsewhere_does_not_replace_the_statement_line(tmp_path):
    """McDonald's files the 447 inside its overhead costs under the tag Métis tries first, beside 2,097 in all."""
    part = cash_cell("Depreciation and amortization", "DepreciationDepletionAndAmortization", 447)
    line = ("Depreciation and amortization", "DepreciationAndAmortization", 2097)
    items, sources = cash_statement(tmp_path, [line], CHANGES, notes=part)
    assert amounts(items, sources, DEPRECIATION) == [2097]


@pytest.mark.parametrize(
    ("tag", "other"),
    [
        ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization"),
        ("DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet"),
    ],
)
@pytest.mark.parametrize(("beside", "expected"), [(607, [4121]), (0, [])])
def test_a_line_that_leaves_amortization_out_needs_the_amortization_line(tmp_path, tag, other, beside, expected):
    """A smaller amount in a note does not stand in for the whole either."""
    lines = [("Depreciation and amortization, excluding amortization of intangible assets", tag, 3514)]
    lines += [("Intangible asset amortization", "AmortizationOfIntangibleAssets", beside)] * bool(beside)
    note = cash_cell("Expense in operating costs", other, 3273)
    items, sources = cash_statement(tmp_path, lines, CHANGES, notes=note)
    assert amounts(items, sources, DEPRECIATION) == expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Right-of-use assets obtained in exchange for new lease liabilities", [318]),
        ("Finance lease assets obtained, apart from operating leases", [318]),
        # H&R Block puts the finance lease tag on this line and owes no finance lease.
        ("New operating right of use assets and related lease liabilities", []),
    ],
)
def test_a_finance_lease_tag_on_operating_leases_is_not_used(tmp_path, label, expected):
    note = cash_cell(label, "RightOfUseAssetObtainedInExchangeForFinanceLeaseLiability", 318)
    items, sources = cash_statement(tmp_path, PLAIN, CHANGES, notes=note)
    assert amounts(items, sources, "finance_lease_additions") == expected


def test_amortization_in_a_note_leaves_depreciation_alone_incomplete(tmp_path):
    note = cash_cell("Amortization expense", "AmortizationOfIntangibleAssets", 110)
    items, sources = cash_statement(tmp_path, [("Depreciation", "Depreciation", 1237)], CHANGES, notes=note)
    assert amounts(items, sources, DEPRECIATION) == []


@pytest.mark.parametrize(
    ("above", "changes", "expected"),
    [
        (PLAIN, CHANGES, [25]),  # 30 more stock and 15 less owed, less 20 collected
        # A company's own tag counts with the effect the statement prints, whatever sign its data carries.
        (PLAIN, [("Prepaid assets", "kr:IncreaseDecreaseInPrepaidAssets", -166),
                 ("Accrued incentives", "kr:IncreaseDecreaseInAccruedIncentives", 20),
                 ("Inventories", INVENTORIES, -30)], [176]),
        # Part of a line split by related party counts like any other printed line.
        (PLAIN, [*CHANGES, ("Payables to related parties", PAYABLES, 5, "Related")], [20]),
        # An "Other" line among the changes counts while it is small. Above them it is not working capital.
        (PLAIN, [*CHANGES, ("Other", "OtherOperatingActivitiesCashFlowStatement", 4)], [21]),
        (PLAIN, [*CHANGES, ("Other", "OtherOperatingActivitiesCashFlowStatement", 40)], []),
        ([*PLAIN, ("Other", "OtherOperatingActivitiesCashFlowStatement", 40)], CHANGES, [25]),
        (PLAIN, [*CHANGES, ("Deferred income taxes", "IncreaseDecreaseInDeferredIncomeTaxes", -99)], [25]),
        (PLAIN, [*CHANGES, ("Total changes", "IncreaseDecreaseInOperatingCapital", -25)], [25]),
        (PLAIN, [("Net change", "IncreaseDecreaseInOperatingCapital", -400), ("Other", "x:Other", 3)], [397]),
        (PLAIN, [], []),
    ],
)  # fmt: skip
def test_operating_capital_is_the_printed_changes_with_their_sign_reversed(tmp_path, above, changes, expected):
    items, sources = cash_statement(tmp_path, above, changes)
    assert amounts(items, sources, CAPITAL) == expected


def test_a_statement_without_a_heading_is_read_by_its_tags(tmp_path):
    """Procter & Gamble and Chevron print the changes between other lines, with no heading above them."""
    above = [
        *PLAIN,
        *CHANGES,
        ("Deferred taxes", "IncreaseDecreaseInDeferredIncomeTaxes", 7),
        ("Other", "x:Other", 900),
    ]
    items, sources = cash_statement(tmp_path, above, heading="")
    assert amounts(items, sources, CAPITAL) == [25]


def test_a_row_of_dashes_is_not_the_heading(tmp_path):
    rows = [*PLAIN, ("Stock pay", "ShareBasedCompensation", 9)]
    dashes = "</td></tr><tr><td>Change in accounting method</td><td>—</td></tr><tr><td>"
    items, sources = cash_statement(tmp_path, [], [*rows, *CHANGES], heading=dashes)
    assert amounts(items, sources, CAPITAL) == [25]


def test_a_later_filing_that_restates_a_period_in_one_line_is_used():
    """The figure worked out from an older statement's lines gives way to the restated one."""

    def row(tag, val, filed):
        return dict(tag=tag, val=val, filed=filed, kind="fiscal_year", start="2024-01-01", end="2024-12-31", days=366,
                    unit="USD")  # fmt: skip

    worked, wanted = xbrl_facts.WORKED_OUT[DEPRECIATION], [(DEPRECIATION, "fiscal_year", "2024-12-31")]
    for later, expected in (("2026-02-01", 60), ("2025-02-01", 100)):
        rows = [row(worked, 100, "2025-02-01"), row("DepreciationAndAmortization", 60, later)]
        [(*_, used)] = structured._select_rows(structured._Rows({"rows": rows}), wanted, ["2024-12-31"], None, None)
        assert used["val"] == expected


def test_a_change_under_a_company_tag_counts_without_a_heading(tmp_path):
    """Arthur J. Gallagher tags one of its changes itself, and no heading stands above them."""
    accrued = "x:NetChangeInAccruedCompensation"
    above = [*PLAIN, ("Change in fair value of warrants", "x:WarrantChange", 8), CHANGES[0],
             ("Change in fair value of notes", "x:NoteChange", 3), ("Net change in accrued compensation", accrued, 12), ("Stock pay", "ShareBasedCompensation", 6), *CHANGES[1:]]  # fmt: skip
    items, sources = cash_statement(tmp_path, above, heading="")
    assert amounts(items, sources, CAPITAL) == [13]


@pytest.mark.parametrize(
    "heading",
    [
        "Change in operating assets and liabilities, net:",
        "Other changes in assets:\u200b",
        "Working capital that provided (used) cash:",
    ],
)
def test_the_heading_can_be_worded_in_other_ways(tmp_path, heading):
    items, sources = cash_statement(
        tmp_path, [("Other", "IncreaseDecreaseInOther", 9), *PLAIN], CHANGES, heading=heading
    )
    assert amounts(items, sources, CAPITAL) == [25]


def test_a_heading_about_other_items_does_not_start_the_changes(tmp_path):
    above = [("Items not requiring working capital:</td></tr><tr><td>Write-offs", "x:WriteOffs", 900), *PLAIN]
    items, sources = cash_statement(tmp_path, above, CHANGES)
    assert amounts(items, sources, CAPITAL) == [25]


@pytest.mark.parametrize(("line", "expected"), [("Trade receivables", 50), ("Prepaid expenses", 530)])
def test_bad_debts_offset_only_receivables(tmp_path, line, expected):
    """Customers who never pay are a cost, not new receivables. A lender's receivables stand elsewhere."""
    above = [*PLAIN, ("Provision for credit losses", "ProvisionForDoubtfulAccounts", 480)]
    changes = [(line, "IncreaseDecreaseInOtherOperatingAssets", -500), CHANGES[1]]
    items, sources = cash_statement(tmp_path, above, changes)
    assert amounts(items, sources, CAPITAL) == [expected]


@pytest.mark.parametrize("case", ["does not add up", "untagged line"])
def test_nothing_is_worked_out_from_a_statement_that_does_not_add_up(tmp_path, case):
    split = [("Depreciation", "Depreciation", 1237), ("Amortization", "AmortizationOfIntangibleAssets", 110)]
    items, sources = cash_statement(tmp_path, split, CHANGES, short=268 if case == "untagged line" else 9)
    assert amounts(items, sources, CAPITAL) == amounts(items, sources, DEPRECIATION) == []


def test_only_continuing_operations_count_where_the_statement_separates_them(tmp_path):
    lines = [
        ("Net income", "ProfitLoss", 500),
        ("Loss from discontinued operations", "x:LossFromDiscontinued", 80),
        *PLAIN,
    ]
    total = "NetCashProvidedByUsedInOperatingActivities"
    after = [
        ("Net cash from continuing operations", total + "ContinuingOperations", 605),
        ("Net cash from discontinued operations", "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", -40),
        ("Net cash provided by operating activities", total, 565),
    ]
    printed = "".join(cash_cell(*line) for line in lines) + "<tr><td>Changes in assets and liabilities:</td></tr>"
    printed += "".join(cash_cell(*line) for line in [*CHANGES, *after])
    items, sources = filed(tmp_path, f"<table>{printed}</table>")
    assert amounts(items, sources, CAPITAL) == [25]


@pytest.mark.parametrize(
    ("tag", "beside", "in_note", "expected"),
    [
        (LEASE, "", False, 50),  # operating profit already bears 480 of the 500 paid
        (COMMISSION, "", False, 50),
        (LEASE, "", True, 530),  # a cost told only in a note is no part of the column
        ("OperatingLeaseCost", "Impairment of leases", False, 50),
        ("OperatingLeaseCost", "Lease payments", False, 530),  # Yellow and Goodyear print the payment beside its cost
        (COMMISSION, "Lease payments", False, 50),
    ],
)
def test_a_payment_already_charged_to_profit_is_no_new_capital(tmp_path, tag, beside, in_note, expected):
    cost = ("Cost already charged", tag, 480)
    above = [*PLAIN, *([] if in_note else [cost]), *([(beside, "x:OperatingAndFinanceLeases", -495)] if beside else [])]
    changes = [("Lease and contract payments", "IncreaseDecreaseInOtherOperatingAssets", -500), CHANGES[1]]
    notes = cash_cell("Total lease payments", "LesseeOperatingLeaseLiabilityPaymentsDue", 900)
    items, sources = cash_statement(tmp_path, above, changes, notes=notes + (cash_cell(*cost) if in_note else ""))
    assert amounts(items, sources, CAPITAL) == [expected]


def test_a_worked_out_figure_is_rejected_when_any_part_of_it_changes(tmp_path):
    lines = [("Depreciation", "Depreciation", 1237), ("Amortization", "AmortizationOfIntangibleAssets", 110)]
    items, sources = cash_statement(tmp_path, lines, CHANGES)
    [row] = [f for f in items if f["metric"] == DEPRECIATION]
    assert row["text"].startswith("Depreciation and amortization, worked out by code as the sum of the cash flow lines "
                                  "Depreciation; Amortization, for the fiscal year ended 2025-12-31 was 1,347 million")  # fmt: skip

    def bound(row):
        return binding.authorities([row], sources, COMPANY)

    assert bound(row) and not bound({**row, "number": 1350e6}) and not bound({**row, "metric": CAPITAL})
    for key, value in dict(column="other", value=1e6, unit="EUR", accession="0000000001-25-000002").items():
        changed = json.loads(json.dumps(row))
        changed["derivation"]["figures"][1]["authority"][key] = value
        assert not bound(changed), key
    fewer = json.loads(json.dumps(row))
    fewer["derivation"]["figures"].pop()
    fewer["derivation"]["inputs"].pop()
    assert not bound({**fewer, "number": 1237e6})


def test_a_part_year_is_worked_out_like_the_year(tmp_path):
    split = [("Depreciation", "Depreciation", 90), ("Amortization", "AmortizationOfIntangibleAssets", 10)]
    body = ""  # both columns stand in one table in a real filing; here each has its own
    for months in (12, 9):
        rows = [("Net income", "NetIncomeLoss", 1000), *split]
        body += "<table>" + "".join(cash_cell(*line, months=months) for line in rows)
        body += "<tr><td>Changes in assets:</td></tr>" + "".join(cash_cell(*line, months=months) for line in CHANGES)
        body += cash_cell("Net cash", "NetCashProvidedByUsedInOperatingActivities", 1075, months=months) + "</table>"
    filed(tmp_path, body, months=9)
    rows = json.loads((tmp_path / xbrl_facts.ROWS_FILE).read_text("utf-8"))["rows"]
    worked = {(r["tag"], r["kind"]): r["val"] / 1e6 for r in rows if r["tag"] in xbrl_facts.WORKED_OUT.values()}
    names = xbrl_facts.WORKED_OUT
    assert worked == {(names[DEPRECIATION], "fiscal_year"): 100, (names[DEPRECIATION], "part_year"): 100,
                      (names[CAPITAL], "fiscal_year"): 25, (names[CAPITAL], "part_year"): 25}  # fmt: skip


def _income_statement(pretax_tag, *, tax=300, profit=700, label="Earnings before income taxes"):
    lines = [("Sales", "Revenues", 15629), ("Costs", "CostsAndExpenses", 14629), (label, pretax_tag, 1000),
             ("Income taxes", "IncomeTaxExpenseBenefit", tax), ("Net earnings", "ProfitLoss", profit)]  # fmt: skip
    return "<table>" + "".join(cash_cell(*line) for line in lines) + "</table>"


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (_income_statement("mcd:IncomeBeforeProvisionForIncomeTaxes"), [1000]),
        (_income_statement("IncomeLossIncludingPortionAttributableToNoncontrollingInterest"), [1000]),
        (_income_statement("x:Profit", profit=701), [1000]),  # rounding, as in McDonald's 2024 report
        (_income_statement("x:Profit", profit=650), []),  # the tax does not lead from this line to the profit
        (_income_statement("x:Profit", label="Earnings of joint ventures"), []),
    ],
)
def test_profit_before_tax_is_read_from_its_printed_line_under_any_tag(tmp_path, statement, expected):
    items, sources = filed(tmp_path, statement)
    assert amounts(items, sources, PRETAX) == expected
    if expected:
        [row] = [f for f in items if f["metric"] == PRETAX]
        assert "Earnings before income taxes | " in row["derivation"]["figures"][0]["authority"]["passage"]


def test_a_standard_tag_needs_no_worked_out_profit_before_tax(tmp_path):
    items, sources = filed(tmp_path, _income_statement(xbrl_facts.TAGS[PRETAX][0]))
    assert amounts(items, sources, PRETAX) == [1000]
    assert not any(f.get("derivation") for f in items if f["metric"] == PRETAX)


def test_the_readers_are_not_asked_for_a_figure_that_code_worked_out():
    """They may never add lines up, so their single line would contradict the sum of two."""
    company = dict(cik=1, sic="3500", as_of="2026-03-01", reporting_currency="USD")
    source = dict(form="10-K", period="2025-12-31", filed="2026-02-12", cik=1)
    year = dict(start="2025-01-01", end="2025-12-31")
    row = dict(year, tag=xbrl_facts.WORKED_OUT[DEPRECIATION])
    flow = dict(year, tag="NetCashProvidedByUsedInOperatingActivities")

    def asked(rows):
        requests = reader_statements._requests(source, company, {"rows": rows}, ["2025-12-31", "2024-12-31"], True)
        return {(q["metric"], q["end"]) for q in requests if q["period_type"] == "fiscal_year"}

    before, after = asked([flow]), asked([flow, row])
    assert before - after == {(DEPRECIATION, "2025-12-31")} and not after - before
