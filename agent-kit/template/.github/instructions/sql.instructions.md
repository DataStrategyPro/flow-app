---
name: 'SQL replicas of Excel inputs'
description: 'Use when writing or editing SQL that replicates an Excel input or reconciles to a workbook.'
applyTo: 'sql/**/*.sql'
---
- Read-only: `SELECT` or `WITH` only. No DDL, DML, `EXEC`, temp-table writes or procedure calls.
- One file per replicated input: `sql/<slug>/process_<input_slug>.sql` (the `process_` prefix is the naming convention for scripts that replicate or transform data; use `check_<name>.sql` for SQL that backs a check and `report_<output>.sql` for SQL that backs an output). Start with a comment header: input node id in Flow, workbook tab, grain (one row per ...), key column(s), measure column(s), period parameter, filters and why, author and date.
- Parameterise the period (`:period` or the platform's equivalent, YYYYMM). Never hardcode a period, a credential, a server address or a person's name.
- Name every output column to match the workbook's header, snake_cased, so the verification script can join on names.
- State filters, joins and date cut-offs explicitly; comment each business rule with its source (workbook formula, note, or confirmed with the consultant).
- Never read or copy from the reference workbook. Mappings the workbook hardcodes live in the Excel config `<data_root>/<process>/_config/mappings.xlsx` (`tools/extract_mappings.py`) and are applied in the `process_` Python step that consumes this query (or in a table the client's data team loads); do not paste them into `CASE` expressions or `IN (...)` lists. Never put a figure from the workbook (amount, total, target, rate, adjustment) in SQL: figures come from tables or `input/` files each period. Business rules (filters, cut-offs, tiers) may be written in SQL with a comment citing their source; mark a deliberate numeric constant with `-- rule:`.
- Select only the columns the comparison needs. Do not select sensitive personal columns (home addresses, personal phone numbers, IDs, health, salary, passwords or secrets); if those are needed for a key, stop and ask. Staff names and work email addresses may be selected when they are required to document ownership or are themselves the comparison key.
- Probe with aggregates (`COUNT`, `SUM`, `MIN`, `MAX`) and small `LIMIT` or `TOP` samples; never dump a table to chat.
- Match type and rounding to the workbook (decimals, currency, date grain). Rounding differences are a finding to record, not a reason to widen tolerance.
