---
name: run-verification
description: Phase 5 of the Excel decomposition. Run and iterate the verification scripts for a period and record every run in Flow with both sides, capped masked rows, counts and a message. Use when verification scripts exist and a period needs proving; people sign off, never the agent.
argument-hint: Period YYYYMM, optionally followed by one target name
disable-model-invocation: true
---
# Run verification for a period

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/run-verification 202610 claims_extract`); if something required is missing, ask for it before doing anything.

Run verification for the period named after the command (optionally followed by one target; default all).

1. Run Phase 0 (the pinned period in `flow.project.json` may differ; confirm with me before using another).
2. Call `get_process_settings` once (`get_project_settings` on an older Flow): note the masked fields, whether keys are masked, and the server's max stored rows. For each verification node in Flow (or only the named target), run its script, then `record_run` with both sides, capped masked rows, counts and a message. If the script hashed keys, send `keys_hashed` and `key_hash_alg` as the payload file has them.
3. If an `xlsx:` side picks up rows that are not part of the table (a control block or notes below it), bound it in the spec instead of writing a custom loader: `#Sheet!4:blank` (stop at the first blank row), `!4:20` (last row), `!A4:E8`, `!table:Name` or `!name:Name`.
4. On a mismatch, diagnose from the local validation CSV, change one thing, rerun and record. Stop after three iterations on the same cause and ask me.
5. Finish with a table per target: period, run no., matched, rows compared, mismatched, missing left and right, pass rate so far, and the next step.

Verification is the separate validation pass and the only code that reads the reference (left side). If a script exits 3, the period has no reference file: report it as "validation skipped (no reference)", record nothing, and do not treat it as a failure or create a reference. Verification scripts are `verify_<target>.py`. Permanent checks (`check_` scripts) are run by `/build-checks`, not here.

Never widen tolerance or drop rows. Sign-off is mine, not yours.
