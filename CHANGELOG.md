# Changelog

## Unreleased

- Keep a report running when Codex shortens its conversation history. Métis used to mistake that notification for a forbidden tool call.

## 0.4.1 (January 1, 2027)

- Keep distinct company-defined equipment tags separate so an inflow cannot hide a purchase of the same amount under another tag.
- Keep the filed sign while using the same payment amount for capital spending, buybacks and dividends in the first calculation and on replay. Keep net payments when a caption also mentions proceeds. Withhold a purchase that reverses direction when the investing subtotal confirms an inflow.
- Exclude separately identified intangible purchases from the filing readers’ equipment total. Recognize cash labels with nested notes, combined preferred series and reconciled no-par preferred balances.
- Count separately filed financing obligations in the debt minimum. Distinguish redeemable and permanent minority interests and keep each deduction tied to its filing line.
- Read common dividend declarations from annual equity changes. Require a stated binding approach for the bank capital grade. Remove the inference from matching minimums.
- Document the conflicting Medinotec lease disclosures and the buybacks missing from KeyCorp’s payout.
- Ask for later developments, dates, markets and units in reports. State how often historical operating profit missed the forecast range.
- Protect existing reports on resume, allow a new sign-in after a filing reader session expires, and use Métis in the app and launcher.
- Keep rejected figures and unpublished scenarios out of filing validation. Restore the frozen inventory check and use the issuer’s industry in validation.

## 0.4.0 (December 31, 2026)

### Changes

- More companies get a balance sheet grade, such as Oshkosh and Boston Beer, or a value per share, such as Costco. When a quarterly report leaves out the finance leases, their last filed amount now sets how large they could be, if it is less than 400 days old. Before, any liability that Métis could not name counted as a possible lease.
- A dividend that a company has declared but not yet paid is taken off its value and counts in its net debt. Costco's balance sheet of November 2026 still held the cash for a special dividend of $30 a share.
- When more than 10% of the base value rests on an unusual margin in the latest twelve months, the report says so and gives the value without it. Examples are a jury verdict at Boston Beer and a peak in refining margins at Valero.
- Balance sheets that print a subtotal inside a list, as Philip Morris and Lumen do, or a line for each share class, as Snap does, are added up correctly.
- Outside owners' shares that can be handed back to the company are recognised under one more data tag, as at Archer-Daniels-Midland.
- A company to which the SEC gives no industry code, such as Main Street Capital, is research only. Before, it was graded like an ordinary business and got an F for issuing the shares it funds itself with.
- A finding quoted from one of the company's own filings that a research agent opened itself now counts in the grades, by the date it was filed. Before, it was dropped. Eli Lilly's own notice that it had missed its sales forecast was lost this way, so the part of its leadership grade about commitments rested on the good news alone.
- A stated target missed by less than 5% now counts as a mixed finding and not as a failure. Eli Lilly's sales for 2024 came in about 3% below its forecast, and that alone would have made its leadership grade an F.
- Whether a company met a stated plan is judged only from findings that the checker accepted for that purpose. Code used to pair a spending plan with its result by itself, which worked for the wording of one company, Costco, and could count a finding that the checker had refused.
- When the checker finds a statement true and refuses only its grade label, the statement stays beside the agent's answer from another passage, as long as the 40 words allowed from its page cover both. Before, the answer always replaced it.
- A named rival no longer leaves the comparison because other quotations had used up the words allowed from its page. If that still happens, the report gives this reason instead of saying that the claim failed its checks.
- An agent that is asked to shorten a quotation is told how many words its page has left.
- Short-term investments are no longer read as zero when only a note to the balance sheet still shows them.
- An amount that a later filing prints with more rounding is no longer listed as restated history, and no longer keeps the sales of the latest twelve months blank, as at Arthur J. Gallagher.
- More ways to say "in millions" above a table are recognised, so the amounts under them are not refused for having no unit.
- A written table no longer carries a note such as "(in millions)" over amounts that name their own scale, such as $14.781 billion.
- Growth worked out from two filed amounts is not tagged Estimated when a later filing has replaced one of them.
- When two findings quote the same line of a filing, only the first is shown. Eli Lilly's earnings had stood beside its plan for sales as if they were the result of it.
- The limits of the report name the size of the company's markets as an open question when nothing was found on it. In seven industries they also name the most important one, such as the medicines in development or comparable sales.
- A long check by the AI checker is no longer cut off after it has answered. Eight checks in seven live reports were, and had to be repeated. When Claude stops at a limit, the log now says which.
- The share count behind a value per share comes only from a filing's cover, or for a bank also from its balance sheet. A yearly average of diluted shares no longer stands in for it. None of the companies tested had needed one.
- Card companies, brokers and online lenders that file their total as revenues net of interest expense, such as American Express and SoFi, get that total as revenue. Before, only the fees from customers counted: $0.6 billion instead of $3.6 billion for SoFi in 2025.
- Return on equity leaves out profit that belongs to outside owners of subsidiaries. Freeport-McMoRan's for 2025 goes from 22.0% to 11.7%. It leaves out preferred shares as well, and stays blank when the filings disagree on their amount.
- Dividends paid and buybacks are the amounts printed on the annual cash flow statement, where Métis can read it as one table. Before, another data tag could give a part of them: $159 million instead of $9.6 billion of dividends for TransDigm in fiscal 2025, and $400 million instead of $944 million of buybacks for Leidos in fiscal 2025.
- When a company starts to print its amounts in millions instead of thousands, the older and newer filings still agree on a year. Before, Eli Lilly's tax and investment records lost the years that both had printed, and its base value came out at $1,861 a share instead of $1,601.
- When a company files its interest expense with a minus sign, as Walt Disney does, cash flow to all investors stays blank. Before, the interest was subtracted instead of added back, which made Disney's figure for 2026 about $3 billion too low, and a note said that the company had net interest income.
- A bank's report states the yearly return that its share price implies while the return on equity that the base case ends at stays where it was. Before, the two moved together, and U.S. Bancorp's line said 6.6% a year instead of 9.5%.
- More banks get a capital allocation grade, such as U.S. Bancorp and Regions Financial. When Métis cannot read the common dividends that a bank declared for all three years, the grade uses the common dividends it paid, and says so.
- A bank that paid out more than it earned over three years gets no capital allocation grade, because that can be sound when it has capital to spare, as at Wells Fargo. The report gives the share it paid out and the reason. Beside a grade, it now says what the grade measures.
- A bank's table of key figures shows one revenue for each year, and its deposits and total assets for every year. Before, a filed total that adjusts income for tax, or counts it before interest expense, could stand beside the revenue used everywhere else.
- When Métis cannot read a bank's core capital ratio together with its required minimum, the report says that this is what is missing. Most banks get no balance sheet grade for this reason.
- Company names are written as the company prints them in its filings, such as U.S. Bancorp instead of “Us Bancorp \De\”. The names of 72 of the 187 companies tested change.
- A share count that a filing prints in very few digits, such as 1.6 billion, is no longer shown in the table as if it were exact.
- Earnings per share are checked against net income and against the profit left for common shares, so preferred dividends no longer set off a warning.
- The two AI readers get a filing's balance sheet, income statement and cash flow statement under more kinds of title, such as one with the company's name in front, “Statements of Consolidated Cash Flows” or “Statements of Financial Condition”. Before, they missed at least one of these at companies such as Macy's, Johnson & Johnson, AutoZone and TSMC, and those figures went unconfirmed.
- The library opens at once however many reports it holds. Before, it checked each report's filing answers again every few seconds, which took 5 to 8 seconds for a report made by the current version, so a few such reports could keep the page from loading. That full check still runs when a report is opened, and is faster.
- The table of key figures shows cash, debt and total assets for every year for which the SEC's data has them on the same basis as the latest year. Before, the oldest year often stayed blank.
- Companies that report under international standards, such as TSMC, Novo Nordisk and Shell, now show their dividends and buybacks, and their stock-based pay where they file it, with the figures worked out from them. The report says so when a dividend total can include payments to minority owners of subsidiaries.
- When a quarterly report leaves out the finance leases, their last filed amount is now also enough where the balance sheet prints equity on one line, as Macy's does. Before, Macy's got no value per share and no balance sheet grade for that reason.
- When a company revises an earlier year, the old amount that the AI readers took from the earlier report is no longer used. For Macy's fiscal 2022 it stood beside the revised one, so that year was missing from the valuation without a word.
- A control weakness and the restatement it led to are now two matters, each with its own end. Macy's leadership grade was an F because a corrected error still counted as open, although the weakness was repaired and the pay recovered. A repair that no clean audit has confirmed yet is a mixed finding.
- Usual governance terms, such as a director who fails to win a majority having to offer to resign, no longer count as a limit on shareholders.
- One-off gains and charges above a tenth of operating profit are listed beside the profitability grade, such as the $328 million settlement in Macy's operating profit for 2025.
- The line “Cash returned to shareholders” is now called “Dividends paid plus share repurchases”, which is what it adds up.
- Growth in sales is shown when a foreign company stops using one of its two revenue labels. TSMC's 31.6% for 2025 had stayed blank.
- A web page that says “Issued on” in front of its date is dated, so a company's own announcement of a plan can count in the grades.
- The reasons for giving no valuation to foreign companies, utilities, property trusts and insurers are in plainer words, and the note under the rival table mentions the proxy statement only where a rival was found there.
- When a filing reader answers one question twice, only that question is lost. Before, all the questions sent with it were.
- The checker sees the headings and units above a table on a web page, and not only the row that a claim quotes.
- A web page that prints one plain date beside its headline is dated by it. Before, such a page counted as undated, so its facts could not support a grade.
- A finance lease that only a note places inside other liabilities is no longer looked for. It mattered to one of the 187 companies tested, a real estate trust that is research only.
- An unfinished report can be resumed after an update that changed how filings are read. Before, it could stop and ask for a new report, although its paid answers were still good.
- A report left unfinished on an earlier version no longer loses points because its old grades do not match the figures read again.
- Buybacks filed only under the tag for all equity are read, as at Sherwin-Williams, Aon and SLB. Their share count grade no longer stops at C for that reason.
- Capital spending is found on more cash flow statements, such as Verizon's, Ralph Lauren's, Knight-Swift's and Graphic Packaging's, which file it under unusual data tags. The printed line must name all capital spending, or one kind of it beside another spending line, as at Churchill Downs, Western Union and Macy's. Their cash generation had been too high because a part was missing.
- Cash flow statements whose totals cover only continuing operations are read line by line like any other.
- Revenue is read from more income statements: those that give earnings per partnership unit, or only from continuing operations, as Ares Management, Energy Transfer and Monster Beverage do. Ares's 2025 revenue goes from $4.8 billion to the printed $5.6 billion. Quarterly income statements are read the same way.
- A full-year amount in a quarterly report no longer replaces the annual report's, as it did for McEwen's 2025 profit, unless it restates the company's whole year.
- Outside owners' equity is worked out from the balance sheet when it prints equity both with and without them, whatever the data tag, as at Hewlett Packard Enterprise. Partnerships are not covered yet. A small equity line that may hold it, as at Eli Lilly, no longer keeps the value per share blank. The report says how much it could change the value.
- Companies whose income statement prints no operating profit, such as Pfizer, Eli Lilly and Nucor, now get one, worked out line by line from the statement. Their profitability, business and valuation letters no longer stay blank for that reason. Lines that can hold operating costs, such as one called only “other”, can still withhold them, and the report says so.
- Working capital and depreciation are read from the lines of the filed cash flow statement, once those lines add up to its printed total. More companies get a value per share, such as Microsoft, McDonald's, Procter & Gamble, PayPal and Nucor. Lease and commission costs now offset payments that a company files under a data tag of its own, as at Kroger and Salesforce, and bad debts offset the receivables they belong to.
- Assets obtained through finance leases count as capital spending in the forecast. Leaving them out made the values of heavy users of such leases too high, such as Microsoft.
- The value per share is withheld when the bull value would be more than five times the base value. Chevron's cases ran from $36 to $865 a share after one spring of high oil prices.
- Debt that a company reclassified as due within a year, as Rite Aid did before its bankruptcy, is read in full.
- More balance sheets and share counts can be confirmed: common stock printed by class, and a share class that ended years ago, as at GoDaddy.
- Companies that report in their own currency and translate the latest year into U.S. dollars, as JD.com does, get their filed figures and fundamentals grades. Before, such a report found no usable figures.
- Profit before tax is read from its printed line when the company gives that line an unusual data tag.
- Preferred shares that are only authorized, with none issued, no longer leave the balance sheet unconfirmed. Neither does a line with an amount only for an older date, or redeemable owners' equity that was last filed as zero.
- Segment profit no longer stands in for a company's operating profit. Disney's profitability had been graded on it, a B at 18.4% of sales instead of a C at 12.6%.
- Lease and sales-commission payments no longer count as new capital when operating profit already bears their cost. Values had been too low for companies such as Crocs, whose base case goes from $184 to $189 a share.
- When one matter decides the leadership letter, the report names it and gives the letter without it.
- A rival's operating margin is left out of the table when it rests on lines that can hold operating costs.
- A report left unfinished on an earlier version reads the company's filed figures again under the current rules. It keeps the filing readers' answers that still apply.
- The value per share is withheld when the base case would have new investment earn less than it costs for ten years, as in a building boom. The few years used cannot show whether such spending pays off. Before, Amazon's report showed values of $0, $40 and $72 beside a price of $274.
- The findings beside the business letter are the latest one of each evidence area. An order still in force comes before one that a court or regulator ended, and an ended one says so.
- Sales by insiders that the SEC's ownership pages split into many rows are added up for each person and year, with the dates of the first and last sale, before the research reads them.
- When the check refuses a sentence, the rewrite is told which facts only that sentence carried. A publisher with a digit in its name, such as NY1, no longer costs a sentence.
- The run folder no longer holds `assumptions.json`, a copy of what `valuation.json` contains.
- Settings lists the models that the installed Claude Code and Codex CLIs offer, so new ones such as Claude Opus 5.6 appear without a Métis update. Report stages, the filing reader and `switch-model` accept them. The defaults and the automatic filing pair stay as they were.
- **Limits of this report** counts the research questions that ended without a supported answer and names the important ones, such as pending legal decisions, debt maturities and current guidance. It also counts the questions that a research agent closed as not applicable. Research agents now say why they could not answer a question. `python tools/question_coverage.py RUN_DIR` prints the same counts for saved runs.
- A page on a U.S. government site can show that a filed weakness ended, as a later company filing can. A news report that it ended appears beside the finding and leaves the grade unchanged.
- Beside the business letter, the report gives the letters that no points and full points for the missing parts would lead to. Beside the valuation letter, it says when a price 5% lower or higher would change it or leave it blank.
- When the base case taxes profit below the 21% U.S. federal rate, the report also shows its value at 21%. The valuation letter and values are withheld when the forecast's growth may come from acquired businesses, unless the letter is an F even so.
- The appendix calls its source list “Sources of all accepted evidence”, because it includes sources that the text does not cite.
- Price returns and trend grades use the same trading dates. The 52-week range and dividend yield keep their own cutoffs when the anniversary falls on a weekend. A missing peer quote or damaged dividend history leaves the other measures available.
- Peer comparisons count each issuer once across share classes. Bank reports use a consistent definition of revenue and margin throughout the report. Bank ratios and valuations now check the same equity balances.
- Reports can reconcile debt listed by borrowing type. Conflicting balances, mismatched periods and currency changes block the affected calculations.
- Balance-sheet checks distinguish note numbers from amounts and count liability subtotals once. They can verify preferred equity even when the filing also breaks down borrowings by business segment.
- Filing downloads reject incomplete responses before replacing saved data. A company search returns promptly when the SEC pauses requests, and an empty filing refresh clears its obsolete source reference. Resumed reports respect filing exclusions whether the SEC accession number contains hyphens or only digits.
- The cover dates the model values and shows how far the closing price is from the nearest available case. The report compares the price used for grading with the earlier model inputs when the dates differ.
- Operating-company cases show the share of operating value from cash flows beyond the forecast. Where relevant, they also show the effect of a sales decline leveling out or new investment earning the cost of capital.
- The annual forecast distinguishes reported sales from projected sales in an unfinished fiscal year and labels annualized bank returns. When comparable filings support it, a second full-year sales estimate uses the previous year's final quarter.
- Insurers, real estate investment trusts and chip makers get their own research questions: underwriting, reserves and capital; leases, occupancy and funds from operations; process technology, capacity and the industry cycle.
- Research agents are asked for one fact per claim, with every part of the statement in its own passage. Compound claims made the first check drop two thirds or more of the claims and cost a repair round.
- Share classes with a fixed conversion ratio, such as Berkshire's Class A at 1,500 Class B, are counted together in the listed class's shares. The ratio must come from the company's own filed share count in class equivalents, reconciled on every date it is filed, or from per-class diluted EPS that keeps one whole-number ratio in every period. Per-share values and the share count were withheld for these companies.
- A balance the company files only by segment, such as Berkshire's cash, stays missing. It is not summed into a company total.
- Insurers are checked for the key figures their statements have under SEC Regulation S-X Article 7: equity and cash in place of operating income and long-term debt, which an insurer's statements do not present.
- Revenue growth and share dilution are graded for insurers, REITs and other companies on the research-only route. Margins, cash flow, leverage and the business grade stay withheld there.
- A moat finding about one business of a company with several counts only when that business is at least a tenth of revenue or operating profit, a Métis scoring convention. A move under one percent in one quarter is not a finding. Lawsuits, verdicts, accidents and disasters no longer count as missed plans.
- `python -m metis_lite switch-model RUN_DIR STAGE MODEL` moves the research, writing or checking stage of an unfinished report to another model of the same subscription, such as when one model reaches its usage limit. The switch is recorded with the report's settings. The filing reader's pair stays fixed, because its sealed answers are keyed to that pair.
- The profitability grade uses the operating margin of three fiscal years together and names them, so one charge or one very good year no longer decides it.
- Asset managers, insurance brokers, property agents, exchanges and similar fee businesses can get business grades. When the filed balance sheet shows deposits or other money held for clients above 5% of total assets, the grades stay blank and the reason names the line.
- The capital allocation grade of companies other than banks is now called share count change, which is what it measures. Credit for buybacks grows from 90% to 100% free cash flow cover in place of a jump at 100%, and the report prints the cover or names the amount it could not read.
- The balance sheet grade of a company that loses money and burns cash takes the years of cash left into account. With less than two years it cannot be above a C, and with less than one it cannot be above a D.
- A good finding filed under two evidence areas now counts in one of them. Before, it left both areas without a grade. Several findings of one direction from one web page count as one in competitive advantage.
- A share count filed at the wrong scale, such as 716.4 shares for 716.4 million, is no longer used in values, grades or tables.
- One adverse evidence area no longer gives competitive advantage an F while the other two are unknown. Its findings are still shown.
- An unfinished report whose values or grades came from earlier rules is valued and graded again when it resumes, and keeps its research. A finished one keeps its published file.
- The same operating margin earns the same profitability grade in every industry except general merchandise and food stores, and the report names the scale. Software, chip, machinery and car companies had scales of their own that similar companies under a neighboring industry code did not get.
- Every report shows all of its sections. A section without checked text says so, and **Limits of this report** names each subject, such as debt or upcoming events, for which the report shows no checked fact.
- Métis no longer asks Yahoo Finance for a company's total market value to compare with its own. Yahoo returned no such value for any company tried, so the comparison never ran.

### Fixes

- The checker sees the name of the segment a table row belongs to, and the years and units of a quote that spans a heading and its row. Units stated once for all notes, as Kroger does, are recognised. A quotation is no longer lost when a second one from the same page is refused.
- The writer can explain the bear and bull values with the amount per share that each changed input alone adds to or removes from the base value. Before, it saw only differences without a unit.
- A paragraph heading is judged on every paragraph under it, and one repaired sentence no longer costs a section its other repairs.
- True statements are no longer refused for naming a credit rating with its agency and debt, a month whose day the source prints, or two figures of one foreign company.
- A report whose filing reader was stopped by a usage limit under version 0.3.0 or earlier can't be resumed. Start a new one.
- **Limits of this report** counts the web pages that the research could not open and names the official sites among them.
- When a report shows no values, its text no longer describes bear, base and bull scenarios. The writer was given the unused assumptions, so a report on Deere described sales falling for ever although no valuation was made.
- A segment total that an old filing tagged as the company's operating income is dropped once a later filing tags it as a segment total. Deere's operating margin, EBITDA and interest cover were built on such a total.
- Foreign companies that file property and intangible purchases as one line, such as SAP, get a cash generation grade. Their report said that no capital spending was filed.
- Companies that file one earnings per share for all their share classes, such as Alphabet, Meta and Nike, get a share count and values. Their report said that the filings lacked a complete share count.
- A company whose share count is supported by its earnings per share can get a valuation letter. Those figures were never counted as evidence, so the letter stayed blank with an untrue reason.
- When Métis could not work out a figure such as debt, cash or a bank's capital ratio, the reason under a blank grade says so. It no longer says that the filings lack it.
- The amount paid for other businesses uses the goodwill that the filings say was acquired. Before, a rise caused by exchange rates counted as purchases, as for Equinix in 2025.
- Growth and cash generation are graded only up to the latest fiscal year. When that year's sales were missing, they were graded on older years: Geron got an F for its sales of 2020 to 2023 while its new drug was selling. No value starts from an older year, and the table of rivals no longer calls one the latest.
- Money a company received for a share of its future royalties or sales counts as debt, as U.S. accounting rules require. It was missing from net debt, and its cost made the rate on the other borrowings look twice as high.
- A weakness that a company repaired no longer counts as open because later filings repeat both in their risk factors. Geron's leadership grade was F for a control weakness that its auditor had confirmed as repaired.
- When a valuation is withheld, the report keeps the net cash that it worked out. Every loss-making company was told that its debt and cash “were not established” when they were. Its enterprise value over sales is now shown, and the discount rate leaves out its cash.
- Free cash flow, EBITDA and interest cover are worked out for a year whose total sales are missing, and no chart of sales stops at an older year.
- A web page that is kept up to date carries the day of its last change beside its first date. A market-size page updated in August 2026 was described as “dated February 17, 2020”.
- Reports on drug makers now research the main trial result and serious side effects of each main product, and which uses a rival's sales cover. For every rival, the research asks which one-time item made up much of its latest revenue or profit.
- The month-end price chart shows cents for a share under $10.
- Long-term marketable debt securities filed under the name that leaves out accrued interest count in net cash. Geron's $51.0 million was left out.
- For a company with a large finance arm, the report gives that arm as the reason for the missing valuation, and the grades that rest on free cash flow say that it is included.
- A result that met a stated plan is printed with the plan. When no enterprise value can be worked out, the report no longer says that the share count is missing. A report whose cost is not fully known says so in words.
- An SEC address that does not exist no longer stops a report. The SEC answers some with “403”, as it does when asked too often, and Métis then paused all its SEC requests for 10 to 70 minutes. A research agent now hears at once that the page could not be opened.
- Reports on drug makers now research what happened to sales after earlier products lost protection. That question was never given to an agent.
- Debt and cash read every balance-sheet line that its caption or tag identifies, such as Beyond Meat's three borrowing lines, Delta's fuel card obligation and Boeing's short-term investments. A borrowing line that cannot be placed withholds the whole amount instead of leaving a partial one.
- Withdrawn accounts (Form 8-K, Item 4.02) withhold the financial grades and the values, a bankruptcy (Item 1.03) withholds the values, and a signed cash purchase of the company withholds the valuation letter. The report gives the date and the reason.
- Finance leases with their own balance-sheet lines are always deducted, and leases that a debt line names are not deducted again. Financing obligations count as borrowings. A company whose only mention of finance leases is a combined debt tag no longer gets a possible lease claim worth billions. Finance arms such as Harley-Davidson's, Ford's and GM's are recognized.
- A company that moved to a new SEC number and has no annual report there yet, such as ExxonMobil, stops with that reason and the date.
- The test of whether stakes in other companies would change the valuation letter reads the balance-sheet line, or the notes when no line shows them, and states the amount as a minimum. It now covers Alphabet, Amazon and Nvidia.
- A checked passage is printed once under its factor. When the forecast years use more cash than they bring in, the report says that all of the value comes later instead of printing a share above 100%.
- Capital spending printed in two tables of one filing is deducted once. Harley-Davidson's was deducted twice, which lowered its cash generation and business grades.
- A one-time payment inside working capital, such as Coca-Cola's tax deposit, no longer counts as capital that sales growth needs. The increase counts up to the sales added in the same period.
- A purchase in the first year compared no longer withholds the values, because the forecast uses no growth from that year. The amount paid for businesses follows the cash flow statement.
- When reported sales fell, the report says that the lost sales of a business count as a decline if the company sold one.
- A bank that paid out more than it earned keeps that year in its payout rate, held at 100%. Before, an older year took its place and the report called it one of the latest.
- An amount written with a currency code, such as “EUR 36.8 billion”, can no longer be restated in dollars. Before, the currency check read only symbols such as € and C$.
- When an input for the values is missing, the report says that Métis could not establish it. It no longer says that no evidence supports it, because the filing can hold it in a form that code cannot read.
- **Limits of this report** calls a question “not fully answered” instead of open, because another section can hold part of the answer. It also counts the questions that the research answered only in part and names the important ones, such as the next results date and market shares. One checked fact no longer hides that the rest was not found.
- Charts draw every bar after a year with a loss, and two dates in the same year get different labels.
- A table no longer disappears because Métis rewrote an amount in another scale. A refused table heading or row label is named in the repair request instead of the cells under it. The “Next results release” row stays, with “Not found” when no date is supported.
- Each rule that withholds a grade or value gives its own reason. When only the bear or bull case is missing, the report and the report list say so instead of calling the whole valuation unavailable.
- The search of filings for leadership weaknesses also finds fines in other currencies, penalties, consent decrees, prosecution and integrity agreements, warning letters, votes written as words, shares without votes, staggered boards and controls that were not effective.
- That search now also finds share classes with a small fraction of a vote and boards described as members divided into three classes.
- Dilution is no longer measured on a share count rounded to figures such as 1.8 billion, or on one that includes shares the company bought back and holds. Boeing showed no dilution for that reason.
- One sentence dropped as a repeat no longer costs its paragraph the heading or the report a repair request. A claim with an empty passage is refused instead of stopping the run.
- The checker now sees the line a web claim quotes from above its passage, when code finds it there. The report does not print it.
- A web page is dated only from its own article. A promoted story's date is no longer used, and a page with conflicting dates is undated.
- Laying out a finished report from an earlier version again keeps the published file when its grades no longer reproduce under the new rules. Text that only the new checks accept appears in new reports.
- An amount is refused when its digits match the filing only at another scale, such as “$81,412 million” for “$81,412 thousand”. A table title that states a figure, such as “Net sales of $812M”, no longer passes as a product name.
- An amount in Canadian, Australian, Hong Kong or other dollars no longer supports the same amount written in U.S. dollars.
- Named competitors now come before pay peers in the rival table, which holds up to eight companies. The note under it names each rival left out and why.
- A rival's ticker is used only when it belongs to the company named. A business inside a larger company, such as GEICO or AWS, no longer shows the whole group's figures, and the note names the company its ticker belongs to. P/E is no longer shown where the quoted share is a depositary share.
- Beside a bank, a rival without net interest income shows its filed revenue, marked as such. A bank beside another kind of company is marked too. Growth that compares a 53-week year with a 52-week year is marked in the rival table.
- A repair request gives the true reason a context line was refused, and the log counts refused lines.
- A company whose fiscal year ends near February 29, such as Rite Aid, no longer stops the report with a date error.
- On Windows, two reports that download filings at the same moment no longer stop with a permission error.
- The growth grade is checked against what the filings show the company paid for other businesses, not against the wording of one sentence. It is withheld only when leaving that amount out of sales would lower the letter, and the report then gives both letters. Shrinking companies keep their F. Banks get the same check.
- Share counts, equity and revenue that agree in value are no longer refused because their internal names differ. More companies have dilution measured on year-end share counts over three years.
- Updating Métis while it is open no longer empties the model lists in Settings. The running app keeps the page it started with, and opening Métis again replaces it with the new version. Open pages then reload, and a report in progress keeps running. An app that was updated but not opened again asks for that before it starts a report.
- A version from before this change can't be replaced this way, so the new one opens at the next address, such as `http://127.0.0.1:8643/`. Settings at the old address says so.
- Opening Métis several times at once leaves one copy running. On Windows, two or three could share one address. On a busy computer, a copy that was slow to answer was taken for another program and a second one stayed open. When another program has the address, Métis opens at the next one.
- Settings no longer stays at “Checking…” after a failed Codex connection check. A temporary file left by Claude Code no longer hides its model list. `switch-model` refuses a newly released Codex model that lacks the effort the report uses.
- Settings opens without waiting for the Codex connection check. The connection status and model lists fill in when the checks finish.
- A valuation uses one date for its forecast, discounting and net cash. When only an earlier fiscal close has comparable sales and operating profit, the net cash of that close is used. The values are withheld when the gap, or shares issued or bought back since then, could move the middle value by more than 5%. The test counts debt, and the report says when the filings do not allow that comparison.
- Values are withheld when options, awards and convertibles would lower the value per share by more than 5%, or when the company has a large finance arm, which the model cannot value separately.
- The forecast measures new capital in every year sales grew, including a year with a loss or an unusual tax rate, counts the sales added next to a 53-week year per week, and reads a company's own working-capital line in the direction its statement prints. A report saved by an earlier version keeps its values and cannot be laid out again.
- Cash taxes set the forecast's tax rate only when they cover the latest three years, and a small result printed below the tax line no longer discards them. The report says when and why the filed tax expense is used instead.
- Sales growth and new capital in the forecast count the months since the last fiscal year, both or neither. Before, only the opening sales and margin did.
- The cost of debt is interest over average borrowings and never below the Treasury yield. A doubtful rate is tested in the direction it can be wrong, so ordinary older debt no longer hides the values of a sound borrower, and a weak borrower is tested up to its cost of equity.
- The discount rate leaves out the cash that the model adds to the value of the business separately. Companies with much cash get a higher rate and lower values.
- Under “What would match the share price?”, the report sets the yearly return the model requires beside the one the price implies, and says when a price lies above or below every value tested instead of “No single match”. Growth in the forecast fades with time, so the value no longer drops as a fiscal year runs on.
- The limits of a report with values say how often past results ended inside the range of the three-year cases.
- Filed long-term investments left out of the values are stated per share, after the securities of the same date that the values count, with a link to the filed amounts. The valuation letter and values are withheld when adding them would change the letter. When the filed amounts conflict, the report says the investments are left out.
- When the valuation letter is withheld, the writer and the sentence checker no longer receive the case values, so the text cannot state a value that the report leaves out.
- Provider output that is cut off or unreadable no longer ends a run for good, unless the damaged text shows paid use. Signing out of Claude or reaching its usage limit no longer counts as a failed attempt at a stage. A timeout does, unless the usage limit was reached first.
- A Codex research answer is saved before its pages are archived, so a failed download no longer pays for the answer again. A repair that failed twice leaves the original rejections in place and the report continues.
- Moving research to another model gives the areas that had failed a new try.
- A rerun that cannot start because of a sign-in or run-history problem no longer removes the finished report. Once a step is being redone, the old report goes, as before. A model cannot be switched while the report is running.
- Dropped quotations give back their words to the page's 40-word allowance, and claims that were waiting for it are checked. An agent that uses one ID for two claims no longer loses the second. A repair can change only the claims it was asked about. A claim whose page was never saved can be repaired.
- When a checker answers twice for one claim, the rejection counts. When a passage appears more than once in a filing, the checker sees the headings above each copy, up to four, and is told when there are more.
- A sentence is removed as a repeat only when another sentence in the section holds all of its words in the same order. The sentence checker also reviews paragraph headings.
- When a web page and the company's own filings give the same large amount, the writer and the checker see what the filings say about it.
- A web page is judged by the address it ends on after a redirect. An undated page saved more than a day after the report's date no longer supports the text.
- A report needs four named rivals with at least one verified figure each to be Final. Rivals without figures no longer count.
- Companies listed on Cboe's own exchange get a closing price, price trend and P/E. The SEC and filing covers name that exchange in ways Métis did not know.
- When the market value is missing, the report says that no filed share count could be matched to the close. Before, it said that the price could not be verified, even beside a verified price.
- On a computer screen, the price, key figures and quarterly tables no longer hide their last columns.
- A date printed as 03/31/2026, as in ownership filings, supports the same date in words. A date with two readings, such as 03/04/2026, still supports neither.
- Exchanges, brokers, asset managers and similar companies get a note under their key figures and rival table: cash flow can include customers' money, and revenue and margins can include fees passed on to others. Research agents are asked for such money in the latest year to date too.
- The key figures show current borrowings when a filing gives them, not only the current part of long-term debt.
- An old order or fine counts against leadership only when the passage shows its year or that it is still open.
- A report without a valuation no longer prints a table of missing multiples, and it names a strongest and a weakest factor only when their scores differ.
- **Limits of this report** says that part of an answer is missing, and its topics name analysts' estimates and refinancing, which it had left out.
- A table cell that failed its check says so instead of looking like missing data, and a cell for which nothing was found says “Not found”.
- Beside an adverse finding, the report shows what else was checked about the same event, such as a court ruling that cut or annulled a fine. Before, Amazon's two European fines appeared in the grades without the rulings that the report's own risk section gave.
- A true finding whose grade label is refused goes back to its research agent once. If the label still fails, the statement stays as ordinary research. The same holds for a finding from an undated web page, which was lost before.
- When the values leave out long-term investments, the cover says so and the report gives the bear, base and bull values with them. A bear value of $0 now says that debt and other claims exceed the value of the business, not that the equity is worth nothing.
- The check of the base case at a 21% tax rate keeps the model's own rule that new capital after year ten earns at least its cost. The text on the bear case says that new capital can earn less than it costs.
- A grade can draw on filings outside the narrative. The evidence panel now resolves those extra records, including bank capital, credit quality and payout figures, against the original filing data.
- Source links open the specific SEC filing when the filing identifier is known. Web citations distinguish the publication date from the time the page was saved.
- The report identifies assumptions calculated by the program, distinguishes ungraded evidence from a zero score, and avoids repeating the same filing under a calculation.
- The price chart retains fractional prices for low-priced shares. The maximum drawdown calculation now tracks the running high in one pass.
- Partial reports identify a missing check in the library and sidebar. A saved report with a failed check cannot appear as Completed. Malformed claim rows or web source records in a report with filing-reader evidence no longer prevent the library from loading. Métis also checks the contents of newly published HTML files when reopening them, including changes that leave the file size unchanged.
- The `layout` command preserves a report from an earlier format when it cannot reproduce the valuation or scorecard. It explains incompatible saved evidence without a traceback.
- Cash-flow history, business grades and valuation now use consistent capital spending. The reader recognizes qualifying capital-improvements lines, checks separately reported depreciation and amortization, and reconciles signed company-specific working-capital changes.
- The balance sheet recognizes debt that already includes finance leases and checks the listed share class before using class-specific earnings. Conflicting conversion ratios block a combined count. The reader recognizes long-term convertible notes and checks amounts split between related and unrelated parties before totaling borrowings.
- Scorecard findings need a matching independent verdict. A repeated passage counts once. Saved filing evidence from earlier releases remains usable when its original checks still match.
- Checkers reuse the normalized text of recently cited sources while the content is unchanged. Publication rechecks whole numbers and words, including short financial table cells.
- The report and forecasts use consolidated revenue when a filing also lists a contract-sales component. Capital spending totals link to each contributing line.
- Filing comparisons use the printed scale. Trailing cash flows keep fiscal years separate from rolling twelve-month columns. P/E stays blank when the latest year lacks usable diluted earnings.
- A share count that changes by less than half a percent a year counts as flat for capital allocation, instead of grading Taiwan Semiconductor's 0.0025% a year a D.
- Share growth is not graded for REITs, funds, business development companies and blank-check companies, which grow by issuing shares.
- Micron's working-capital changes are read: a "Change in" heading counts like "Changes in", and a small "Other" line printed under it counts when its filed amount matches. Its reinvestment had been unobserved.
- A withheld balance sheet grade names every balance that could not be established.
- `switch-model` refuses the filing reader and checker stages, refuses a hand-edited switch that doesn't follow from the saved models, and writes the new settings in one step. A switched codex stage keeps its earlier stage history valid.
- Per-class EPS in cents no longer passes as a whole-number class ratio within rounding, and a class-equivalent total without the second class it converts to is refused.
- Earlier share counts stay as comparisons when the count is in listed-class shares, divided by the same ratio.
- A 10-K that prints its Items out of form order, such as a cross-reference 10-K, keeps every Item. A table row after an Item heading is no longer taken for a contents row.
- A 10-K or 10-Q is split into Items in the form's order. A stray Item heading inside another Item, such as a statements index listing "Item 1" inside Item 8, no longer takes over that Item, and contents rows are skipped. Realty Income's statements had been saved as Item 1 with its business section inside Item 9C, and Berkshire's quarterly discussion was cut to its first pages.
- A cost of debt below the Treasury yield, from older fixed coupons or borrowings that rose during the year, is labeled Estimated. The range up to that yield must pass the 5% materiality test.
- A trailing-twelve-months total is withheld when its prior-year interim was restated after the fiscal year, so it no longer mixes two bases.
- Statements in a 10-KT or 10-QT transition report are read.
- Stock splits after the report's cutoff no longer adjust the saved prices.
- A missing bear or bull case is shown as unavailable, with what it counts as, instead of as a value.
- Scorecard evidence matches passages the way the checker does. A number cut from a larger one, such as 5 million from $1.5 million, no longer counts as found.
- The report's number check no longer lets a year, such as 2025, vouch for a dollar amount such as $2,025.
- Negated disclosures, such as "no material weaknesses", no longer count as adverse findings.
- A filed figure is credited to the readers that located it.
- An SEC contact that an HTTP header cannot carry is refused when it is saved, not on the first request.
- Log redaction no longer corrupts the filing reader's event stream, and only secrets of 16 characters or more are redacted.
- The report's embedded evidence escapes every `<`, so a filing passage cannot end the script block.
- The filing reader no longer stops on usage limits it has not hit.

## 0.3.0 (December 2, 2026)

### Upgrading

- Reports made with an earlier version open as they were saved. A report that was started but not finished on an earlier version should be started again.
- The sample reports are now Amazon and JPMorgan Chase from December 2, 2026. The Costco sample was removed.

### Research and forecasts

- Competitive advantage and leadership are graded from checked findings in the company's filings and dated web sources such as news, regulators, courts and industry data. A competitive-advantage area needs at least two findings. A leadership area takes its worst finding. Findings carried from an earlier report can lower a leadership grade but no longer sink a competitive-advantage area.
- Forecasts are built from the company's own latest years: growth, margin, tax and reinvestment. The discount rate comes from the dated Treasury yield and the share's beta. An input with no supporting evidence shows no value. Cash flows are discounted from the middle of each year.
- A dated price and trading block, a price-trend grade and peer P/E ratios.
- A bank is graded on all seven factors and valued on residual income: return on equity fades to the cost of equity by year ten, and all three cases use the median payout. Its pages show price to book and a forecast of equity, return on equity and residual income.
- A company that returns cash only through buybacks is no longer capped on capital allocation.
- A missing valuation range is listed under the report's limits, with the reason.

### Reading the filings

- About one filing-reader answer in seven was discarded because the reader added notes after it. These answers are now kept.
- A borrowing printed in brackets is read as an amount, not a negative number.
- A share count that both readers confirm keeps its stock listing.
- Exhibits of a filing a company made jointly with its subsidiaries are saved under the company's own address.
- A cited source with a description appended still matches its saved file.
- The Federal Reserve backup for the ten-year Treasury yield is retried when it fails.

### The app and the report

- The evidence panel separates a source's origin and title with a dot instead of a question mark.
- A finished report's progress page says the report is ready, shows its status once, and shows the cost without gaps in the number.
- Plain wording, dates in words, and the cover's closing price always shown.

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
- The README screenshots were taken again from the current app.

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
