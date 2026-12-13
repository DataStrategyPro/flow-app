---
name: replicate-input
description: Phase 4 of the Excel decomposition. Replicate one Excel input from read-only SQL, record its connection details (no credentials) in Flow, create the replacement input and its verification, write the verification script and run it once. Use when an input named in Flow is ready to move off Excel.
argument-hint: Input name as it appears in Flow
disable-model-invocation: true
---
# Replicate one input from the database

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/replicate-input "Claims extract.xlsx"`); if something required is missing, ask for it before doing anything.

Replicate the input named after the command (as it appears in Flow) from the database.

1. Run Phase 0. Read the input's node, source and links in Flow.
2. Check the DB role is read-only (`database.dsn_env_var`). Explore metadata and aggregates only. Staff-name and work-email columns may be used when needed to document ownership. List genuinely sensitive personal columns (home addresses, personal phones, IDs, health, salary, secrets) by name and stop if those are needed.
3. The reference workbook is the validation target only: use its totals to compare, never as values. Mappings come from `_config/mappings.xlsx` (`tools/extract_mappings.py`), rules go into SQL or code, and a figure the database lacks is a period input for `input/` (ask). Write `sql/<slug>/process_<input_slug>.sql` (the `process_` prefix marks scripts that replicate or transform data) with the required header, then (pass `via_system` when the SQL reads from a warehouse that SAP or another system feeds, so the lineage stays) call `replace_source` with the connection details (platform, server or project, database, table, sql; no credentials) and a verification node.
4. Create `tests/verification/<slug>/verify_<input_slug>.py` from the template and run it for the period. Before recording, call `get_process_settings` (`get_project_settings` on an older Flow) and respect the process's masking and the server's row cap. Record the run in Flow.
5. Add the SQL file as a `code` link on the input's process node (`add_link`, path and commit sha) and the verification script as a `code` link on the verification node. Leave the input's maturity stage as it is (the replica is being proven; a person's sign-off turns it green). Report counts and the failure classification. Do not iterate further until I say so.
