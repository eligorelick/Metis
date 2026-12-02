# Changelog

## Unreleased

### Reports and grades

- More reports get a full set of grades. Growth is graded on reported revenue when an acquisition added under 5% of the year's revenue. Operating income is worked out from the filed lines when a filing prints no total, and kept only when it reconciles to pretax income.
- Working-capital changes are read from more cash-flow statement layouts. In a check of fifteen large companies, ten now have all five years, up from five.
- A year in which depreciation and released working capital exceed capital spending counts as no reinvestment. Such years were discarded before, which left most asset-light companies without a valuation letter.
- A figure that a filing states exactly and also repeats in rounded form is read once, from the exact statement. The two were treated as a conflict and both discarded, which lost Amazon's tax figures.
- Return on equity is left blank when year-end equity is not positive.
- A share listed on several exchanges keeps its price, valuation letter and price trend when the price source uses one of them.
- A report says when its values per share predate a stock split.
- The code checks no longer delete sound sentences and table cells. Day-first dates, a period or scale implied by the cited passage, a table title that names its subject and "FY ended" headings are now accepted. Research agents are told the 40-word limit on web quotations.
- A report whose table says "Not found in the sources" is published. The capitalized phrase used to fail the whole report.

### Running a report

- One failed request to the SEC no longer stops a report. Server errors, timeouts and dropped connections are retried, and a document that arrives cut off is requested again and never saved.
- A report no longer freezes while recording long AI output.
- A report can be resumed after Claude Code signs out during a stage. Sign in with the same account and resume.
- A report finishes when a market data source was down during the run. The affected grade is left blank with the reason.
- An empty Claude Code remote-settings file no longer stops the app from starting.

### The app

- Dark workspace across All reports, progress, Settings and the reader. Choose Dark, Light or Auto from the header. Printed reports use white paper.
- Sign in with ChatGPT inside Métis as an alternative to Claude. Choose the provider, model and effort separately for Research, Writing and Checking, and for the two optional filing roles. A report keeps its original choices and account when resumed.

### Project

- Added third-party notices, contributing and security notes, and license details in the package metadata.

## 0.2.1

- Redesigned the report: a dark page with a cover panel showing the business grade, valuation letter, price trend, and the bear, base and bull values beside the dated closing price.
- Tables use aligned figures with right-aligned numbers and thin rules. Every grade uses the same compact badge. Source references are quieter and stay underlined.
- The Errata and the grading method now appear at the end of the report.
- Saved PDFs print dark text on white pages with the company, date and page number on every page, and table rows are never split.
- Improved table semantics, keyboard focus in the evidence panel and link visibility. The local app uses the same colours and type.
- No grades, figures, valuations or findings changed.

## 0.2.0

- Added a sector-aware business scorecard with dated source evidence, coverage ranges, and separate valuation and technical grades.
- Added operating-company cash-flow and bank residual-income scenarios with explicit assumptions, model dates, equity bridges, and rate sensitivity.
- Expanded filing reconciliation and added publication checks that can mark an incomplete report as partial.
- Added three input confidence levels, independent filing checks and Claude reading of complete financial statements and notes. The writer gets one chance to correct missing or unsupported content, and the app checks the correction.
- Added per-stage provider, model and effort settings, plus improved recovery and navigation for saved reports.
- Added a no-key market data route with dated price and rate inputs and explicit reasons for withheld grades.

## 0.1.0

- Initial local research app and CLI with SEC filing ingestion, checked AI claims, and source-linked HTML reports.
