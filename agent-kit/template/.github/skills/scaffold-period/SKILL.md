---
name: scaffold-period
description: Create the folder structure (reference, validation, input, output and output/archive, each with a README stub) for a new process or reporting period under the configured data root (paths.data_root, or env var FLOWKB_DATA_ROOT / DATA_ROOT), without creating any data files. Use when a new period or process starts.
argument-hint: Period YYYYMM
disable-model-invocation: true
---
# Scaffold a reporting period

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/scaffold-period 202611`); if something required is missing, ask for it before doing anything.

Find the data root first. Do not assume `Automated Processes/`: it is the env var `FLOWKB_DATA_ROOT` (or `DATA_ROOT`) if set, otherwise `paths.data_root` in `flow.project.json`, otherwise `Automated Processes` under the repo root (run `python -c "import sys; sys.path.insert(0,'tools/checks'); import check_common as c; cfg,root=c.load_cfg('flow.project.json'); print(c.data_root_info(cfg,root))"` to see the resolved path and which of the three applied). It may be an absolute path outside the repo, such as a OneDrive-mapped SharePoint root. If it is outside the repo and does not exist, stop and tell me (the folder is probably not synced); do not create it.

Create the folders for process `process.name` and the period named after the command, from `flow.project.json`, under that data root as `<data_root>/<process.name>/<period>/`:

`reference/`, `validation/`, `input/`, `output/` and `output/archive/`, each with a short README stub (copy from the kit's `Automated Processes/_EXAMPLE Process/202601/` stubs, or from any existing period folder). Do not copy or create any data files. Do not touch existing folders. Then list which files I need to place in `reference/` and `input/`, and add a line to `docs/WORKING_LOG.md`.
