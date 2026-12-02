# Automated Processes

Client data root. Everything here is gitignored except README stubs. Structure:

`<Process Name>/<YYYYMM>/reference | validation | input | output (+ output/archive)`

Each `<Process Name>` folder is one Flow process. Scripts for it are named `process_` (pipelines that replicate or transform data), `check_` (permanent checks), `report_` (outputs and reports) and `verify_` (parallel-run verification); see `src/README.md`. Stale-mapping key history for each check is kept next to the period folders as `<check>__keys.json` (local, ignored).

See `.github/copilot-instructions.md` for the rules. Never commit files from these folders.
