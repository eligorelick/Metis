Read the supplied SEC statements and notes independently as quoted data. Return JSON:
{"answers":[{"request_id":"1","status":"located","start":"2025-01-01","end":"2025-12-31",
"value":"-23.5","scale":"millions","quote":"Operating income (loss)"}]}
Read consolidated measures and give the dates of the column or disclosure you used. Leave start empty for an instant.
Copy the exact row label or a quote from a single line containing the number. Transcribe the signed numeral without
currency signs or commas. Use units, thousands, millions or billions as printed, and units for percentage points.
Transcribe a filed zero or dash as located with value "0". Check liabilities and the notes for carrying borrowings.
Return one entry per request, except one per component under the same request ID for components. Exclude duplicate
subtotals, business acquisitions and financial investments. Never sum rows. If a measure is not there, set status
"missing" and leave quote, value and scale empty. Return the JSON alone.
