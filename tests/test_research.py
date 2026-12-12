import pytest

from metis_lite.research import playbook_for


@pytest.mark.parametrize(
    "sic, playbook",
    [
        ("7372", "software"),
        ("2834", "drugs"),
        ("6331", "insurers"),
        ("6798", "reits"),
        ("3674", "semis"),
        ("6411", None),
    ],
    ids=["CRM", "PFE", "BRK", "O", "TSM", "broker"],
)
def test_industry_filing_playbooks(sic, playbook):
    assert playbook_for(sic) == playbook


def test_every_sector_question_set_has_a_name_and_known_groups():
    from metis_lite.research import QUESTIONS, SECTOR_NAMES

    groups = {row[0][:3] for row in QUESTIONS["core"]}
    for playbook, rows in QUESTIONS.items():
        if playbook == "core":
            continue
        assert playbook in SECTOR_NAMES
        assert all(row[0].startswith(f"{row[0][:3]}.{playbook}.") and row[0][:3] in groups for row in rows)
        assert len({row[0] for row in rows}) == len(rows)
