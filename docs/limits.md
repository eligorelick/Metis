# Limits

## Why a report can be Partial

The report list and sidebar summarize the missing check. **Limits of this report** gives more detail. A report can keep hundreds of claims and still lack a required calculation. A withheld grade can also appear in a completed report when the method permits it. The app reopens an existing report for the same ticker and local date. Start a report on a new date to run the current method. Earlier published reports keep their original results.

Métis checks the contents of newly published HTML against a SHA-256 digest when you reopen the report. Older files retain their original checks. The optional `layout` command uses the current code to rebuild a report from saved evidence. If the report uses an earlier publication format and Métis cannot reproduce the valuation or grades, it leaves the published report in place. When the current format is rebuilt with changed inputs, it withholds unverifiable results. A filing reader or valuation method from an earlier version can also prevent a rebuild.

### When comparisons are unavailable

A second share class can leave the report with fewer distinct competitors. A peer may still appear without a multiple if its quote is stale or the share class, earnings or split history cannot be verified. A change of reporting currency prevents a direct growth comparison. Conflicting equity balances can leave a bank without calculated common equity growth or a valuation. The report can still show a return on equity that the bank disclosed directly.

The latest saved close can be shown with its date even when the history is too short or too stale for a trend grade. A missing benchmark or dividend series can leave an individual measure blank. An incomplete dividend record does not establish that the company paid no dividends. When only diluted weighted-average shares support the calculation, market equity is an estimate because that share count covers a period.

## Why a grade can be blank

The report names the missing or uncertain input and explains why it could not use it. These problems left grades blank in the blind test.

| Problem | Why it matters |
| --- | --- |
| Borrowings could not be confirmed | The filing did not establish how much the company owed or show that it owed nothing. For example, the company may split a debt line across parties without reporting both parts or a confirmed total. This can also leave the cost of borrowing unconfirmed. |
| A year of capital spending was missing | The report could not confirm how much the company spent on long-lived assets that year. It needs that figure to grade cash generation. |
| Diluted share counts could not be compared | The reported share counts, including shares that could be issued, did not support a fair comparison over time. |
| Revenue did not come from one consistent line | Sales figures covered different parts of the business or used definitions that could not be matched. That can block growth and cash generation grades. |
| Cash and liquid investments could not be confirmed | The report could not establish the cash and short-term investments available on the date it needed. |
| Finance leases might already be counted in debt | The filing did not make clear whether debt already included these lease obligations. Counting them twice would overstate what the company owed. |
| Borrowings or finance leases were too uncertain | The possible amounts could change the middle estimate of value per share by more than 5%. |
| The range of borrowing costs was too wide | The possible borrowing rates could change the middle estimate of value per share by more than 5%. |
| The share count did not match the quoted shares | The report could not confirm a share count for the valuation date that matched the shares represented by the quoted price. |
| Other owners’ claims could not be confirmed | Without the amount owed to owners outside the parent company, the report could not establish what was left for common shareholders. |
| A forecast input had no supporting year | No filed year gave the sales growth, operating margin, tax rate or reinvestment matched with that year's sales growth (return on equity or payout for banks), or no market data gave the discount rate and Treasury yield. The valuation is Not available and the report shows no bear, base or bull value. |

A blank can also result from an unconfirmed claim such as preferred stock or a guarantee. Missing or incompatible market data can block a grade too. That includes the share price, its currency, the price history or the Treasury yield. Yahoo Finance prices can be missing or incomplete. A missing SPY history, trading volume, dividend record or rival price leaves out only that measure. Métis leaves the yield blank if a payment is malformed. It cannot detect a payment that Yahoo Finance silently omitted from an otherwise valid response. A historical comparison can use filings that became public after the price date. The report shows both dates.

Reinvestment is measured against the sales a company added in the same years, so it needs both figures for a year. Fewer than three years of evidence give a narrower range of cases than a longer history would. Without a filed working-capital subtotal, a missing heading, an untagged change, a mismatched sign or a line from a different column can block reinvestment. A capital-improvements figure that covers only some purchases cannot stand in for total spending. A company may quote a narrower capital spending figure that excludes equipment leased to others. Using that figure would produce higher free cash flow than the consolidated measure here. Ambiguous expense components, an operating loss or a pretax loss can also leave a year unusable. A company that has never reported a profit therefore has no valuation.

The business grade averages only the parts that could be graded. A leadership evidence slot with no checked finding, a moat slot with fewer than two, and a moat or leadership factor with fewer than two graded slots are left out, so the letter can be higher or lower than it would be with that evidence. The sentence under the letter names each part left out. Evidence that a company delivered on a dated plan is the slot most often empty. Web research counts only from saved pages that show a publication date and come from a known host, so a page without a date cannot fill a slot. The host is not vetted, so a dated page from any site can count once an independent checker accepts the finding.

For companies with multiple share classes, conflicting class-equivalent totals, inconsistent EPS ratios or an ambiguous listed class can prevent a per-share valuation. A ratio inferred from rounded EPS is less direct evidence than a filed conversion. A class-specific P/E also requires a unique match between the quoted ticker and the class on the filing cover. If the latest fiscal year lacks usable diluted earnings, P/E stays blank.

Métis withholds the price-trend grade when Yahoo Finance’s exchange differs from the SEC listing and the app cannot verify a move. This check also protects the closing price and the market data used to measure how the share price moves with the market.

After a stock split, values per share stay on the share count filed before the split until a later filing reports the new count. The report says so and leaves the valuation letter blank. Yahoo Finance can also return no closing prices for the sessions just after a split, which leaves the price trend blank.

Extremely small nonzero percentages can be rounded by more than 2%. The report preserves a nonzero digit.

Bank analysis was limited in v0.2: Métis marked its one JPMorgan Chase report Partial, with all five bank financial factors and the valuation withheld. After the fixes of December 2, 2026 a new JPMorgan Chase report graded all seven business factors, gave a valuation and passed every publication check. One bank is not a test of the method, and a bank's total loans are not a required figure, because banks file that line gross, net or partly at fair value. [JPMorgan Chase results](results.md#jpmorgan-chase)

The report can still miss a disclosure that a company has no finance leases or has already counted them in debt. An unfamiliar borrowing label, an unexplained liability or conflicting investment balances can prevent reconciliation. A company can also include minority interests in a line such as other equity. Reconciling total equity alone cannot establish that those interests are zero. A blank balance-sheet grade can therefore reflect a limitation of the filing reader.

Deposit-taking banks use a method based on common book value and future earnings. Valuation is unavailable for real estate investment trusts, insurers, regulated utilities, companies that report in a currency other than U.S. dollars, and foreign filers that use annual Form 20-F or 40-F. Some other financial intermediaries also require a method Métis does not offer. Their reports can still show research and supported grades. For a company filing in IFRS, the balance sheet grade is usually withheld: Métis reads IFRS cash but not yet IFRS current investments, bonds or bank loans, which such a filer reports as several lines without a U.S.-style total (Taiwan Semiconductor in December 2026). The report names every balance it could not establish. A company that is losing money can have a blank valuation when its filings give too little evidence of a path to positive cash flow.

The cash generation grade uses one scale across industries. The scorecard has no separate grade for return on the capital used to run the business.

## What the forecasts can miss

- The cases look back three years. A cyclical company such as a memory-chip maker can have two strong years in a row, and then the base case carries a high margin. Its bear case still takes the weakest of the three years.
- A single bad sales year can set the bear case. If its growth is negative, the ordinary case carries that decline forward indefinitely. The additional flat-growth check shows how much this matters. A $0 case means the model leaves no positive common equity after other claims. It supplies no estimate of the likelihood of bankruptcy.
- The spread across cases is a sensitivity range. Actual results may fall outside it. The model assigns no probabilities and reports no expected stock price.
- A price can be consistent with many combinations of growth, profitability, reinvestment and discount rates. The price check varies one input. It cannot identify what investors believe. Its finite grid can miss a turning point or two crossings in one interval. Changes after the model date can also matter.
- Reinvestment is measured only over those of the latest three years with a reinvestment record in which sales grew. When a cyclical company grew in just one of them, that one year sets its record: of those years, Qualcomm in late 2026 grew only in fiscal 2025, in which depreciation and released working capital exceeded capital spending, so the forecast lets it grow without new capital. When sales grew in none of the three years, the model assumes new capital earns only the cost of capital.
- Reinvestment excludes acquisitions, as free cash flow does. A company that grows by buying other companies looks as if growth needs little capital.
- The base and bull cases let a company keep its record of returns on new capital after year ten. A company whose record shows no net new capital, such as Adobe, keeps growing without new capital in those cases, through year ten and after it. That fits an asset-light business whose investment in growth runs through operating costs rather than capital spending, but the long-run value is sensitive to it: for Adobe in late 2026, new capital earning only the cost of capital after year ten would lower the base value by about a quarter.
- A record of new capital per added sales above the level at which new capital earns its cost means faster growth lowers value. The three cases then do not form a range and the valuation is Not available.
- A case whose discount rate is within one percentage point of long-run growth, such as a low-beta, heavily indebted company when the Treasury yield is high, is unavailable, because its value after year ten would be unstable.
- A year's cash taxes can include one-time payments. Apple's fiscal 2025 payments included the European State Aid charge it had expensed a year earlier, which set the bear case's tax rate at 32.7% and, through working capital, raised the capital per added sales used in all three cases.
- Revenue growth in the tables is as filed. When one of two years has 53 weeks, the table says so, while the forecast and the growth grade compare the two years per week.
- The model uses a constant tax rate. It can miss the effects of past losses that offset future taxable profit or changes in where the company earns its income.
- The forecast holds year-one sales growth within 20% either way. Very fast growers can look expensive when their price reflects growth above that limit.
- The cost of equity adds the share's adjusted beta times a fixed 5% equity risk premium to the Treasury yield. For an operating company with borrowings, the discount rate also weights in the after-tax cost of debt. With the yield above 5% in late 2026, large companies such as Apple, Costco and Amazon traded at prices that imply returns of about 7% to 8%, below the model's 9% to 11%, so their prices sit well above the base value.
- For a bank, loans are the filed total of loans held at amortized cost, which can be smaller than the balance-sheet line that also counts loans held at fair value or for sale. When a bank discloses unrealized losses and no capital ratio that reflects them, its balance-sheet grade is capped at C.
- A bank's model moves return on equity to the cost of equity by year ten and values nothing earned after that, on common book value including goodwill. For a bank that earns well above its cost of equity the three values sit close together and well below the price: JPMorgan Chase's were $182 to $192 a share against a $324 close, and the model found no matching target return on equity in its −20% to 40% search. The three bank cases share one payout rate, the median of the latest years, and differ by return on equity.
- The bridge from the firm's value to its shares adds cash and liquid investments and subtracts borrowings and leases. It does not add stakes in other companies carried among noncurrent assets. Amazon's September 2026 stakes in Anthropic and OpenAI, about $299 billion at fair value, were left out of its December 2026 values, about $28 a share before tax.
- The separate final-quarter sales check assumes the prior year's seasonal pattern continues. Acquisitions, divestitures, the timing of orders and shifts in pricing can all break that pattern. The growth cap can understate unusually rapid changes. The check is omitted when the periods cannot be matched or an extra reporting week changes either period.
- The first forecast period grows the trailing twelve months' sales at the case rate. It does not use the company's own guidance for that quarter, so it can fall short of guidance: Amazon's remaining 2026 sales were $235 billion to $237 billion in the three cases against guidance of $240 billion to $247 billion.
- Historical free cash flow to the firm adds after-tax interest to cash from operations less capital spending. Operating cash flow can add back noncash stock-based pay. The forecast treats stock-based pay as an operating cost. Take care when comparing the two periods.
- The cost of debt is the trailing year's interest over closing borrowings. When borrowings rose sharply during the year, as Amazon's nearly tripled in 2026, this understates the rate the company now pays. Older fixed coupons can do the same: Costco's 2026 rate was 2.35%. A rate below the Treasury yield is labeled **Estimated**, and the range up to that yield must pass the 5% test.
- Métis offers weak, middle and strong cases. It does not offer industry-specific scenarios.
- The summary sets out the investment case and the strongest cited bull and bear arguments. It does not weigh them, rate the stock or give a price target.
- Publication and retrieval dates are shown separately. A saved timestamp only records when the program obtained the page. In a current report an undated page can supply background, but cannot support a sentence about a grade or valuation case. Reports with a historical cutoff exclude undated pages from the narrative.
- Each web page outside U.S. government sites can supply at most 40 quoted words. Further facts must come from other pages or the original publisher, so some market-share and competitor figures can be missing.
- Peer P/E ratios divide each company's latest close by its last fiscal year's diluted earnings per share. Fiscal years end on different dates, and one-off gains or losses are not removed.

## AI research and writing

Research, writing, and checking can each use Claude Code Max or an included ChatGPT model available to the signed-in account. Codex research uses saved filing excerpts, web search, and the source archiver. Automatic filing checks on an all-Codex report require two distinct models that support low effort. Each proposed figure still needs independent agreement and source verification. The published blind-test results describe the model configuration used for that test.

AI models write the reports. Métis checks reported figures and the filed inputs behind its calculations, but the checks can miss errors. Models can overlook disclosures or misread a table. The report links to its evidence and shows the assumptions behind its estimates.

Grades for competitive advantage and leadership can vary from run to run because the research can find different filings and web pages, and an independent checker must accept the evidence each time. [Costco example](results.md#costco)

A weakness reported in a company filing stays in the leadership grade until a later company filing reports it resolved. A news report or a regulator's release that it has ended appears in the text and does not change the grade. JPMorgan Chase's December 2026 report still counted a 2024 consent order that a saved news page reported as terminated in 2026.

If the Claude subscription reaches an included usage limit or signs out during any stage, including the filing readers, the report pauses without spending beyond the subscription and resumes with its saved work once the limit resets or you sign in again. A billing-route, overage, account-change, or archive-integrity stop still ends that run permanently; start a new report to continue.

A report started on an earlier version of Métis and resumed on a later one can publish with its grades or valuation withheld, and pays for both filing readers again. Start such a report afresh. Finished reports from an earlier version open as they were saved.
