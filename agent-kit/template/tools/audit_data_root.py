#!/usr/bin/env python3
"""audit_data_root.py: READ-ONLY check that the data root holds only what it should. Run it before hand-off (agent.md Phase 6).

Usage:  python tools/audit_data_root.py [--process "Process Name"]

Lists, under the resolved data root (env FLOWKB_DATA_ROOT / DATA_ROOT, else paths.data_root, else "Automated Processes"):
  - code or SQL files (.py .sql .ps1 .sh ...): scripts live in the repo (src/, sql/, tests/, tools/), never under the data root
  - files loose at the root, process or period level other than README.md (everything belongs in a role folder)
  - folders that are not <process>/<YYYYMM>/{reference,input,output,validation}, output/archive, <process>/_history or
    <process>/_config (the Excel mapping config, with _config/archive)
Exit code 0 = clean, 1 = findings. It changes nothing and prints portable paths (<data_root>/...), not local absolute ones.
"""
import argparse
import os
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

OK_LOOSE = {"README.md", ".gitkeep", ".DS_Store", "Thumbs.db", "desktop.ini"}


def audit(dr, process=None):
    "[(portable path, why)] for everything under `dr` that breaks the layout."
    found = []
    dr = Path(dr)
    for dirpath, dirnames, filenames in os.walk(dr):
        d = Path(dirpath)
        parts = list(d.relative_to(dr).parts)
        n = len(parts)
        if process and n >= 1 and parts[0] != process:
            dirnames[:] = []
            continue
        dirnames.sort()

        def shown(name=None):
            return "<data_root>/" + "/".join(parts + ([name] if name else []))
        for f in sorted(filenames):
            if Path(f).suffix.lower() in cc.CODE_SUFFIXES:
                found.append((shown(f), "code or SQL under the data root (move it to the repo)"))
            elif f in OK_LOOSE or f.startswith("~$"):
                continue
            elif n <= 2 and not (n == 2 and parts[1] in (cc.HISTORY_DIR, cc.CONFIG_DIR)):
                found.append((shown(f), "loose file at the %s level (belongs in a role folder)" % ("root", "process", "period")[n]))
        for sub in list(dirnames):
            ok = (n == 0 or (n == 1 and (re.fullmatch(r"\d{6}", sub) or sub in (cc.HISTORY_DIR, cc.CONFIG_DIR))) or
                  (n == 2 and parts[1] not in (cc.HISTORY_DIR, cc.CONFIG_DIR) and sub in cc.ROLE_FOLDERS) or
                  (n == 2 and parts[1] == cc.CONFIG_DIR and sub == "archive") or
                  (n == 3 and parts[2] == "output" and sub == "archive") or n >= 4 or
                  (n >= 3 and parts[2] in ("reference", "input", "validation", "output")))
            if not ok:
                found.append((shown(sub) + "/", "folder outside the layout <process>/<YYYYMM>/{reference,input,output,validation}, _history or _config"))
                dirnames.remove(sub)
    return found


def main(argv=None):
    cfg, root = cc.load_cfg(__file__)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--process", default=None, help="audit one process folder only (default: all)")
    a = ap.parse_args(argv)
    dr = cc.resolve_data_root(cfg, root, must_exist=True)
    found = audit(dr, a.process)
    for p, why in found:
        print("%s: %s" % (p, why))
    print("%d finding(s) under the data root." % len(found) if found else "Data root is clean: no code files, no loose files, no unexpected folders.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
