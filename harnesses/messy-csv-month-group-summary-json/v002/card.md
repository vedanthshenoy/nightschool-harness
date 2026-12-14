# Summarize a messy CSV per month and group, as JSON

**Goal:** write a small reusable script that reads a CSV of dated, categorized amounts, totals it per month and category, saves JSON, and survives bad rows without hiding them.

## Steps
1. Before writing code, read the whole CSV. Note headers, date formats, thousands commas, case/space variants, blank lines, truncated rows, impossible dates.
2. Write the script, run it, read the JSON.
3. Recalculate some totals from the raw rows without the script; check used + skipped = non-blank data rows.
4. Report to the user (see Done).

## Conventions
- **Files:** `summarize.py` beside the CSV; output `summary.json`. Never edit the input.
- **Invocation:** `python summarize.py [input.csv] [output.json]`, both optional; defaults are the given CSV's name and `summary.json`. Python standard library only.
- **Reading:** UTF-8, tolerate a BOM and either line ending; access columns by header name.
- **Dates:** trim; accept `YYYY-MM-DD`, then `DD/MM/YYYY` (day-first, if values such as 24/10/2026 prove it). Month key is `YYYY-MM`.
- **Category:** trim and title-case, so `SOFTWARE`, ` software ` and `Software` merge.
- **Amount:** trim, remove commas, parse as exact decimal; reject non-finite values. Accept negatives.
- **Bad rows:** skip if date is invalid or impossible, category is empty, or amount is missing or non-numeric. Never guess or count as zero. Ignore blank lines without counting them as skipped. Keep duplicates.
- **JSON:** top-level object keyed by month, no wrapper or metadata:
  - month → `{"total": number, "categories": {Name: {"total": number, "count": integer}}}`
  - Months ascending, categories alphabetical; only combinations with data.
  - Sum as decimals, convert to float at the end, no extra rounding. Plain numbers: no separators, symbols or locale; trailing zeros drop (50916.4).
  - 2-space indent, non-ASCII kept, trailing newline.
- **Console:** only `Wrote summary.json: N rows used, M skipped`, then per skipped row `  line L: reason`. L is the physical file line (header = 1). Reasons: `missing amount`, `invalid amount 'abc'`, `invalid date '...'`, `missing category`.

## New domain
Take the date, grouping and value column names from the CSV header; ask only if several columns fit. Keep `summarize.py`, `summary.json`, `total` and `count`. Rename the `categories` key to the plural of the grouping column (region → `regions`) and use the real column names in messages (`missing region`, `invalid <value column> ...`).

## Done
- Script ran without error, JSON inspected, totals cross-checked. Claim only checks actually performed.
- Final message has: a month/total/rows table, what was normalized automatically, every skipped row with line and reason, the sum of valid amounts left out through a bad date or category (here only, not in console or JSON), and how to rerun.