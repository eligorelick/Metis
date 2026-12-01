# Methodology

## How Métis checks a report

Métis starts with company filings from the U.S. Securities and Exchange Commission. It checks reported figures for the right company, period and units. For calculated figures, it checks the filed inputs and shows how it used them. The report identifies the source and date of market observations, such as closing prices and Treasury yields. Model estimates are labeled and the report explains what they depend on. When two AI models look for a figure in filing tables or notes, they must agree on what it measures and where it appears.

AI models write the report. A separate check compares written claims with their sources. The report links to the evidence so readers can check it themselves.

A report is Final when it passes the app’s checks, includes all required information and every available grade, and shows only content that passed an independent check. When the app withholds a grade, the report gives the reason. The appendix counts draft sentences the app removed. A separate review can still find mistakes in a Final report. [Costco example](results.md#costco)

## The business grade

Métis grades five financial factors. It looks at growth, profitability, cash generation, the balance sheet and how management uses capital. For banks, it uses loan losses in place of cash generation. It also grades competitive advantage and how leaders run the company.

Cash generation uses free cash flow: operating cash flow minus capital spending. Capital spending is every filed purchase of property, plant and equipment plus capitalized software, as standard free-cash-flow practice defines it; purchased intangibles such as patents are excluded.

- **Net sales.** When the filed amounts show that sales less excise taxes equals net sales, Métis uses net sales.
- **Share classes.** Métis adds share counts one for one only when every outstanding class has equal, nonzero filed diluted earnings per share for the same period. Otherwise it withholds the combined count.
- **Interest cover.** Métis divides operating profit by net interest expense. It leaves the figure blank when interest income exceeds interest expense.
- **Acquisitions.** Growth uses reported sales when the acquired sales a filing quantifies are under 5% of the year’s sales. A larger acquisition, or one the filing does not quantify, leaves the growth grade blank.
- **Operating profit.** When the income statement prints no operating profit, Métis works it out from gross profit and the filed operating lines. It keeps the result only when it reconciles to profit before tax through the filed interest and other non-operating lines.
- **Display precision.** Métis adds decimal places as needed to keep the displayed figure within 2% of its underlying value. Very small nonzero percentages can exceed that tolerance. [Precision limit](limits.md#why-a-grade-can-be-blank)

The business grade is one letter. It averages the factors and evidence areas that could be graded, by their weights, and leaves out the ones that could not. Under the letter, one sentence says how many of the seven factors were graded and which parts were not, and why. When fewer than four of the five financial factors can be measured, the report leaves the business grade blank and says why. Valuation and price trend have their own grades.

Moat and leadership evidence is graded in five-point slots: customer retention, pricing, cost and distribution, controls and audit, shareholder rights and related parties, and delivery on commitments. The research looks for this evidence in the company's own filings and on the web, such as news reports, regulators, courts and industry data. A web page counts only when Métis saved it, the quoted passage appears in it word for word, it names its publisher and it was published by the report's cutoff date. Another company's filing never counts. An independent checker must agree that each finding shows an advantage or a weakness, not just a fact. A slot takes the lowest reading among its checked findings, so one adverse finding outweighs a favorable finding about something else. If checked findings read the same event both ways, the slot takes the adverse reading. Métis also searches the latest annual report and later filings for passages that may show a weakness. A slot with such a passage that the research did not review is left out of the grade, unless an adverse finding already scores it.

## The valuation model

Métis estimates what a share could be worth under a weak, middle and strong case. For most companies, it projects future cash flows and estimates what they are worth today. It adds eligible cash and investments and deducts debts and other claims before estimating value for common shareholders. For deposit-taking banks, it starts with book value for common shareholders and adds the estimated value of future earnings above the shareholders’ required return.

Every forecast input comes from the company's filings or from dated market data. No input is a fixed number chosen for every company, and none is chosen to match the share price. The report's assumptions table states each rule beside its values.

- **Sales growth.** Year one grows at a rate from the company's latest three years of comparable sales growth: the lowest for the bear case, the middle one for the base case and the highest for the bull case. A rate beyond 20% either way is held at 20%, because such rates rarely last. Growth then moves in equal steps to the long-run rate by year ten.
- **Operating margin.** Year one starts from the latest year's margin, which is the trailing twelve months when a quarterly filing is newer than the annual report. The margin moves in equal steps by year five to the lowest, middle or highest margin of the latest three years. A single unusually good or bad year therefore cannot set the base case, and the base case does not assume a fall from today's margin unless two of the latest three years were lower.
- **Tax rate.** The highest, middle and lowest rate of the latest three years. Tax uses cash taxes paid when three years support them and otherwise the basis with more years, preferring the filed tax expense on a tie, because one year's payments can fall in a different year from the profit they tax.
- **Reinvestment.** Each added dollar of sales needs new capital: capital spending less depreciation plus the increase in operating working capital. Through year ten the forecast uses the company's own record, the new capital it put in per dollar of sales it added over its latest three years. Capital is tied to growth, so a company that is investing ahead of growth carries that cost only while it grows.
- **After year ten.** In the bear case, new capital earns no more than the cost of capital, as if competition had removed the company's advantage. The base and bull cases keep the company's own record, since no filing shows when an advantage will end, but never earn less than the cost of capital.
- **Long-run growth.** From year ten, sales grow at the ten-year Treasury yield on the model date, the market's rate for a long-lived nominal investment and the usual ceiling for growth that lasts forever. A case whose year-one growth is lower keeps that lower rate, since a slower company is not assumed to speed up.
- **Discount rate.** The dated Treasury yield, the share's beta against the market with an equity risk premium of 5%, and the cost and amount of borrowing. The same rate applies to all three cases.

Métis takes the increase in operating working capital from the filed subtotal. Without one, it adds every line printed between the statement's "Changes in" heading and its operating cash flow total, once that total equals the filed operating cash flow and each line carries a recognized tag. A year in which depreciation and released working capital exceed capital spending counts as no reinvestment, and shrinking sales release no capital in the forecast. When the latest three years show no net sales growth to measure reinvestment against, new capital earns exactly the cost of capital from year one.

A company with only one or two filed years uses the years it has and the report names them. One year gives the same value in all three cases. An input with no supporting year leaves the valuation **Not available**, and the report gives the reason and shows no bear, base or bull value. A case whose margin would be a loss in every later year has no positive cash flow to value, so the report shows that case as unavailable and gives the reason.

For deposit-taking banks, return on equity starts from the latest year, moves to the lowest, middle or highest of the latest three years by year five, and then moves to the cost of equity by year ten, as competition erodes returns above it. Book value grows by the earnings the bank keeps, and long-run growth is the ten-year Treasury yield.

A valuation letter requires a supported basis for each input. It usually requires a usable middle case and a closing price for the same kind of share. The model can accept an estimate, such as a borrowing cost, if its uncertainty could move the middle value per share by at most 5%. The report labels those inputs **Estimated** and explains their basis. If uncertainty exceeds that limit or the evidence is missing, the report explains why it left the letter blank and shows no value per share. Bear, base and bull values appear only beside a valuation letter.

The valuation letter places the dated closing price against the three case values: **A** at or below the bear value, **B** up to the base value, **C** up to the bull value, **D** up to twice the bull value, and **F** above that or when the base case leaves zero or negative value for common shareholders. A bear case without a value counts as zero, and a missing bull case counts as the base value. A reader can check the letter from the closing price and the three values the report prints beside it.

The report also states what the closing price assumes: the year-one sales growth that, with every other base assumption unchanged, gives a value equal to the price. When no growth from -30% to 60% does, the report says the price rests on wider margins than the company has recorded, returns above the cost of capital beyond year ten, or a lower cost of capital.

The price-trend grade uses the past 12 months of share-price changes, adjusted for stock splits. It excludes dividends.

## Price and trading measures

Code calculates a factual price block from the daily closes saved with the report, each with its dates and source. It shows the latest close; the 52-week closing high and low and how far the latest close sits below the high; the average close over the last 50 and 200 sessions; the price return over the year and the return of SPY, an S&P 500 fund, over the same dates; the largest fall from an earlier closing high during the year; the market value (latest close times the filed common share count); the average daily traded value over 50 sessions (close times shares traded); and the trailing twelve-month dividend yield (dividends per share with ex-dates in the year divided by the latest close, including any special dividend). A chart shows month-end closes. Closes and dividends are adjusted for stock splits; returns exclude dividends. The measures describe the past and are not trading signals. A measure whose data Yahoo Finance did not return is left out with the reason.

For the company and each named rival, P/E is the last close on or before the report cutoff divided by diluted earnings per share for the latest fiscal year filed. The rival table shows a dash when the price or earnings figure is missing, earnings are negative, the figure is not in U.S. dollars, two share-class figures differ, or a stock split followed that fiscal year.

## What the audit found

The original round 5 audit recorded two material errors in its main sample of 60 figures. The figures were diluted earnings per share at Brown-Forman and Heartland Express. A later review confirmed both against the filings. The automated check had missed the per-share unit in the row heading, so both figures stayed as printed. The additional review recorded one material error, for Bel Fuse’s debt, and flagged 15 forecast assumptions. Source review confirmed nine of those assumptions and identified six to correct. [Full list of findings](results.md#audit)

- **Bel Fuse debt.** The September 2026 valuation deducted $198.8 million based on a December 2025 balance. The September filing showed the company had repaid its borrowings. The revised valuation uses zero borrowings and deducts $1.26 million as an estimate for finance leases. It also deducts the previously omitted claim held by outside owners of a subsidiary who can have their stake bought back.
- **Bel Fuse discount rate.** With zero borrowings confirmed, the model uses the return required by shareholders to value future cash flows. The rate in the middle case moved from the 10.0% default to 11.4% based on market data.
- **ESCO Technologies sales growth.** One year included a business that the comparison year left out. The model now compares filed sales for the same businesses in both years. The weak case moved from 5.5% to 10.5%. The middle case moved from 13.3% to 15.3%.
- **ESCO Technologies cash tax rate.** The model divided taxes paid by the whole company by the profit of only its ongoing businesses. It now uses taxes and profit for the same businesses. The rates moved from 32.3%, 29.0% and 27.4% to 29.3%, 25.4% and 12.7% in the weak, middle and strong cases, respectively.

The later check found support for all 58 items sent for source review after the fixes. The company results and the audit counts come from the original blind test.
