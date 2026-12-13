#!/usr/bin/env python3
"""extract_mappings.py: lift ONE mapping table out of a reference workbook into the process's Excel config workbook. Design time only.

Reference files are for assessment and validation only. Two things may be taken from them, once, while the process is being
decomposed: (a) MAPPINGS, which go into the Excel config workbook <data_root>/<process>/_config/mappings.xlsx (this tool), and
(b) transformation RULES, which are written as code in src/<slug>/. Figures (amounts, balances, targets, rates that change each
period) are never extracted: they refresh every period and come from live inputs (input/ or SQL).

Usage:
  python tools/extract_mappings.py "<workbook.xlsx>" --sheet Product_Map --name product_map --key product_code \
         --columns category[,more...] [--bounds 1 | 4:blank | A4:C40 | table:Name | name:Name]
         [--allow-numeric commission_rate --reason "standing rate per product, maintained by Sales Finance"]
         [--replace] [--dry-run]

What it does, and refuses:
  - Copies only the key column and the named --columns (header names are lowercase snake_case, as in check_common.norm).
  - Refuses formula cells in those columns (a formula is a calculation: a rule for code, or a figure; not a mapping entry).
  - Refuses blank or duplicate keys, and keys that are non-integer numbers (a figure, not a code).
  - Refuses numeric value columns unless named in --allow-numeric with a --reason (a standing attribute of the mapping, such as
    a commission rate per product). Columns whose name says they are a figure (amount, balance, total, target, budget, sales,
    actual, forecast, value, quantity, YTD/MTD, a currency code...) are refused even then.
  - Writes sheet <name> of _config/mappings.xlsx plus an `_about` sheet (source workbook file name and sheet, columns, numeric
    columns allowed and why, UTC time). An existing sheet is kept unless --replace; before any change to an existing config
    workbook a copy goes to _config/archive/mappings_<YYYYMMDD-HHMMSS>.xlsx. Writes go through check_common.guard_write(config=True).
  - Prints counts and column names only, never values.
After extraction people own the config workbook (they update it when products or accounts change). The automation reads it
with check_common.load_mapping() or the spec xlsx:{config_dir}/mappings.xlsx#<name>; it never reads the reference workbook.
"""
import argparse
import datetime as dt
import re
import shutil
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

FIGURE_NAME = re.compile(r"(^|_)(amount|amt|balance|bal|total|subtotal|actual|actuals|target|targets|budget|forecast|fcst|sales|revenue|"
                         r"cost|costs|value|qty|quantity|volume|ytd|mtd|qtd|nzd|aud|usd|eur|gbp|debit|credit|movement|closing|opening)(_|$)")
ABOUT = "_about"
ABOUT_HEAD = ["mapping", "source_workbook", "source_sheet", "key", "columns", "numeric_columns_allowed", "reason", "rows", "extracted_utc", "tool"]


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _header_cells(path, sheet, bounds):
    """(worksheet title, header row, {normalised header: column index}) on a formula-mode load, for the formula scan."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=False)                      # formulas; never saved
    try:
        b = (bounds or "").strip()
        ws, c1, c2 = None, None, None
        if b.lower().startswith(("table:", "name:")):
            kind, _, nm = b.partition(":")
            if kind.lower() == "table":
                for w in ([wb[sheet]] if sheet else wb.worksheets):
                    if nm.strip() in w.tables:
                        ws, b = w, w.tables[nm.strip()].ref
                        break
            else:
                dest = list(wb.defined_names[nm.strip()].destinations)
                ws, b = wb[dest[0][0]], dest[0][1]
        ws = ws or (wb[sheet] if sheet else wb.worksheets[0])
        m = cc._A1_RANGE.match(b)
        if m:
            c1, c2, hdr = cc._col_index(m.group(1)), cc._col_index(m.group(3)), int(m.group(2))
        else:
            hdr = int(b.partition(":")[0]) if b and b.partition(":")[0].strip().isdigit() else 1
        cols = {}
        for c in ws[hdr]:
            if c.value is not None and (c1 is None or c1 <= c.column <= c2):
                cols.setdefault(cc.norm(c.value), c.column)
        formulas = {}
        for name, ci in cols.items():
            n = 0
            for r in ws.iter_rows(min_row=hdr + 1, min_col=ci, max_col=ci):
                if r[0].data_type == "f" or (isinstance(r[0].value, str) and r[0].value.startswith("=")):
                    n += 1
            formulas[name] = n
        return ws.title, hdr, formulas
    finally:
        wb.close()


def build(rows, key, columns, allow_numeric, reason):
    "Validated [[key, col...], ...] or SystemExit with the reason (column names and counts only, never values)."
    if not rows:
        sys.exit("The table is empty.")
    have = set(rows[0])
    missing = [c for c in [key] + columns if c not in have]
    if missing:
        sys.exit("Column(s) not in the table header: %s (headers: %s)" % (", ".join(missing), ", ".join(sorted(h for h in have if h))))
    if key in columns:
        sys.exit("--key must not also be in --columns")
    for c in allow_numeric:
        if c not in columns:
            sys.exit("--allow-numeric %s is not one of --columns" % c)
        if FIGURE_NAME.search(c):
            sys.exit("Refusing %s: its name says it is a figure (amount, total, target, budget, currency...). Figures refresh every "
                     "period and come from live inputs (input/ or SQL), never from the reference workbook." % c)
    if allow_numeric and not (reason or "").strip():
        sys.exit("--allow-numeric needs --reason: say why the number is a standing attribute of the mapping, not a period figure.")
    out, seen, blank, frac = [], set(), 0, 0
    for r in rows:
        k = r.get(key)
        if k is None or (isinstance(k, str) and not k.strip()):
            if all(r.get(c) in (None, "") for c in columns):
                continue                                                    # a fully blank line inside the bounds
            blank += 1
            continue
        if isinstance(k, float) and not k.is_integer():
            frac += 1
        ks = str(int(k)) if isinstance(k, float) and k.is_integer() else str(k).strip()
        if ks in seen:
            sys.exit("Duplicate key(s) in %s: a mapping needs one row per key. Ask the process owner which entry is right." % key)
        seen.add(ks)
        out.append([ks] + [r.get(c) for c in columns])
    if blank:
        sys.exit("%d row(s) have a blank %s but values in other columns." % (blank, key))
    if frac:
        sys.exit("%d key(s) in %s are non-integer numbers: that is a figure, not a mapping key." % (frac, key))
    for i, c in enumerate(columns, start=1):
        nums = sum(1 for row in out if _is_num(row[i]))
        if nums and c not in allow_numeric:
            sys.exit("Refusing column %s: %d numeric value(s). Numbers are not copied from the reference by default. If this is a standing "
                     "attribute of the mapping (e.g. a rate per product that does not change each period), pass --allow-numeric %s "
                     "--reason \"...\"; if it is a period figure, it must come from a live input instead." % (c, nums, c))
        if c in allow_numeric and FIGURE_NAME.search(c):
            sys.exit("Refusing %s (name says it is a figure)." % c)
    return out


def main(argv=None):
    cfg, root = cc.load_cfg(__file__)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("--sheet", default="")
    ap.add_argument("--bounds", default="", help="where the table sits: N | N:blank | N:endrow | A1:E9 | table:Name | name:Name")
    ap.add_argument("--name", required=True, help="mapping name = sheet name in _config/mappings.xlsx (lowercase snake_case)")
    ap.add_argument("--key", required=True)
    ap.add_argument("--columns", required=True, help="comma-separated value columns to keep")
    ap.add_argument("--allow-numeric", default="", help="comma-separated value columns that may hold numbers (needs --reason)")
    ap.add_argument("--reason", default="")
    ap.add_argument("--replace", action="store_true", help="replace an existing mapping sheet (the old workbook is archived first)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", a.name) or a.name == ABOUT:
        sys.exit("--name must be lowercase snake_case, at most 31 characters, and not %s" % ABOUT)
    src = Path(a.workbook).expanduser()
    if not src.is_file():
        sys.exit("Workbook not found: %s" % src.name)
    key = cc.norm(a.key)
    columns = [cc.norm(c) for c in a.columns.split(",") if c.strip()]
    allow = [cc.norm(c) for c in a.allow_numeric.split(",") if c.strip()]

    title, hdr, formulas = _header_cells(src, a.sheet, a.bounds)
    bad = {c: n for c, n in formulas.items() if c in [key] + columns and n}
    if bad:
        sys.exit("Refusing: formula cells in %s. A formula is a calculation (write it as code) or a figure, not a mapping entry." %
                 ", ".join("%s (%d)" % kv for kv in sorted(bad.items())))
    rows, _ = cc.read_xlsx_table(src, a.sheet, a.bounds)
    table = build(rows, key, columns, allow, a.reason)

    dest = cc.config_workbook(cfg, root)
    shown = cc.portable_ref(dest, cfg, root)
    import openpyxl
    exists = dest.is_file()
    if exists:
        wb = openpyxl.load_workbook(dest)
        if a.name in wb.sheetnames and not a.replace:
            sys.exit("Mapping %r already exists in %s. People may have edited it since; re-run with --replace only if they agree." % (a.name, shown))
    else:
        wb = openpyxl.Workbook()
        wb.active.title = a.name
    print("%s mapping %r: %d row(s), key %s, columns %s%s -> %s#%s" % (
        "Would write" if a.dry_run else "Writing", a.name, len(table), key, ", ".join(columns),
        (" (numeric allowed: %s)" % ", ".join(allow)) if allow else "", shown, a.name))
    if a.dry_run:
        return 0

    cdir = cc.safe_mkdir(dest.parent, cfg, root, config=True)
    if exists:
        arch = cdir / "archive" / ("%s_%s%s" % (dest.stem, dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S"), dest.suffix))
        cc.safe_mkdir(arch.parent, cfg, root, config=True)
        cc.guard_write(arch, cfg, root, config=True)
        shutil.copy2(dest, arch)
        print("Archived the previous config to %s" % cc.portable_ref(arch, cfg, root))
    if a.name in wb.sheetnames and exists:
        del wb[a.name]
    ws = wb[a.name] if a.name in wb.sheetnames else wb.create_sheet(a.name)
    ws.append([key] + columns)
    for row in table:
        ws.append(row)
    keep = []
    if ABOUT in wb.sheetnames:
        old = list(wb[ABOUT].iter_rows(values_only=True))
        keep = [list(r) for r in old[1:] if r and r[0] not in (None, a.name)]
        del wb[ABOUT]
    ab = wb.create_sheet(ABOUT)
    ab.append(ABOUT_HEAD)
    for r in keep:
        ab.append(r)
    ab.append([a.name, src.name, title, key, ", ".join(columns), ", ".join(allow), a.reason.strip(), len(table),
               dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), Path(__file__).name])
    cc.guard_write(dest, cfg, root, config=True)
    wb.save(dest)                                                           # the config workbook only; never the source
    readme = cdir / "README.md"
    if not readme.exists():
        cc.safe_write_text(readme, "# _config\n\nExcel config for this process: `mappings.xlsx`, one sheet per mapping (lookups such as "
                           "product to category), plus `_about` (where each came from). Created once from the reference workbook by "
                           "`tools/extract_mappings.py`; owned and updated by people from then on. Mappings only, never figures. "
                           "The automation reads this every period; it never reads `reference/`.\n", cfg, root, config=True)
    print("Done. Record the mapping in Flow (create_mapping / attach_mapping) and point process_ and check_ scripts at "
          "xlsx:{config_dir}/mappings.xlsx#%s (or check_common.load_mapping(%r, ...))." % (a.name, a.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
