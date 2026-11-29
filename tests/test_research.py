import pytest

from metis_lite.research import playbook_for


@pytest.mark.parametrize("sic, playbook", [("7372", "software"), ("2834", "drugs")], ids=["CRM", "PFE"])
def test_industry_filing_playbooks(sic, playbook):
    assert playbook_for(sic) == playbook
