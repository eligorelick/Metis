# Métis

Métis is an app that writes a research report on a US-listed company. It reads the company's SEC filings, researches the company and its leaders on the web, and checks the share price and its trend. It grades the company's finances, competitive position and leadership, and separately grades its valuation and share-price trend. Every grade comes with the evidence behind it, and a grade the evidence cannot support is left blank with the reason.

## Sample reports

![The Amazon report in Métis, with the evidence panel open beside a revenue growth figure.](docs/screens/report.png)

Two reports from December 2, 2026, both marked Final and both checked figure by figure by an independent reviewer. Métis's rules have changed since then, so a new report on either company can give other grades and values. Download an HTML file and open it in your browser. No sign-in is required.

- **Amazon:** [Report HTML](docs/samples/amazon-2026-12-02.html)
- **JPMorgan Chase**, which is valued as a bank: [Report HTML](docs/samples/jpmorgan-2026-12-02.html)

[Grades and audits](docs/results.md#verification-runs-december-2-2026)

## What a report contains

- The business, its sector and competitors, its leadership and governance, its financial results, its outlook and valuation, and dated risks and upcoming events.
- Seven factor grades: growth, profitability, cash generation, balance sheet, share count change (capital allocation for banks), competitive advantage and leadership, combined into one business grade. Competitive advantage and leadership are graded from checked findings in filings and dated web sources such as news, regulators and courts.
- A valuation with bear, base and bull cases built from the company's own record: its growth, margins, tax and reinvestment, discounted at a rate set from the dated Treasury yield and the share's beta. A bank is valued on its returns on equity instead.
- A comparison of the dated closing price with the case values. It shows how much sales growth or bank profitability would match that price with the other base assumptions held fixed, when the calculation gives a single answer.
- Sensitivity checks for operating companies. See how much of operating value depends on cash flows beyond the forecast and how different long-run assumptions affect value per share.
- A full-year sales estimate that separates reported sales from the remaining forecast. With comparable nine-month filings, a second estimate checks the final quarter against the same quarter last year.
- A price-trend grade, a dated price and trading block, and peer P/E ratios.
- A link from every filed figure to the filing it came from, and the source of each market price. Web citations show the publication date when available, a later date of change if the page gives one, and when the page was saved.

## How it works

- Research agents gather claims from the filings and the web. A separate checker accepts a claim only when its source contains the quoted passage and supports it.
- Two AI models read the filing tables and notes independently. A figure they find is used only when both agree on what it measures and where it appears.
- Code calculates every ratio, forecast and value. Every written sentence is checked against its sources before the report is published.
- Linked figures and claims open their supporting evidence. Estimates are labeled. If a grade is withheld, the report explains why. The report provides research for readers to check and gives no investment recommendation or price target.

[Methodology](docs/methodology.md)

## Results

The [January 1 accuracy check](docs/results.md#accuracy-check-january-1-2027) compared the same companies before and after filing fixes. In that check, 18 of the 36 working companies received all five financial grades, up from 15, and 10 received valuation letters, up from seven. Of ten companies set aside until the end, two received all five grades and none received a valuation letter, unchanged. One lacked a supported annual filing. A new Lilly report passed the automatic checks but still had omissions in its prose. A [follow-up check](docs/results.md#independent-review-follow-up-january-1-2027) restored Cheniere’s cash grade and withdrew Bank of America’s balance sheet grade. That left 17 of the 36 working companies with all five grades.

**Medinotec’s reinvestment estimate needs a qualification.** Two rebuilds reproduce 30.42% because Métis counts a $76,940 addition tagged as a finance lease. The balance sheet and note 11 point to an operating lease. Excluding that addition gives **29.47%**, the estimate better supported by the statements. The report remains Partial with no share valuation.

On December 30, 2026, Métis wrote reports on the drug maker Eli Lilly, the bank U.S. Bancorp, the Taiwanese chip maker TSMC and the retailer Macy's. The first two passed all 13 publication checks and were marked Final. The other two passed 12 and were marked Partial. Independent AI reviewers compared all four with their saved sources: 945 of 991 sentences were right, 37 misled and 9 were wrong. The faults that can affect other companies were fixed afterwards. After those fixes, 187 companies were graded again from their filings without an AI model and without an error. [Verification runs](docs/results.md#verification-runs-december-30-2026)

On December 29, 2026, Métis wrote reports on Amazon, the exchange operator Cboe, the manufacturer Deere and the small, loss-making drug maker Geron. Amazon and Cboe passed all 13 publication checks and were marked Final. Deere and Geron passed 11 and were marked Partial. Independent AI reviewers compared all four with their saved sources and found faults in each. The faults that can affect other companies were fixed. [Verification runs](docs/results.md#verification-runs-december-29-2026)

On December 2, 2026, after an earlier round of fixes, Métis wrote reports on JPMorgan Chase and Amazon. Both passed all 13 publication checks and were marked Final. An independent reviewer checked each against its saved sources: no wrong number in JPMorgan's 172 figures and 187 table cells, and Amazon's figures, valuation and grades all reproduced. [Verification runs](docs/results.md#verification-runs-december-2-2026)

Before those fixes, round 6 was a blind test on 10 companies Métis had never run, registered before the test.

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

Choose the provider, model, and effort separately for Research, Writing, and Checking. Settings lists the models that your installed Claude Code and Codex CLIs offer, so a new model appears once the CLI supports it. The defaults don't change on their own. Set the two optional filing roles to distinct models at low effort. A report keeps its original choices and subscription account on resume. If Claude Code signs out during research, writing or checking, or the filing reader asks for a new ChatGPT sign-in, reconnect the same account and resume in the same folder. Use the original ticker. Only one process may update a report at a time. [Research and checking limits](docs/limits.md#ai-research-and-writing)

## License

Métis is free to use, change and share under the [Metis No-Sale Attribution License 1.0](LICENSE). You may not sell it or charge for access to it, and copies must keep the attribution to Eli Gorelick. The license text sets the exact terms. It is not an OSI-approved open source license.

The bundled typefaces and time zone data keep their own licenses, listed in the [third-party notices](THIRD_PARTY_NOTICES.md).

[Methodology](docs/methodology.md) · [Limits](docs/limits.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
