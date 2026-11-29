# Changelog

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
