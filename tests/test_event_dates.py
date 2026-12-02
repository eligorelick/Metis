import pytest

from metis_lite import writer


@pytest.mark.parametrize(
    "date, passage",
    [
        ("2026-12-04", "It is payable December 4, 2026, to shareholders of record."),  # COST, risks.G04.02-a
        ("2027-07-28", "The maturity date of the ABL Revolving Facility is July 28, 2027."),  # BJ, risks.BJ-33
        ("28 July 2027", "The maturity date of the ABL Revolving Facility is July 28, 2027."),  # AMZN: day first
        ("2025-12-31", "The Company adopted this ASU on December 31, 2025, on a retrospective basis."),  # UNP Item 8
        ("FY2027", "We intend to make these investments during fiscal 2027."),
        ("Q1 FY2027", "The event is scheduled for Q1 fiscal 2027."),
    ],
)
def test_event_dates_preserve_the_quoted_precision(date, passage):
    source = {"kind": "sec", "content": passage.replace(" ", "\n", 1)}
    claim = {"id": "event", "source": "filing", "text": passage, "passage": passage}
    ev = writer.evidence([claim], [], {"filing": source})
    assert not writer.check_sentence({"text": date, "cites": ["event"]}, ev)
    bad = date.replace("2027", "2028") if "2027" in date else date.replace("-", "-01-", 1)
    assert writer.check_sentence({"text": bad, "cites": ["event"]}, ev)
