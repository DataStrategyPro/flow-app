#!/usr/bin/env python3
"""check_template.py: run permanent reconciliation checks for one process and period, and write Flow payloads.

Copy this file to `src/<slug>/check_<slug>.py` (the `check_` prefix is the naming convention for permanent checks), then edit
CHECKS below. Library modules live in `tools/checks/` (check_common.py, check_accounting.py, check_mapping_coverage.py).

Every entry in CHECKS is one Flow check node:
    {"slug": "debits_equal_credits",                 # file stem for the results; unique per entry
     "check": "debits_equal_credits",                # a function in check_accounting.REGISTRY, or "mapping_coverage"
     "node_id": 123,                                 # the Flow check node this run is recorded on (0 = not created yet)
     "data": "csv:{process_dir}/input/gl_lines.csv", # first data set; {period}, {process_dir}, {data_root} are filled in
     "data2": "...",                                 # second data set for two-input checks (see INPUTS)
     "params": {"debit_col": "debit", ...}}          # the function's keyword arguments (column names are lowercase snake_case)

Run:  python src/<slug>/check_<slug>.py --period 202610            (all checks)
      python src/<slug>/check_<slug>.py --only debits_equal_credits --message "added entity to the grouping"
      python src/<slug>/check_<slug>.py --list                      (show the available checks and their parameters)

Checks run every period as part of the automated process, so they never read the reference workbook: a data spec in a period's
reference/ folder is refused (check_common.assert_runtime_source). Check the automated outputs (output/), live inputs (input/, sql:)
and the Excel mapping config ({config_dir}/mappings.xlsx#<mapping>, created once by tools/extract_mappings.py). Comparing against
the reference is verification (tests/verification/verify_*.py), not a check.

Data paths may be relative to the repo root, absolute, or use the placeholders {data_root}, {process_dir}, {period} and
{config_dir} (= <data_root>/<process>/_config). The data
root is read from the env var FLOWKB_DATA_ROOT (or DATA_ROOT), else `paths.data_root` in flow.project.json, else "Automated
Processes" (see check_common.resolve_data_root). Only a portable reference (never a local absolute path) goes to Flow.

Each check writes, in `<data_root>/<process>/<period>/validation/` (outside the repo when the data root is external; unmasked):
    <slug>__<period>__runNN.csv        every compared item
    <slug>__<period>__runNN.flow.json  the capped, masked payload for the `record_run` tool
    <slug>__<period>__runNN.md         a short human summary
The stale-mapping check (mapping_coverage with "history": True) also keeps `<data_root>/<process>/_history/<slug>__keys.json` (local).
When row_results.hash_row_keys or mask_columns is on, the reason text in the .flow.json has raw keys and amounts replaced (hashed like the
keys, or ***); the local .csv and .md keep full detail. Writes under the data root are checked by check_common.guard_write.
The agent then calls `record_run` with the .flow.json contents (the script never contacts Flow itself). Never edit data or widen
a tolerance to make a check pass; change thresholds only with the consultant's written approval and log it in the run message.
"""
import argparse
import inspect
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
for cand in [HERE.parent] + list(HERE.parents):
    if (cand / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(cand / "tools" / "checks"))
        break
    if (cand / "check_common.py").is_file():
        sys.path.insert(0, str(cand))
        break

import check_accounting as acc          # noqa: E402
import check_mapping_coverage as mc     # noqa: E402
from check_common import (guard_write, history_paths, load_cfg, load_rows, safe_mkdir, write_outputs)   # noqa: E402

# Which positional data sets each function takes (data -> first, data2 -> second).
INPUTS = {
    "subledger_to_gl": ("sub_rows", "gl_rows"),
    "pnl_ties_to_retained_earnings": ("pnl_rows", "re_rows"),
    "rounding_within_tolerance": ("left_rows", "right_rows"),
    "mapping_coverage": ("data_rows", "mapping_rows"),
}
FUNCS = dict(acc.REGISTRY, mapping_coverage=mc.mapping_coverage)

# ---- EDIT THIS: one entry per check node ------------------------------------------------------------------------------
CHECKS = [
    # {"slug": "debits_equal_credits", "check": "debits_equal_credits", "node_id": 0,
    #  "data": "csv:{process_dir}/input/gl_lines.csv",
    #  "params": {"debit_col": "debit", "credit_col": "credit", "group_by": ["journal_id"]}},
    # {"slug": "balance_sheet_balances", "check": "balance_sheet_balances", "node_id": 0,
    #  "data": "csv:{process_dir}/input/trial_balance.csv",
    #  "params": {"class_col": "account_class", "amount_col": "balance", "group_by": ["entity", "period"]}},
    # {"slug": "month_on_month", "check": "month_on_month_movement", "node_id": 0,
    #  "data": "csv:{process_dir}/input/tb_history.csv",
    #  "params": {"key_col": "account", "period_col": "period", "value_col": "balance", "pct_threshold": 0.25, "abs_threshold": 1000}},
    # {"slug": "mapping_coverage_products", "check": "mapping_coverage", "node_id": 0,
    #  "data": "csv:{process_dir}/input/claims.csv", "data2": "xlsx:{config_dir}/mappings.xlsx#product_category",
    #  "params": {"data_key_col": "product_code", "mapping_key_col": "product_code", "mapping_value_col": "category",
    #             "amount_col": "paid", "history": True}},
]
# -----------------------------------------------------------------------------------------------------------------------


def run_one(entry, cfg, root, period, message, script):
    func = FUNCS.get(entry["check"])
    if not func:
        sys.exit("Unknown check %r. Run with --list." % entry["check"])
    params = dict(entry.get("params", {}))
    tol = params.pop("tolerance", cfg.get("verification", {}).get("tolerance"))
    if tol is not None:
        params["tolerance"] = tol
    names = INPUTS.get(entry["check"], ("rows",))
    metas = []
    for name, key in zip(names, ("data", "data2")):
        spec = entry.get(key)
        if not spec:
            sys.exit("%s needs %r" % (entry["slug"], key))
        rows, meta = load_rows(root, spec, cfg, period)                 # placeholders filled in there; reference/ paths are refused
        params[name] = rows
        metas.append(meta)
    hist_path = None
    if params.pop("history", False) and entry["check"] == "mapping_coverage":
        # one file per check, kept across periods, local: <data_root>/<process>/_history/<slug>__keys.json. A file at the old place
        # (<process>/<slug>__keys.json) is read when there is no new one yet; it is left where it is (never deleted).
        hist_path, hist_read = history_paths(cfg, root, entry["slug"])
        params["history"] = mc.load_history(hist_read)
        params["period"] = period
    res = func(**params)
    res.name = entry["slug"]
    if hist_path is not None:
        guard_write(hist_path, cfg, root)
        safe_mkdir(hist_path.parent, cfg, root)
        mc.save_history(hist_path, params["history"], period, {str(r.get(params["data_key_col"], "")).strip() for r in params["data_rows"]})
    payload, stem = write_outputs(res, cfg, root, period, entry.get("node_id") or None, script, message, *(metas + [None, None])[:2])
    return res, payload, stem


def main(argv=None):
    cfg, root = load_cfg()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--period", default=cfg["process"]["period"])
    ap.add_argument("--only", default="", help="run just this slug")
    ap.add_argument("--message", default="", help="what changed since the last run. No data values.")
    ap.add_argument("--list", action="store_true", help="list the available checks and their parameters")
    a = ap.parse_args(argv)
    if a.list:
        for n, f in sorted(FUNCS.items()):
            print("%-34s %s" % (n, (f.__doc__ or "").strip().split("\n")[0][:110]))
            print("%-34s %s" % ("", ", ".join(p for p in inspect.signature(f).parameters)))
        return 0
    if not re.fullmatch(r"\d{6}", a.period):
        sys.exit("period must be YYYYMM")
    todo = [c for c in CHECKS if not a.only or c["slug"] == a.only]
    if not todo:
        sys.exit("No checks configured (edit CHECKS in this file) or --only matched nothing.")
    script = Path(sys.argv[0]).name
    failed = 0
    for entry in todo:
        res, payload, stem = run_one(entry, cfg, root, a.period, a.message, script)
        print(res.summary())
        print("  -> validation/%s.flow.json%s" % (stem, "" if entry.get("node_id") else "  (node_id 0: create the Flow check node first, then set node_id)"))
        failed += 0 if res.matched else 1
    print("%d check(s) run, %d failed. Record each .flow.json with the record_run tool." % (len(todo), failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
