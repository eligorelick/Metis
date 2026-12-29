import pytest

from metis_lite import figures as filing_figures
from metis_lite import financial_history, meaning, writer


def test_unp_rival_revenue_displays_cad_and_cannot_be_ranked_in_usd():
    row = dict(
        id="rivals.f1",
        company="CP",
        currency="CAD",
        metric="revenue",
        period_type="fiscal_year",
        period_end="2025-12-31",
        value=15078e6,
    )
    rev = financial_history.rival_calcs([row])[0]
    assert rev.display == "CAD 15.08 billion"
    ev = writer.evidence(
        [], [vars(rev), vars(filing_figures.Calc("csx", "CSX revenue", 14000e6, "usd", "as reported"))]
    )
    assert not ev  # these calculation-only records have no retained filed inputs
    assert writer.check_sentence(
        {"text": "CP revenue exceeded CSX revenue.", "cites": ["calc:" + rev.id, "calc:csx"]}, ev
    )


def test_deere_style_unqualified_segment_does_not_establish_consolidated_income():
    def filing(scope):
        return f"""<html><body>
<context id="c"><entity><identifier>315189</identifier>{scope}</entity>
<period><startDate>2024-10-28</startDate><endDate>2025-11-02</endDate></period></context>
<unit id="u"><measure>iso4217:USD</measure></unit>
<nonFraction name="us-gaap:OperatingIncomeLoss" unitRef="u" contextRef="c">51</nonFraction>
</body></html>""".encode()

    assert meaning.InlineFiling(filing(""), 315189).facts[0]["signed"] == 51
    assert meaning.InlineFiling(filing("<segment><issuerOnly/></segment>"), 315189).facts == []


def test_amgen_historical_firm_cash_includes_after_tax_interest():
    values = {
        "revenue": 40e9,
        "operating_income": 10e9,
        "operating_cash_flow": 10e9,
        "capital_expenditures": 1.9e9,
        "interest_expense": 3e9,
        "pretax_income": 10e9,
        "income_tax_expense": 2.1e9,
    }
    figs = [
        dict(id=k, metric=k, value=v, period_type="fiscal_year", period_end="2025-12-31") for k, v in values.items()
    ]
    by = {r.id: r for r in financial_history.history(figs, False)}
    assert by["fcff_2025-12-31"].value == pytest.approx(10.47e9)
    assert by["reinvestment_rate_2025-12-31"].value == pytest.approx(100 * (1 - 10.47 / 7.9))
