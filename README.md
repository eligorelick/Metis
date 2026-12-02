# Métis

Métis is an app that reads a public company's SEC filings and writes a research report on it. It grades the company's finances, competitive position and leadership, and separately grades its valuation and share-price trend. Every grade comes with the evidence behind it, and a grade the evidence cannot support is left blank with the reason.

## Sample report

![The Costco report cover with the company name, business grade, market grades, bear, base and bull values, and closing price.](docs/screens/report.png)

**Costco, November 28, 2026**, marked Final. Download the HTML file and open it in your browser. No sign-in is required. [Report HTML](docs/samples/costco-2026-11-28.html) · [Grades and audit](docs/results.md#costco)

## What a report contains

- Seven factor grades: growth, profitability, cash generation, balance sheet, capital allocation, competitive advantage and leadership, combined into one business grade.
- A valuation with bear, base and bull cases, and the sales growth implied by today's share price.
- A price-trend grade, with a dated price and trading block and peer P/E ratios.
- Dated catalysts and risks.
- A link from every filed figure to the filing it came from, and a source and date for every market price.

## How it works

- Two AI models read the filing tables and notes independently. A figure they find is used only when both agree on what it measures and where it appears.
- A separate checker compares the written claims with their sources.
- Nothing is shown that cannot be traced to its source, and model estimates are labeled. Missing or uncertain evidence leaves a grade blank, and the report says why.

[Methodology](docs/methodology.md)

## Results

Round 6 was a blind test on 10 companies Métis had never run, registered before the test.

| Measure | Round 6 | Target |
| --- | ---: | ---: |
| Companies with all five financial factor grades | 5 of 10 | 8 of 10 |
| Companies with a valuation letter | 3 of 10 | 7 of 10 |
| Companies with a price-trend grade | 7 of 10 | 10 of 10 |
| Financial factor grades shown | 44 of 50 | |

All 10 reports were published as Partial, and the round missed all three coverage targets. An audit of 60 figures confirmed 6 material errors, which Métis has since fixed or now withholds, and round 6 stays recorded as measured.

[Full results, audits and round 5](docs/results.md)

## Limits

Some grades are left blank by design, and some kinds of companies are research only. [Limits](docs/limits.md)

## Run Métis

Métis runs on your computer. Use Python 3.11 or newer and run these commands from the project folder.

### Windows PowerShell

```powershell
python -m venv .venv
./.venv/Scripts/python.exe -m pip install --no-binary mypy -e '.[dev]'
./.venv/Scripts/python.exe -m playwright install chromium
./.venv/Scripts/python.exe check.py
./.venv/Scripts/python.exe -m metis_lite.app
```

### macOS and Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m playwright install chromium
.venv/bin/python check.py
.venv/bin/python -m metis_lite.app
```

On Linux, add `--with-deps` to the Playwright install command if Chromium needs system libraries.

Open [the local app](http://127.0.0.1:8642/). Enter your SEC contact name and email in **Settings**, then choose a company by name or ticker.

- **Claude.** Install Claude Code and sign in with a Max subscription with extra usage turned off.
- **OpenAI sign-in.** Install the Codex CLI separately, open **Settings, then Connections, then Continue with ChatGPT**, and complete the browser sign-in. Métis keeps its own session in the operating system keyring and checks inference with one short, included model request. Métis accepts Plus, Pro and Pro Lite. It checks that included Codex usage is available and that no usage or spending limit has been reached. The paid-credit balance must be zero, with no paid or unlimited credits, overage or automatic recharge.

Choose the provider, model, and effort separately for Research, Writing, and Checking. Set the two optional filing roles to distinct models at low effort. A report keeps its original choices and subscription account on resume. If Claude Code signs out during a research, writing, or checking stage, sign in again with the same account and run the same command to resume. [Research and checking limits](docs/limits.md#ai-research-and-writing)

## License

Métis is free to use, change and share under the [Metis No-Sale Attribution License 1.0](LICENSE). You may not sell it or charge for access to it, and copies must keep the attribution to Eli Gorelick. The license text sets the exact terms. It is not an OSI-approved open source license.

The bundled typefaces and time zone data keep their own licenses, listed in the [third-party notices](THIRD_PARTY_NOTICES.md).

[Methodology](docs/methodology.md) · [Limits](docs/limits.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
