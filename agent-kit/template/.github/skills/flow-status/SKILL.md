---
name: flow-status
description: Phase 6 summary. Report where the pinned Flow process stands (nodes by type, sources still on Excel, verification progress and pass rates, outputs without delivery, proposed changes waiting for review) and what people must do next. Read-only; use any time for a status check.
argument-hint: Optional focus, e.g. Excel sources left
disable-model-invocation: true
---
# Flow status

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/flow-status "Excel sources left"`); if something required is missing, ask for it before doing anything.

Run Phase 0, then summarise the pinned Flow process (give extra weight to any focus typed after the command): nodes by type, sources still on Excel with priority, input maturity (`list_input_maturity` with the pinned process id: how many inputs are red, amber and green, which amber or green ones have no location recorded, and the next step for the most useful red ones), verification nodes with periods run, pass rate and last result, outputs without delivery, check nodes with their latest run per period (accounting and stale-mapping checks: pass rate, failing items), mappings in use with their stale-mapping result, the workbook map (sub-nodes per sheet / query / module, nodes and edges marked `map_stale` / `stale` since the last `apply_workbook_map`, and external-source placeholders whose `source_system`, `owner`, `how_obtained`, `refresh` or `format` are still empty), code links whose file name does not follow the `process_` / `check_` / `report_` / `verify_` convention, and proposed changes waiting in the review queue, and the result of `python tools/audit_data_root.py` (read-only: code files, loose files or unexpected folders under the data root) and of `python tools/audit_reference_use.py` (read-only: any runtime dependency on reference files, and literals that look like copied figures). List open questions and the next three actions for the agent and for me (approvals, sign-offs). No writes in this skill.
