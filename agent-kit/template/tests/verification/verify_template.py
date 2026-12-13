#!/usr/bin/env python3
"""Verification script template: compare a LEFT side (Excel / reference) with a RIGHT side (SQL / automated output).

This is the VALIDATION pass, separate from the automated process. Reference files are for assessment and validation only:
  - Only the LEFT side may read a period's reference/ folder. The RIGHT side is what the automation produced (output/, a live
    input or SQL); a right side in reference/ is refused, because then nothing automated is being checked.
  - The automated process (process_ / report_ / check_ scripts) never imports or runs this file, and never needs a reference file.
  - When a period has no reference file (the normal case once the process is automated) the script says so, writes nothing and
    exits with code 3 ("validation skipped"), so a scheduler can tell it apart from a pass (0) or a mismatch (1).

Copy to tests/verification/<slug>/verify_<target_slug>.py (the verify_ prefix is the naming convention for parallel-run verification; permanent checks are check_ scripts, see tools/checks/), then edit DEFAULTS (or pass arguments). Run from the repo root.
Compares the FULL data locally, writes results to the period's validation/ folder, and writes a capped, masked
payload (`.flow.json`) in the exact shape of Flow's `record_run` MCP tool. The agent then calls `record_run` with it.

Side specs:
  xlsx:<path>#<sheet>[!<bounds>]       e.g. xlsx:{process_dir}/reference/Book.xlsx#Calc!1
      <bounds> says where the table sits on the sheet (default: header on row 1, data to the end of the sheet):
        4  header on row 4 | 4:blank  stop at the first blank row (a control block or notes below are not read) | 4:20  last data row 20
        A4:E8  an explicit range (first row = header) | table:Name  an Excel table | name:Name  a defined (named) range
      e.g. xlsx:{process_dir}/reference/Book.xlsx#Report!4:blank   or   xlsx:{process_dir}/reference/Book.xlsx#!table:TeamSales
  csv:<path>                            first row = header
  sql:<path to .sql>                    read-only; uses the DSN in env var database.dsn_env_var; :period is substituted
A <path> is relative to the repo root, or absolute (e.g. a OneDrive-mapped SharePoint folder); it may start with ~, use env vars,
and use the placeholders {data_root}, {process_dir} (= <data_root>/<process>/<period>) and {period}. The data root is the env var
FLOWKB_DATA_ROOT (or DATA_ROOT), else paths.data_root in flow.project.json, else "Automated Processes" (check_common.py).
What Flow records is a portable reference ("<data_root>/Proc/202601/input/x.csv"), never a local absolute path.
No credentials are accepted or printed.

Row keys (optional hashing, off by default): set "hash_row_keys": true under row_results in flow.project.json. Keys are then
replaced by "h:" + the first key_hash_length (default 12) hex characters of HMAC-SHA256(salt, key) BEFORE anything is sent,
and the run is flagged keys_hashed in Flow. The salt is read from the env var named by row_results.key_hash_salt_env_var
(default ROW_HASH_SALT); it is never in a file. Keep the same salt for a client so the same key hashes the same in every run.
Look a key up locally (needs the same salt; nothing is sent anywhere):
  python verify_<target>.py --lookup-key "CLM-100017"        -> prints the hash to search for in Flow
  python verify_<target>.py --lookup-hash "h:3fa9c0d1e2b4"   -> finds the real key in this period's local validation CSVs
"""
import argparse
import csv
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

# The shared data-root resolver lives in tools/checks/check_common.py (found by walking up from this file or the working folder).
for _c in [Path(__file__).resolve().parent] + list(Path(__file__).resolve().parents) + [Path.cwd()] + list(Path.cwd().parents):
    if (_c / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "tools" / "checks"))
        break
import check_common as cc   # noqa: E402

# ---- edit per target (or pass as arguments) -------------------------------------------------------------------------
DEFAULTS = {
    "target_slug": "example_input",          # used in file names: <target>__<period>__runNN.*
    "verification_node_id": "",              # Flow node id of the verification node (record_run node_id)
    "left": "", "right": "",                 # side specs (see above)
    "left_node_id": "", "right_node_id": "", # Flow node ids of what each side is (Excel input / reference output; DB input / automated output)
    "left_label": "Excel (reference)", "right_label": "SQL / automated",
    "key": "",                               # comma-separated key column(s), after header normalisation (lowercase snake_case)
    "values": "",                            # comma-separated value column(s) to compare
}
# ---------------------------------------------------------------------------------------------------------------------

ROOT = Path.cwd()


def load_cfg():
    return cc.load_cfg(__file__)


def norm(h):
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def num(v):
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return "sha256:" + h.hexdigest()


def iso_mtime(p):
    return dt.datetime.fromtimestamp(Path(p).stat().st_mtime, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rel(root, p, cfg=None, period=None):
    "Absolute Path for a data path (relative to the repo root, or absolute, with {data_root}/{process_dir}/{period} placeholders)."
    return cc.expand_spec_path(p, cfg or {}, root, period)


# ---- loaders: each returns (rows: list[dict normalised-name -> value], meta: dict for Flow side) -------------------
def load_xlsx(root, spec, cfg=None, period=None):
    path_s, _, rest = spec.partition("#")
    sheet, _, bounds = rest.partition("!")
    path = rel(root, path_s, cfg, period)
    rows, title = cc.read_xlsx_table(path, sheet, bounds)       # bounds: N | N:blank | N:endrow | A4:E8 | table:Name | name:Name
    return rows, {"ref": cc.portable_ref(path, cfg or {}, root), "sheet": title, "hash": sha256_file(path), "modified": iso_mtime(path)}


def load_csv(root, spec, cfg=None, period=None):
    path = rel(root, spec, cfg, period)
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f)
        head = [norm(h) for h in next(rd)]
        rows = [dict(zip(head, r)) for r in rd]
    return rows, {"ref": cc.portable_ref(path, cfg or {}, root), "hash": sha256_file(path), "modified": iso_mtime(path)}


def load_sql(root, spec, cfg, period):
    "Read-only SQL side; the loader lives in tools/checks/check_common.py (runtime library), this script only uses it."
    return cc.load_sql_rows(root, spec, cfg, period, connect=get_connection)


def get_connection(dsn):
    """Return a DB-API connection using a READ-ONLY role (default: check_common.get_connection). Adapt here only if this
    verification needs a different driver. Never print dsn."""
    return cc.get_connection(dsn)


SKIPPED = 3          # exit code: no reference for this period, nothing compared or written


class NoReference(Exception):
    "The left (reference) file for this period does not exist."


def load_side(root, spec, cfg, period, side="left"):
    """(rows, meta) for one side. side="left" may read reference/ (the validation baseline; raises NoReference when the period has
    none); side="right" is the automated result and is refused if it points into reference/."""
    kind, _, rest = spec.partition(":")
    if kind in ("xlsx", "csv"):
        path = rel(root, rest.partition("#")[0], cfg, period)
        if cc.is_reference_path(path, cfg, root):
            if side != "left":
                cc.assert_runtime_source(path, cfg, root, what="right (automated) side")
            if not path.is_file():
                raise NoReference(cc.portable_ref(path, cfg or {}, root))
    if kind == "xlsx":
        return load_xlsx(root, rest, cfg, period)
    if kind == "csv":
        return load_csv(root, rest, cfg, period)
    if kind == "sql":
        return load_sql(root, rest, cfg, period)
    sys.exit("Unknown side spec %r (use xlsx:, csv: or sql:)" % spec)


# ---- comparison -------------------------------------------------------------------------------------------------------
def index(rows, keys, vals):
    """key -> {val: value}; duplicate keys are summed for numbers (counted and reported, never silent)."""
    out, dups = {}, 0
    for r in rows:
        k = "|".join(str(r.get(c, "")).strip() for c in keys)
        cur = out.get(k)
        if cur is None:
            out[k] = {v: r.get(v) for v in vals}
        else:
            dups += 1
            for v in vals:
                a, b = num(cur[v]), num(r.get(v))
                if a is not None and b is not None:
                    cur[v] = a + b
    return out, dups


def compare(left, right, keys, vals, tol):
    L, dl = index(left, keys, vals)
    R, dr = index(right, keys, vals)
    res = []
    for k in sorted(set(L) | set(R)):
        for v in vals:
            lv = L.get(k, {}).get(v) if k in L else None
            rv = R.get(k, {}).get(v) if k in R else None
            key = k if len(vals) == 1 else "%s|%s" % (k, v)
            ln, rn = num(lv), num(rv)
            diff = None
            if k not in L:
                st, why = "missing_left", "Key not found in left (%s) side" % "reference"
            elif k not in R:
                st, why = "missing_right", "Key not found in right (automated) side"
            elif ln is not None and rn is not None:
                diff = round(ln - rn, 10)
                st = "match" if abs(diff) <= tol + 1e-9 else "mismatch"
                why = None if st == "match" else "Difference exceeds tolerance %g" % tol
            else:
                st = "match" if str(lv).strip() == str(rv).strip() else "mismatch"
                why = None if st == "match" else "Text values differ"
            res.append({"key": key, "col": v, "key_parts": k, "left": lv, "right": rv, "diff": diff, "status": st, "reason": why})
    return res, dl, dr


def hash_settings(cfg_rows):
    "(hash_all_keys, salt_env_var, hex_length). hash_row_keys is the switch; legacy key_mode=='hash' still works."
    on = bool(cfg_rows.get("hash_row_keys")) or cfg_rows.get("key_mode") == "hash"
    n = int(cfg_rows.get("key_hash_length", 12))
    if not 8 <= n <= 32:
        sys.exit("row_results.key_hash_length must be between 8 and 32")
    return on, cfg_rows.get("key_hash_salt_env_var", "ROW_HASH_SALT"), n


def get_salt(env_name, needed):
    salt = os.environ.get(env_name, "")
    if needed and len(salt) < 16:
        sys.exit("Key hashing needs env var %s: a secret of at least 16 characters, the same for every run of this client, "
                 "held in your OS or secret store (never in a file or in Flow)." % env_name)
    return salt


def hash_key(part, salt, n=12):
    return "h:" + hmac.new(salt.encode(), str(part).encode(), hashlib.sha256).hexdigest()[:n]


def mask_key(key_parts, cfg_rows, keys, salt):
    hash_all, _env, n = hash_settings(cfg_rows)
    parts = key_parts.split("|")
    masked_cols = set(cfg_rows.get("mask_columns", []))
    out = []
    for name, p in zip(keys, parts):
        if hash_all or name in masked_cols:
            if not salt:
                sys.exit("hash_row_keys / mask_columns need the salt env var (a stable secret, not in any file).")
            out.append(hash_key(p, salt, n))
        else:
            out.append(p)
    return "|".join(out)


def lookup(cfg, root, a):
    "Local-only helpers. They print real keys on THIS machine only; never paste the output into chat or Flow."
    rows_cfg = cfg.get("row_results", {})
    _on, env_name, n = hash_settings(rows_cfg)
    salt = get_salt(env_name, True)
    if a.lookup_key:
        print("|".join(hash_key(p, salt, n) for p in a.lookup_key.split("|")))
        return 0
    wanted = a.lookup_hash.strip()
    toks = wanted.split("|")      # hashed tokens start with "h:"; anything else (e.g. a value-column suffix) is plain
    ntok = len(toks)
    vdir = cc.validation_dir(cfg, root, a.period)
    pat = "%s__%s__run*.csv" % ((a.target_slug if a.target_slug != DEFAULTS["target_slug"] else "*"), a.period)
    found = 0
    for f in sorted(vdir.glob(pat)):
        with open(f, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                parts = r["key"].split("|")[:ntok]
                if len(parts) == ntok and all((hash_key(p, salt, n) if t.startswith("h:") else p) == t
                                              for p, t in zip(parts, toks)):
                    print("%s: key %s (left %s, right %s, %s)" % (f.name, "|".join(parts), r["left"], r["right"], r["status"]))
                    found += 1
    if not found:
        print("No local row hashes to %s in %s (same salt? same period?)" % (wanted, cc.portable_ref(vdir, cfg, root)))
    return 0 if found else 1


def mask_val(v, col, cfg_rows):
    if col in set(cfg_rows.get("mask_columns", [])):
        return "***"
    if num(v) is None and v is not None and cfg_rows.get("mask_text_values", True):
        return "***"
    return v


def main(argv=None):
    cfg, root = load_cfg()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k, d in DEFAULTS.items():
        ap.add_argument("--" + k.replace("_", "-"), default=d)
    ap.add_argument("--period", default=cfg["process"]["period"])
    ap.add_argument("--tolerance", type=float, default=cfg.get("verification", {}).get("tolerance", 0.005))
    ap.add_argument("--message", default="", help="what changed in this iteration (hypothesis and change). No data values.")
    ap.add_argument("--print-payload", action="store_true", help="print the Flow payload JSON (masked, capped)")
    ap.add_argument("--lookup-key", default="", help="print the hash of a real key (local only; needs the salt env var)")
    ap.add_argument("--lookup-hash", default="", help="find the real key for a hash in this period's local validation CSVs")
    a = ap.parse_args(argv)
    if a.lookup_key or a.lookup_hash:
        if not re.fullmatch(r"\d{6}", a.period):
            sys.exit("period must be YYYYMM")
        return lookup(cfg, root, a)
    if not (a.left and a.right and a.key and a.values):
        sys.exit("Set left, right, key and values (DEFAULTS in this file or arguments).")
    if not re.fullmatch(r"\d{6}", a.period):
        sys.exit("period must be YYYYMM")
    keys, vals = [norm(x) for x in a.key.split(",")], [norm(x) for x in a.values.split(",")]
    rows_cfg = cfg.get("row_results", {})
    cap, sample_n = int(rows_cfg.get("max_rows_to_flow", 500)), int(rows_cfg.get("matches_sample", 25))
    hash_all, salt_env, hash_n = hash_settings(rows_cfg)
    salt = get_salt(salt_env, hash_all or bool(rows_cfg.get("mask_columns")))   # fail before any file is written

    try:
        left, lmeta = load_side(root, a.left, cfg, a.period, side="left")
    except NoReference as e:
        print("%s: validation skipped for %s: no reference file (%s). The automated process does not need one; nothing written." % (
            a.target_slug, a.period, e))
        return SKIPPED
    right, rmeta = load_side(root, a.right, cfg, a.period, side="right")
    res, dl, dr = compare(left, right, keys, vals, a.tolerance)
    counts = {s: sum(1 for r in res if r["status"] == s) for s in ("match", "mismatch", "missing_left", "missing_right")}
    matched = counts["mismatch"] + counts["missing_left"] + counts["missing_right"] == 0 and len(res) > 0

    # local files (full, UNMASKED; under the data root, never in a tracked folder)
    period = a.period
    vdir = cc.validation_dir(cfg, root, period, create=True)      # under the data root: outside the repo when it is external
    run_no = 1 + len(list(vdir.glob("%s__%s__run*.csv" % (a.target_slug, period))))
    stem = "%s__%s__run%02d" % (a.target_slug, period, run_no)
    with cc.safe_open(vdir / (stem + ".csv"), cfg, root, "w", newline="", encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(["key", "left", "right", "diff", "status", "reason"])
        for r in res:
            w.writerow([r["key"], r["left"], r["right"], r["diff"], r["status"], r["reason"] or ""])

    # capped, masked rows for Flow: failures first (largest abs diff first), then an even sample of matches
    bad = [r for r in res if r["status"] != "match"]
    bad.sort(key=lambda r: -(abs(r["diff"]) if r["diff"] is not None else float("inf")))
    good = [r for r in res if r["status"] == "match"]
    step = max(1, len(good) // sample_n) if sample_n else 0
    pick = bad[:cap] + (good[::step][:sample_n] if sample_n else [])
    masked_vals = set(rows_cfg.get("mask_columns", []))
    rc = {"hash": hash_all, "n": hash_n, "mask_cols": masked_vals, "redact": rows_cfg.get("redact_reason_text")}
    redact = cc.make_redactor(rc, salt, [r["key_parts"] for r in res]) if cc._redact_on(rc) else (lambda t, own_key="": t)
    flow_rows = []
    for r in pick:
        item = {"key": mask_key(r["key_parts"], rows_cfg, keys, salt) + ("" if len(vals) == 1 else "|" + r["col"]),
                "left": mask_val(r["left"], r["col"], rows_cfg), "right": mask_val(r["right"], r["col"], rows_cfg),
                "status": r["status"]}
        if r["reason"]:
            item["reason"] = redact(r["reason"], r["key_parts"])      # no raw keys or amounts in text sent to Flow when hashing / masking
        if r["diff"] is not None and r["col"] not in masked_vals:
            item["diff"] = r["diff"]
        flow_rows.append(item)

    msg = a.message.strip()
    notes = ["Rows sent to Flow: %d of %d (failures first, capped at %d; plus a sample of matches). Full results are local." % (
        len(flow_rows), len(res), cap)]
    if dl or dr:
        notes.append("Duplicate keys summed: left %d, right %d." % (dl, dr))
    payload = {
        "node_id": a.verification_node_id, "period": period, "tolerance": a.tolerance, "matched": matched,
        "rows_compared": len(res), "rows_matched": counts["match"], "rows_mismatched": counts["mismatch"],
        "missing_left": counts["missing_left"], "missing_right": counts["missing_right"],
        "key_label": " + ".join(keys), "value_label": ", ".join(vals),
        "left": dict(lmeta, node_id=a.left_node_id, label=a.left_label),
        "right": dict(rmeta, node_id=a.right_node_id, label=a.right_label),
        "message": (msg + " | " if msg else "") + " ".join(notes),
        "run_by": cfg.get("flow", {}).get("actor", "copilot-excel-decomposer"),
        "rows": flow_rows,
    }
    if hash_all:
        payload["keys_hashed"] = True
        payload["key_hash_alg"] = "hmac-sha256/%d" % hash_n
    for side in ("left", "right"):
        payload[side] = {k: v for k, v in payload[side].items() if v not in ("", None)}
    if len(vals) == 1 and vals[0] not in masked_vals:
        payload["old_value"] = round(sum(num(r["left"]) or 0 for r in res if r["status"] != "missing_left"), 6)
        payload["new_value"] = round(sum(num(r["right"]) or 0 for r in res if r["status"] != "missing_right"), 6)
    cc.safe_write_text(vdir / (stem + ".flow.json"), json.dumps(payload, indent=2, default=str), cfg, root)

    causes = {}
    for r in bad:
        causes[r["reason"]] = causes.get(r["reason"], 0) + 1
    md = ["# %s, period %s, run %02d" % (a.target_slug, period, run_no), "",
          "- Result: **%s**" % ("MATCH" if matched else "NO MATCH"),
          "- Rows compared %d: matched %d, mismatched %d, missing left %d, missing right %d" % (
              len(res), counts["match"], counts["mismatch"], counts["missing_left"], counts["missing_right"]),
          "- Tolerance %g; key %s; values %s" % (a.tolerance, ", ".join(keys), ", ".join(vals)),
          "- Left: %s | Right: %s" % (lmeta["ref"], rmeta["ref"])] + ["- Cause: %s x %d" % (k, v) for k, v in causes.items()]
    cc.safe_write_text(vdir / (stem + ".md"), "\n".join(md) + "\n", cfg, root)

    print("%s: %s | compared %d, matched %d, mismatched %d, missing_left %d, missing_right %d" % (
        stem, "MATCH" if matched else "NO MATCH", len(res), counts["match"], counts["mismatch"], counts["missing_left"], counts["missing_right"]))
    print("Files: %s.{csv,flow.json,md} in %s" % (stem, cc.portable_ref(vdir, cfg, root)))
    if a.print_payload:
        print(json.dumps(payload, indent=2, default=str))
    return 0 if matched else 1


if __name__ == "__main__":
    sys.exit(main())
