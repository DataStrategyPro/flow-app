---
name: scaffold-period
description: Create the folder structure (reference, validation, input, output and output/archive, each with a README stub) for a new process or reporting period under the configured data root (paths.data_root, or env var FLOWKB_DATA_ROOT / DATA_ROOT), without creating any data files. Use when a new period or process starts.
argument-hint: Period YYYYMM
disable-model-invocation: true
---
# Scaffold a reporting period

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/scaffold-period 202611`); if something required is missing, ask for it before doing anything.

Do not create anything by hand: the kit script does it, so the README stubs exist even when the data root is an external folder with no example period. This skill is the **only** place the agent may create anything under the data root, and only period folders and README stubs (see "Never write to the data root" in `.github/copilot-instructions.md`). Do not create `src/`, `sql/`, `tests/`, `.github/` or other kit folders in the process repo: default setup leaves only `flow.project.json` there. If `tools/scaffold_period.py` is not in the process repo, run the same script from the Flow agent-kit (`agent-kit/template/tools/scaffold_period.py`) with the process repo as the working directory.

1. Find the data root. Do not assume `Automated Processes/`: it is the env var `FLOWKB_DATA_ROOT` (or `DATA_ROOT`) if set, otherwise `paths.data_root` in `flow.project.json`, otherwise `Automated Processes` under the repo root (run `python -c "import sys; sys.path.insert(0,'tools/checks'); import check_common as c; cfg,root=c.load_cfg('flow.project.json'); print(c.data_root_info(cfg,root))"` to see the resolved path and which of the three applied). It may be an absolute path outside the repo, such as a OneDrive-mapped SharePoint root. If it is outside the repo and does not exist, stop and tell me (the folder is probably not synced); do not create it. The script refuses too.
2. Preview: `python tools/scaffold_period.py --period <period> --dry-run`. The period is the text after the command; the process is `process.name` from `flow.project.json` (pass `--process` only if I name another one).
3. Create: `python tools/scaffold_period.py --period <period>`. It makes `<data_root>/<process.name>/<period>/` with `reference/`, `input/`, `output/`, `output/archive/` and `validation/`, each with a short README stub, and the data root's own `README.md` if it has none. It never overwrites, never creates data files or scripts, and prints `<data_root>/...` paths. Do not copy stubs from another period or from the kit's `_EXAMPLE Process`.
4. Tell me which files I need to place in `reference/` and `input/` (people put them there, not you), and add a line to `docs/WORKING_LOG.md`.
