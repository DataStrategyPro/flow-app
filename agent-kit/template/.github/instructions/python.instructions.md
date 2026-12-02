---
name: 'Python for process automation and verification'
description: 'Use when writing or editing Python process code, tools or verification scripts.'
applyTo: '**/*.py'
---
- Name scripts by job: `process_` (pipelines that replicate or transform data), `check_` (permanent reconciliation and accounting checks, incl. the stale-mapping check), `report_` (scripts producing outputs, reports or deliveries), `verify_` (parallel-run verification). Library helpers for checks live in `tools/checks/` and are also `check_`-prefixed. The agent links each script as a `code` link on the matching Flow node type (process, check, output / delivery, verification).
- Read settings from `flow.project.json`; never hardcode ids, paths, servers or periods. Resolve data paths through the shared resolver in `tools/checks/check_common.py` (`resolve_data_root`, `process_dir`, `validation_dir`, `expand_spec_path`; the data root is env var `FLOWKB_DATA_ROOT` or `DATA_ROOT`, else `paths.data_root`, else `Automated Processes`), then the folder structure `<data_root>/<Process>/<YYYYMM>/{reference,input,output,output/archive,validation}`. The data root may be absolute and outside the repo. Never write a data path, SharePoint site or client name into code; use the `{data_root}` / `{process_dir}` / `{period}` placeholders in data specs.
- Credentials only from environment variables (for the database, `database.dsn_env_var`). Never print, log or write them. Never accept them as CLI arguments.
- Open Excel read-only: `openpyxl.load_workbook(path, read_only=True, data_only=True)` for values, `data_only=False` only to inspect formulas. Never call `save` on a file in `reference/` or `input/`. Do not execute macros.
- Database connections are read-only (set read-only at the session level where the driver allows). Only `SELECT`/`WITH` statements.
- Outputs: write to `output/`; first move any existing copy to `output/archive/` with a timestamp suffix.
- Check scripts (`check_`) write the same local files and `.flow.json` payload as verification scripts and never contact Flow. For financial data use `tools/checks/check_accounting.py`; for lookups use `check_mapping_coverage.py`. Do not hardcode thresholds in prose: keep them in the script's CHECKS block and log any change.
- Verification scripts compare full data locally, write results to `validation/`, and send Flow only the capped and masked payload (`row_results`). Do not print row values to the console beyond counts and masked samples.
- Do not log, print or `repr` data frames. Log counts, column names, file names and hashes.
- Keep functions small and deterministic; no network calls except to the pinned database. Pin dependencies in `tools/requirements.txt`.
- Python 3.10+, type hints on public functions, `pathlib` for paths, explicit timezones for timestamps.
