import pytest

from metis_lite import input_confidence


@pytest.mark.parametrize(
    ("observed", "rounding", "level", "status"),
    [
        (100, 0.0, "Verified", "passed"),
        (100.4, 0.5, "Verified", "passed"),
        (101, 0.0, "Standard", "passed"),
        (105, 0.0, "Standard", "failed"),
    ],
)
def test_diagnostic_tolerance_is_distinct_from_reconciliation(observed, rounding, level, status):
    row = {"id": "filed", "confidence": "Standard", "cross_checks": []}
    input_confidence._accounting_identity([row], "balance identity", 100, observed, rounding)
    assert row["confidence"] == level
    assert row["cross_checks"][0]["status"] == status
