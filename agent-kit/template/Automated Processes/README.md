# Automated Processes

Client data root (`paths.data_root` in `flow.project.json`, or env var `FLOWKB_DATA_ROOT` / `DATA_ROOT`). It is either this folder inside the repo (gitignored except README stubs) or an external folder such as a OneDrive-mapped SharePoint root, in which case it is not in the repo at all. The same structure applies to every process, and a file's role is read from the folder it sits in:

`<Process Name>/<YYYYMM>/reference | validation | input | output (+ output/archive)`

Each `<Process Name>` folder is one Flow process. Scripts for it are named `process_` (pipelines that replicate or transform data), `check_` (permanent checks), `report_` (outputs and reports) and `verify_` (parallel-run verification); see `src/README.md`. The stale-mapping key history of each check is kept in `<Process Name>/_history/<check>__keys.json` (local, never sent to Flow; kits before this change kept it directly in the process folder and that old file is still read).

Who writes where: only the repo's scripts write here, and only to `output/`, `output/archive/` and `validation/` (plus `_history/`). `reference/` and `input/` are read-only to the agent and to every script; files reach them only from people. No code or SQL is ever saved here. The agent never creates, edits, moves or deletes anything in this tree itself; the one exception is `tools/scaffold_period.py` (the `/scaffold-period` skill), which creates period folders and these README stubs.

See `.github/copilot-instructions.md` for the rules. Never commit files from these folders.
