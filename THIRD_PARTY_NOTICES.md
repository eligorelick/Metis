# Third-party notices

Métis is licensed under the [Metis No-Sale Attribution License 1.0](LICENSE). The material listed here is not covered by that license. Each item stays under its own terms.

## Bundled with Métis

| Material | Files | License | Source |
| --- | --- | --- | --- |
| Newsreader typeface | `metis_lite/web/newsreader.woff2`, `metis_lite/web/newsreader-italic.woff2` | SIL Open Font License 1.1. Copyright 2020 The Newsreader Project Authors. Full text in [`metis_lite/web/newsreader-OFL.txt`](metis_lite/web/newsreader-OFL.txt). | <https://github.com/productiontype/Newsreader> |
| Schibsted Grotesk typeface | `metis_lite/web/schibsted-grotesk.woff2` | SIL Open Font License 1.1. Copyright 2023 The Schibsted-Grotesk Project Authors. Full text in [`metis_lite/web/schibstedgrotesk-OFL.txt`](metis_lite/web/schibstedgrotesk-OFL.txt). | <https://github.com/schibsted/schibsted-grotesk> |
| IANA time zone data for America/New_York, release 2026f | `metis_lite/new_york.tzif` | Public domain | <https://github.com/python/tzdata/releases/tag/2026.6> |

The app serves the two typefaces from these files. A report opened outside the app loads the same typefaces from Google Fonts, so the browser contacts Google when the page opens.

## Used but not included

Métis needs no third-party Python packages to run. It uses the Python standard library.

- **Claude Code and the Codex CLI.** Métis starts these programs when you choose them in Settings. You install them yourself, and their makers' terms apply to them and to the AI models they call.
- **Development tools.** Ruff, mypy, pytest and Playwright are installed by the `dev` extra to run the checks. They are not part of Métis and are not redistributed with it.

## Data in reports

A report quotes and cites material that Métis downloads when it runs. That material belongs to its publishers.

- **SEC filings and Company Facts.** Downloaded from the U.S. Securities and Exchange Commission's EDGAR system. Métis sends the contact name and email you enter, as the SEC asks of automated readers, and makes at most two requests a second.
- **Share prices.** Daily prices come from Yahoo Finance's chart service. Yahoo's terms apply to that data.
- **Treasury yields.** The ten-year yield comes from the U.S. Department of the Treasury's published daily rates. When that file cannot be read, it comes from the Federal Reserve's H.15 release of selected interest rates.
- **Web pages.** Research agents read public web pages. A report quotes at most 40 words from a page and links to it.

The sample reports in [`docs/samples`](docs/samples) contain such quotations and figures. They are included to show what Métis produces.
