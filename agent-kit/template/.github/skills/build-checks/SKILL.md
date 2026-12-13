---
name: build-checks
description: Build and run the permanent checks for a process and period, and record each to Flow as a check node with a run. Financial data gets the full accounting check set by default (debits equal credits, balance sheet balances, month-on-month movement, opening and prior-year consistency, roll-forward, subledger to GL, detail sums to totals, intercompany, P&L to retained earnings, completeness, duplicate journals, sign conventions, FX, rounding) plus a stale-mapping check for every lookup. Use when inputs and outputs are mapped and the process needs standing reconciliation checks.
argument-hint: Period YYYYMM, optionally followed by one check name
disable-model-invocation: true
---
# Build and run the checks

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/build-checks 202610`); if something required is missing, ask for it before doing anything.

Build the permanent `check_` scripts for the period named after the command (default: the pinned period) and record them in Flow.

1. Run Phase 0. Call `get_process` and `get_process_settings` (`get_project` / `get_project_settings` on an older Flow) for the masking and row cap.
2. Decide which checks apply. Treat the data as **financial** when columns or notes mention accounts, ledger, journals, debits or credits, balances, amounts with currencies, periods or entities. For financial data propose all of these and build each one the data supports, naming the ones you skip and why:
   debits equal credits; balance sheet balances; month-on-month movement (ask me for the thresholds, default 25% and an absolute floor); opening and prior-year figures consistent across reporting periods; roll-forward (closing equals next opening); subledger to GL; detail sums to reported totals and subtotals; intercompany eliminates to zero; P&L ties to retained-earnings movement; completeness (periods, accounts, row counts); duplicate journals; sign conventions; FX translation consistency; rounding tolerance.
   For every lookup or mapping the process uses, add a **stale-mapping check** (`mapping_coverage`): unmapped values with counts and amounts, new keys since last period, entries no longer used. Its mapping side is the Excel config (`xlsx:{config_dir}/mappings.xlsx#<mapping>`). Checks run every period, so no check reads `reference/` (the runner refuses it); comparing to the reference is verification, not a check.
3. Copy `tools/checks/check_template.py` to `src/<slug>/check_<slug>.py` and fill in `CHECKS` (column names are lowercase snake_case; `python src/<slug>/check_<slug>.py --list` shows every check and its parameters). Put thresholds in the script, never widen a tolerance to pass, and keep the script free of data and credentials.
4. For each check, create (or find) its Flow `check` node (`create_node`, type `check`, `compares_node_id` / `against_node_id` or `against_ref` where it compares two nodes) and set `node_id` in the script. Add the script as a `code` link on that node (`add_link`, path under `src/<slug>/`, commit sha). Use `check_` file names; Flow warns when a code link's file name does not match its node type.
5. For each mapping: `list_mappings` / `find_mapping_candidates` first (reuse, do not duplicate); otherwise `create_mapping` with labels. `attach_mapping` it to the nodes that use it, and attach it to its stale-mapping check node with `role: coverage_check`.
6. Run the script for the period. For each `validation/<slug>__<period>__runNN.flow.json`, call `record_run` with its contents. Report PASS or FAIL per check with counts and the failing items (keys masked as in the payload; reason text is scrubbed of raw keys and amounts when hashing or masking is on). The stale-mapping history is kept locally in `<data_root>/<process>/_history/`; the scripts write it, not you.
7. On a failure: classify the cause (genuine error in the data, mapping gap, threshold, wrong grouping, timing), make one change, rerun, record. Stop after three iterations on the same cause and ask me. A new unmapped key is a finding for me to decide on, not something to map yourself.

Report which checks were built, which were suggested but skipped, and the Flow ids. Never widen tolerance or thresholds without my written approval.
