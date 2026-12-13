"""Shared helpers for the check_ library: results, data loading, masking and the Flow `record_run` payload.

A check is a function that takes rows (list of dicts, column names normalised to lowercase snake_case) plus parameters
and returns a `Result`. Every compared item becomes a row: key, left, right, status and a reason, so a failure can be
diagnosed from the row, and Flow's check node gets a run per period in exactly the shape `record_run` expects.

Nothing here reads or prints credentials, and nothing is sent anywhere: payloads are written as files for the agent to
pass to the `record_run` MCP tool. Full, unmasked results stay in the period's `validation/` folder under the data root
(outside the repo when `paths.data_root` is external; gitignored when it is inside).

Writes under the data root go through `guard_write` / `safe_open` / `safe_write_text`: only `output/`, `output/archive/`,
`validation/` and the per-process `_history/` folder may be written, never `reference/` or `input/`, never code files, and never
loose files at the process or period level. The one exception is `tools/scaffold_period.py` (scaffold=True), which creates the
period folders and README stubs. See the "Never write to the data root" rule in .github/copilot-instructions.md.

Reference files are for assessment and validation only (the "reference is never a runtime input" rule). `reference/` holds the
client's original workbook for a period; once the process is automated it will not exist. So every runtime reader here
(`load_rows`, the `check_` runner, `process_` / `report_` scripts) refuses a path in `reference/` (`assert_runtime_source`). Only a
`verify_` script (tests/verification/) may read it, and only as its LEFT side (`load_rows(..., allow_reference=True)`).
What the reference may give the automation is (a) mappings, extracted once into the Excel config workbook
`<data_root>/<process>/_config/mappings.xlsx` by `tools/extract_mappings.py` and maintained there by people, and (b) transformation
rules, written as code in `src/<slug>/`. Never a number: figures refresh every period and come from live inputs (`input/`, SQL).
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

    def add(self, key, left=None, right=None, status=None, reason=None, tol=None, safe_reason=None):
        """Add a compared item. Numbers are compared within tolerance (abs diff); otherwise pass `status` yourself.
        `reason` is the full local text. `safe_reason` (optional) is the same without raw keys or amounts: when key hashing or masking
        is on, the Flow payload uses it (still scrubbed) instead of `reason`. Use it when a reason names a key or an amount."""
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
        self.rows.append({"key": str(key), "left": left, "right": right, "diff": diff, "status": status, "reason": reason,
                          "safe_reason": safe_reason})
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

    def summary(self, clean=None):
        "One line. `clean` (optional) scrubs the free-text warnings; the name and the counts are never data."
        c = self.counts
        base = "%s: %s | %d item(s): %d ok, %d mismatch, %d missing left, %d missing right" % (
            self.name, "PASS" if self.matched else "FAIL", len(self.rows), c["match"], c["mismatch"], c["missing_left"], c["missing_right"])
        warns = [clean(w) for w in self.warnings] if clean else self.warnings
        return base + ("; " + "; ".join(warns) if warns else "")


def fmt(v):
    if v is None:
        return "-"
    return ("%.2f" % v) if isinstance(v, float) else str(v)


# ---- config and data loading ------------------------------------------------------------------------------------------
def load_cfg(start=None):
    here = Path(start or __file__).resolve()
    for p in [Path.cwd()] + list(here.parents):
        f = p / "flow.project.json"
        if not f.is_file():
            continue
        data = json.loads(f.read_text(encoding="utf8"))
        # the kit template still has __PLACEHOLDER__ values; never treat it as a live project
        raw = json.dumps(data)
        if "__FLOW_MCP_URL__" in raw or "__PROCESS_NAME__" in raw or "__DATA_ROOT__" in raw:
            continue
        return data, p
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
HISTORY_DIR = "_history"                                             # <data_root>/<process>/_history/: state kept across periods by check_ scripts
CONFIG_DIR = "_config"                                               # <data_root>/<process>/_config/: Excel config (mappings) kept across periods
CONFIG_WORKBOOK = "mappings.xlsx"                                    # the mapping config workbook in _config/ (one sheet per mapping)
WRITABLE_ROLES = ("output", "archive", "validation", "history")      # the only places a script may write under the data root
# _config/ is written only by tools/extract_mappings.py (config=True) and by people; runtime scripts only read it.
CODE_SUFFIXES = (".py", ".pyw", ".pyc", ".ipynb", ".sql", ".ps1", ".psm1", ".sh", ".bash", ".bat", ".cmd", ".js", ".ts", ".vbs", ".r", ".rb", ".pl")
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
        safe_mkdir(d, cfg, repo_root, environ=environ)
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
    role = "history" if len(parts) > 1 and parts[1] == HISTORY_DIR else "config" if len(parts) > 1 and parts[1] == CONFIG_DIR else None
    if period and len(parts) > 2:
        first = parts[2].lower()
        if first == "output" and len(parts) > 3 and parts[3].lower() == "archive":
            role = "archive"
        elif first in ROLE_FOLDERS:
            role = first
    return proc, period, role


def infer_role(path, cfg=None, repo_root=None, environ=None):
    "reference | input | output | archive | validation | history (<process>/_history/) | config (<process>/_config/) | None, from the folder."
    return locate(path, cfg, repo_root, environ)[2]


def history_dir(cfg, repo_root, environ=None):
    "<data_root>/<process>/_history: state the check_ scripts keep across periods (the stale-mapping key history). Local, never sent to Flow."
    return process_dir(cfg, repo_root, None, environ) / HISTORY_DIR


def config_dir(cfg, repo_root, environ=None):
    """<data_root>/<process>/_config: the Excel config workbook(s) that hold the process's MAPPINGS (product to category, account to
    reporting line...). They were extracted once from the reference workbook by tools/extract_mappings.py and are maintained by people
    from then on, so they exist every period, unlike reference/. Mappings only: never figures that refresh each period."""
    return process_dir(cfg, repo_root, None, environ) / CONFIG_DIR


def config_workbook(cfg, repo_root, environ=None):
    "<data_root>/<process>/_config/mappings.xlsx"
    return config_dir(cfg, repo_root, environ) / CONFIG_WORKBOOK


def is_reference_path(path, cfg=None, repo_root=None, environ=None):
    """True when `path` is (or is inside) a period's reference/ folder: <process>/<YYYYMM>/reference/... under the data root, or any
    <YYYYMM>/reference/ segment when the data root cannot be resolved."""
    if infer_role(path, cfg, repo_root, environ) == "reference":
        return True
    parts = [x.lower() for x in Path(os.path.normpath(str(path))).parts]
    return any(re.fullmatch(r"\d{6}", parts[i]) and parts[i + 1] == "reference" for i in range(len(parts) - 1))


def assert_runtime_source(path, cfg=None, repo_root=None, environ=None, what="runtime input"):
    """Refuse (SystemExit) a runtime read from a period's reference/ folder. Reference files are for assessment and validation only:
    the automated process must run when no reference file exists. Mappings belong in _config/ (tools/extract_mappings.py), rules in
    code, and figures in live inputs (input/ or SQL). Never add a fallback to the reference when a live input is missing."""
    if is_reference_path(path, cfg, repo_root, environ):
        shown = portable_ref(path, cfg or {}, repo_root or ".", environ) if cfg is not None and repo_root is not None else Path(path).name
        sys.exit("Refusing to read %s as a %s: reference/ is for assessment and validation only (verify_ scripts, left side). "
                 "Take figures from input/ or SQL, mappings from _config/ (tools/extract_mappings.py), rules from code." % (shown, what))
    return Path(path)


def history_paths(cfg, repo_root, slug, environ=None):
    """(write_path, read_path) for a check's history file. It is written to <process>/_history/<slug>__keys.json. Kits before this change
    kept it at <process>/<slug>__keys.json, so that old file is still READ when the new one does not exist yet (and is never deleted)."""
    new = history_dir(cfg, repo_root, environ) / ("%s__keys.json" % slug)
    old = process_dir(cfg, repo_root, None, environ) / ("%s__keys.json" % slug)
    return new, (new if new.is_file() or not old.is_file() else old)


def _rel_parts(p, dr):
    try:
        return list(Path(os.path.realpath(str(p))).relative_to(os.path.realpath(str(dr))).parts)
    except ValueError:
        return None


def _scaffold_shape(parts, is_dir):
    "True for the folders (and README.md files) the scaffold-period tool may create: the root, <process>, <period>, the five role folders, _history."
    n = len(parts)
    if is_dir:
        if n <= 1:
            return True
        if n == 2:
            return bool(re.fullmatch(r"\d{6}", parts[1])) or parts[1] in (HISTORY_DIR, CONFIG_DIR)
        if n == 3 and re.fullmatch(r"\d{6}", parts[1]):
            return parts[2] in ROLE_FOLDERS
        return n == 4 and re.fullmatch(r"\d{6}", parts[1]) is not None and parts[2] == "output" and parts[3] == "archive"
    return bool(parts) and parts[-1] == "README.md" and _scaffold_shape(parts[:-1], True)


def guard_write(path, cfg, repo_root, scaffold=False, is_dir=False, environ=None, config=False):
    """Refuse (SystemExit) a write the data-root rule forbids; return the absolute Path when it is fine. Applies only to paths under the data
    root (the repo and other folders are not this guard's business). Under the data root a script may write ONLY to
    <process>/<period>/{output, output/archive, validation}/ and <process>/_history/. Never to reference/ or input/, never loose files
    at the root/process/period level, and never a code file (.py .sql .ps1 .sh ...) anywhere. `scaffold=True` is for
    tools/scaffold_period.py alone: it may also create the period folders and README.md stubs, nothing else. `config=True` is for
    tools/extract_mappings.py alone: it may also write the Excel config under <process>/_config/ (mappings, never figures)."""
    p = Path(os.path.abspath(os.path.expanduser(str(path))))
    dr = data_root_info(cfg, repo_root, environ)["path"]
    parts = _rel_parts(p, dr)
    if parts is None:
        return p
    shown = "<data_root>/" + "/".join(parts)
    if not is_dir and p.suffix.lower() in CODE_SUFFIXES:
        sys.exit("Refusing to write %s: code and SQL live in the repo (src/, sql/, tests/, tools/), never under the data root." % shown)
    role = locate(p, cfg, repo_root, environ)[2]
    if role in WRITABLE_ROLES:
        return p
    if config and role == "config" and (is_dir or p.suffix.lower() in (".xlsx", ".md")):
        return p
    if scaffold and _scaffold_shape(parts, is_dir):
        return p
    sys.exit("Refusing to write %s: under the data root scripts may write only to output/, output/archive/, validation/ and <process>/_history/ "
             "(reference/ and input/ are read-only; only /scaffold-period creates period folders and README stubs; only tools/extract_mappings.py writes _config/)." % shown)


def safe_mkdir(path, cfg, repo_root, scaffold=False, environ=None, config=False):
    "mkdir -p, after guard_write."
    p = guard_write(path, cfg, repo_root, scaffold=scaffold, is_dir=True, environ=environ, config=config)
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_open(path, cfg, repo_root, mode="w", scaffold=False, environ=None, config=False, **kw):
    "open() for writing under the guard (creates the parent folder through safe_mkdir). Reading modes are not guarded."
    if not set(mode) & set("wax+"):
        return open(path, mode, **kw)
    p = guard_write(path, cfg, repo_root, scaffold=scaffold, environ=environ, config=config)
    safe_mkdir(p.parent, cfg, repo_root, scaffold=scaffold, environ=environ, config=config)
    return open(p, mode, **kw)


def safe_write_text(path, text, cfg, repo_root, scaffold=False, environ=None, config=False):
    with safe_open(path, cfg, repo_root, "w", scaffold=scaffold, environ=environ, config=config, encoding="utf8") as f:
        f.write(text)
    return Path(path)


def expand_spec_path(text, cfg, repo_root, period=None):
    """Fill {data_root}, {process_dir}, {period}, {process} and {config_dir} in a data spec path (other braces are left alone), expand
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
    if "{config_dir}" in text:
        vals["config_dir"] = str(config_dir(cfg, root))
    text = re.sub(r"\{(data_root|process_dir|period|process|config_dir)\}", lambda m: vals[m.group(1)], text)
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


_A1_RANGE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+):\$?([A-Za-z]{1,3})\$?(\d+)$")


def _col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def read_xlsx_table(path, sheet="", bounds=""):
    """(rows, sheet title) for one table on a worksheet. Header names are normalised (norm). `bounds` says where the table sits:
      ""                 header on row 1, data to the end of the sheet (blank rows skipped). The default, as before.
      "4"                header on row 4, data to the end of the sheet
      "4:blank"          header on row 4, data stops at the first completely blank row (a control block or notes below are not read)
      "4:20"             header on row 4, last data row is row 20 (inclusive)
      "A4:E8"            an explicit range: first row is the header, columns A to E, last row 8
      "table:<Name>"     an Excel table (Insert > Table); `sheet` may be empty to search every sheet
      "name:<Name>"      a defined (named) range that covers the header and data
    Spec form: xlsx:<path>#<sheet>!<bounds>, e.g. xlsx:{process_dir}/reference/Book.xlsx#Report!4:blank"""
    import openpyxl
    b = (bounds or "").strip()
    hdr, end, stop_blank, c1, c2 = 1, None, False, None, None
    rich = b.lower().startswith(("table:", "name:"))
    wb = openpyxl.load_workbook(path, read_only=not rich, data_only=True)
    try:
        ws = None
        if rich:
            kind, _, nm = b.partition(":")
            nm = nm.strip()
            ref = None
            if kind.lower() == "table":
                for w in ([wb[sheet]] if sheet else wb.worksheets):
                    if nm in w.tables:
                        ws, ref = w, w.tables[nm].ref
                        break
                if ref is None:
                    sys.exit("No Excel table %r%s in %s." % (nm, " on sheet %r" % sheet if sheet else "", Path(path).name))
            else:
                try:
                    dn = wb.defined_names[nm]
                    dest = list(dn.destinations)
                except Exception:                                   # noqa: BLE001
                    dest = []
                if not dest:
                    sys.exit("No defined name %r in %s." % (nm, Path(path).name))
                ws, ref = wb[dest[0][0]], dest[0][1]
            b = ref
        m = _A1_RANGE.match(b)
        if m:
            c1, c2, hdr, end = _col_index(m.group(1)), _col_index(m.group(3)), int(m.group(2)), int(m.group(4))
        elif b:
            first, _, last = b.partition(":")
            if not first.strip().isdigit() or (last and last.strip().lower() != "blank" and not last.strip().isdigit()):
                sys.exit("Bad table bounds %r (use N, N:blank, N:endrow, A1:E9, table:Name or name:Name)." % bounds)
            hdr = int(first)
            if last.strip().lower() == "blank":
                stop_blank = True
            elif last.strip():
                end = int(last)
        if ws is None:
            ws = wb[sheet] if sheet else wb.worksheets[0]
        it = ws.iter_rows(min_row=hdr, max_row=end, min_col=c1, max_col=c2, values_only=True)
        first_row = next(it, None)
        if first_row is None:
            sys.exit("Sheet %r has no header row at row %d." % (ws.title, hdr))
        head = [norm(h) if h is not None else "" for h in first_row]
        rows = []
        for r in it:
            if all(v is None or (isinstance(v, str) and not v.strip()) for v in r):
                if stop_blank:
                    break
                continue
            rows.append(dict(zip(head, r)))
        return rows, ws.title
    finally:
        wb.close()


def load_rows(root, spec, cfg=None, period=None, allow_reference=False):
    """Side spec -> (rows, meta). Specs: csv:<path> | xlsx:<path>#<sheet>[!<bounds>] (bounds: see read_xlsx_table; default header row 1, to the end) | sql:<path to .sql>.
    A path may be relative to the repo root (as before) or absolute (e.g. under an external data root), may start with ~ or use
    environment variables, and may use the placeholders {data_root}, {process_dir} (= <data_root>/<process>/<period>), {period} and
    {config_dir} (= <data_root>/<process>/_config, the Excel mapping config).
    A path in a period's reference/ folder is REFUSED (assert_runtime_source): reference files are assessment and validation only.
    Only a verify_ script passes allow_reference=True, for its left (reference) side.
    Flow only ever sees a portable reference (see portable_ref), never a local absolute path."""
    cfg = cfg or {}
    kind, _, rest = spec.partition(":")
    if kind in ("csv", "xlsx"):
        path_s, _, tail = rest.partition("#")
        path = expand_spec_path(path_s, cfg, root, period)
        if not allow_reference:
            assert_runtime_source(path, cfg, root)
        ref = portable_ref(path, cfg, root)
        if not path.is_file():
            sys.exit("Data file not found: %s. A missing live input is an error: never fall back to the reference workbook." % ref)
    if kind == "csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            rd = csv.reader(f)
            head = [norm(h) for h in next(rd)]
            rows = [dict(zip(head, r)) for r in rd]
        return rows, {"ref": ref, "hash": sha256_file(path)}
    if kind == "xlsx":
        sheet, _, bounds = tail.partition("!")
        rows, title = read_xlsx_table(path, sheet, bounds)
        return rows, {"ref": ref, "sheet": title, "hash": sha256_file(path)}
    if kind == "sql":
        return load_sql_rows(root, rest, cfg, period or "")
    sys.exit("Unknown data spec %r (use csv:, xlsx: or sql:)" % spec)


# ---- read-only SQL (runtime library; verify_template.py uses this too, never the other way round) ---------------------
FORBIDDEN_SQL = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|exec|execute|call|into)\b", re.I)


def get_connection(dsn):
    """Return a DB-API connection using a READ-ONLY role. Adapt to the client's platform (pyodbc, psycopg, google-cloud-bigquery
    DB-API, snowflake-connector...). Set the session read-only where the driver allows. Never print dsn."""
    try:
        import pyodbc  # example for SQL Server / Azure SQL; replace as needed
    except ImportError:
        sys.exit("Install a DB driver and adapt get_connection() (tools/checks/check_common.py; tools/requirements.txt).")
    return pyodbc.connect(dsn, readonly=True, autocommit=True)


def load_sql_rows(root, spec, cfg, period, connect=None):
    """(rows, meta) from a read-only .sql file in the repo (SELECT / WITH only; :period is substituted). The DSN comes from the env var
    named by database.dsn_env_var and is never printed. `connect` overrides get_connection (verify_template passes its own)."""
    path = expand_spec_path(spec, cfg or {}, root, period)
    text = path.read_text(encoding="utf8")
    body = re.sub(r"--[^\n]*|/\*.*?\*/", "", text, flags=re.S).strip()
    if not re.match(r"(?is)^(select|with)\b", body) or FORBIDDEN_SQL.search(body):
        sys.exit("Refusing to run %s: read-only SELECT/WITH only (found a forbidden statement or keyword)." % spec)
    if not re.fullmatch(r"\d{6}", str(period)):
        sys.exit("period must be YYYYMM")
    sql = text.replace(":period", "'%s'" % period)
    env = (cfg or {}).get("database", {}).get("dsn_env_var", "DB_DSN_READONLY")
    dsn = os.environ.get(env)
    if not dsn:
        sys.exit("Set env var %s to the read-only connection string (do not put it in any file)." % env)
    conn = (connect or get_connection)(dsn)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        head = [norm(d[0]) for d in cur.description]
        rows = [dict(zip(head, r)) for r in cur.fetchall()]
    finally:
        conn.close()
    return rows, {"ref": portable_ref(path, cfg or {}, root), "hash": sha256_file(path),
                  "modified": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def load_mapping(name, cfg, repo_root, key_col=None):
    """Rows of one mapping (a sheet of <data_root>/<process>/_config/mappings.xlsx), for process_ and check_ scripts. With `key_col`,
    returns {key: row} and refuses duplicate or blank keys. A missing config workbook or sheet is an error (never a reference fallback)."""
    path = config_workbook(cfg, repo_root)
    if not path.is_file():
        sys.exit("Mapping config not found: %s. Create it once with tools/extract_mappings.py (from the reference workbook) "
                 "or have the process owner save it; the automation never reads mappings from reference/." % portable_ref(path, cfg, repo_root))
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if name not in wb.sheetnames:
            sys.exit("Mapping %r is not a sheet of %s (sheets: %s)." % (name, portable_ref(path, cfg, repo_root), ", ".join(wb.sheetnames)))
    finally:
        wb.close()
    rows, _ = read_xlsx_table(path, name, "")
    if key_col is None:
        return rows
    out = {}
    for r in rows:
        k = r.get(key_col)
        k = "" if k is None else str(k).strip()
        if not k:
            sys.exit("Mapping %r has a row with a blank %s." % (name, key_col))
        if k in out:
            sys.exit("Mapping %r has duplicate key(s) in %s; fix _config/%s (people own it)." % (name, key_col, CONFIG_WORKBOOK))
        out[k] = r
    return out


# ---- masking, capping, hashing and the Flow payload -------------------------------------------------------------------
def _row_cfg(cfg):
    r = cfg.get("row_results", {})
    return {"cap": int(r.get("max_rows_to_flow", 500)), "sample": int(r.get("matches_sample", 25)),
            "hash": bool(r.get("hash_row_keys")) or r.get("key_mode") == "hash", "salt_env": r.get("key_hash_salt_env_var", "ROW_HASH_SALT"),
            "n": int(r.get("key_hash_length", 12)), "mask_cols": set(r.get("mask_columns", [])), "mask_text": r.get("mask_text_values", True),
            "redact": r.get("redact_reason_text")}


def _redact_on(c):
    """Reason / note text sent to Flow is scrubbed of raw keys and amounts when key hashing or column masking is on (the default for
    row_results.redact_reason_text = null), or always / never when it is true / false."""
    return bool(c["hash"] or c["mask_cols"]) if c["redact"] is None else bool(c["redact"])


def _salt(c):
    salt = os.environ.get(c["salt_env"], "")
    if c["hash"] and len(salt) < 16:
        sys.exit("Key hashing needs env var %s: a secret of at least 16 characters, the same for every run of this client, "
                 "held in your OS or secret store (never in a file or in Flow)." % c["salt_env"])
    return salt


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.,:/\\\-]*")
_PERIOD = re.compile(r"20\d{2}(0[1-9]|1[0-2])")


def make_redactor(c, salt, keys):
    """Returns redact(text, own_key="") -> text with raw key values and amounts replaced, for anything that goes to Flow. A known key (or
    part of a key) becomes the SAME hash as in the row's key column when hashing is on (so it can be looked up locally), otherwise '***'.
    Any other number with 3+ digits or a decimal (an amount such as 9249.82) becomes '***'; any other id with digits (P-500, J1, a date)
    is hashed like a key (or '***' when not hashing). Kept as they are: words, bare 1-2 digit numbers (counts, percentages) and YYYYMM periods. Local files keep the full detail."""
    def split(k):
        return [x.strip() for x in str(k).split("|") if len(x.strip()) >= 2]
    single = {x.casefold(): x for k in keys for x in split(k) if " " not in x}

    def hide(tok):
        return ("h:" + hmac.new(salt.encode(), tok.encode(), hashlib.sha256).hexdigest()[:c["n"]]) if c["hash"] else "***"

    def redact(text, own_key=""):
        if not text:
            return text
        own = sorted(set(split(own_key)), key=lambda x: -len(x))
        canon = {x.casefold(): x for x in own}
        pat = _TOKEN.pattern
        if own:                                    # this row's own key (it may hold spaces) first, then any token
            pat = r"(?<![A-Za-z0-9])(?P<key>%s)(?![A-Za-z0-9])|%s" % ("|".join(re.escape(x) for x in own), pat)
        rx = re.compile(pat, re.I)

        def sub(m):
            if own and m.group("key"):
                return hide(canon[m.group("key").casefold()])
            t = m.group(0)
            tail = re.search(r"[.,:/\\\-]+$", t)
            core, trail = (t[:tail.start()], tail.group(0)) if tail else (t, "")
            if not core or _PERIOD.fullmatch(core) or re.fullmatch(r"\d{1,2}", core):
                return t
            if core.casefold() in single:
                return hide(single[core.casefold()]) + trail
            if re.fullmatch(r"[\d.,]+", core):       # an amount or a count: not a key, never a hash
                return "***" + trail
            return hide(core) + trail if re.search(r"\d", core) else t
        return rx.sub(sub, str(text))
    return redact


def to_payload(res, cfg, period, node_id, run_by=None, message="", left_meta=None, right_meta=None):
    """Capped, masked payload in the exact shape of Flow's record_run (failures first, then a sample of matches)."""
    c = _row_cfg(cfg)
    salt = _salt(c)
    rows = res.rows
    bad = sorted(res.failures, key=lambda r: -(abs(r["diff"]) if r["diff"] is not None else float("inf")))
    good = [r for r in rows if r["status"] == "match"]
    step = max(1, len(good) // c["sample"]) if c["sample"] else 0
    pick = bad[:c["cap"]] + (good[::step][:c["sample"]] if c["sample"] else [])
    redact = make_redactor(c, salt, [r["key"] for r in rows]) if _redact_on(c) else (lambda t, own_key="": t)
    out = []
    for r in pick:
        key = r["key"]
        if c["hash"]:
            key = "|".join("h:" + hmac.new(salt.encode(), p.encode(), hashlib.sha256).hexdigest()[:c["n"]] for p in key.split("|"))
        item = {"key": key, "left": _mask(r["left"], c), "right": _mask(r["right"], c), "status": r["status"]}
        if r["reason"]:
            item["reason"] = redact(r.get("safe_reason") or r["reason"], r["key"]) if _redact_on(c) else r["reason"]
        if r["diff"] is not None:
            item["diff"] = r["diff"]
        out.append(item)
    cnt = res.counts
    notes = [redact(n) for n in res.notes]
    notes.append("Rows sent to Flow: %d of %d (failures first, capped at %d; plus a sample of matches). Full results are local." % (
        len(out), len(rows), c["cap"]))
    payload = {"node_id": node_id, "period": period, "tolerance": res.tolerance, "matched": res.matched,
               "rows_compared": len(rows), "rows_matched": cnt["match"], "rows_mismatched": cnt["mismatch"],
               "missing_left": cnt["missing_left"], "missing_right": cnt["missing_right"],
               "key_label": res.key_label, "value_label": res.value_label,
               "left": dict(left_meta or {}, label=res.left_label), "right": dict(right_meta or {}, label=res.right_label),
               "summary": res.summary(redact)[:400],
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
    """Write <check>__<period>__runNN.{csv,flow.json,md} to the period's validation/ folder (under the data root) and return (payload, stem).
    The .csv and .md are local and keep full detail; the .flow.json is what may go to Flow (keys hashed, reasons redacted when configured)."""
    vdir = validation_dir(cfg, root, period, create=True)
    run_no = 1 + len(list(vdir.glob("%s__%s__run*.csv" % (res.name, period))))
    stem = "%s__%s__run%02d" % (res.name, period, run_no)
    with safe_open(vdir / (stem + ".csv"), cfg, root, "w", newline="", encoding="utf8") as f:      # full and UNMASKED, local only
        w = csv.writer(f)
        w.writerow(["key", "left", "right", "diff", "status", "reason"])
        for r in res.rows:
            w.writerow([r["key"], r["left"], r["right"], r["diff"], r["status"], r["reason"] or ""])
    payload = to_payload(res, cfg, period, node_id, run_by=script, message=message, left_meta=left_meta, right_meta=right_meta)
    safe_write_text(vdir / (stem + ".flow.json"), json.dumps(payload, indent=2, default=str), cfg, root)
    causes = {}
    for r in res.failures:
        causes[r["reason"] or r["status"]] = causes.get(r["reason"] or r["status"], 0) + 1
    md = ["# %s, period %s, run %02d" % (res.name, period, run_no), "", "- %s" % res.title,
          "- Result: **%s**" % ("PASS" if res.matched else "FAIL"), "- " + res.summary()] + \
         ["- Cause: %s x %d" % (k, v) for k, v in sorted(causes.items(), key=lambda kv: -kv[1])[:20]]
    safe_write_text(vdir / (stem + ".md"), "\n".join(md) + "\n", cfg, root)
    return payload, stem
