"""Shared helpers for the check_ library: results, data loading, masking and the Flow `record_run` payload.

A check is a function that takes rows (list of dicts, column names normalised to lowercase snake_case) plus parameters
and returns a `Result`. Every compared item becomes a row: key, left, right, status and a reason, so a failure can be
diagnosed from the row, and Flow's check node gets a run per period in exactly the shape `record_run` expects.

Nothing here reads or prints credentials, and nothing is sent anywhere: payloads are written as files for the agent to
pass to the `record_run` MCP tool. Full, unmasked results stay in the period's `validation/` folder (gitignored).
"""
import csv
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

STATUSES = ("match", "mismatch", "missing_left", "missing_right")
FAIL_STATUSES = ("mismatch", "missing_left", "missing_right")


# ---- small helpers ----------------------------------------------------------------------------------------------------
def norm(h):
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def num(v):
    "float or None. Handles 1,234.50 and accounting negatives such as (1,234.50)."
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("$", "").strip()
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        f = float(s)
    except ValueError:
        return None
    return -f if neg else f


def total(rows, col):
    return round(sum(num(r.get(col)) or 0.0 for r in rows), 6)


def norm_key(v, strip_zeros=False, fold_case=True):
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    if fold_case:
        s = s.lower()
    if strip_zeros and s.isdigit():
        s = s.lstrip("0") or "0"
    return s


def period_add(period, months):
    "YYYYMM + months -> YYYYMM"
    y, m = int(period[:4]), int(period[4:])
    i = y * 12 + (m - 1) + months
    return "%04d%02d" % (i // 12, i % 12 + 1)


def norm_period(v):
    "Accepts 202610, '2026-10', '2026/10', a date, or a datetime and returns 'YYYYMM' (None when it cannot)."
    if v is None or v == "":
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return "%04d%02d" % (v.year, v.month)
    s = re.sub(r"[^0-9]", "", str(v))
    return s[:6] if len(s) >= 6 and 1 <= int(s[4:6]) <= 12 else None


def fy_of(period, fy_start_month=1):
    "Financial year label for a YYYYMM period: the calendar year in which the FY ends."
    y, m = int(period[:4]), int(period[4:])
    return y if fy_start_month == 1 else (y + 1 if m >= fy_start_month else y)


# ---- results ----------------------------------------------------------------------------------------------------------
class Result(object):
    """One check's outcome. `rows` are dicts: key, left, right, status, reason (and diff when numeric)."""

    def __init__(self, name, title, key_label="", value_label="", left_label="", right_label="", tolerance=0.005):
        self.name, self.title, self.key_label, self.value_label = name, title, key_label, value_label
        self.left_label, self.right_label, self.tolerance = left_label, right_label, tolerance
        self.rows, self.notes, self.warnings, self.stats = [], [], [], {}
        self.matched_override = None
        self.rows_total = None   # when the check summarises more items than rows kept

    def add(self, key, left=None, right=None, status=None, reason=None, tol=None):
        "Add a compared item. Numbers are compared within tolerance (abs diff); otherwise pass `status` yourself."
        tol = self.tolerance if tol is None else tol
        ln, rn = num(left), num(right)
        diff = None
        if status is None:
            if left is None:
                status = "missing_left"
            elif right is None:
                status = "missing_right"
            elif ln is not None and rn is not None:
                diff = round(ln - rn, 6)
                status = "match" if abs(diff) <= tol + 1e-9 else "mismatch"
                reason = reason if status == "mismatch" else None
                if status == "mismatch" and not reason:
                    reason = "difference %s exceeds tolerance %g" % (fmt(diff), tol)
            else:
                status = "match" if str(left).strip() == str(right).strip() else "mismatch"
        elif ln is not None and rn is not None:
            diff = round(ln - rn, 6)
        self.rows.append({"key": str(key), "left": left, "right": right, "diff": diff, "status": status, "reason": reason})
        return self.rows[-1]

    def warn(self, text):
        "Something worth a person's attention that does not fail the check (shown in the run message)."
        self.warnings.append(text)

    @property
    def counts(self):
        return {s: sum(1 for r in self.rows if r["status"] == s) for s in STATUSES}

    @property
    def matched(self):
        if self.matched_override is not None:
            return self.matched_override
        c = self.counts
        return bool(self.rows) and not any(c[s] for s in FAIL_STATUSES)

    @property
    def failures(self):
        return [r for r in self.rows if r["status"] != "match"]

    def summary(self):
        c = self.counts
        base = "%s: %s | %d item(s): %d ok, %d mismatch, %d missing left, %d missing right" % (
            self.name, "PASS" if self.matched else "FAIL", len(self.rows), c["match"], c["mismatch"], c["missing_left"], c["missing_right"])
        return base + ("; " + "; ".join(self.warnings) if self.warnings else "")


def fmt(v):
    if v is None:
        return "-"
    return ("%.2f" % v) if isinstance(v, float) else str(v)


# ---- config and data loading ------------------------------------------------------------------------------------------
def load_cfg(start=None):
    here = Path(start or __file__).resolve()
    for p in [Path.cwd()] + list(here.parents):
        f = p / "flow.project.json"
        if f.is_file():
            return json.loads(f.read_text(encoding="utf8")), p
    sys.exit("flow.project.json not found")


def flow_ids(cfg):
    "(process id, process name) from flow.process_id / process_name, falling back to the older project_id / project_name keys."
    f = cfg.get("flow", {})
    return f.get("process_id", f.get("project_id")), f.get("process_name", f.get("project_name"))


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return "sha256:" + h.hexdigest()


def load_rows(root, spec, cfg=None, period=None):
    """Side spec -> (rows, meta). Specs: csv:<repo-relative path> | xlsx:<path>#<sheet>[!<header row>] | sql:<path to .sql>.
    Paths are repo-relative. SQL goes through tests/verification/verify_template.py's read-only loader when it is present."""
    kind, _, rest = spec.partition(":")
    if Path(rest.partition("#")[0]).is_absolute():
        sys.exit("Use repo-relative paths, not absolute: %s" % rest)
    if kind == "csv":
        path = root / rest
        with open(path, newline="", encoding="utf-8-sig") as f:
            rd = csv.reader(f)
            head = [norm(h) for h in next(rd)]
            rows = [dict(zip(head, r)) for r in rd]
        return rows, {"ref": rest, "hash": sha256_file(path)}
    if kind == "xlsx":
        import openpyxl
        path_s, _, tail = rest.partition("#")
        sheet, _, hdr = tail.partition("!")
        path = root / path_s
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb[sheet] if sheet else wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        for _ in range(int(hdr or 1) - 1):
            next(it)
        head = [norm(h) if h is not None else "" for h in next(it)]
        rows = [dict(zip(head, r)) for r in it if any(v is not None for v in r)]
        wb.close()
        return rows, {"ref": path_s, "sheet": ws.title, "hash": sha256_file(path)}
    if kind == "sql":
        import importlib.util
        vt = root / "tests" / "verification" / "verify_template.py"
        if not vt.is_file():
            sys.exit("sql: specs need tests/verification/verify_template.py (read-only SQL loader).")
        spec_ = importlib.util.spec_from_file_location("verify_template", vt)
        mod = importlib.util.module_from_spec(spec_)
        spec_.loader.exec_module(mod)
        return mod.load_side(root, spec, cfg or {}, period or "")
    sys.exit("Unknown data spec %r (use csv:, xlsx: or sql:)" % spec)


# ---- masking, capping, hashing and the Flow payload -------------------------------------------------------------------
def _row_cfg(cfg):
    r = cfg.get("row_results", {})
    return {"cap": int(r.get("max_rows_to_flow", 500)), "sample": int(r.get("matches_sample", 25)),
            "hash": bool(r.get("hash_row_keys")) or r.get("key_mode") == "hash", "salt_env": r.get("key_hash_salt_env_var", "ROW_HASH_SALT"),
            "n": int(r.get("key_hash_length", 12)), "mask_cols": set(r.get("mask_columns", [])), "mask_text": r.get("mask_text_values", True)}


def _salt(c):
    salt = os.environ.get(c["salt_env"], "")
    if c["hash"] and len(salt) < 16:
        sys.exit("Key hashing needs env var %s: a secret of at least 16 characters, the same for every run of this client, "
                 "held in your OS or secret store (never in a file or in Flow)." % c["salt_env"])
    return salt


def to_payload(res, cfg, period, node_id, run_by=None, message="", left_meta=None, right_meta=None):
    """Capped, masked payload in the exact shape of Flow's record_run (failures first, then a sample of matches)."""
    c = _row_cfg(cfg)
    salt = _salt(c)
    rows = res.rows
    bad = sorted(res.failures, key=lambda r: -(abs(r["diff"]) if r["diff"] is not None else float("inf")))
    good = [r for r in rows if r["status"] == "match"]
    step = max(1, len(good) // c["sample"]) if c["sample"] else 0
    pick = bad[:c["cap"]] + (good[::step][:c["sample"]] if c["sample"] else [])
    out = []
    for r in pick:
        key = r["key"]
        if c["hash"]:
            key = "|".join("h:" + hmac.new(salt.encode(), p.encode(), hashlib.sha256).hexdigest()[:c["n"]] for p in key.split("|"))
        item = {"key": key, "left": _mask(r["left"], c), "right": _mask(r["right"], c), "status": r["status"]}
        if r["reason"]:
            item["reason"] = r["reason"]
        if r["diff"] is not None:
            item["diff"] = r["diff"]
        out.append(item)
    cnt = res.counts
    notes = list(res.notes)
    notes.append("Rows sent to Flow: %d of %d (failures first, capped at %d; plus a sample of matches). Full results are local." % (
        len(out), len(rows), c["cap"]))
    payload = {"node_id": node_id, "period": period, "tolerance": res.tolerance, "matched": res.matched,
               "rows_compared": len(rows), "rows_matched": cnt["match"], "rows_mismatched": cnt["mismatch"],
               "missing_left": cnt["missing_left"], "missing_right": cnt["missing_right"],
               "key_label": res.key_label, "value_label": res.value_label,
               "left": dict(left_meta or {}, label=res.left_label), "right": dict(right_meta or {}, label=res.right_label),
               "summary": res.summary()[:400],
               "message": ((message.strip() + " | ") if message.strip() else "") + " ".join(notes),
               "run_by": run_by or cfg.get("flow", {}).get("actor", "copilot-excel-decomposer"), "rows": out}
    if c["hash"]:
        payload["keys_hashed"] = True
        payload["key_hash_alg"] = "hmac-sha256/%d" % c["n"]
    for side in ("left", "right"):
        payload[side] = {k: v for k, v in payload[side].items() if v not in ("", None)}
    return payload


def _mask(v, c):
    if num(v) is None and v is not None and c["mask_text"]:
        return "***"
    return v


def write_outputs(res, cfg, root, period, node_id, script, message="", left_meta=None, right_meta=None):
    """Write <check>__<period>__runNN.{csv,flow.json,md} to the period's validation/ folder and return (payload, stem)."""
    proc = cfg["process"]["name"]
    vdir = root / cfg["paths"]["data_root"] / proc / period / "validation"
    vdir.mkdir(parents=True, exist_ok=True)
    run_no = 1 + len(list(vdir.glob("%s__%s__run*.csv" % (res.name, period))))
    stem = "%s__%s__run%02d" % (res.name, period, run_no)
    with open(vdir / (stem + ".csv"), "w", newline="", encoding="utf8") as f:      # full and UNMASKED, local only
        w = csv.writer(f)
        w.writerow(["key", "left", "right", "diff", "status", "reason"])
        for r in res.rows:
            w.writerow([r["key"], r["left"], r["right"], r["diff"], r["status"], r["reason"] or ""])
    payload = to_payload(res, cfg, period, node_id, run_by=script, message=message, left_meta=left_meta, right_meta=right_meta)
    (vdir / (stem + ".flow.json")).write_text(json.dumps(payload, indent=2, default=str), encoding="utf8")
    causes = {}
    for r in res.failures:
        causes[r["reason"] or r["status"]] = causes.get(r["reason"] or r["status"], 0) + 1
    md = ["# %s, period %s, run %02d" % (res.name, period, run_no), "", "- %s" % res.title,
          "- Result: **%s**" % ("PASS" if res.matched else "FAIL"), "- " + res.summary()] + \
         ["- Cause: %s x %d" % (k, v) for k, v in sorted(causes.items(), key=lambda kv: -kv[1])[:20]]
    (vdir / (stem + ".md")).write_text("\n".join(md) + "\n", encoding="utf8")
    return payload, stem
