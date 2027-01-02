# Blind test results

## Company-defined spending tags (January 1, 2027)

A synthetic filing exposed a problem in the inflow check. Two different equipment tags shared a label, so a $10 million inflow hid a $10 million property purchase. Métis deducted only $4 million of software purchases from $100 million of operating cash. Keeping the original tags separate changed free cash flow from $96 million to the correct $86 million. The test also verifies that two equal purchases under separate tags both count.

We compared the 36 working companies, Cheniere and Medinotec against `db9e559` at the original cutoff. No letter, calculation or share value changed. Five Xerox observations retained the company’s equipment and software tag. Their amounts stayed the same. Cheniere retained all three annual payments. No other company in the saved runs triggered the inflow check.

Two checks of Medinotec used different evidence. Rebuilding the saved report with the 2024 cash flow statement withheld 2023 free cash flow and kept $11,987 for 2024. The filing validator had only the 2026 annual and quarterly statements. On both revisions it incorrectly deducted $55,277 from 2023 operating cash because it had only the structured amount for that year.

## Independent review follow-up (January 1, 2027)

**Two companies changed grades. No share value or valuation letter changed.** We ran the filing validator separately with market data for 245 companies, using the original cutoff of December 31, 2026 at 22:15:30 Pacific time. We compared the final results with the saved working, method and unseen runs and the independent review’s 184 additional companies. Eleven overlapping review companies were counted once. INBT still had no supported annual filing by the cutoff. Its missing result is included in the group size.

| Group | All five financial grades, before → after | Valuation letters, before → after | Changed grades |
| --- | ---: | ---: | --- |
| Working (36) | 18 → 17 | 10 → 10 | Bank of America lost its balance sheet grade |
| Method (15) | 5 → 5 | 5 → 5 | None |
| Unseen (10) | 2 → 2 | 0 → 0 | None |
| Additional review (184) | 50 → 51 | 32 → 32 | Cheniere gained a cash grade and three letters improved |

Of 244 comparable validation summaries, 242 were unchanged. We also compared the underlying figures, calculations, scorecards and valuations. Other differences were retrieval times, market source links and payment sign labels in older runs. None changed a financial amount. No grading weight, cutoff or valuation formula changed.

### Cheniere Energy

Only Cheniere triggered the receipt wording check in 755 saved filing runs. Its [2025 cash flow statement](https://www.sec.gov/Archives/edgar/data/3570/000000357026000005/lng-20251231.htm) reports equipment purchases net of commissioning sales. In 2025 the $3,078 million payment, $2 million of equity investments and $68 million of other receipts give the filed $3,012 million investing outflow. The $174 million of commissioning proceeds is already included. Counting it again would overstate spending.

The following measures were blank. Amounts are millions of dollars. Cash flow to all investors adds back after-tax interest. Cash conversion divides that result by after-tax operating profit. Historical reinvestment is the remaining percentage.

| Year | Operating cash less equipment payments | Free cash flow margin | After stock compensation | Cash flow to all investors | Cash conversion | Historical reinvestment |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2023 | 8,418 − 2,121 = 6,297 | 30.88% | 6,047 | 7,240.84 | 56.51% | 43.49% |
| 2024 | 5,394 − 2,238 = 3,156 | 20.10% | 2,941 | 4,011.54 | 77.28% | 22.72% |
| 2025 | 5,539 − 3,078 = 2,461 | 12.32% | 2,300 | 3,238.68 | 43.33% | 56.67% |

The [September 2026 quarterly statement](https://www.sec.gov/Archives/edgar/data/3570/000000357026000038/lng-20260930.htm) restores two more payments. Trailing free cash flow is $2,461m + ($5,124m − $2,648m) − ($3,484m − $2,334m) = $3,787m.

Three years of free cash flow totaled $11,914 million on sales of $56,073 million. The resulting 21.25% margin earns an A for cash generation (93.75 points). Diluted shares still fell 4.71% a year. Free cash flow covered $5,617 million of $5,849 million returned in 2024 and 2025, or 96.03%. That moves the share-count grade from the missing-evidence cap of C (50 points) to B (68.10). Business coverage rose from 55% to 70%. The business and financial grades both rose from D to C (42.94 to 56.41). The valuation stayed blank.

### Bank capital and payouts

Of 440 distinct annual and quarterly filings checked, 33 from 20 issuers mentioned CET1. Only [Bank of America’s September 2026 filing](https://www.sec.gov/Archives/edgar/data/70858/000007085826000548/bac-20260930.htm) matched the removed wording. It gives a 10.0% requirement for both approaches, with ratios of 10.9% and 12.0%. The inferred 0.9 percentage point cushion and D grade are now blank. Dropping the 47.5-point factor cut business coverage from 70% to 55%. It raised the average from 59.88 to 63.26 without changing either C letter. All three $39.63 estimates and the D valuation remain. JPMorgan still identifies the binding approach and supplies the matching table.

[KeyCorp’s 2025 consolidated cash flows](https://www.sec.gov/Archives/edgar/data/91576/000162828026010546/key-20251231.htm) and its statement of equity both show $200 million of open-market purchases and $35 million of employee-plan purchases. Neither enters the 2025 payout. Only the first cash flow line uses a company-specific tag. This gap remains.

### Medinotec

The [2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/1931055/000166357724000168/mdnc10k_022924.htm), page F-6, calls the comparative equipment line a payment. In 2023 the printed $55,277 **added** to cash. It offsets a $585,000 note advance to give the $529,723 investing outflow. Opening cash of $131,577 less $490,549 from operations and $529,723 from investing, plus $3,577,194 from financing and $138,958 from currency movements, gives the filed $2,827,457 closing balance. Reversing the sign misses by $110,554. The filing does not establish gross purchases or identify the inflow as a sale. The former −$545,826 of free cash flow and −54.61% margin are now blank. The 2024 purchase of $2,255 and free cash flow of $11,987 remain.

**29.47% is the better-supported reinvestment estimate.** The $76,940 noncash addition has a finance lease tag on a generic right-of-use line. The same filing reports an operating asset of $61,979, denies equipment acquired under capital leases and describes the operating lease in note 11. Its $24,316 current and $39,698 long-term liabilities equal the note’s $64,014. Excluding the addition gives $428,241 of new capital for 2024. Adding $1,963,171 for 2025 and dividing by $8,114,028 of added sales gives 29.47%.

The app still uses the tag and returns 30.42%. The note does not explicitly allocate the addition. An operating balance does not rule out a separate finance lease, and the addition less the $13,299 liability change differs from the ending liability by $373. There is no reliable general reclassification from those balances. Two independent financial rebuilds from the same saved evidence produced identical calculations, grades, models and HTML. Both passed the saved checks and left the valuation blank. No new prose was generated.

## Medinotec follow-up (January 1, 2027)

**30.42% was the reproducible estimate.** The earlier 47.96% used 2025 alone. The primary statement reader kept a negative amount for an equipment payment while the structured reader used the positive amount spent. Comparing those amounts rejected 2024 before the spending total was calculated. During layout, only the positive amount passed the evidence check, so 2024 came back. Both readers now preserve the original sign in the citation and use the same payment amount in calculations.

The [2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1931055/000166357725000171/mdnc10k_022825.htm) shows the 2024 payment on page F-6. A $12,380 receipt less $2,255 of equipment purchases equals the $10,125 investing inflow. Operating cash of $14,242 less the purchase leaves $11,987 of free cash flow, previously blank.

| Fiscal year | Purchases | Lease additions included | Depreciation | Increase in working capital | New capital | Sales added |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2024 | $2,255 | $76,940 | $88,225 | $514,211 | $505,181 | $4,020,812 |
| 2025 | $89,013 | — | $73,846 | $1,948,004 | $1,963,171 | $4,093,216 |

The calculation follows the filing’s finance lease tag for the 2024 addition. Purchases plus eligible lease additions less depreciation plus the increase in working capital gave $2,468,352. Sales grew by $8,114,028, from $999,579 in the [2024 comparative](https://www.sec.gov/Archives/edgar/data/1931055/000166357724000168/mdnc10k_022924.htm) to $9,113,607. Dividing the totals gives 30.420797%. These were the two years with all the required inputs in the saved evidence. The reader could not reconcile the 2026 tagged operating cash flow lines to their subtotal.

Two independent copies of the original evidence produced byte-identical calculations, grades, model and HTML. Each passed the saved model and scorecard checks on repeated layout. Both remain Partial. The listing could not be matched to a supported market for the discount rate, so no valuation was shown. The rebuilds contained financial tables only. No new prose was generated or certified, and the original report was left intact.

At the original cutoff, all 36 working companies had identical validation summaries before and after this follow-up. Eighteen had all five financial grades and ten had valuation letters. No letter or value changed or got worse. The method and unseen groups were left untouched.

## Accuracy check (January 1, 2027)

The starting revision was `57cf603`. The information cutoff was December 31, 2026 at 22:15:30 Pacific time (UTC−08:00). The groups were fixed before editing the code. Each filing check ran separately with market data and without a model. Repeats of Lilly, U.S. Bancorp and Taiwan Semiconductor gave identical validation summaries. Some later market requests failed temporarily. Fresh controls using the starting code helped separate those losses from the filing changes.

| Group | All five financial grades, before → after | Valuation letters, before → after | Companies with a confirmed output fault, before → after | New letters checked against filings and correct |
| --- | ---: | ---: | ---: | ---: |
| Working, 36 | 15 → 18 | 7 → 10 | 12 → 0 | 6 of 6 |
| Method, 15 | 5 → 5 | 5 → 5 | 3 → 0 | None added |
| Unseen, 10 | 2 → 2 | 0 → 0 | 2 → 0 | None added |

The fault column counts companies where a specific figure, omission or validation failure was reproduced and then retested. It includes rejected rows in validation files, even when the page had already hidden them. It does not measure the accuracy of every figure. The archived reader replay and the two new written reports are separate checks. The six new letters are three factor grades and three valuation letters, at five companies.

- **Working.** LLY, USB, TSM, M, BA, BAC, BIIB, BYND, CF, CHDN, CZR, GE, JNJ, JPM, PFE, XRX, V, ACN, BRC, TAP, STZ, SNAP, AAPL, MSFT, GOOGL, AMZN, COST, WMT, DE, GERN, SAP, KR, GM, GDDY, NTRS and F. This group included 25 of the 71 companies previously missing an input. Their first obstacles were grouped across all 71. Equity or other owners’ claims accounted for 10, discount or reinvestment for nine, share classes and acquisitions for seven each, tax for six, other operating items, borrowing costs and debt or leases for five each, profit and sales and dilution or investments for four each, returns on new capital for three, bank distributions and nonpositive margins for two each, and opening period and cash for one each. A first obstacle need not be an error.
- **Method.** ADBE, TGT, CSCO, IBM, NFLX, QCOM, ORCL, AMD, SBUX, HD, LOW, PEP, WFC, UNH and AMAT. No scoring or valuation rule was changed. The group was used only for a final comparison. Qualcomm, Home Depot and PepsiCo had saved scorecards but no completed validation summary on the first pass. Their acquisition checks correctly withheld the modeled values. Validation had required those values to appear on the page. All 15 checks now finish. The saved grades and underlying case values match.
- **Unseen.** INBT, EVOH, MALG, WEWA, SCTH, MTTN, BSAI, NOBH, RVRC and BCRD. Starting at offset 400 in the SEC ticker list, take the first ten four-letter tickers outside the prior panel and other groups, excluding endings F, Y, W or Q. Require a first company-name word at least six characters long and no word match for that name or ticker in the repository or saved report text. This rule favored small, thinly traded companies. INBT lacked a supported annual filing in both runs. The other nine had identical figures, grades and values. The final summaries omitted 16 superseded entries for SCTH and six for RVRC. This group showed no gain in coverage.

### What changed and what got worse

- Alphabet’s September 30 balance sheet showed $18.023 billion of preferred shares. Counting them lowered its base case from $188.81 to $187.35 across 12.294 billion common shares. The valuation stayed D. Xerox’s minority claims rose from $6 million to $16 million. The $3.808 billion net debt figure and 18.76× ratio disappeared because the latest finance leases could not be established. Churchill Downs’ $24 million redeemable claim no longer blocked a separate zero for permanent minority equity. The valuation remained withheld because excluded investments could change the letter.
- CF Industries’ $2.820 billion cash balance put net debt at 2.47% of assets, a B. Caesars’ separately reported financing obligations raised its debt minimum from 34.1% to 76.1% of assets. The factor went from blank to F. The financial and business letters both fell from C to D.
- Bank of America’s capital cushion was 0.9 percentage points, a D. Common dividend declarations for Bank of America and JPMorgan and preferred stock of $884.9 million at Northern Trust restored three D valuations. Separately recalculating the cases gave base values of $39.63, $186.92 and $80.31 respectively. The first and last have only one usable year of opening-book returns. All three cases coincide at each of those two banks.
- Replaying the two original Taiwan Semiconductor reader answers on the 2022 column of the 2023 Form 20-F removed NT$6,954.3 million of intangible purchases. Capital spending fell from NT$1,089,626.4 million to NT$1,082,672.1 million. Free cash flow rose from NT$520,972.8 million to NT$527,927.1 million. The filing-only check already had the property amount.
- The working summaries stopped exposing 24 rejected figures at five companies. A trial edit incorrectly treated lease amounts in notes as separate balance-sheet lines at ten companies. The working comparison caught it. Restoring the location check removed the ten differences before the unseen run.

### How much the letters say

The working group produced 30 business letters without model research. Scoring every omitted point at its minimum would lower 28 letters. Giving every omitted point full credit would raise 21. The two extremes differed at 29 companies. These are bounds, with no assumption about what missing evidence would show. Retailers Costco, Walmart and Kroger earned D for both profitability and cash generation, while Microsoft earned A for both. Margins alone cannot establish relative standing within an industry.

The 187-company archive had five A, eleven B, six C, thirteen D and three F valuation letters. One F had a zero base value. Two had positive base values. In this working group, Walmart’s $123.21 close exceeded twice the $50.09 high case. Different company pools, prices and case estimates prevent attributing the earlier frequency of F to any single cause. The warning now states that operating profit missed the scenario range more often than it landed inside it at every tested horizon. No future share returns were tested.

### Two new written reports

Lilly passed the app’s checks. Medinotec (MDNC), a separate previously unused issuer, was Partial. Reviewing the prose against saved evidence raised six concerns in 313 Lilly sentences and section conclusions and three in 271 at Medinotec. Tables, headings and rejected drafts were outside those counts. Lilly named the three products making up 66% of revenue, but again missed a later CVS formulary announcement. Its $199 competitor price omitted the two-month and dose limits. Medinotec mixed continuing operations with a net loss including discontinued businesses in its Teleflex comparison. These checks do not establish a change in the writing error rate.

Medinotec also failed the saved scorecard and model checks. The 2024 property purchase of $2,255 appeared with opposite signs in two sources derived from the same cash-flow statement. The first calculation rejected that year. Rebuilding on a copy discarded the negative entries before testing agreement, included the year and changed reinvestment per dollar of added sales from 47.96% to 30.42%. Neither run gave a valuation. The [payment fix](#medinotec-follow-up-january-1-2027) resolved the difference between runs. The [later review](#independent-review-follow-up-january-1-2027) identified a separate lease classification issue.

## Test targets

Each blind test ran Métis once on ten companies it had never run before, registered before the test.

| Measure | Round 6 | Round 5 | Target |
| --- | ---: | ---: | ---: |
| Companies with all five financial factor grades | 5 of 10 | 2 of 10 | 8 of 10 |
| Companies with a valuation letter | 3 of 10 | 1 of 10 | 7 of 10 |
| Companies with a price-trend grade | 7 of 10 | 10 of 10 | 10 of 10 |
| Financial factor grades shown | 44 of 50 | 37 of 50 | |

Round 6 missed the financial coverage, valuation coverage and price-trend targets. It also missed the requirement to explain every blank grade in plain words. The United Airlines and Magnolia Oil & Gas reports cited a missing balance when uncertainty about borrowing costs held back the grade.

Round 6 missed the accuracy target of zero material errors. The audit flagged 8 of 60 figures in the main sample, and filing review confirmed 6 material errors. The pooled valuation letters met their target of at least three different letters with none above half. Four letters appeared, and the most common was F at 13 of 28 letters (46%). [Round 6 audit](#audit-1) · [Pooled valuation letters](#where-the-valuation-letters-came-from)

Métis then fixed how it handles sales after excise taxes, share classes, interest cover and display rounding. A separate recheck rebuilt the reports from saved evidence and checked 66 items, finding support for 44 figures and 15 forecast assumptions, with 2 figures withheld and 5 assumptions unavailable. [Fixes and recheck](#fixes-after-the-audit-and-the-recheck)

Round 5 met the price-trend target and missed the financial coverage and valuation targets. Its audit recorded 2 material errors in the main sample of 60 figures. Both were diluted earnings per share. A later review confirmed both figures against the filings. The automatic check had missed the unit in the row heading.

The round 5 additional review recorded 1 material error, for debt Bel Fuse had repaid, and flagged 15 forecast assumptions. Source review confirmed 9 of those assumptions. The other 6 were corrected. An independent recheck found support for all 58 items sent for source review after the fixes. [Round 5 audit findings](#audit) · [Valuation fixes](methodology.md#what-the-audit-found)

## First blind test (round 5)

The fifth blind test used ten companies that Métis had never run before. The list was set before the test, with a filing cutoff of November 25, 2026 (UTC). These are the original results. A later source check tested the fixes against the saved evidence. The blind test itself ran once.

### Company results

A check mark means the report showed a grade for that financial factor. A dash means it left the factor blank.

| Company | Growth | Profitability | Cash generation | Balance sheet | Capital allocation | Valuation letter or reason it was blank | Price trend |
| --- | :---: | :---: | :---: | :---: | :---: | --- | :---: |
| Bel Fuse | ✓ | ✓ | ✓ | — | — | The report lacked comparable interest expense and borrowings to estimate the cost of capital. | A |
| Brown-Forman | ✓ | ✓ | — | ✓ | ✓ | The report could not establish a common share count for the valuation date or match it to the quoted shares. | C |
| Merit Medical Systems | ✓ | ✓ | ✓ | ✓ | — | The report could not confirm cash and liquid investments. | D |
| ESCO Technologies | ✓ | ✓ | ✓ | — | ✓ | F | D |
| Agilysys | ✓ | ✓ | ✓ | — | ✓ | Uncertain borrowings and finance leases could each move the middle value per share by up to 14.6%. The report also lacked comparable interest expense and borrowings to estimate the cost of capital. | D |
| Heartland Express | ✓ | ✓ | ✓ | ✓ | ✓ | The report could not confirm finance leases or the equity owned by outside investors in subsidiaries. | A |
| The Cato Corporation | ✓ | ✓ | — | — | ✓ | The report could not confirm borrowings or outside investors’ equity in subsidiaries, or match the listed shares to the filed share count. | F |
| Interparfums | — | ✓ | — | — | ✓ | The report could not confirm cash and liquid investments. | A |
| Martin Marietta Materials | ✓ | ✓ | ✓ | ✓ | ✓ | Uncertainty in the borrowing cost could move the middle value per share by up to 10.4%. | F |
| Chord Energy | ✓ | ✓ | — | ✓ | — | The report could not confirm cash and liquid investments. | A |

The reports showed 37 of 50 possible financial factor grades. Two companies showed all five, one received a valuation letter, and all ten received a price-trend grade. See the [test targets](#test-targets).

### Audit

The main sample contained 60 figures, six from each company. An additional sample contained 20 more figures, one estimated debt balance and 20 forecast assumptions. Two AI reviewers, one using Claude and one using Codex, independently reviewed the same 58 items. That included 22 items from the main sample and 36 from the additional sample. The audit compared the rest with the filings automatically.

The original audit recorded **two material errors in the main sample and one in the additional review**.

- **Brown-Forman, fiscal 2026 diluted earnings per share ($1.53).** The later filing check confirmed the figure. The automatic check had missed the per-share unit in the row heading.
- **Heartland Express, fiscal 2024 diluted earnings per share (−$0.38).** The later filing check confirmed the figure. The automatic check had missed the same unit. Both earnings figures stayed as printed and were outside the 58 items sent for source review.
- **Bel Fuse, debt deducted in the September 2026 valuation.** The model used $198.8 million from December 2025, including borrowings the company had since repaid. The audit used the September valuation date to judge the error.

The original audit flagged **15 forecast assumptions** as errors in the basis for the estimate. Source review found nine supported and six that needed correction.

| Company | Flagged assumption | Cases | Source review |
| --- | --- | --- | --- |
| Bel Fuse | Starting sales growth | Weak, middle and strong | Supported |
| Bel Fuse | Forecast sales growth | Weak, middle and strong | Supported |
| Bel Fuse | Discount rate | Middle | Corrected |
| ESCO Technologies | Discount rate | Strong | Supported |
| ESCO Technologies | Operating profit margin | Middle and strong | Supported |
| ESCO Technologies | Forecast sales growth | Weak and middle | Corrected |
| ESCO Technologies | Cash tax rate | Weak, middle and strong | Corrected |

The fixes changed seven displays across Bel Fuse and ESCO. The later independent check found all 58 items supported, with zero material errors or unsupported assumptions in that group. The automated check still flagged 14 supported assumptions because it compared rounded numbers too strictly or expected identical wording. The original audit counts stand. [What changed](methodology.md#what-the-audit-found)

An error was material when the displayed amount differed from the matching filing amount by more than 2%, when a nonzero amount was shown for a filed zero, or when the issuer, period, scope or unit was wrong. Forecast assumptions were checked for whether the cited evidence supported them.

## Verification runs (December 30, 2026)

Métis wrote four more reports, one at a time, on the author's signed-in Claude subscription, with Claude Opus 5.6 for research, writing and checking. Two independent AI reviewers compared each with its saved filings and web pages, as described under [December 29](#verification-runs-december-29-2026). The faults they proved that can affect other companies were fixed afterwards with general rules, so none of the reports comes from the final version.

| Company | Integrity | Business | Valuation | Price trend | Claims kept | Cost at list prices |
| --- | --- | :---: | --- | :---: | ---: | ---: |
| Eli Lilly (drug maker) | Final, all 13 checks passed | B | B: $573.20 / $1,861.21 / $1,887.35 against a $1,339.25 close | B | 774 of 784 | $47.39 |
| U.S. Bancorp (bank) | Final, all 13 checks passed | Withheld | D: $41.92 / $42.88 / $45.31 against a $52.61 close | D | 512 of 523 | $44.75 |
| TSMC (foreign chip maker) | Partial, 12 of 13 checks passed | A | Not offered for foreign companies | B | 669 of 683 | $42.48 |
| Macy's (shrinking retailer) | Partial, 12 of 13 checks passed | D | Withheld | F | 587 of 599 | $42.61 |

- **Eli Lilly.** The reviewers read 258 sentences: 252 were right and 6 misled, because a later fact, a market or a unit was missing. The values and grades followed from the figures that the program used, but it had lost two years of tax and investment records when Lilly changed from thousands to millions. With them the base value is $1,601, not $1,861. Three short-term investment balances were shown as zero although a note gives them. A missed sales forecast had been left out of the leadership grade.
- **U.S. Bancorp.** The reviewers read 235 sentences: 221 were right, 7 misled and 7 said something wrong. All 523 quoted passages were in their sources word for word, and the values, the letters and the rival table could be recalculated from the filings. The yearly return that the price implies was wrong, 6.6% instead of 9.5%. The capital allocation grade was missing although the filed dividends allow one. The table showed two different revenues for the same years.
- **TSMC.** The reviewers read 248 sentences: 236 were right, 10 misled and 2 were wrong. Both wrong ones gave 2028 as the start of a second factory in Arizona, although the company had moved it to 2027 two months before. Of 390 figures 352 were right and 3 were wrong, because capital spending for 2022 included intangible assets and that for the other years did not. That is not fixed. The other 35 were blank although the filings hold them, mostly dividends, buybacks, stock-based pay and earlier balance sheets, which are now read.
- **Macy's.** The reviewers read 250 sentences: 236 were right, 14 misled and none was wrong. The text did not say that growth had slowed for three quarters. Of 393 figures 367 were right, 1 was wrong, because a later filing had revised it, and 25 were blank although the filings hold them. The valuation was withheld for want of a lease amount that the company had filed. With both faults fixed, the values are $14.48, $20.08 and $42.29 against a $17.36 close, which is a B. They count a one-time settlement of $328 million as if it were ordinary profit, so they are too high. The leadership F was too harsh, because it counted a corrected accounting error as open.

The fixes in the code are covered by tests. The new instructions about settled matters were tried on Macy's again. The research then reported the control weakness and the restatement as two matters. The checker accepted the end of the first at once, and that of the second after its instructions had been made clearer. With the final wording it was asked about 16 cases, twice, and it was right each time. Eleven of them had to be refused, such as a repair that was only planned or an inquiry that was still open. What the other instructions change can only be seen in later reports.

### 187 companies graded without an AI model

After the last fixes, 187 companies were graded again from their saved filings and dated prices. This tests the figures, grades and values, but not the web research, the moat, leadership or the text. All 187 finished without an error.

| | Ordinary companies | Banks | Research only |
| --- | ---: | ---: | ---: |
| Companies | 153 | 11 | 23 |
| With all financial factor grades | 62 | 1 | — |
| With a letter for the financial factors together | 124 | 4 | — |
| With a valuation letter | 32 | 6 | — |
| With a price-trend grade | 140 | 10 | 22 |

So 38 of the 187 got a valuation letter. For 57 the model does not fit the kind of company: insurers, other financial companies, foreign filers, real estate trusts, utilities and manufacturers with a large finance arm. For 11 a bankruptcy or an agreed takeover decides what the shares are worth. For 10 the bull value was more than five times the base value. For the other 71 Métis could not confirm something the model needs, such as the share count, the tax rate, the debt, or growth without bought sales. Each blank comes with its reason.

The yearly amounts were also compared with Yahoo Finance's standardized ones, for the 171 companies saved from Yahoo and the years it covers. An amount counts as the same when it is within 1%.

| Measure | Same | Different | Métis had several amounts, one the same |
| --- | ---: | ---: | ---: |
| Total assets | 662 | 0 | 6 |
| Cash flow from operations | 659 | 0 | 15 |
| Income tax | 630 | 3 | 30 |
| Profit before tax | 627 | 8 | 23 |
| Net income | 640 | 24 | 10 |
| Shareholders' equity | 598 | 10 | 11 |
| Capital spending | 494 | 46 | 34 |
| Revenue | 437 | 150 | 48 |
| All 15 measures with a match | 7,893 | 699 | 225 |

A difference is not always an error. Métis takes the amount from the company's own filing, and Yahoo defines some lines in its own way, such as revenue, capital spending and working capital. Net income differs mostly where Métis shows the profit before the share of outside owners, as at Freeport-McMoRan, or where the filing prints another amount than Yahoo, as at Beyond Meat. Dividends differ mostly at banks, because Yahoo adds those on preferred shares.

These tests say little about the judgments in a report. They do not show whether companies with better grades do better later.

## Verification runs (December 29, 2026)

Before this version was merged, Métis wrote four reports, one at a time, on the author's signed-in Claude subscription. They used Claude Opus 5.6 for research, writing and checking. After each one, two independent AI reviewers compared it with its saved filings and web pages: one read every written sentence, and one recalculated the figures, grades and values. Each page was also opened at desktop and phone sizes. Proven faults that can affect other companies were fixed with general rules. Each report therefore comes from a slightly different version, and none comes from the final one.

| Company | Integrity | Business | Valuation | Price trend | Claims kept | Cost at list prices |
| --- | --- | :---: | --- | :---: | ---: | ---: |
| Amazon | Final, all 13 checks passed | C | F: $0.00 / $39.84 / $71.90 against a $274.04 close | B | 750 of 758 | $44.85 |
| Cboe Global Markets (exchange) | Final, all 13 checks passed | Withheld | Not offered for this kind of financial company | Withheld | 599 of 604 | $43.87 |
| Deere (manufacturer with a finance arm) | Partial, 11 of 13 checks passed | Withheld | Withheld | A | 617 of 623 | $44.70 |
| Geron (small loss-making drug maker) | Partial, 11 of 13 checks passed | F | Withheld | F | 586 of 588 | $41.47 |

- **Amazon.** The reviewers found no false statement and no wrong unit, year or currency. The page did not show that the values leave out Amazon's stakes in other companies, which would raise the bear value from $0.00 to $6.26. It also showed two fines without their later outcome and did not name the questions that were answered only in part. All three are fixed.
- **Cboe.** The figures and the arithmetic were right. The share price was missing because Métis did not know the exchange label “CBOE”, and the reason printed for that was untrue. Cash from operations was shown without saying that most of its rise was customers' deposits. The label and the reason are fixed, and companies of this kind now carry a note about customers' money.
- **Deere.** The filed amounts, their units and years and the arithmetic were right, but 12 cells of the key figures called a total of segment profits the company's operating income. The text also described bear, base and bull scenarios although the report had no values. Both are fixed. The fixed code was run again on the saved research without a model, and both faults were gone.
- **Geron.** The checked amounts match the filings, but some of what the report built on them was wrong. Geron's latest filings print no total for sales, so growth and cash generation were graded F on its sales of 2020 to 2023. The $129.0 million it received for a share of future royalties was not counted as debt. A control weakness that its auditor had confirmed as repaired was still counted as open. The first two are fixed: the fixed code was run again on the saved research without a model, and it withholds those two grades and the business grade and gives the reason. The third is fixed in code and covered by a test, but it needs a new report to take effect.

The reviewers did not check the share prices against a second source, the number of sources or the filings behind the rival tables.

Ten more companies had been set aside before the work began. They were graded at the end from their filings and dated prices, without an AI model, so web research, moat and leadership were not tested: Regions Financial, Travelers, Equinix, SAP, Cleveland-Cliffs, Snap, Xerox, Express, T. Rowe Price and PACCAR. All ten finished. The figures behind each grade were compared with the companies' own filings. The check found four faults. SAP's capital spending was missed, a rise in Equinix's goodwill caused by exchange rates counted as purchases, Snap had no share count because it files one earnings per share for all its classes, and several reasons blamed a filing for a figure that Métis could not read. They were fixed with general rules and all ten were graded again. The share-class fix also gave Alphabet, Meta and Nike their first values.

## Verification runs (December 2, 2026)

After the final round of fixes, Métis wrote fresh reports one at a time, and each was audited before the next began. Each report was read at phone width. An independent AI reviewer checked its figures against the saved filings and web pages and re-derived its valuation and grades.

| Company | Integrity | Business | Valuation | Price trend | Cost at list prices |
| --- | --- | :---: | --- | :---: | ---: |
| JPMorgan Chase (bank) | Final, all 13 checks passed | B | D: $182.31 / $186.92 / $191.69 against a $324.11 close | C | $46.80 |
| Amazon | Final, all 13 checks passed | C | F: $64.39 / $74.00 / $112.59 against a $262.48 close | B | $37.73 |
| Duke Energy (utility, cheapest model) | Partial, see below | D | Not offered for utilities, and the report says why | C | $3.44 |

- **JPMorgan Chase.** It was the first bank report to grade all seven factors and give a valuation. The reviewer checked 172 figures in the text and 187 table cells, and found no wrong number. The valuation, the price-to-book and P/E ratios, the D letter and all five financial measures reproduced. Nine statements were stale or loosely worded, such as a December 2025 rate-sensitivity figure where a September 2026 filing had a newer one. The leadership grade still counts a 2024 consent order that a saved news page reported as ended in 2026.
- **Amazon.** The reviewer checked about 210 figures in the text and 265 table cells. The valuation, its discount rate and every financial measure reproduced to the cent. Problems were in what the model leaves out and how a few figures were described, and these are now listed in [Limits](limits.md). The model leaves out about $299 billion of stakes in Anthropic and OpenAI. It does not use guidance for the first forecast quarter. Historical and forecast cash flow treat stock pay differently. A moat source was counted twice. A first attempt stopped when one research agent timed out. It resumed with only that agent re-run, which tested the failure-and-resume path on a live report.
- **Duke Energy.** It ran on the cheapest model at about a tenth of the cost. Its first attempt was refused at publication because exhibits of a filing Duke made jointly with its subsidiaries were saved under a subsidiary's address. After that fix the same evidence published, Partial: the cheapest model wrote its sources with a description appended, so 65 claims and every rival were dropped. That is fixed too, and covered by tests. A clean re-run could not be made because the Claude subscription reached its weekly usage limit during the filing readers.

Each audit led to fixes before the next report. The bank fixes covered the case order, the share listing, the loans requirement and the cover price. The other fixes covered the filing readers' answers that were being discarded, a borrowing printed in brackets, a joint filing's exhibits and sources with descriptions appended. Run-to-run variation in the AI-judged moat and leadership grades remains, as described in [Limits](limits.md).

## Sample reports

The current samples are the Amazon and JPMorgan Chase reports from the [verification runs](#verification-runs-december-2-2026). Download an HTML file and open it in your browser. No sign-in is required.

[Amazon report HTML](samples/amazon-2026-12-02.html) · [JPMorgan Chase report HTML](samples/jpmorgan-2026-12-02.html)

The two reports below were made with version 0.2 and are kept as a record. Their HTML files are no longer included.

### Costco

Métis marked the Costco report of November 28, 2026 **Final**. The report layout was refreshed from saved evidence, and its grades and valuation stayed the same.

| Grade | Letter | Grade | Letter |
| --- | :---: | --- | :---: |
| Growth | B | Competitive advantage (moat) | B |
| Profitability | D | Leadership | A |
| Cash generation | D | Business | B |
| Balance sheet | A | Valuation | F |
| Capital allocation | C | Price trend | B |

- An independent reviewer checked 60 sampled figures against the filings. All 60 matched. The reviewer also confirmed the figures behind the scenarios. Three checked events from filings were tied to profit margin. They were a scheduled trial, lawsuits seeking repayment of tariff costs passed on to members, and tariff refunds Costco received. A fourth link used a sales story from the web.
- The first review found 1,389 correct items, 101 incorrect and 1 unverifiable out of 1,491. The recheck found 1,398 correct, 63 incorrect and 1 unverifiable out of 1,462. The report still falls short of full reconciliation.
- The remaining errors include 35 run times whose rounding exceeded the audit's tolerance, 15 figures shown with too little precision and 9 historical rows missing 16 values from company filings. The report's new Errata explains when the outdated board roster was current and who could choose a vesting period for restricted stock units. The reviewer still counted the original claims as errors where they appear in the report and its source details.
- All 42 source links opened in the recheck. The shareholder-return and financial tables now print in full. The revised report removes some repeated headings and sentences. Some repeated passages and unexplained forecasting terms remain.

Grades for competitive advantage and leadership can vary from run to run because an independent checker must accept the evidence each time. Some Costco runs showed a competitive advantage grade and some left it blank. Leadership was blank in earlier runs and received an A in the November 28 report.

### JPMorgan Chase

This is the v0.2 report. The December 2, 2026 report is under [Verification runs](#verification-runs-december-2-2026). Métis ran JPMorgan Chase once and marked the report **Partial**. Price trend received a **C**. Here is why it withheld each other grade.

| Withheld grade | Reason |
| --- | --- |
| Growth | The amount or reporting scope for net interest income conflicted for the year ended December 31, 2022. |
| Profitability | The amount or reporting scope for total assets conflicted as of December 31, 2024. |
| Credit quality | The report could not establish total loans before loss allowances as of December 31, 2022. |
| Balance sheet | The amount or reporting scope for the bank’s core capital ratio (CET1) conflicted as of September 30, 2026. |
| Capital allocation | Filed amounts for common dividends declared for the year ended December 31, 2023 disagreed. The report could not resolve which filing to use or how the amounts were scaled. |
| Competitive advantage (moat) | The report found no adequately supported evidence of competitive advantage. |
| Leadership | The report had unresolved evidence of potential problems and lacked support for another part of the grade. |
| Overall finances | The financial grades were missing or had conflicting evidence. |
| Business | Conflicting evidence prevented an overall business grade. |
| Valuation | The report could not match the listed shares to the common share count in the U.S.-dollar filings. |

## Second blind test (round 6)

Ten companies Métis had never run were registered by identity only on November 28, 2026, before any of this release's final changes were designed, and kept sealed from the people making those changes. Their data date (the latest information a report may use) was first set to November 29, 2026 for an earlier schedule. It was moved to November 28, 2026, 5:30 PM Hawaii time, so the test could run the same day. Only that date changed; the ten companies are exactly as registered.

### Company results

A check mark means the report showed a grade for that financial factor. A dash means it left the factor blank.

| Company | Growth | Profitability | Cash generation | Balance sheet | Capital allocation | Valuation letter or reason it was blank | Price-trend letter or reason it was blank |
| --- | :---: | :---: | :---: | :---: | :---: | --- | --- |
| Molson Coors Beverage Co. | ✓ | ✓ | ✓ | ✓ | — | The company was operating at a loss, and its filings did not support a forecast of a return to profit. | F |
| Biglari Holdings Inc. | ✓ | — | ✓ | ✓ | — | The report lacked comparable operating profit and sales figures for the fiscal year. | The report could not match the price record to the company's listing. |
| Sensus Healthcare, Inc. | ✓ | ✓ | ✓ | — | ✓ | The filings did not establish what the company owed at the end of the period. | F |
| BK Technologies Corp. | ✓ | ✓ | ✓ | ✓ | ✓ | The middle and weak forecasts showed operating losses even in the long run. | The report could not match the price record to the company's listing. |
| Pegasystems Inc. | ✓ | ✓ | ✓ | ✓ | — | F | F |
| United Airlines Holdings, Inc. | ✓ | ✓ | ✓ | ✓ | ✓ | The report said the filings lacked a reliable balance that affects share value. | C |
| Village Super Market Inc. | ✓ | ✓ | ✓ | ✓ | ✓ | A | B |
| Hormel Foods Corp. | ✓ | ✓ | ✓ | ✓ | ✓ | A | D |
| Eagle Materials Inc. | ✓ | — | ✓ | ✓ | ✓ | The report lacked comparable operating profit and sales figures for the fiscal year. | The report could not match the price record to the company's listing. |
| Magnolia Oil & Gas Corp. | ✓ | ✓ | ✓ | ✓ | ✓ | The report said the filings lacked a reliable balance that affects share value. | C |

All 10 round 6 reports were published as Partial, showing 44 of 50 financial factor grades, all five factors for 5 of 10 companies, a valuation letter for 3 of 10 and a price-trend grade for 7 of 10, compared with 37 of 50, 2 of 10, 1 of 10 and 10 of 10 in round 5. See the [test targets](#test-targets).

### Fixes to the test harness during the round

The first batch stopped early because of two defects in the test runner. Its report checks did not recognize the grade labels the app had used since an earlier change, so it counted the first company's correct Partial report as a failure. The runner also stopped when Claude warned that usage had reached 75%. The owner's limit was 95%, and two companies in the batch never started.

The owner approved a runner fix in decision 18. The fix applied only to the test runner. The saved report for the first company was checked again without a new model run. The two companies that had never started ran for the first time. An independent reviewer checked the fix and the correction.

The audit sample step later needed two fixes. It had to match each assumption's displayed title to its saved name and accept the corrected runner. Each of the ten companies ran once, and the original list stayed intact.

### Audit

The main sample contained 60 figures. Two reviewers independently checked the same 66 items sent for source review, including 46 filed figures and 20 forecast assumptions. The audit automatically compared the remaining figures with the filings.

The original audit recorded **10 material flags**, 8 in the main sample and 2 in the additional sample. The filing review confirmed **6 material errors**, all in the main sample.

- **Molson Coors.** Métis used sales before excise taxes to calculate the 2024 free cash flow margin, 2025 operating margin and 2023 net profit margin. The filing shows net sales after those taxes.
- **Biglari Holdings.** The combined share count added Class A and Class B shares one for one. Each Class B share carried one-fifth of the economic rights of a Class A share.
- **BK Technologies, 2025.** The report showed interest cover of 60.3× after treating net interest income as an expense.
- **BK Technologies, 2023.** The report rounded interest cover from −1.351× to −1.4×. The difference exceeded the audit’s 2% threshold.

The other four flags were for diluted earnings per share. The main sample flagged United Airlines at $9.45 and $10.20. The additional sample flagged Pegasystems at $2.13 and Magnolia Oil & Gas at $2.04. All four matched the filings. As in round 5, the automatic check read a bare dollar sign as dollars and missed the per-share unit.

The automatic comparison also flagged eight forecast assumptions. Both reviewers found support for all eight in the saved evidence. The original counts stand, and **round 6 failed the accuracy gate**.

### Fixes after the audit and the recheck

- Métis uses net sales when the filing shows that sales less excise taxes equals net sales.
- It combines share classes one for one only when the filing gives equal, nonzero diluted earnings per share for every outstanding class for the period. Otherwise it withholds the combined count.
- It leaves interest cover blank when the company has net interest income.
- It displays more digits when needed to keep rounding within 2% of the value. [Precision limit](limits.md#why-a-grade-can-be-blank)

The recheck rebuilt all ten reports from saved evidence without calling the models. Of the 66 items checked, 44 figures and 15 assumptions had support. Two figures were appropriately withheld. Biglari’s combined share count was blank because its share classes had different diluted earnings per share. BK Technologies’ 2025 interest cover was blank because the company had net interest income.

Five forecast assumptions were unavailable because Métis withheld Village Super Market’s valuation. Its two share classes had different diluted earnings per share, calculated on different bases for converting shares. Round 6 stays as measured.

## Where the valuation letters came from

The round 6 audit pooled the valuation letters from companies used to build Métis and from its blind tests. Each company counted once. Of the 28 letters, 9 were A, 4 were B, 2 were C and 13 were F. F accounted for 46% of the pool. The mix met the target of at least three different letters with none above half. The blind round 6 reports alone had two As and one F.

The earlier round 5 tally covered 45 companies used to build Métis and 35 from blind tests. Of those 80 companies, 31 received letters. The counts were A 1, B 7, C 4, D 3 and F 16. More than half received an F.
