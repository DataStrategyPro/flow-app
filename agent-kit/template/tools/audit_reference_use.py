#!/usr/bin/env python3
"""audit_reference_use.py: READ-ONLY static check that the automated process has no dependency on reference files.

Usage:  python tools/audit_reference_use.py [--slug <slug>] [--paths src sql] [--strict]

Reference files (<data_root>/<process>/<YYYYMM>/reference/) are for assessment and validation only. Once a process is automated
there is no reference workbook, so the runtime code (process_, report_ and check_ scripts in src/, SQL in sql/) must never read
one, not even as a fallback when a live input is missing. Only verify_ scripts (tests/verification/) may, as their left side.

Errors (exit code 1):
  - a path into a reference folder: "reference/", {process_dir}/reference, / "reference", "reference" as a path part
  - names that load a reference workbook (reference_workbook, reference_file, ref_workbook ...)
  - load_rows(..., allow_reference=True) or an import of the verification template in runtime code
Warnings (exit code 0, or 1 with --strict): numeric literals that look like FIGURES (abs >= 1000, or 3+ decimal places), which may
have been copied from the reference. Rules (thresholds, tiers, rounding places) are fine in code; mark a deliberate constant with a
`# rule:` comment on the same line. Figures belong in live inputs, mappings in _config/mappings.xlsx.
Comments and docstrings are ignored. Prints repo-relative paths and line numbers only.
"""
import argparse
import ast
import io
import re
import sys
import tokenize
from pathlib import Path

REF_STRING = re.compile(r"(^|[/\\{}])reference([/\\]|$)|\{process_dir\}[/\\]reference|^reference$", re.I)
REF_NAME = re.compile(r"^(reference_(workbook|file|book|xlsx|path|dir|tab|sheet)s?|ref_(workbook|book|xlsx))$", re.I)
FIGURE = re.compile(r"^\d[\d_]*(\.\d+)?([eE][-+]?\d+)?$")


def _docstring_lines(tree):
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) and isinstance(node.value.value, str):
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return lines


def _figure(tok):
    t = tok.replace("_", "")
    if not FIGURE.match(t):
        return False
    try:
        v = float(t)
    except ValueError:
        return False
    dec = len(t.split(".")[1]) if "." in t and "e" not in t.lower() else 0
    return abs(v) >= 1000 or dec >= 3


def scan_py(path, text):
    errs, warns = [], []
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return [(e.lineno or 0, "cannot parse: %s" % e.msg)], []
    skip = _docstring_lines(tree)
    lines = text.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "allow_reference" and not (isinstance(node.value, ast.Constant) and node.value.value is False):
            errs.append((node.value.lineno, "allow_reference in runtime code (only verify_ scripts may read reference/)"))
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            if any("verify_template" in (m or "") or (m or "").startswith("verify_") for m in mods):
                errs.append((node.lineno, "runtime code imports a verification script"))
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        ln = tok.start[0]
        if ln in skip or tok.type == tokenize.COMMENT:
            continue
        if tok.type == tokenize.STRING:
            try:
                val = ast.literal_eval(tok.string)
            except Exception:                                               # noqa: BLE001  f-strings and the like
                val = tok.string
            if isinstance(val, bytes):
                val = val.decode("utf8", "replace")
            if isinstance(val, str) and (REF_STRING.search(val) or any(REF_STRING.search(x) for x in re.split(r"[\s#]", val) if x)):
                errs.append((ln, "path into reference/: %s" % val.strip()[:80]))
        elif tok.type == tokenize.NAME and REF_NAME.match(tok.string):
            errs.append((ln, "loads a reference workbook (%s)" % tok.string))
        elif tok.type == tokenize.NUMBER and _figure(tok.string):
            if "# rule:" not in lines[ln - 1]:
                warns.append((ln, "numeric literal %s looks like a figure (copied from the reference?)" % tok.string))
    return errs, warns


def scan_sql(path, text):
    errs, warns = [], []
    body = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    for i, line in enumerate(body.splitlines(), start=1):
        code = line.split("--", 1)[0]
        if REF_STRING.search(code) or re.search(r"reference[/\\]", code, re.I):
            errs.append((i, "path into reference/"))
        for m in re.finditer(r"(?<![\w.])\d[\d]*\.?\d*(?![\w.])", code):
            if _figure(m.group(0)) and "-- rule:" not in line:
                warns.append((i, "numeric literal %s looks like a figure (copied from the reference?)" % m.group(0)))
    return errs, warns


def audit(repo, paths):
    out = []
    for base in paths:
        b = repo / base
        if not b.exists():
            continue
        files = [b] if b.is_file() else sorted(p for p in b.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
        for f in files:
            if f.suffix.lower() not in (".py", ".sql"):
                continue
            text = f.read_text(encoding="utf8", errors="replace")
            errs, warns = (scan_py if f.suffix.lower() == ".py" else scan_sql)(f, text)
            rel = f.relative_to(repo).as_posix()
            out += [("ERROR", rel, ln, why) for ln, why in errs] + [("WARN", rel, ln, why) for ln, why in warns]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--slug", default="", help="limit to src/<slug> and sql/<slug>")
    ap.add_argument("--paths", nargs="*", default=None, help="folders or files to scan (default: src sql)")
    ap.add_argument("--strict", action="store_true", help="warnings fail too")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    paths = a.paths or (["src/" + a.slug, "sql/" + a.slug] if a.slug else ["src", "sql"])
    found = audit(repo, paths)
    for level, rel, ln, why in found:
        print("%s %s:%d: %s" % (level, rel, ln, why))
    n_err = sum(1 for f in found if f[0] == "ERROR")
    n_warn = len(found) - n_err
    print("Runtime reference dependency: %s (%d error(s), %d warning(s)) in %s." % (
        "NONE" if not n_err else "FOUND", n_err, n_warn, ", ".join(paths)))
    return 1 if n_err or (a.strict and n_warn) else 0


if __name__ == "__main__":
    sys.exit(main())
