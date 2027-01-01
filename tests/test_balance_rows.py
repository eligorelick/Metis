"""Balance-sheet rows with captions or tags that no list names. Amounts are filed ones, in millions."""

import pytest

from metis_lite.binding import _bridge_amount
from metis_lite.financial_history import dated_balance
from metis_lite.same_date_claims import _statement_claims, claim_bound

DAY = "2026-09-30"
SOURCE = dict(id="sources/sec/balance.txt", period=DAY, filed="2026-10-30", accession="0000000001-26-000001")
CASH = ("Cash and cash equivalents", "CashAndCashEquivalentsAtCarryingValue", 100)
INSTRUMENT, SEGMENT = "us-gaap:DebtInstrumentAxis", "us-gaap:StatementBusinessSegmentsAxis"


def face(current_assets, other_assets, current, noncurrent, classified=True, unread=0):
    """Lay the rows out as a balance sheet. One without current subtotals adds up to its total liabilities."""
    total = 8000 if classified else 10 + sum(row[2] for row in [*current, *noncurrent])
    return [
        *current_assets,
        *([("Total current assets", "AssetsCurrent", 5000)] if classified else []),
        *other_assets,
        ("Total assets", "Assets", total + unread + 1000),
        ("Accounts payable", "AccountsPayableCurrent", 10),
        *current,
        *([("Total current liabilities", "LiabilitiesCurrent", 3000)] if classified else []),
        *noncurrent,
        ("Total liabilities", "Liabilities", total + unread),
        ("Common stock", "CommonStockValue", 1000),
        ("Total equity", "StockholdersEquity", 1000),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", total + unread + 1000),
    ]


def read(rows, saved=None, pro_forma=None):
    """Read the claims of a filing with these face rows: caption, tag, millions and an optional axis and member."""
    contexts, cells = {"c": ""}, []
    for label, tag, value, *dimension in rows:
        if value is None:
            cells.append(f"<tr><td>{label}</td></tr>")
            continue
        ref = "c"
        if dimension:
            ref = f"d{len(contexts)}"
            axis, member = dimension
            member = member if ":" in member else f"abc:{member}"
            contexts[ref] = f'<segment><explicitMember dimension="{axis}">{member}</explicitMember></segment>'
        name = tag if ":" in tag else "us-gaap:" + tag
        sign = ' sign="-"' if value < 0 else ""
        cell = f'<nonFraction name="{name}" contextRef="{ref}" unitRef="u" scale="6"{sign}>{abs(value)}</nonFraction>'
        if pro_forma and tag.startswith("CommonStockValue"):
            contexts["p"] = (
                '<segment><explicitMember dimension="us-gaap:StatementScenarioAxis">us-gaap:ProFormaMember</explicitMember></segment>'
            )
            cell += (
                f'</td><td><nonFraction name="{name}" contextRef="p" unitRef="u" scale="6">{pro_forma}</nonFraction>'
            )
        cells.append(f"<tr><td>{label}</td><td>{cell}</td></tr>")
    raw = "".join(
        f'<context id="{ref}"><entity><identifier>1</identifier>{segment}</entity>'
        f"<period><instant>{DAY}</instant></period></context>"
        for ref, segment in contexts.items()
    )
    raw = f'<html>{raw}<unit id="u"><measure>iso4217:USD</measure></unit><table>{"".join(cells)}</table></html>'
    found = _statement_claims(raw.encode(), SOURCE, 1, "USD", False, saved)
    for claim in found if saved is None else ():
        saved_table = {**SOURCE, "bridge_table": True, "content": claim["passage"] + "\n" + claim["context"]}
        assert _bridge_amount(claim, claim["authority"], saved_table) == claim["number"], claim["metric"]
    return found


def claims(rows, saved=None, pro_forma=None):
    """Give each claim of these face rows in millions."""
    return {r["metric"]: round(r["number"] / 1e6, 1) for r in read(rows, saved, pro_forma)}


@pytest.mark.parametrize(
    ("current", "noncurrent", "classified", "expected"),
    [
        pytest.param(
            [("2027 Notes", "ConvertibleDebtCurrent", 14.5)],
            [
                ("2030 Notes, net", "ConvertibleDebtNoncurrent", 209.6, INSTRUMENT, "Notes2030Member"),
                ("Delayed draw term loans, net", "LongTermLineOfCredit", 89.8),
                ("Delayed draw term loan warrants at fair value", "abc:TermLoanWarrantLiabilityNoncurrent", 1.2),
                ("Derivative liability on convertible notes", "DerivativeLiabilitiesNoncurrent", 7),
            ],
            True,
            313.9,
            id="BYND",
        ),
        pytest.param(
            [
                (
                    "Current maturities of debt and finance leases",
                    "LongTermDebtAndCapitalLeaseObligationsCurrent",
                    3324,
                ),
                ("Fuel card obligation", "ShortTermNonBankLoansAndNotesPayable", 1100),
            ],
            [("Noncurrent debt and finance leases", "LongTermDebtAndCapitalLeaseObligations", 9527)],
            True,
            13951,
            id="DAL-fuel-card",
        ),
        pytest.param([("Borrowings", "DebtAndCapitalLeaseObligations", 2888.1)], [], False, 2888.1, id="WU-one-line"),
        pytest.param(
            [
                ("Other short-term borrowings", "OtherShortTermBorrowings", 14213),
                ("Federal Home Loan Bank borrowings", "AdvancesFromFederalHomeLoanBanks", 2000),
                ("Long-term debt", "LongTermDebt", 23808),
            ],
            [],
            False,
            40021,
            id="SCHW-unclassified",
        ),
        pytest.param(
            [("Current portion of term loan", "SecuredDebtCurrent", 400)],
            [("Notes payable and term loan", "LongTermDebt", 7292)],
            True,
            7692,
            id="BIIB",
        ),
        pytest.param(
            [("Current maturities of long-term debt", "abc:LongTermDebtObligationsCurrent", 569.5)],
            [("Long-term debt", "LongTermDebtNoncurrent", 0)],
            True,
            569.5,
            id="BIG-company-tag",
        ),
        pytest.param(
            [("Liability related to sale of future royalties", "abc:SaleOfFutureRoyaltiesCurrent", 23.3)],
            [
                ("Long-term debt", "LongTermDebtNoncurrent", 120.4),
                ("Noncurrent liability related to sale of future royalties", "abc:SaleOfFutureRoyalties", 105.7),
            ],
            True,
            249.4,
            id="GERN-royalty-financing",
        ),
        pytest.param(
            [("Current portion of long-term debt", "LongTermDebtCurrent", 5)],
            [
                ("Senior notes", "SeniorNotesNoncurrent", 100),
                ("Term loans", "LongTermLoansPayable", 50),
                ("Total long-term debt", "LongTermDebtNoncurrent", 150),
            ],
            True,
            155,
            id="printed-total-counts-once",
        ),
        pytest.param(
            [("Current portion of long-term debt", "LongTermDebtCurrent", 5)],
            [("Senior notes", "SeniorNotesNoncurrent", 100), ("Total long-term debt", "LongTermDebtNoncurrent", 150)],
            True,
            None,
            id="total-that-misses-a-line",
        ),
        pytest.param(
            [("Current portion of long-term debt", "LongTermDebtCurrent", 5)],
            [
                ("Long-term debt", "LongTermDebtNoncurrent", 60),
                ("Notes payable of the finance company", "NotesPayable", 40, SEGMENT, "FinanceMember"),
            ],
            True,
            None,
            id="one-business-beside-a-read-line",
        ),
        pytest.param(
            [
                (
                    "Notes payable and other borrowings",
                    "DebtAndCapitalLeaseObligations",
                    45767,
                    SEGMENT,
                    "InsuranceMember",
                )
            ],
            [("Notes payable and other borrowings", "DebtAndCapitalLeaseObligations", 85016, SEGMENT, "RailMember")],
            False,
            None,
            id="BRK-B-split-by-business",
        ),
        pytest.param(
            [("Accrued expenses and notes payable", "NotesPayableCurrent", 30)],
            [("Long-term debt", "LongTermDebtNoncurrent", 60)],
            True,
            None,
            id="borrowing-tag-without-a-role",
        ),
        pytest.param(
            [("Short-term debt", "DebtCurrent", 20), ("Bank loans", "BankLoansCurrent", 7)],
            [("Long-term debt", "LongTermDebtNoncurrent", 60)],
            True,
            None,
            id="current-total-beside-another-line",
        ),
    ],
)
def test_debt_counts_every_borrowing_row_or_none(current, noncurrent, classified, expected):
    assert claims(face([CASH], [], current, noncurrent, classified)).get("statement_debt") == expected


def test_a_liability_that_was_not_read_leaves_the_debt_of_an_unclassified_sheet_unresolved():
    borrowings = [("Borrowings", "DebtAndCapitalLeaseObligations", 2888)]
    assert "statement_debt" not in claims(face([CASH], [], borrowings, [], False, unread=30))


@pytest.mark.parametrize(
    ("current_assets", "other_assets", "cash", "securities"),
    [
        pytest.param([CASH, ("Short-term and other investments", "ShortTermInvestments", 11)], [], 111, None, id="BA"),
        pytest.param([CASH, ("Investment securities", "Investments", 1145)], [], 1245, None, id="V"),
        pytest.param(
            [CASH, ("Short-term investment securities", "AvailableForSaleSecuritiesDebtSecuritiesCurrent", 117)],
            [],
            217,
            None,
            id="SAVE",
        ),
        pytest.param(
            [("Cash and cash equivalents", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", 15365)],
            [],
            15365,
            None,
            id="PG",
        ),
        pytest.param(
            [
                (
                    "Cash, cash equivalents and restricted cash",
                    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
                    9,
                )
            ],
            [],
            None,
            None,
            id="GE-restricted-cash",
        ),
        pytest.param(
            [CASH],
            [
                ("Investments, non-current", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent", 2805),
                ("Marketable securities", "MarketableSecuritiesNoncurrent", 5),
                ("Pledged marketable securities", "MarketableSecuritiesNoncurrent", 40),
            ],
            100,
            2810,
            id="MRNA-noncurrent",
        ),
        *(
            pytest.param([CASH, (caption, "ShortTermInvestments", 40)], [], 100, None, id=caption)
            for caption in (
                "Investments held for customers",
                "Restricted short-term investments",
                "Pledged marketable securities",
                "Funds held for clients",
                "Settlement assets",
                "Securities held in escrow",
            )
        ),
    ],
)
def test_cash_counts_current_investments_by_tag_or_caption_but_never_money_held_for_others(
    current_assets, other_assets, cash, securities
):
    found = claims(face(current_assets, other_assets, [], [("Long-term debt", "LongTermDebtNoncurrent", 60)]))
    assert (found.get("statement_cash"), found.get("statement_marketable_debt")) == (cash, securities)


OTHERS = "long_term_investments"


@pytest.mark.parametrize(
    ("caption", "tag"),
    [
        ("Equity and other investments", "LongTermInvestments"),  # MSFT
        ("Non-marketable securities", "OtherLongTermInvestments"),  # GOOGL
        ("Non-marketable securities", "abc:NonMarketableSecurities"),  # NVDA
        ("Non-marketable equity investments", "abc:NonmarketableEquitySecuritiesCarryingValue"),  # META
        ("Investments and advances", "InvestmentsInAffiliatesSubsidiariesAssociatesAndJointVentures"),  # CVX
        ("Equity in net assets of nonconsolidated affiliates (Note 7)", "EquityMethodInvestments"),  # GM
        ("Strategic investments", "OtherLongTermInvestments"),  # CRM
    ],
)
def test_stakes_come_from_the_balance_sheet_line_whatever_its_tag(caption, tag):
    # The notes tag a part of the same line, which is neither added nor preferred.
    rows = face([CASH], [(caption, tag, 700)], [], [])
    found = claims([*rows, ("Private equity", "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount", 400)])
    assert found[OTHERS] == 700


@pytest.mark.parametrize(
    ("caption", "tag"),
    [
        ("Investments and other assets", "OtherAssetsNoncurrent"),  # BIIB
        ("Nuclear decommissioning trust funds", "DecommissioningFundInvestments"),  # DUK
        ("Net investment in operating leases", "abc:NetInvestmentInOperatingLeasesNoncurrent"),  # F
        ("Finance receivables held for investment, net", "abc:FinanceReceivablesNoncurrent"),  # HOG
        ("Investments held for clients", "LongTermInvestments"),
    ],
)
def test_other_long_term_assets_are_not_stakes(caption, tag):
    assert OTHERS not in claims(face([CASH], [(caption, tag, 700)], [], []))


def test_stakes_that_only_the_notes_show_are_a_minimum_and_count_once():
    private = ("Without a readily determinable value", "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount")
    amazon = [(*private, 143700), ("Equity-method investments", "EquityMethodInvestments", 395)]
    assert claims([*face([CASH], [], [], []), *amazon])[OTHERS] == 144095
    microsoft = [(*private, 12400), ("Equity-method investments", "EquityMethodInvestments", 12400)]
    assert claims([*face([CASH], [], [], []), *microsoft])[OTHERS] == 12400


def test_stakes_beside_money_owed_to_policyholders_or_clients_stay_unsettled():
    # GE files $35.9 billion of investment securities beside $34.1 billion of insurance liabilities.
    securities = [("Investment securities", "LongTermInvestments", 35949)]
    owed = [("Insurance liabilities and annuity benefits", "LiabilityForFuturePolicyBenefits", 34123)]
    (stake,) = [r for r in read(face([CASH], securities, [], owed)) if r["metric"] == OTHERS]
    assert stake["held_for_others"] == "Insurance liabilities and annuity benefits"
    assert "held_for_others" not in next(r for r in read(face([CASH], securities, [], [])) if r["metric"] == OTHERS)


def lease_state(rows):
    """Place the finance leases of these face rows beside the borrowings, as the valuation does."""
    found = [{**c, "value": c["number"], "confidence": "Standard", "basis": c["definition"]} for c in read(rows)]
    lease = dated_balance(found, "finance_lease_total", "finance leases", DAY)
    return lease["state"], lease["value"] and lease["value"] / 1e6


NOTES = [("Long-term debt", "LongTermDebtNoncurrent", 1326)]


@pytest.mark.parametrize(
    ("current", "noncurrent", "note", "debt", "lease"),
    [
        pytest.param(  # The leases have their own lines, so they sit outside the borrowings.
            [("Short-term finance lease liabilities", "FinanceLeaseLiabilityCurrent", 4.4)],
            [
                ("2030 Notes, net", "ConvertibleDebtNoncurrent", 313.9),
                ("Finance lease liabilities", "FinanceLeaseLiabilityNoncurrent", 51.6),
            ],
            [],
            313.9,
            ("measured", 56),
            id="BYND",
        ),
        pytest.param(  # The tag for leases covers only a part of the printed line.
            [("Finance leases and financing obligations", "abc:LeaseAndFinancingObligationCurrent", 86)],
            [*NOTES, ("Finance leases and financing obligations", "abc:LeaseAndFinancingObligationNoncurrent", 2253)],
            [("Finance leases", "FinanceLeaseLiability", 1889)],
            1326,
            ("measured", 2339),
            id="KSS",
        ),
        pytest.param(  # The tag for leases carries the total of the financing obligations.
            [
                ("Finance lease liabilities", "FinanceLeaseLiabilityCurrent", 16.4),
                ("Finance obligations", "abc:FinanceObligationCurrent", 56.6),
            ],
            [
                *NOTES,
                ("Finance lease liabilities", "FinanceLeaseLiabilityNoncurrent", 17.3),
                ("Finance obligations", "abc:FinanceObligationNoncurrent", 138.1),
            ],
            [("Total finance obligations", "FinanceLeaseLiability", 194.7)],
            1520.7,
            ("measured", 33.7),
            id="PLUG",
        ),
        pytest.param(  # Two captions name the leases, although the company uses its own tags.
            [("Current portion of long-term debt including finance leases", "abc:DebtAndFinanceLeaseCurrent", 1802)],
            [("Long-term debt including obligations under finance leases", "abc:DebtAndFinanceLease", 15764)],
            [("Finance leases", "FinanceLeaseLiability", 1691)],
            17566,
            ("included", 0),
            id="KR",
        ),
        pytest.param(  # One line covers current and long-term debt with its leases.
            [("Short-term debt", "ShortTermBorrowings", 731)],
            [("Long-term debt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", 32803)],
            [],
            33534,
            ("included", 0),
            id="CVX",
        ),
    ],
)
def test_finance_leases_and_financing_obligations_count_once(current, noncurrent, note, debt, lease):
    rows = [*face([CASH], [], current, noncurrent), *note]
    assert claims(rows)["statement_debt"] == debt
    state, value = lease_state(rows)
    assert (state, round(value, 1)) == lease


def test_lines_that_cannot_hold_leases_do_not_widen_their_upper_bound():
    current = [
        ("Income taxes payable", "AccruedIncomeTaxesCurrent", 400),
        ("Settlement obligations", "abc:SettlementObligations", 300),
        ("Other accrued liabilities", "OtherAccruedLiabilitiesCurrent", 70),
    ]
    found = read(face([CASH], [], current, NOTES, classified=False), saved="")
    assert claim_bound(found, "Finance leases") == 70e6  # only the other liabilities


def equity_face(liabilities, equity, total):
    """Lay out a balance sheet whose liabilities and equity lines are given as they are printed."""
    return [
        CASH,
        ("Total current assets", "AssetsCurrent", 5000),
        ("Total assets", "Assets", total),
        *liabilities,
        *equity,
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", total),
    ]


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(  # The amount before treasury stock is a subtotal, printed without a caption.
            equity_face(
                [("Total current liabilities", "LiabilitiesCurrent", 25195), ("Total liabilities", "Liabilities", 72675)],
                [
                    ("Common stock", "CommonStockValue", 0),
                    ("Additional paid-in capital", "AdditionalPaidInCapitalCommonStock", 2526),
                    ("Earnings reinvested in the business", "RetainedEarningsAccumulatedDeficit", 36866),
                    ("Accumulated other losses", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", -11871),
                    ("", "StockholdersEquityBeforeTreasuryStock", 27521),
                    ("Less: cost of repurchased stock", "TreasuryStockValue", 35458),
                    ("Total stockholders' deficit", "StockholdersEquity", -7937),
                    ("Noncontrolling interests", "MinorityInterest", 1992),
                    ("Total deficit", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", -5945),
                ],
                66730,
            ),
            id="PM",
        ),
        pytest.param(  # No line prints the total liabilities, and one adds up the four before it.
            equity_face(
                [
                    ("Total current liabilities", "LiabilitiesCurrent", 4542),
                    ("Long-term debt", "LongTermDebtAndCapitalLeaseObligations", 13164),
                    ("Deferred income taxes, net", "DeferredIncomeTaxLiabilitiesNet", 1671),
                    ("Benefit plan obligations", "PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent", 1904),
                    ("Deferred revenue", "DeferredRevenueNoncurrent", 8238),
                    ("Other liabilities", "OtherLiabilitiesNoncurrent", 2927),
                    ("Total deferred credits", "DeferredCreditsAndOtherLiabilitiesNoncurrent", 14740),
                ],
                [
                    ("Common stock", "CommonStockValue", 19196),
                    ("Accumulated other loss", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", -551),
                    ("Accumulated deficit", "RetainedEarningsAccumulatedDeficit", -20367),
                    ("Total stockholders' deficit", "StockholdersEquity", -1722),
                ],
                30724,
            ),
            id="LUMN",
        ),
        pytest.param(  # Each class of common stock has its own line.
            equity_face(
                [("Total current liabilities", "LiabilitiesCurrent", 1287.5), ("Total liabilities", "Liabilities", 5336.1)],
                [
                    ("Class A", "CommonStockValueOutstanding", 0.1, "us-gaap:StatementClassOfStockAxis", "ClassAMember"),
                    ("Class B", "CommonStockValueOutstanding", 0.1, "us-gaap:StatementClassOfStockAxis", "ClassBMember"),
                    ("Treasury stock, at cost", "TreasuryStockCommonValue", 416.8),
                    ("Additional paid-in capital", "AdditionalPaidInCapital", 17390.6),
                    ("Accumulated deficit", "RetainedEarningsAccumulatedDeficit", -14744.4),
                    ("Accumulated other income", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", 0.6),
                    ("Total stockholders' equity", "StockholdersEquity", 2230.2),
                ],
                7566.3,
            ),
            id="SNAP",
        ),
    ],
)  # fmt: skip
def test_subtotals_and_share_classes_do_not_leave_preferred_shares_open(rows):
    assert claims(rows, saved="")["statement_preferred"] == 0


def test_a_wrong_subtotal_still_leaves_the_equity_unconfirmed():
    equity = [
        ("Common stock", "CommonStockValue", 100),
        ("Retained earnings", "RetainedEarningsAccumulatedDeficit", 700),
        ("Other line of equity", "abc:OtherEquity", 900),
        ("Total equity", "StockholdersEquity", 800),
    ]
    rows = equity_face([("Total liabilities", "Liabilities", 1200)], equity, 2000)
    assert "statement_preferred" not in claims(rows, saved="")


def test_a_redeemable_stake_under_the_general_tag_is_read_by_its_caption():
    tag = "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests"
    rows = equity_face(
        [("Total liabilities", "Liabilities", 31249)],
        [
            ("Temporary Equity - Redeemable non-controlling interest", tag, 293),
            ("Common stock", "CommonStockValue", 3409),
            ("Reinvested earnings", "RetainedEarningsAccumulatedDeficit", 22877),
            ("Accumulated other loss", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", -2435),
            ("Non-controlling interests", "MinorityInterest", 7),
            ("Total equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 23858),
        ],
        55400,
    )
    found = claims(rows, saved="")
    assert (found["redeemable_minority"], found["statement_preferred"]) == (293, 0)
    unnamed = [("Temporary equity", *r[1:]) if r[1] == tag else r for r in rows]
    assert (
        not {"statement_preferred", "redeemable_minority"} & claims(unnamed, saved="").keys()
    )  # so the claim stays open
    plain = [(r[0], "TemporaryEquityCarryingAmount", *r[2:]) if r[1] == tag else r for r in rows]
    assert claims(plain, saved="")["statement_preferred"] == 0  # the amount under this tag is deducted by itself


def test_a_declared_dividend_is_neither_a_lease_nor_a_borrowing():
    owed = [("Dividend payable", "DividendsPayableCurrent", 400), ("Other liabilities", "OtherLiabilitiesCurrent", 50)]
    found = read(face([CASH], [], owed, [], classified=False), saved="")
    assert claim_bound(found, "Finance leases") / 1e6 == pytest.approx(50, abs=2)


def test_a_column_for_another_scenario_does_not_hide_the_share_line():
    """A newly listed company prints a pro forma amount beside the actual one."""
    equity = [
        ("Common stock", "CommonStockValueOutstanding", 100),
        ("Retained earnings", "RetainedEarningsAccumulatedDeficit", 700),
    ]
    total = ("Total equity", "StockholdersEquity", 800)
    rows = equity_face([("Total liabilities", "Liabilities", 1200)], [*equity, total], 2000)
    assert claims(rows, saved="", pro_forma=130)["statement_preferred"] == 0


def test_combined_preferred_series_use_present_carrying_amount():
    # September 2026 10-Q, 0001652044-26-000084 consolidated balance sheet, USD millions.
    rows = face([CASH], [], [], [])
    rows.insert(
        -3,
        (
            "Series A and Series B preferred stock and additional paid-in capital",
            "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue",
            18_023,
        ),
    )
    assert claims(rows)["statement_preferred"] == 18_023


def test_unrecognized_preferred_caption_cannot_bound_preferred_stock_at_zero():
    rows = face([CASH], [], [], [])
    rows[-3:] = [
        ("Preferred capital", "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue", 18023),
        ("Common stock", "CommonStockValue", 1000),
        ("Total equity", "StockholdersEquity", 19023),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 27023),
    ]
    rows[2] = ("Total assets", "Assets", 27023)
    claims_read = read(rows, saved="")
    assert claim_bound(claims_read, "Preferred equity") >= 18_023_000_000


def test_nested_note_on_cash_caption_preserves_restriction_check():
    # CF Industries, September 2026 cash note, 710 + 114 + 1,996.
    tag = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
    label = "Cash and cash equivalents (amount related to variable interest entity (VIE)— 2026: $496, 2025: $130)"
    assert claims(face([(label, tag, 2820)], [], [], []))["statement_cash"] == 710 + 114 + 1996
    held = label.replace("amount related to", "restricted by")
    assert "statement_cash" not in claims(face([(held, tag, 2820)], [], [], []))


def test_class_tagged_preferred_series_must_reconcile_to_parent_equity():
    # Northern Trust September 2026 balance sheet, dollars in millions.
    axis = "us-gaap:StatementClassOfStockAxis"
    rows = [
        ("Total assets", "Assets", 167270.3),
        ("Total liabilities", "Liabilities", 153907.4),
        ("Preferred Stock, No Par Value", "", None),
        (
            "Series D, authorized and outstanding shares of 5,000",
            "PreferredStockValue",
            493.5,
            axis,
            "us-gaap:SeriesDPreferredStockMember",
        ),
        (
            "Series E, authorized and outstanding shares of 16,000",
            "PreferredStockValue",
            391.4,
            axis,
            "SeriesEPreferredStockMember",
        ),
        ("Common stock", "CommonStockValue", 408.6),
        ("Additional paid-in capital", "AdditionalPaidInCapital", 1055.5),
        ("Retained earnings", "RetainedEarningsAccumulatedDeficit", 18171.3),
        ("Accumulated other comprehensive loss", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", -718.7),
        ("Treasury stock", "TreasuryStockValue", 6438.7),
        ("Total equity", "StockholdersEquity", 13362.9),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 167270.3),
    ]
    header = rows.pop(2)
    assert "statement_preferred" not in claims(rows, saved="")
    rows.insert(2, header)
    assert claims(rows, saved="")["statement_preferred"] == 884.9
    assert "statement_preferred" not in claims(rows[:3] + rows[4:], saved="")
    rows[3] = (*rows[3][:3], SEGMENT, "SeriesDPreferredStockMember")
    assert "statement_preferred" not in claims(rows, saved="")


def test_minority_claims_inside_and_outside_equity_must_reconcile_separately():
    # Xerox Holdings September 2026. A separate claim sits above convertible preferred.
    rows = [
        ("Total Assets", "Assets", 8642),
        ("Total Liabilities", "Liabilities", 9095),
        ("Noncontrolling Interests", "abc:NonredeemableNoncontrollingInterestEquityCarryingAmount", 10),
        ("Convertible Preferred Stock", "TemporaryEquityCarryingAmountAttributableToParent", 214),
        ("Common stock", "CommonStockValue", 133),
        ("Additional paid-in capital", "AdditionalPaidInCapitalCommonStock", 1212),
        ("Retained earnings", "RetainedEarningsAccumulatedDeficit", 1303),
        ("Accumulated other comprehensive loss", "AccumulatedOtherComprehensiveIncomeLossNetOfTax", -3331),
        ("Parent shareholders’ deficit", "StockholdersEquity", -683),
        ("Noncontrolling interests", "MinorityInterest", 6),
        ("Total deficit", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", -677),
        ("Total Liabilities and Deficit", "LiabilitiesAndStockholdersEquity", 8642),
    ]
    claims_by_name = claims(rows, saved="")
    assert claims_by_name["minority_interest"] == 16
    claim = next(c for c in read(rows, saved="") if c["metric"] == "minority_interest")
    table = {**SOURCE, "bridge_table": True, "content": claim["passage"] + "\n" + claim["context"]}
    assert _bridge_amount(claim, claim["authority"], table) == 16_000_000
    assert "| MinorityInterest | 6000000." in claim["context"]
    assert "| NonredeemableNoncontrollingInterestEquityCarryingAmount | 10000000." in claim["context"]
    claim["context"] = claim["context"].splitlines()[0]
    assert _bridge_amount(claim, claim["authority"], table) is None
    assert "redeemable_minority" not in claims_by_name
    rows[2] = (*rows[2][:2], 20)
    assert "minority_interest" not in claims(rows, saved="")
    rows[2] = ("Redeemable noncontrolling interests", "RedeemableNoncontrollingInterestEquityCarryingAmount", 10)
    assert claims(rows, saved="")["redeemable_minority"] == 10
    assert claims(rows, saved="").get("minority_interest") != 16


@pytest.mark.parametrize("note", ["including unrestricted cash", "excluding restricted cash"])
def test_restriction_must_apply_to_the_balance(note):
    label, tag, amount = CASH
    assert claims(face([(f"{label} ({note})", tag, amount)], [], [], []))["statement_cash"] == amount


def test_segment_preferred_amount_is_not_a_parent_claim():
    rows = face([CASH], [], [], [])
    caption = "Series A and Series B preferred stock"
    rows.insert(-3, (caption, "PreferredStockValue", 88, SEGMENT, "SeriesDPreferredStockMember"))
    assert "statement_preferred" not in claims(rows, saved="")


def test_preferred_series_require_parent_subtotal_even_if_total_equity_agrees():
    rows = [
        ("Total assets", "Assets", 1300),
        ("Liabilities", "Liabilities", 1000),
        ("Preferred Stock, No Par Value", "", None),
        ("Series A", "PreferredStockValue", 70, "us-gaap:StatementClassOfStockAxis", "SeriesAPreferredStockMember"),
        ("Common stock", "CommonStockValue", 160),
        ("Parent equity", "StockholdersEquity", 180),
        ("Minority interest", "MinorityInterest", 70),
        ("Total equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 300),
        ("Total liabilities and equity", "LiabilitiesAndStockholdersEquity", 1300),
    ]
    assert "statement_preferred" not in claims(rows, saved="")
    rows[5] = (*rows[5][:2], 230)
    assert claims(rows, saved="")["statement_preferred"] == 70
