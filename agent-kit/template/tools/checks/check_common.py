"""Shared helpers for the check_ library: results, data loading, masking and the Flow `record_run` payload.

A check is a function that takes rows (list of dicts, column names normalised to lowercase snake_case) plus parameters
and returns a `Result`. Every compared item becomes a row: key, left, right, status and a reason, so a failure can be
diagnosed from the row, and Flow's check node gets a run per period in exactly the shape `record_run` expects.

Nothing here reads or prints credentials, and nothing is sent anywhere: payloads are written as files for the agent to
pass to the `record_run` MCP tool. Full, unmasked results stay in the period's `validation/` folder under the data root
(outside the repo when `paths.data_root` is external; gitignored when it is inside).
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


# ---- data root: where client data lives (inside the repo by default, or an external / OneDrive-mapped SharePoint folder) ------
# One resolver for every script (check_, verify_, profile_workbook, scaffolding). Precedence: env > config > default.
#   1. env var FLOWKB_DATA_ROOT (primary), else DATA_ROOT (accepted alias)   per machine, no config edit needed
#   2. flow.project.json  paths.data_root                                    written by setup-client at setup
#   3. "Automated Processes" under the repo root                             the original in-repo default
# The value may use ~, $VAR, ${VAR} and %VAR% (e.g. %OneDrive%\Site\Processes). A relative value resolves against the repo
# root; an absolute value is used as is. Layout under it (the same for every process):
#   <data_root>/<process>/<YYYYMM>/{reference, input, output, output/archive, validation}
# A file's role is read from the folder it sits in (infer_role), never from per-file configuration.
DATA_ROOT_ENV = "FLOWKB_DATA_ROOT"
DATA_ROOT_ENV_ALIASES = ("DATA_ROOT",)
DEFAULT_DATA_ROOT = "Automated Processes"
ROLE_FOLDERS = ("reference", "input", "output", "validation")      # "archive" is output/archive
ROLES = ROLE_FOLDERS + ("archive",)
_WIN_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//[^/])")           # C:\x, C:/x, \\server\share


def _expand_text(s, what="path"):
    """Expand ~, $VAR, ${VAR} and %VAR% (all three on every OS). An unknown variable is an error, never a silent literal folder."""
    s = str(s).strip()
    if s == "~" or s.startswith(("~/", "~\\")):
        s = os.path.expanduser("~") + s[1:]
    miss = []

    def sub(m):
        name = m.group(1) or m.group(2) or m.group(3)
        v = os.environ.get(name)
        if v is None:
            for k, val in os.environ.items():                       # Windows env names are case-insensitive
                if k.lower() == name.lower():
                    v = val
                    break
        if not v:
            miss.append(name)
            return m.group(0)
        return v
    for _ in range(5):                                              # values may themselves hold a variable; bounded
        t = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|%([A-Za-z_][A-Za-z0-9_]*)%", sub, s)
        if t == s:
            break
        s = t
    if miss:
        sys.exit("The %s %r uses environment variable(s) that are not set: %s" % (what, s, ", ".join(sorted(set(miss)))))
    return s


def _to_path(s, what="path"):
    "Text -> Path on this machine, refusing a Windows-style absolute path on a machine that cannot use it."
    if _WIN_ABS.match(s) and os.sep == "/":
        sys.exit("%s %r is a Windows path but this machine is not Windows. Use a path that exists here (or set %s)." % (
            what.capitalize(), s, DATA_ROOT_ENV))
    if os.sep == "/" and "\\" in s:
        s = s.replace("\\", "/")                                    # a relative value written with backslashes
    return Path(s)


def data_root_info(cfg, repo_root, environ=None):
    """{path, source, raw, inside_repo}. source is 'env FLOWKB_DATA_ROOT', 'env DATA_ROOT', 'config' or 'default'."""
    env = os.environ if environ is None else environ
    raw, source = None, None
    for name in (DATA_ROOT_ENV,) + DATA_ROOT_ENV_ALIASES:
        if str(env.get(name, "")).strip():
            raw, source = str(env[name]).strip(), "env " + name
            break
    if raw is None:
        raw = str((cfg.get("paths") or {}).get("data_root") or "").strip()
        source = "config"
    if not raw:
        raw, source = DEFAULT_DATA_ROOT, "default"
    if raw.startswith("__") and raw.endswith("__"):
        sys.exit("paths.data_root in flow.project.json is an unfilled placeholder (%s). Re-run setup-client with --data-root." % raw)
    p = _to_path(_expand_text(raw, "data root"), "data root")
    root = Path(repo_root)
    p = Path(os.path.normpath(str(p if p.is_absolute() else root / p)))
    return {"path": p, "source": source, "raw": raw, "inside_repo": _inside(p, root)}


def _inside(path, root):
    try:
        Path(os.path.normcase(os.path.realpath(str(path)))).relative_to(Path(os.path.normcase(os.path.realpath(str(root)))))
        return True
    except ValueError:
        return False


def resolve_data_root(cfg, repo_root, environ=None, must_exist=None):
    """The data root as an absolute Path. An EXTERNAL root must already exist (a OneDrive / SharePoint folder that is not
    synced or mounted must fail loudly, not be created as a stray folder tree); an in-repo root is created on demand."""
    info = data_root_info(cfg, repo_root, environ)
    need = (not info["inside_repo"]) if must_exist is None else must_exist
    if need and not info["path"].is_dir():
        sys.exit("Data root does not exist: %s (from %s). Is the OneDrive / SharePoint folder synced and mounted? "
                 "Set %s to the right path, or fix paths.data_root in flow.project.json." % (info["path"], info["source"], DATA_ROOT_ENV))
    return info["path"]


def process_dir(cfg, repo_root, period=None, environ=None):
    "<data_root>/<process>[/<period>]"
    d = resolve_data_root(cfg, repo_root, environ) / cfg["process"]["name"]
    return d / period if period else d


def validation_dir(cfg, repo_root, period, create=False, environ=None):
    "<data_root>/<process>/<period>/validation: where unmasked, row-level results go (never the repo when the root is external)."
    d = process_dir(cfg, repo_root, period, environ) / "validation"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def locate(path, cfg=None, repo_root=None, environ=None):
    """(process, period, role) for a path inside <data_root>/<process>/<YYYYMM>/<role>/..., read from the folders. Any part
    that cannot be read is None. With no cfg the path is scanned for a YYYYMM folder instead."""
    p = Path(os.path.normpath(str(path)))
    parts = None
    if cfg is not None and repo_root is not None:
        try:
            dr = data_root_info(cfg, repo_root, environ)["path"]
            parts = list(Path(os.path.realpath(str(p))).relative_to(os.path.realpath(str(dr))).parts)
        except ValueError:
            parts = None
    if parts is None:
        ps = list(p.parts)
        idx = [i for i, x in enumerate(ps) if re.fullmatch(r"\d{6}", x)]
        parts = ([None] + ps[idx[-1]:] if idx[-1] == 0 else ps[idx[-1] - 1:]) if idx else []
    proc = parts[0] if len(parts) > 1 else None
    period = parts[1] if len(parts) > 2 and re.fullmatch(r"\d{6}", parts[1]) else None
    role = None
    if period and len(parts) > 2:
        first = parts[2].lower()
        if first == "output" and len(parts) > 3 and parts[3].lower() == "archive":
            role = "archive"
        elif first in ROLE_FOLDERS:
            role = first
    return proc, period, role


def infer_role(path, cfg=None, repo_root=None, environ=None):
    "reference | input | output | archive | validation | None, from the folder the file sits in."
    return locate(path, cfg, repo_root, environ)[2]


def expand_spec_path(text, cfg, repo_root, period=None):
    """Fill {data_root}, {process_dir}, {period} and {process} in a data spec path (other braces are left alone), expand
    ~ and environment variables, and return an absolute Path. A relative path resolves against the repo root; an absolute one
    (e.g. a OneDrive-mapped folder) is used as is."""
    root = Path(repo_root)
    vals = {}
    if "{data_root}" in text:
        vals["data_root"] = str(resolve_data_root(cfg, root))
    if "{process_dir}" in text:
        vals["process_dir"] = str(process_dir(cfg, root, period))
    if "{period}" in text:
        vals["period"] = str(period or "")
    if "{process}" in text:
        vals["process"] = cfg["process"]["name"]
    text = re.sub(r"\{(data_root|process_dir|period|process)\}", lambda m: vals[m.group(1)], text)
    p = _to_path(_expand_text(text, "data path"), "data path")
    return Path(os.path.normpath(str(p if p.is_absolute() else root / p)))


def portable_ref(path, cfg, repo_root, environ=None):
    """What is recorded in Flow for a file: never a local absolute path. Inside the repo: the repo-relative path (as before).
    Under an external data root: '<data_root>/<process>/<period>/<role>/<file>'. Anywhere else: '<external>/<file name>'."""
    p, root = Path(path), Path(repo_root)
    if _inside(p, root):
        return Path(os.path.relpath(p, root)).as_posix()
    try:
        dr = data_root_info(cfg, root, environ)["path"]
        return "<data_root>/" + Path(os.path.relpath(p, dr)).as_posix() if _inside(p, dr) else "<external>/" + p.name
    except Exception:                                               # noqa: BLE001
        return "<external>/" + p.name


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
    """Side spec -> (rows, meta). Specs: csv:<path> | xlsx:<path>#<sheet>[!<header row>] | sql:<path to .sql>.
    A path may be relative to the repo root (as before) or absolute (e.g. under an external data root), may start with ~ or use
    environment variables, and may use the placeholders {data_root}, {process_dir} (= <data_root>/<process>/<period>) and {period}.
    Flow only ever sees a portable reference (see portable_ref), never a local absolute path.
    SQL goes through tests/verification/verify_template.py's read-only loader when it is present."""
    cfg = cfg or {}
    kind, _, rest = spec.partition(":")
    if kind in ("csv", "xlsx"):
        path_s, _, tail = rest.partition("#")
        path = expand_spec_path(path_s, cfg, root, period)
        ref = portable_ref(path, cfg, root)
    if kind == "csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            rd = csv.reader(f)
            head = [norm(h) for h in next(rd)]
            rows = [dict(zip(head, r)) for r in rd]
        return rows, {"ref": ref, "hash": sha256_file(path)}
    if kind == "xlsx":
        import openpyxl
        sheet, _, hdr = tail.partition("!")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb[sheet] if sheet else wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        for _ in range(int(hdr or 1) - 1):
            next(it)
        head = [norm(h) if h is not None else "" for h in next(it)]
        rows = [dict(zip(head, r)) for r in it if any(v is not None for v in r)]
        wb.close()
        return rows, {"ref": ref, "sheet": ws.title, "hash": sha256_file(path)}
    if kind == "sql":
        import importlib.util
        vt = Path(root) / "tests" / "verification" / "verify_template.py"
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
    """Write <check>__<period>__runNN.{csv,flow.json,md} to the period's validation/ folder (under the data root) and return (payload, stem)."""
    vdir = validation_dir(cfg, root, period, create=True)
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
