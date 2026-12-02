# Contributing

Métis is maintained by Eli Gorelick. Bug reports are welcome as GitHub issues. Before writing a larger change, open an issue to agree on it first. The [license](LICENSE) sets the terms for using and sharing the code.

## Reporting a bug

Say which company and date the report was for, what you expected and what you saw. Attach the lines from the run's `app.log` around the problem. That file is in the report's folder under `runs/`. Remove your SEC contact from anything you attach.

Report security problems privately, as [SECURITY.md](SECURITY.md) describes.

## Setting up

Follow **Run Métis** in the [README](README.md). The `dev` extra installs the tools the checks use.

## Checks

Run every check before opening a pull request:

```sh
python check.py
```

It runs Ruff, mypy, the tests and the code-quality gate. GitHub runs the same checks with these versions: Ruff 0.17.6, mypy 1.19.1, pytest 9.2.0 and Playwright 1.65.2. A different Ruff version can format a file differently, so install the same one if the format check fails on a file you did not touch.

Four tests are skipped unless private archives are present. That is expected.

## Rules for a change

- **Test first.** A fix comes with a test that fails without it.
- **No net growth.** A change may not add more lines under `metis_lite/` than it removes, and the app stays under the limit in `tools/check_code_quality.py`. The pull request check enforces both.
- **No invented company values.** A figure in a report comes from a filing, a dated and saved web page, or dated market data, or is calculated from those by the program. A missing input is reported as not available and is never replaced by a default. The few fixed conventions the method uses are named in [docs/methodology.md](docs/methodology.md).
- **Method changes are documented.** If a change alters how a grade or a value is worked out, update [docs/methodology.md](docs/methodology.md) and [docs/limits.md](docs/limits.md) in the same pull request.
- **No paid runs in tests.** Tests never start an AI model or download from the internet. Use saved inputs.

## Pull requests

Keep one subject per pull request. Describe what went wrong, what changed and how you checked it. Add a line to [CHANGELOG.md](CHANGELOG.md) under **Unreleased** when the change is visible to someone using the app or reading a report.
