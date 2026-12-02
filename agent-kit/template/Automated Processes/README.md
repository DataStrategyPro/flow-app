# Automated Processes

Client data root (`paths.data_root` in `flow.project.json`, or env var `FLOWKB_DATA_ROOT` / `DATA_ROOT`). It is either this folder inside the repo (gitignored except README stubs) or an external folder such as a OneDrive-mapped SharePoint root, in which case it is not in the repo at all. The same structure applies to every process, and a file's role is read from the folder it sits in:

`<Process Name>/<YYYYMM>/reference | validation | input | output (+ output/archive)`

Each `<Process Name>` folder is one Flow process. Scripts for it are named `process_` (pipelines that replicate or transform data), `check_` (permanent checks), `report_` (outputs and reports) and `verify_` (parallel-run verification); see `src/README.md`. Stale-mapping key history for each check is kept next to the period folders as `<check>__keys.json` (local, ignored).

See `.github/copilot-instructions.md` for the rules. Never commit files from these folders.
