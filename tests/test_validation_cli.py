import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    ("module", "option"),
    [("tools.figures_run", "filed-figures"), ("tools.release_validation", "--preflight")],
)
def test_validation_commands_expose_help_without_starting_a_run(module: str, option: str) -> None:
    result = subprocess.run([sys.executable, "-m", module, "--help"], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert option in result.stdout


def test_only_report_layout_and_switch_model_are_public_commands() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "metis_lite", "filed-figures", "reference.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "{report,layout,switch-model}" in result.stderr


def test_switch_model_does_not_create_a_missing_run(tmp_path):
    from metis_lite import cli

    run = tmp_path / "missing"
    assert cli.main(["switch-model", str(run), "research", "unknown"]) == 2
    assert not run.exists()
