import pytest

from metis_lite.valuation import present_value


def test_bank_stub_reconciles_to_cash_distributions():
    from metis_lite.valuation import bank_rows

    a = dict(
        starting_roe=14.0,
        return_on_equity=12.0,
        terminal_roe=11.0,
        cost_of_equity=10.0,
        long_term_growth=3.0,
        payout_rate=40.0,
    )
    for fraction, expected in ((0.5, 127.38252327061217), (1.0, 127.65729959013096)):
        rows = bank_rows(100, a, fraction)
        explicit, terminal = present_value(rows, 10, 3, "residual_income")
        dividend_pv = sum(r["common_distributions"] / 1.1 ** r["time"] for r in rows[:-1])
        dividend_pv += rows[-1]["common_distributions"] / 0.07 / 1.1 ** rows[-2]["time"]
        assert dividend_pv == pytest.approx(expected, abs=1e-12)
        assert 100 + explicit + terminal == pytest.approx(dividend_pv, abs=1e-12)
        stub = rows[0]
        annual_roe = (14 + (12 - 14) * fraction / 5) / 100
        assert stub["common_earnings"] == pytest.approx(100 * ((1 + annual_roe) ** fraction - 1))
        assert stub["common_earnings"] - stub["residual_income"] == pytest.approx(100 * (1.1**fraction - 1))
        neutral = bank_rows(100, {**a, "starting_roe": 10, "return_on_equity": 10, "terminal_roe": 10}, fraction)
        assert 100 + sum(present_value(neutral, 10, 3, "residual_income")) == pytest.approx(100, abs=1e-12)
