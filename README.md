# Metis Lite

Writes a sourced research report on a US-listed company that files a 10-K or 20-F. Every sentence can be traced to the filing or web page it
rests on.

Metis Lite is the rebuilt version of [Metis](https://github.com/eligorelick/Metis). The first version computes a
financial view of a company and adds AI commentary. This one starts from research: agents read the filings and the
web, code confirms every quoted passage word for word, a second model checks each claim against its passage, and the
report is written only from what survives. It is about one-sixteenth the size of the first version.

Research software, not investment advice. Reports are written by AI agents, are not reviewed by a person, and can be
wrong.

## What you need

- Python 3.11 or newer. No Python packages are needed to run it.
- [Claude Code](https://code.claude.com/docs) installed and signed in. Research and writing run through your own
  Claude plan; no API key is used.
- Codex installed and signed in with a ChatGPT plan, for the independent checker. Without it the checker falls back
  to Claude Sonnet 5.5 in a fresh context, and the report says so.
- A contact name and email address for the SEC, which it asks of automated readers.
- Optional: a Financial Modeling Prep key for a share price, beta and analyst consensus.

Copy `.env.example` to `.env` in this folder and fill it in. Built and tested on Windows; the command-line start
below should work on macOS and Linux but has not been tested there.

## Starting it

**Double-click "Start Metis Lite.bat" in this folder.** It opens in your browser. On macOS or Linux, run
`python -m metis_lite.app`.
Type a company's name or ticker, pick it from the list and press **Write the report**. A report takes about half an
hour; the page shows each step as it happens, and you can close the browser and come back. Your reports are listed
under the box; click one to read it.

If something the program needs is missing (the Claude sign-in, the ChatGPT sign-in through Codex, or a contact
address for the SEC), the first screen says what and how to fix it.

**Home:** type a company, see every report.

![Home screen](docs/screens/home.png)

**Progress:** each step in plain words, the research agents, claims found and kept, time and cost so far. A stopped
report shows Resume; a running one shows Cancel.

![Progress screen](docs/screens/progress.png)

**Report:** sections down the side, tap any sentence to see its source and exact passage, save as PDF.

![Report screen](docs/screens/report.png)

Every screen follows the device's light or dark setting; the button at the top right switches it.

![Report screen, dark](docs/screens/report-dark.png)

The interface is a small web page served by this program on this PC only (127.0.0.1, port 8642). It starts the
same steps as the command line and reads the files each run saves. Only one process works on a report at a time:
a lock in the report's folder is shared by the interface and the command line.

## For developers

```
python -m metis_lite.app             # the interface (what the shortcut starts)
python -m metis_lite TICKER          # writes runs/TICKER-<date>/TICKER-report.html
python -m metis_lite TICKER          # run it again to resume a run that stopped part way
python -m metis_lite layout RUN_DIR  # lay the report out again from saved files, no AI call
python -m metis_lite refresh RUN_DIR # revalue a saved report, revise affected prose and lay it out again
python -m metis_lite figures REFERENCE_JSON # figures-only comparison for a filing reference panel
python -m metis_lite compare FORECAST_JSON # compare exact fiscal periods and definitions with subsequent filings
python check.py                      # every check: lint, format, types, tests, browser tests (as on GitHub)
python tools/checker_eval.py RUN_DIR MODEL   # the checker test below
```

## What happens

1. **SEC filings** (code). The latest annual report, latest quarterly report, latest proxy statement, and
   every current report (8-K, with its press-release exhibits) since the annual report are downloaded and
   saved as text. So are the two annual reports before the latest and last year's results releases, for
   history. A foreign issuer's research uses its 20-F and subsequent 6-K filings, including supported results exhibits. At most 2 requests a second; everything is cached; a refusal makes the program wait at least
   10 minutes. The contact address comes from `EDGAR_CONTACT`. Code also reads the financial data the company
   filed with the SEC in structured form (XBRL "company facts") and saves the rows it may use as one more text
   source, `sources/sec/structured-data.txt`, so a figure taken from it still rests on an exact line of a saved
   source. That data is used in steps 4 and 7; the research agents do not read it.
2. **Six research agents at once** (headless Claude Code on the owner's sign-in, no API key): business and
   history, sector, leadership and governance, financial results and outlook (Opus), risks and upcoming
   events, and peers. Each gets the general questions plus the sector questions when a playbook fits
   (software, consumer, banks, drug makers). Web pages are saved as text by code through the `fetch_page`
   tool. Every claim carries its source and exact passage, and may carry one context line from above the
   passage (a table's heading row or units line, or the sentence that names the period); code confirms that
   line stands in the source above the passage before the checker sees it. Each brief asks for what an
   analyst needs: every year the filings print, segment and operating measures with their definitions,
   capital allocation, debt by maturity, earnings quality, and what the company said it would do against
   what happened. The agents' instructions explain how the checker reads a claim and show the common ways a
   claim fails. An agent that stops well short of its budget of lookups is sent back once for the parts of
   its brief it left out, and the two passes are merged. Each run has a turn cap and a cost cap, and runs
   with only the tools it needs, confined to its run folder.
3. **Rivals.** The peers agent names rivals in this order: the annual report's competition section, the
   proxy statement's peer group (labelled as peers for pay comparison), then other companies' filings and
   news. Code downloads each SEC-filing rival's latest annual report; a rivals agent quotes what it sells, its
   revenue, its operating profit (net interest income, fees and net income for banks) and its strategy.
4. **Passage check** (code). Each passage must appear word for word in the saved source; at most 40 words are
   kept from any one non-SEC source. When an agent retypes a table's header line, code takes the source's
   own header line instead. Code also finds what stands above a passage for the checker: the table's
   heading row and units line, and, when a filing states its units once at the top of a section ("amounts
   in millions"), that line, used only if every such line above agrees. A claim whose source is a site that
   only repackages share-price data, stock opinion or press releases is dropped, and `fetch_page` refuses
   such sites.
5. **Independent checker.** GPT-6.2 Sol through the ChatGPT sign-in (Codex) judges each claim against its
   passage, the table's column headings and units, and the source facts code holds (company, form, period,
   filing date; site and date for web pages). Currency comes from the filing. A failed or cut-off
   checker run is tried again (Claude Sonnet 5.5 in a fresh context as the fallback), never counted as a
   drop. Codex has no turn or cost flag, so code watches each checker run and stops it at one turn, any tool
   use, or $0.50.
6. **Repair, once.** Each rejected claim goes back to the agent that wrote it, with the checker's reason. The
   agent corrects it or withdraws it; the correction is checked once more, then kept or dropped.
7. **Figures and calculations** (code).
   - *Figures set against the SEC's structured data.* Each figure the agents quoted is looked up in the
     structured data for the same period: it is confirmed, or reported as differing, or not found there.
     Figures the agents did not return (or that failed a check) are added from the structured data: five
     fiscal years, the year to date and the same period a year earlier, the latest balance sheet, and four
     lines the agents are not asked for (interest expense, stock-based compensation, dividends paid, share
     repurchases). A figure for part of a year is only taken from the same data line as its fiscal year. A
     balance sheet line is added beside one the agents returned only when theirs is confirmed as that very
     line. The structured check records signed exact, opposite-sign and signed tolerance matches separately. Calculations
     retain the source context and reject incompatible figures. Foreign-currency rivals retain their filing currency.
   - *Operating income where none is printed.* Some income statements print no operating income line. Code
     works it out as gross profit less operating expenses, and keeps it only when it reconciles to income
     before income taxes through the non-operating lines the company filed. The report says when this was done.
   - *Signs and checks.* A tax charge printed in brackets is read as an expense when income before taxes less
     the figure equals net income. Code then checks that the figures fit together (net income over diluted
     shares against earnings per share, the tax rate, a jump in scale between years, profit lines against
     revenue) and the report lists anything that does not.
   - *History.* Growth, margins, free cash flow, returns, EBITDA, interest cover, free cash flow after
     stock-based compensation and cash returned to shareholders, for every year; the latest twelve months
     (the fiscal year, plus the year to date, less the same period a year earlier); net debt to EBITDA; each
     rival's growth and margin.
   - *Model value.* A three-scenario range from a ten-year cash flow model: growth holds for five years and
     then fades to the long-run rate, the margin moves to its assumed level over five years, and reinvestment
     falls as growth slows. When a newer quarter has the required figures, the model uses trailing-twelve-month flows, diluted shares and the matching balance sheet. If those inputs are incomplete, the report identifies the newer quarter and uses the fiscal-year anchor. It shows the fiscal and trailing starting figures together when available. An Opus valuation agent picks the operating
     assumptions with the company's own history beside each one, including cash flow to all investors after adding back interest net of tax; the checker reads the reason against the cited business facts. Reasons that fail both attempts are flagged.
   - *Forecast comparison.* With an FMP key, the report shows annual consensus revenue and EPS for the next two fiscal closes alongside the base case. The table dates retrieval and identifies the provider's fiscal date when it differs. EPS is illustrative when the starting period supports a bridge from operating income to common earnings. An unavailable model measure stays blank or is labelled unavailable. Each growth and margin choice is checked against the cited business facts, history, available guidance and external estimates. FMP estimates are labelled unverified. [FMP estimates endpoint](https://site.financialmodelingprep.com/developer/docs/stable/financial-estimates)
   - *Discount rate.* With an `FMP_API_KEY` code works the discount rate out instead of leaving it to the
     agent: the 10-year Treasury yield, plus the share's beta (up to five years of returns between adjacent trading weeks against the S&P
     500, moved a third of the way to 1) times an equity risk premium of 5%, weighted with the after-tax cost
     of debt (interest expense over debt) by market value; for a bank, the cost of equity alone. The premium
     is a stated convention. The discount rate and the terminal growth rate are the same in all three
     scenarios, so the range reflects the business and not the rate; a table shows the base value at higher
     and lower rates. Without the key the rate is a stated convention, as before.
   - *Market measures* at the latest close: market value, enterprise value, price to earnings on the latest
     fiscal year and on the latest twelve months, enterprise value to EBITDA, to operating income and to
     revenue, free cash flow yield, cash return yield, price to book, and each rival's price to earnings. Two
     cross-checks on the base scenario: the model's first-year free cash flow beside the latest reported one,
     and the revenue growth (for a bank, the return on equity) at which the model value would equal the
     closing price at the model balance sheet date under the report's assumptions. The report gives the trading date of the last
     available close in the week ending on the balance sheet date. The implied measure requires the as-traded and
     split-adjusted closes to agree on the share basis. Other market measures use the latest close. A range is labelled illustrative beside the
     per-share values when growth, operating margin, reinvestment or bank return lacks company-specific support.
8. **Writer** (Opus 5.5) writes from the surviving claims only, as an analyst would: each section leads
   with its main point, sets the numbers side by side over the years, and is split under short headings;
   each section ends with a short "What this means (judgment)" paragraph. Code drops any sentence that
   cites nothing, cites an unknown item, uses advice wording, or has a number or amount not found in what
   it cites. Then the checker reads every sentence and table cell against its cites; the writer gets one
   rewrite of each failed sentence, and a sentence that still fails is removed. A table row whose label
   fails is removed whole. Code also removes a sentence that repeats another one in its section, and a
   table row in which nothing was found.
9. **Layout** (code): one self-contained HTML file in the Metis identity (light and dark, and a clean print), amounts in one style ($3.22 billion), code-drawn charts of
   revenue, operating margin and free cash flow, the competitors table built by code, and the question list
   in a collapsed appendix. Tap a sentence to see its source and exact passage.

Each new forecast adds a dated JSON record under `forecasts/`. A retry in the same run reuses the original record
when the forecast inputs and assumptions match. The DCF projects rolling twelve-month periods from the measurement date. To record comparable whole fiscal years, the archive projects the annual run rate to the next fiscal close using just the remaining fraction of a year's growth and margin change. A bank starts from the latest verified common equity.
The comparison command uses the earliest subsequent filing with a complete set of inputs for each measure,
records its SEC accession number, and identifies unavailable measures.

Each run folder keeps the saved sources, every agent's prompt, log and output, the checker's verdicts,
the repairs, the calculations and the time and list-price cost of every run.

Informational only; not investment advice.

## Financial accuracy on the version 1 filing panel

The panel covers 535 figure requests for 25 companies. Both columns use the same reference rows. Lite read each company's annual and interim statements at the panel cutoff with Claude Sonnet 5.5, with up to 20 quoted figures per company, independent passage and claim checks, structured filing data, and the normal financial calculations. Each company had a cumulative $2 list-price budget. The measured maximum was $0.26. The second pass reused all 25 reader outputs. Only changed checker inputs required new verdicts.

| Outcome | Metis Lite | Version 1 |
|---|---:|---:|
| Match | 322 | 331 |
| Differs | 13 | 13 |
| Not produced / withheld | 149 | 121 |
| Different period | 38 | N/A |
| Company not covered | 0 | N/A |
| Produced, no established reference | 13 | 70 |
| **Total** | **535** | **535** |

There are **375 numeric reference values**. On these alone Lite matched **322**, differed on **13**, produced no figure on **28**, and had a different period on **12**. Version 1 matched **331**, differed on **13**, and withheld **31**. The other 160 rows have no numeric reference. Version 1 classified 90 of those as withheld. Lite classified them by whether it produced the requested period. Version 1's expectation file has no separate period or company-coverage category.

The first Lite pass matched 244. General fixes included supplementing lagging Company Facts data with inline facts from the saved issuer's filings, handling IFRS and reporting currency, separating consolidated profit from parent earnings, and reading filed lease and investment balances. The comparison requires compatible units and exact period endpoints, with a relative numeric tolerance of one part per billion and an absolute floor of 0.00000001. It does not substitute another quarter or assume a missing balance is zero. A reference ADS and a filed ordinary share keep their respective share bases.

The audit records all 535 outcomes, including each missing figure and the reason for each difference. The command saves the reader output, checker decisions, inputs, costs and unrounded comparison under `runs/accuracy/`. [Row-by-row audit](docs/accuracy-panel.json)

## Forecast assumptions in the eight saved valuations

The November 18 refresh used the eight November 17 reports. The count includes each assumption once per company across all three scenarios. It records an assumption as unsupported when the evidence check found no company-specific basis for its value.

| Company | Before | After |
|---|---:|---:|
| ADBE | 4 | 4 |
| AMGN | 5 | 4 |
| CFR | 1 | 1 |
| COST | 4 | 3 |
| LNN | 4 | 4 |
| NKE | 5 | 4 |
| OLLI | 4 | 4 |
| UNP | 3 | 3 |
| **Total across 45 assumptions** | **30** | **27** |

All eight received two fiscal years of FMP revenue and EPS estimates. The bank model for CFR projects common equity and earnings, so its base revenue cells are marked unavailable.

## Checker test

On the ADBE run: 20 plainly true claims the old checker had dropped, and 20 claims altered to be false (a
changed number, year, direction or name). The checker must keep at least 18 true and reject at least 19
false. Results (`tests/data/checker_eval_adbe.json`, `runs/checker-eval/<model>/results.json`):

| Checker      | True kept | False rejected | Cost  |
|--------------|-----------|----------------|-------|
| GPT-6.1 Sol  | 19 of 20  | 20 of 20       | $0.05 |
| GPT-6.2 Sol  | 20 of 20  | 20 of 20       | $0.05 |

GPT-6.2 Sol is used. Its cost is estimated at GPT-6.1 Sol prices; no separate price was found.

## Acceptance checks

Each layout also runs these checks on the finished report and prints PASS or FAIL (saved as
`acceptance.json` in the run folder): every section present; every sentence cites kept evidence; every
calculation traces back to kept evidence; every kept claim passed both the passage check and the checker; at
most 40 words quoted from any non-SEC source; the company and at least four named rivals side by side; every
section ends with a What this means paragraph; every written sentence was read by the checker; a
three-scenario valuation range or an explicit research-only valuation limitation; counts, checker and notice shown.

## What it cannot do

- Insurers, real estate investment trusts and 20-F filers receive research-only reports explaining the valuation limitation. Foreign figures retain the reporting currency. Form 40-F is outside the supported filing routes.
- Consensus availability depends on the FMP subscription, fiscal-period coverage and analyst participation. Results-call transcripts are outside the source set. The report uses end-of-day share prices.
- Web pages that need a browser, PDFs, and sites that refuse automated requests cannot be used.
- Rivals that do not file with the SEC (private or foreign companies) get no revenue or margin figures.
- The valuation is a simple ten-year cash flow model (a perpetual excess-return formula on common equity for
  banks) on an agent's operating assumptions. Its value is as of the balance sheet date it starts from, not
  the report date. It counts debt, cash, short-term investments and preferred stock; leases, pensions,
  minority interests and long-term investments are left out, and a company with no borrowings line gets no
  model value. The share count is a period's diluted weighted average, not the shares outstanding today. A
  pending merger is not modelled.
- The equity risk premium in the discount rate is a stated convention, and a beta measured from five years of
  weekly prices is an estimate. Without an `FMP_API_KEY` the whole discount rate is a stated convention.
- The structured data covers the standard data tags only. A company that files a line under its own tag gets
  no figure from it; operating income is worked out only for an income statement that reconciles.
- A rival's figures still come from an agent's reading of its annual report; they are not set against the
  rival's structured data. There are no historical price multiples.
- Code cannot tell whether a named rival has since been acquired.

## Tests

`python check.py` also drives the interface in a real browser (Playwright with Chromium) against small saved runs:
the home list, opening a report, clicking a sentence, the PDF button, a stopped run showing Resume, a running run
showing Cancel, and the setup notice. No AI call is made. To set it up once: `pip install playwright` and
`python -m playwright install chromium`.

## Brand

The Metis emblem, wordmark and colours (deep ink, warm ivory, muted bronze) come from the Metis repository's brand
files and are used as supplied.

## Licence

Source-available under the Metis No-Sale Attribution License 1.0. See [LICENSE](LICENSE). Data from the SEC is
public. Data from Financial Modeling Prep is licensed to the key holder and is not redistributed by this repository.
