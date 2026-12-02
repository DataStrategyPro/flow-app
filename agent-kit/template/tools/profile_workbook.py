#!/usr/bin/env python3
"""Profile an Excel workbook for decomposition: sheets, formulas, cross-sheet references, named ranges,
external links, pivot sources, data connections, hardcoded blocks, macros. READ-ONLY: the workbook is never saved.

By default NO cell values are written (only counts, sheet names, addresses, formula text). Formula text can
contain literals; use --no-formulas to leave it out. Use --headers to include the first non-empty text row of
each sheet (these may be sensitive).

Usage:  python tools/profile_workbook.py "<workbook.xlsx>" [--out DIR] [--period YYYYMM] [--headers] [--no-formulas] [--max-formula-samples N]
Output: <DIR>/workbook_profile.json and .md
Default DIR = <data_root>/<process>/<period>/validation, where the data root comes from the env var FLOWKB_DATA_ROOT (or
DATA_ROOT), else paths.data_root in flow.project.json, else "Automated Processes" (tools/checks/check_common.py). When the workbook
already sits in <data_root>/<process>/<YYYYMM>/reference/ its own process and period are used; otherwise process.name and --period
(default process.period) from flow.project.json. The profile never lands next to the workbook or in a tracked folder.
"""
import argparse
import hashlib
import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

for _c in [Path(__file__).resolve().parent] + list(Path(__file__).resolve().parents) + [Path.cwd()] + list(Path.cwd().parents):
    if (_c / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "checks"))
        break
    if (_c / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "tools" / "checks"))
        break

import openpyxl
from openpyxl.utils import get_column_letter

# 'Sheet name'!A1:B2  |  Sheet1!A1  |  [1]Sheet!A1 (external)  |  Sheet1!$A:$A
REF_RE = re.compile(r"(?:(?P<ext>\[\d+\])?(?:'(?P<q>(?:[^']|'')+)'|(?P<u>[A-Za-z_][\w.]*))!)"
                    r"(?P<addr>\$?[A-Z]{1,3}\$?\d*(?::\$?[A-Z]{1,3}\$?\d*)?)")
FUNC_RE = re.compile(r"\b([A-Z][A-Z0-9.]+)\(")
LOOKUP_FUNCS = {"VLOOKUP", "HLOOKUP", "XLOOKUP", "LOOKUP", "INDEX", "MATCH", "SUMIF", "SUMIFS", "COUNTIF", "COUNTIFS",
                "SUMPRODUCT", "GETPIVOTDATA", "INDIRECT", "OFFSET"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def sheet_refs(formula, own):
    """Yield (target_sheet, is_external) for every sheet-qualified reference in a formula."""
    for m in REF_RE.finditer(formula):
        name = (m.group("q") or m.group("u") or "").replace("''", "'")
        ext = bool(m.group("ext")) or bool(re.match(r"\[\d+\]", name))
        if name:
            yield name, ext, m.group("addr")


def profile(path, headers=False, formulas=True, max_samples=5):
    path = Path(path)
    ext = path.suffix.lower()
    macros = ext in (".xlsm", ".xlsb")
    wf = openpyxl.load_workbook(path, data_only=False, keep_vba=False)  # formulas; never saved
    result = {"file": path.name, "sha256": sha256(path), "size_bytes": path.stat().st_size,
              "has_macros": macros, "sheets": [], "named_ranges": [], "external_links": [], "connections": [],
              "pivots": [], "edges": []}

    # package-level facts: connections, power query, external link targets, vba
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            result["has_macros"] = macros or any(n.startswith("xl/vbaProject") for n in names)
            result["has_power_query"] = any("DataMashup" in n for n in names) or any(n.startswith("customXml/") and "item" in n for n in names)
            if "xl/connections.xml" in names:
                xml = z.read("xl/connections.xml").decode("utf8", "replace")
                for m in re.finditer(r'<connection\b[^>]*?\bname="([^"]*)"[^>]*?(?:\btype="(\d+)")?', xml):
                    result["connections"].append({"name": m.group(1), "type_code": m.group(2)})
            for n in names:
                if n.startswith("xl/externalLinks/_rels/"):
                    xml = z.read(n).decode("utf8", "replace")
                    for m in re.finditer(r'Target="([^"]+)"', xml):
                        result["external_links"].append({"target": Path(m.group(1)).name or m.group(1), "part": n.split("/")[-1]})
    except zipfile.BadZipFile:
        pass

    # named ranges (workbook + sheet scoped)
    for name, dn in wf.defined_names.items():
        result["named_ranges"].append({"name": name, "scope": "workbook", "refers_to": dn.attr_text})
    for ws in wf.worksheets:
        for name, dn in ws.defined_names.items():
            result["named_ranges"].append({"name": name, "scope": ws.title, "refers_to": dn.attr_text})
    named_targets = defaultdict(list)
    for nr in result["named_ranges"]:
        for tgt, _, _ in sheet_refs(nr["refers_to"] or "", ""):
            named_targets[tgt].append(nr["name"])

    inbound, outbound = Counter(), Counter()
    edge_counts = Counter()
    for ws in wf.worksheets:
        n_form = n_const = n_num = n_text = 0
        funcs = Counter()
        samples = []
        targets = Counter()
        ext_refs = 0
        first_row_text = None
        const_cells = []
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if v is None:
                    continue
                if isinstance(v, str) and v.startswith("="):
                    n_form += 1
                    funcs.update(FUNC_RE.findall(v.upper()))
                    for tgt, is_ext, _ in sheet_refs(v, ws.title):
                        if is_ext:
                            ext_refs += 1
                        elif tgt != ws.title:
                            targets[tgt] += 1
                    if formulas and len(samples) < max_samples and any(k in v.upper() for k in LOOKUP_FUNCS | {"!"}):
                        samples.append({"cell": c.coordinate, "formula": v[:200]})
                elif hasattr(v, "text") and getattr(v, "ref", None):   # array formula
                    n_form += 1
                else:
                    n_const += 1
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        n_num += 1
                    elif isinstance(v, str):
                        n_text += 1
                        if headers and first_row_text is None:
                            first_row_text = c.row
                    const_cells.append((c.row, c.column))
        for tgt, cnt in targets.items():
            if tgt in wf.sheetnames:
                edge_counts[(ws.title, tgt)] += cnt
                outbound[ws.title] += cnt
                inbound[tgt] += cnt
        # pivots
        pivots = []
        for pv in getattr(ws, "_pivots", []) or []:
            try:
                src = pv.cache.cacheSource.worksheetSource
                pivots.append({"pivot": pv.name, "source_sheet": getattr(src, "sheet", None),
                               "source_ref": getattr(src, "ref", None) or getattr(src, "name", None)})
            except Exception:
                pivots.append({"pivot": getattr(pv, "name", "?"), "source_sheet": None, "source_ref": None})
        result["pivots"] += [dict(p, sheet=ws.title) for p in pivots]
        # hardcoded blocks: dense constant rectangles (>= 50 numeric+text constants, no formulas in them)
        dense = n_const >= 50 and n_form <= n_const * 0.05
        entry = {
            "name": ws.title, "state": ws.sheet_state, "dimensions": ws.dimensions,
            "rows": ws.max_row, "cols": ws.max_column,
            "formula_cells": n_form, "constant_cells": n_const, "numeric_constants": n_num, "text_constants": n_text,
            "functions": dict(funcs.most_common(12)),
            "references_sheets": dict(targets), "external_refs": ext_refs,
            "referenced_by_named_ranges": named_targets.get(ws.title, []),
            "tables": [{"name": t.name, "ref": t.ref} for t in ws.tables.values()],
            "charts": len(getattr(ws, "_charts", [])), "images": len(getattr(ws, "_images", [])),
            "data_validations": len(ws.data_validations.dataValidation) if ws.data_validations else 0,
            "merged_ranges": len(ws.merged_cells.ranges), "pivots": pivots,
            "looks_hardcoded_table": dense,
            "print_area": ws.print_area if ws.print_area else None,
            "formula_samples": samples,
        }
        if headers and first_row_text:
            hdr = [str(c.value)[:60] for c in ws[first_row_text] if c.value is not None][:30]
            entry["first_text_row"] = {"row": first_row_text, "cells": hdr}
        result["sheets"].append(entry)

    for (a, b), cnt in sorted(edge_counts.items()):
        result["edges"].append({"from_sheet": b, "to_sheet": a, "formula_refs": cnt,
                                "note": "data flows from 'from_sheet' into formulas on 'to_sheet'"})
    # classification hints (hypotheses, never conclusions)
    for e in result["sheets"]:
        n = e["name"]
        ins, outs = inbound.get(n, 0), outbound.get(n, 0)
        hints = []
        total = e["formula_cells"] + e["constant_cells"]
        if total == 0:
            hints.append("empty")
        else:
            if e["constant_cells"] > 3 * e["formula_cells"] and ins > 0 and outs == 0:
                hints.append("input (constants, referenced by others, no outward refs)")
            if e["looks_hardcoded_table"]:
                hints.append("hardcoded table or pasted data (input or lookup)")
            if e["formula_cells"] > 0 and outs > 0 and ins > 0:
                hints.append("calculation (formulas, both in and out)")
            if e["formula_cells"] > 0 and outs > 0 and ins == 0:
                hints.append("output or reporting candidate (formulas pulling from other sheets, nothing refers to it)")
            if e["charts"] or e["print_area"]:
                hints.append("output candidate (charts or print area)")
            if any(f in e["functions"] for f in ("VLOOKUP", "XLOOKUP", "INDEX", "MATCH", "HLOOKUP")) and e["constant_cells"] > e["formula_cells"]:
                hints.append("lookup or mapping candidate")
            if e["state"] != "visible":
                hints.append("hidden sheet: ask what it is for")
            if e["external_refs"]:
                hints.append("external workbook references: identify the source")
            if e["pivots"]:
                hints.append("pivot: output candidate, source sheet listed")
        e["inbound_refs"], e["outbound_refs"] = ins, outs
        e["hints"] = hints or ["no strong signal: ask"]
    return result


def to_markdown(r):
    L = ["# Workbook profile", "", "File `%s`, %s, macros: %s, power query: %s" % (
        r["file"], r["sha256"], r["has_macros"], r.get("has_power_query")), "",
        "| Sheet | State | Formulas | Constants | Reads from | Read by | Hints |", "|---|---|---|---|---|---|---|"]
    for e in r["sheets"]:
        L.append("| %s | %s | %d | %d | %d | %d | %s |" % (e["name"], e["state"], e["formula_cells"], e["constant_cells"],
                                                            e["outbound_refs"], e["inbound_refs"], "; ".join(e["hints"])))
    L += ["", "## Data flow between sheets (formula references)", ""]
    L += ["- `%s` -> `%s` (%d refs)" % (e["from_sheet"], e["to_sheet"], e["formula_refs"]) for e in r["edges"]] or ["- none"]
    for title, key in (("Named ranges", "named_ranges"), ("External links", "external_links"),
                       ("Data connections", "connections"), ("Pivot tables", "pivots")):
        L += ["", "## " + title, ""]
        L += ["- `%s`" % json.dumps(x, ensure_ascii=False) for x in r[key]] or ["- none"]
    L += ["", "Hints are hypotheses from structure only. Confirm with the notes in `reference/` and with the process owner."]
    return "\n".join(L) + "\n"


def default_out(wb, period=None):
    "<data_root>/<process>/<period>/validation, resolved through the shared data-root resolver (no ../.. guessing)."
    try:
        import check_common as cc
    except ImportError:
        sys.exit("tools/checks/check_common.py not found: pass --out DIR, or run this from the client repo (see setup-client).")
    cfg, root = cc.load_cfg(__file__)
    proc, per, _role = cc.locate(wb.resolve(), cfg, root)
    if proc and per and proc == cfg["process"]["name"]:
        period = per                                  # the workbook already sits in <data_root>/<process>/<period>/...
    period = period or cfg["process"].get("period")
    if not period or not re.fullmatch(r"\d{6}", str(period)):
        sys.exit("period must be YYYYMM (pass --period)")
    return cc.validation_dir(cfg, root, str(period))


def write_profile(out, r):
    """Write workbook_profile.{json,md} to `out`. Under the data root only validation/ may be written (check_common.guard_write):
    --out pointing at reference/, input/ or a code location is refused. Outside the data root the folder is the caller's choice."""
    try:
        import check_common as cc
        cfg, root = cc.load_cfg(__file__)
    except (ImportError, SystemExit):
        cc = cfg = root = None
    files = {"workbook_profile.json": json.dumps(r, indent=2, ensure_ascii=False), "workbook_profile.md": to_markdown(r)}
    if cc:
        cc.safe_mkdir(out, cfg, root)
        for name, text in files.items():
            cc.safe_write_text(out / name, text, cfg, root)
        return
    out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("--out", help="output folder (default: <data_root>/<process>/<period>/validation)")
    ap.add_argument("--period", help="YYYYMM for the default output folder when the workbook is not inside <data_root>/<process>/<period>/ (default: process.period)")
    ap.add_argument("--headers", action="store_true", help="include the first text row of each sheet (may be sensitive)")
    ap.add_argument("--no-formulas", action="store_true", help="omit formula text samples")
    ap.add_argument("--max-formula-samples", type=int, default=5)
    a = ap.parse_args(argv)
    wb = Path(a.workbook)
    if not wb.is_file():
        sys.exit("Workbook not found: %s" % wb)
    out = Path(a.out) if a.out else default_out(wb, a.period)
    r = profile(wb, headers=a.headers, formulas=not a.no_formulas, max_samples=a.max_formula_samples)
    write_profile(out, r)
    print("Profiled %d sheets, %d named ranges, %d external links. Written to %s" % (
        len(r["sheets"]), len(r["named_ranges"]), len(r["external_links"]), out))
    for e in r["sheets"]:
        print("  %-30s %-8s formulas=%-6d constants=%-6d %s" % (e["name"][:30], e["state"], e["formula_cells"],
                                                              e["constant_cells"], "; ".join(e["hints"])[:80]))


if __name__ == "__main__":
    main()
