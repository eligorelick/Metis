"""Run every check: lint, type check and tests. Usage: python check.py"""

import subprocess
import sys

STEPS = [
    [sys.executable, "-m", "ruff", "check", "."],
    [sys.executable, "-m", "ruff", "format", "--check", "."],
    [sys.executable, "-m", "mypy", "metis_lite", "check.py"],
    [sys.executable, "-m", "pytest", "-q"],
]


def main() -> int:
    for step in STEPS:
        print("$", " ".join(step[2:]), flush=True)
        if subprocess.run(step).returncode != 0:
            print("FAILED:", " ".join(step[2:]))
            return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
