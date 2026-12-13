#!/usr/bin/env python3
"""scaffold_period.py: create the folders (and README stubs) for a reporting period under the data root. No data files, no scripts.

Usage:  python tools/scaffold_period.py --period 202612 [--process "Process Name"] [--dry-run]

Creates <data_root>/<process>/<period>/{reference, input, output, output/archive, validation}/ and a README.md stub in each, plus the
data root's own README.md when it has none. Existing folders and files are never touched, so it is safe to run twice. The data root
is resolved like everywhere else (env FLOWKB_DATA_ROOT / DATA_ROOT, else paths.data_root in flow.project.json, else "Automated
Processes"; see tools/checks/check_common.py). An EXTERNAL data root that does not exist (an unsynced OneDrive / SharePoint folder) is
never created: this tool stops and says so.

The stubs are built into this file, so it works for the first period of an external data root, where the kit's _EXAMPLE Process folder
does not exist. This is the ONLY kit tool allowed to create anything in the data root outside output/, output/archive/, validation/
and _history/ (check_common.guard_write(scaffold=True)): period folders and README.md stubs, nothing else. It prints portable
paths (<data_root>/...), not local absolute ones.
"""
import argparse
import re
import sys
from pathlib import Path

for _c in [Path(__file__).resolve().parent] + list(Path(__file__).resolve().parents) + [Path.cwd()] + list(Path.cwd().parents):
    if (_c / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "checks"))
        break
    if (_c / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "tools" / "checks"))
        break
import check_common as cc   # noqa: E402

# README stubs for a period folder (relative to <data_root>/<process>/<period>/). Kept identical to the kit's
# template/Automated Processes/_EXAMPLE Process/202601/ files (a selftest checks that).
PERIOD_STUBS = {
    'README.md': '# Reporting period (YYYYMM)\n\nOne folder per month. Four folders below, plus `output/archive`. Data files in them are never committed.\n',
    'reference/README.md': '# reference (read-only; assessment and validation only)\n\nThe original Excel workbook for this period and any process notes (walkthrough notes, emails saved as text, screenshots of controls). Used to assess and decompose the process, and by the `verify_` scripts to validate the automation: kept for historic and parallel runs. It is never a runtime input: the automated process must run when this folder is empty, because once the process is automated there is no workbook. Mappings found here are extracted once into `<Process Name>/_config/mappings.xlsx` (`tools/extract_mappings.py`), transformation rules become code, and figures are never copied out of it. Never edit, rename, save or recalculate files here.\n',
    'input/README.md': '# input (read-only for agents)\n\nExcel or CSV input files supplied each month (by the team that owns them) that cannot be pulled through a database or other data connector. These, SQL and the `_config` mappings are the only inputs of the automation; it never reads `reference/`. As sources move to a database connection, files stop appearing here; Flow tracks which are left.\n',
    'output/README.md': '# output\n\nWhere the automation drops the Excel, PDF or other report and check files it generates. Only the latest copy of each lives here. Before an output is overwritten, the previous copy moves to `archive/` as `<name>_<YYYYMMDD-HHMMSS>.<ext>`.\n',
    'output/archive/README.md': '# output/archive\n\nAll copies of outputs other than the latest, kept for organisation and regression testing.\n',
    'validation/README.md': '# validation\n\nResults of `verify_` scripts (reference files vs automatically generated files) and `check_` scripts (accounting and stale-mapping checks): `<target or check>__<YYYYMM>__run<NN>.csv` (full row-level results, local only), `.flow.json` (the capped, masked payload recorded in Flow) and `.md` (summary). Also `workbook_profile.json` and `.md`.\n',
}
ROOT_README = "# Automated Processes\n\nClient data root (`paths.data_root` in `flow.project.json`, or env var `FLOWKB_DATA_ROOT` / `DATA_ROOT`). It is either this folder inside the repo (gitignored except README stubs) or an external folder such as a OneDrive-mapped SharePoint root, in which case it is not in the repo at all. The same structure applies to every process, and a file's role is read from the folder it sits in:\n\n`<Process Name>/<YYYYMM>/reference | validation | input | output (+ output/archive)`\n\nEach `<Process Name>` folder is one Flow process. Scripts for it are named `process_` (pipelines that replicate or transform data), `check_` (permanent checks), `report_` (outputs and reports) and `verify_` (parallel-run verification); see `src/README.md`. The stale-mapping key history of each check is kept in `<Process Name>/_history/<check>__keys.json` (local, never sent to Flow; kits before this change kept it directly in the process folder and that old file is still read). Mappings (lookups such as product to category) live in the Excel config workbook `<Process Name>/_config/mappings.xlsx`: created once from the reference workbook by `tools/extract_mappings.py`, then maintained by people. Reference files are for assessment and validation only; the automation never reads them.\n\nWho writes where: only the repo's scripts write here, and only to `output/`, `output/archive/` and `validation/` (plus `_history/`; `_config/` only by `tools/extract_mappings.py`). `reference/` and `input/` are read-only to the agent and to every script; files reach them only from people. No code or SQL is ever saved here. The agent never creates, edits, moves or deletes anything in this tree itself; the one exception is `tools/scaffold_period.py` (the `/scaffold-period` skill), which creates period folders and these README stubs.\n\nSee `.github/copilot-instructions.md` for the rules. Never commit files from these folders.\n"
FOLDERS = ("reference", "input", "output", "output/archive", "validation")


def plan(cfg, root, process, period):
    "[(kind, absolute Path, text or None)] in creation order, for what is missing."
    dr = cc.resolve_data_root(cfg, root)
    pdir = dr / process / period
    items = [("dir", dr, None), ("file", dr / "README.md", ROOT_README), ("dir", dr / process, None), ("dir", pdir, None)]
    items.append(("file", pdir / "README.md", PERIOD_STUBS["README.md"]))
    for f in FOLDERS:
        items.append(("dir", pdir / f, None))
        items.append(("file", pdir / f / "README.md", PERIOD_STUBS[f + "/README.md"]))
    return dr, [(k, p, t) for k, p, t in items if not p.exists()]


def main(argv=None):
    cfg, root = cc.load_cfg(__file__)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--period", default=cfg["process"].get("period"), help="YYYYMM")
    ap.add_argument("--process", default=cfg["process"]["name"], help="process folder name (default: process.name)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be created, create nothing")
    a = ap.parse_args(argv)
    if not a.period or not re.fullmatch(r"\d{6}", str(a.period)):
        sys.exit("period must be YYYYMM")
    if not a.process or re.search(r'[\\/:*?"<>|]', a.process) or a.process.strip(". ") != a.process or a.process.startswith("_"):
        sys.exit("process name must be a plain folder name (no path separators or special characters, not starting with _ or .)")
    dr, todo = plan(cfg, root, a.process, str(a.period))
    show = lambda p: "<data_root>/" + "/".join(Path(p).relative_to(dr).parts) if Path(p) != dr else "<data_root>"   # noqa: E731
    if not todo:
        print("Nothing to create: %s/%s already has every folder and README stub." % (a.process, a.period))
        return 0
    for kind, p, text in todo:
        if not a.dry_run:
            if kind == "dir":
                cc.safe_mkdir(p, cfg, root, scaffold=True)
            else:
                with cc.safe_open(p, cfg, root, "x", scaffold=True, encoding="utf8", newline="\n") as f:
                    f.write(text)
        print("%s %s%s" % ("would create" if a.dry_run else "created", show(p), "/" if kind == "dir" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
