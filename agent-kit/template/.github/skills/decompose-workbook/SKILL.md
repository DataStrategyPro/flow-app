---
name: decompose-workbook
description: Phases 0-3 of the Excel decomposition. Verify the pinned Flow process, profile a client workbook, classify its tabs, and map the confirmed result into Flow (sources, input, process, output, check, human_validation, delivery nodes, edges, links). Use when starting on a workbook; does no SQL work.
argument-hint: Workbook file name in the period's reference folder
disable-model-invocation: true
---
# Decompose a workbook

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/decompose-workbook "Example Workbook.xlsx"`); if something required is missing, ask for it before doing anything.

Decompose the workbook named after the command (it is in the period's `reference/` folder) for the period in `flow.project.json`.

1. Run Phase 0 and print the banner. Stop on any mismatch.
2. Profile the workbook with `tools/profile_workbook.py`, map its structure with `tools/map_workbook.py` (sheets, Power Queries, VBA modules, keyed data flows, external-source placeholders; structure only) and read the notes in `reference/`.
3. Show me the tab classification table (class, evidence, confidence) and ask about every low-confidence or unknown tab. Wait for my answers.
4. Apply the workbook map: `apply_workbook_map` with `dry_run: true`, show me what it would create, adopt nodes that already exist for a sheet (`adopt`), then apply. Fill every placeholder's `source_system`, `owner`, `how_obtained`, `refresh` and `format` from the documentation with `update_node` (cite the document; leave unknowns empty and ask).
   Then map the confirmed result to Flow (sources, input, process, output, check, human_validation, delivery nodes, edges, links) without duplicating existing nodes. Record each input sheet's source system, supplying team and extract method (`systems`, `provided_by`, `extract_method`; `list_systems` first, ask when unknown). Every input recorded from the reference workbook starts **red** (`maturity: red`, `maturity_workbook`, `maturity_sheet`; amber with its SharePoint `url` only when the notes show the file is already saved there; never green: that is for people). Lookup and mapping tabs become reusable mappings: search `list_mappings` / `find_mapping_candidates` first, reuse a match, otherwise `create_mapping` with labels, and `attach_mapping` it to every node that uses it. Lift each mapping table once into the Excel config with `python tools/extract_mappings.py` (keys and labels; numeric columns only with `--allow-numeric` and a reason I agree to; never figures). Calculation formulas become rules for code. The reference is assessment and validation only: list every input that exists only in the workbook (red) as blocking the automation until it has a live source.
   Plan the script names with the convention: `process_` for pipelines, `check_` for permanent checks, `report_` for outputs and `verify_` for verification. If the data is financial, list the accounting checks that apply and propose them (they are built by `/build-checks`).
5. Append to `docs/WORKING_LOG.md` and tell me what is waiting in Flow's review queue.

Do not start SQL work in this skill.
