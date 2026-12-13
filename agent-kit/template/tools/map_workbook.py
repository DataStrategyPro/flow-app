#!/usr/bin/env python3
"""Map an Excel workbook as ONE Flow KB node with drill-down sub-nodes. STRUCTURE ONLY, READ-ONLY.

What it maps
  * one sub-node per worksheet (role guess: input / mapping / calc / report / pivot), per VBA module and per Power Query;
  * directional edges between them (one Flow edge per pair; each mechanism on it is one entry in data.flows), from
      - cross-sheet formulas: VLOOKUP / HLOOKUP / XLOOKUP / INDEX-MATCH / MATCH, SUMIF(S) / COUNTIF(S) / AVERAGEIF(S) /
        MAXIFS / MINIFS, SUMPRODUCT, FILTER, GETPIVOTDATA and plain references (named ranges and Excel tables resolved),
      - pivot tables (cache source -> sheet holding the pivot; row / column / page fields and data fields),
      - Power Query (sources, references to other queries, merges with their join keys, appends, load destination),
      - VBA (sheets a module reads and writes, workbooks it opens, database connections);
    each flow records the mechanism, formula count, one example formula (numbers redacted), the lookup / criteria keys
    resolved to header names, and the returned / aggregated columns;
  * placeholder nodes for the external inputs (source systems) that feed the workbook: external workbook links, Power
    Query sources (files, folders, databases, SharePoint, web), ODBC / OLE DB / text connections, files VBA opens, and
    input sheets with nothing upstream (typed or pasted data). Each placeholder has empty fields to fill in from
    documentation: source_system (system), owner, how_obtained (extract), refresh (frequency), format.

Rule 2 (reference = assessment and validation only): this reads the reference workbook's STRUCTURE (sheet names, header
names, formula shapes, query and macro code) and never stores a figure. No cell value is written except header text;
numeric literals in example formulas are replaced by '#'; connection strings keep only provider / server / database /
DSN names; URLs lose their query string. The workbook is opened read-only and never saved, recalculated or run.

Usage
  python tools/map_workbook.py "<workbook.xlsx|xlsm>" [--period YYYYMM] [--out DIR] [--map-id ID] [--title TITLE]
Output
  <DIR>/workbook_map.json  (format "flowkb-workbook-map": pass it whole to the Flow MCP tool apply_workbook_map)
  <DIR>/workbook_map.md    (the same as tables, for people)
  Default DIR = <data_root>/<process>/<period>/validation (as tools/profile_workbook.py).
  python tools/map_workbook.py --selftest   runs the built-in parser checks.
"""
import argparse
import base64
import io
import json
import posixpath
import re
import struct
import sys
import zipfile
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
for _c in [HERE] + list(HERE.parents) + [Path.cwd()] + list(Path.cwd().parents):
    if (_c / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "checks"))
        break
    if (_c / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "tools" / "checks"))
        break
sys.path.insert(0, str(HERE))

FORMAT = "flowkb-workbook-map"
MAX_LIST = 12                  # cap on keys / columns listed per edge
LOOKUPS = {"VLOOKUP", "HLOOKUP", "XLOOKUP", "LOOKUP", "INDEX/MATCH", "MATCH", "XMATCH"}
NUM_RE = re.compile(r"^[+-]?(\d+([.,]\d+)*|\d*\.\d+)([eE][+-]?\d+)?%?$")
PERIOD_RE = re.compile(r"(?<!\d)(20\d{2})[-_ .]?(0[1-9]|1[0-2])(?!\d)|(?<!\d)(0[1-9]|1[0-2])[-_ .]?(20\d{2})(?!\d)")
MONTHS = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
FIELDS_TO_FILL = ("source_system", "owner", "how_obtained", "refresh", "format")


# ----------------------------------------------------------------------------------------------- small helpers
def redact_digits(s):
    return re.sub(r"\d+(?:[.,]\d+)*", "#", s)


def safe_text(s, n=60):
    "Header / name text for the map: trimmed; a value that is itself a number is never kept."
    if s is None:
        return None
    s = re.sub(r"\s+", " ", str(s)).strip()
    if not s or NUM_RE.match(s.replace(" ", "")):
        return None
    return s[:n]


def basename(p):
    p = (p or "").strip().strip('"')
    p = p.replace("\\", "/")
    if p.lower().startswith("file:///"):
        p = p[8:]
    return unquote(p.rstrip("/").split("/")[-1] or p)


def safe_url(u):
    "Scheme, host and path only: no user info, query string or fragment (signed URLs never leave the workbook)."
    try:
        s = urlsplit(u.strip())
    except ValueError:
        return "<url>"
    host = (s.hostname or "")
    return ("%s://%s%s" % (s.scheme, host, s.path)) if s.scheme else basename(u)


SAFE_CONN_KEYS = {"provider": "provider", "data source": "server", "server": "server", "address": "server",
                  "addr": "server", "network address": "server", "initial catalog": "database", "database": "database",
                  "dbq": "database", "dsn": "dsn", "location": "location", "driver": "driver"}


def safe_connection(cs):
    "Keep only provider / server / database / DSN names from a connection string. Never user, password or tokens."
    out = OrderedDict()
    for part in re.split(r";(?=(?:[^\"']|\"[^\"]*\"|'[^']*')*$)", cs or ""):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        if k in SAFE_CONN_KEYS:
            v = v.strip().strip('"').strip("'")
            if SAFE_CONN_KEYS[k] == "database" and ("/" in v or "\\" in v):
                v = basename(v)
            out.setdefault(SAFE_CONN_KEYS[k], v[:80])
    return dict(out)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:60] or "workbook"


def default_map_id(stem):
    "Workbook name without its period, so next month's reference updates the same Flow nodes."
    s = PERIOD_RE.sub(" ", stem)
    s = re.sub(r"(?i)\b" + MONTHS + r"[-_ .]*(20\d{2}|\d{2})\b", " ", s)
    s = re.sub(r"(?i)\b(fy|q[1-4])[-_ ]?\d{2,4}\b", " ", s)
    return slug(s)


def col_letter(i):
    s = ""
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def xml_attr(tag, name):
    m = re.search(r'\b%s="([^"]*)"' % re.escape(name), tag)
    return unescape(m.group(1)) if m else None


def unescape(s):
    return (s or "").replace("&quot;", '"').replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


# ----------------------------------------------------------------------------------------------- formula parsing
def tokenize(formula):
    from openpyxl.formula.tokenizer import Tokenizer
    return Tokenizer(formula).items


def parse_tree(items):
    """Nest openpyxl tokens into function calls: {'func': NAME, 'args': [[item|call, ...], ...]}."""
    root = {"func": None, "args": [[]]}
    stack = [root]
    for t in items:
        if t.type == "FUNC" and t.subtype == "OPEN":
            name = t.value[:-1].upper()
            for pre in ("_XLFN._XLWS.", "_XLFN.", "_XLWS."):
                if name.startswith(pre):
                    name = name[len(pre):]
            call = {"func": name, "args": [[]]}
            stack[-1]["args"][-1].append(call)
            stack.append(call)
        elif t.type == "FUNC" and t.subtype == "CLOSE":
            if len(stack) > 1:
                stack.pop()
        elif t.type == "SEP" and t.subtype == "ARG" and len(stack) > 1:
            stack[-1]["args"].append([])
        elif t.type == "WHITE-SPACE":
            continue
        else:
            stack[-1]["args"][-1].append(t)
    return root


def calls(node):
    "Every function call in a tree, outermost first."
    for arg in node["args"]:
        for x in arg:
            if isinstance(x, dict):
                yield x
                yield from calls(x)


def operands(arg, subtype=None):
    for x in arg:
        if isinstance(x, dict):
            for a in x["args"]:
                yield from operands(a, subtype)
        elif x.type == "OPERAND" and (subtype is None or x.subtype == subtype):
            yield x


def single(arg, subtype):
    "The one operand of an argument that is just that operand (e.g. a plain range), else None."
    xs = [x for x in arg if not (hasattr(x, "type") and x.type == "WHITE-SPACE")]
    if len(xs) == 1 and not isinstance(xs[0], dict) and xs[0].type == "OPERAND" and xs[0].subtype == subtype:
        return xs[0]
    return None


def redacted_formula(items, ext_books=None):
    "The formula with every number literal as '#' (digits in text too); [1]-style external links show the file name."
    out = []
    for t in items:
        if t.type == "OPERAND" and t.subtype == "RANGE" and ext_books:
            out.append(re.sub(r"\[(\d+)\]", lambda m: "[%s]" % ext_books.get(m.group(1), m.group(1)), t.value))
            continue
        if t.type == "OPERAND" and t.subtype == "NUMBER":
            out.append("#")
        elif t.type == "OPERAND" and t.subtype == "TEXT":
            out.append(redact_digits(t.value))
        else:
            out.append(t.value)
    return "=" + "".join(out)


REF_SPLIT = re.compile(r"^(?:(?:'(?P<q>(?:[^']|'')+)'|(?P<u>[^'!]+))!)?(?P<addr>.+)$")
CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")
COL_RE = re.compile(r"^\$?([A-Za-z]{1,3})$")
ROW_RE = re.compile(r"^\$?(\d+)$")
STRUCT_RE = re.compile(r"^(?P<table>[A-Za-z_\\][\w.]*)?(?P<spec>\[.*\])$")


class Ref:
    __slots__ = ("sheet", "ext", "c1", "c2", "r1", "r2", "cols", "table", "name", "dynamic")

    def __init__(self, sheet=None, ext=None, c1=None, c2=None, r1=None, r2=None, cols=None, table=None, name=None):
        self.sheet, self.ext, self.c1, self.c2, self.r1, self.r2 = sheet, ext, c1, c2, r1, r2
        self.cols, self.table, self.name, self.dynamic = cols, table, name, False


class Book:
    "Structure of one workbook: sheets, header rows, names, tables, external links (no values beyond header text)."

    def __init__(self, path):
        import openpyxl
        self.path = Path(path)
        self.wb = openpyxl.load_workbook(self.path, data_only=False, keep_vba=False, read_only=False)
        self.sheets = list(self.wb.sheetnames)
        self.lower = {s.lower(): s for s in self.sheets}
        self.headers = {}          # sheet -> (header row, {col index: text})
        self.tables = {}           # TABLE NAME -> (sheet, [column names], first col index)
        self.names = {}            # NAME -> (sheet, a1 range) for single-area sheet ranges
        self.ext_books = {}        # "1" -> external workbook file name
        self.ext_sheets = defaultdict(list)
        for ws in self.wb.worksheets:
            self.headers[ws.title] = self._header_row(ws)
            for t in ws.tables.values():
                try:
                    from openpyxl.utils.cell import range_boundaries
                    c1 = range_boundaries(t.ref)[0]
                except Exception:
                    c1 = 1
                cols = [safe_text(c.name) or "col %d" % (i + 1) for i, c in enumerate(t.tableColumns or [])]
                self.tables[t.name.upper()] = (ws.title, cols, c1)
        try:
            items = list(self.wb.defined_names.items())
        except AttributeError:
            items = [(d.name, d) for d in self.wb.defined_names.definedName]
        for name, dn in items:
            txt = (dn.attr_text or "").lstrip("=")
            m = REF_SPLIT.match(txt)
            if m and (m.group("q") or m.group("u")) and "," not in txt:
                self.names[name.upper()] = ((m.group("q") or m.group("u")).replace("''", "'"), m.group("addr"))
        self._external_links()

    def _external_links(self):
        try:
            z = zipfile.ZipFile(self.path)
        except zipfile.BadZipFile:
            return
        with z:
            names = set(z.namelist())
            # workbook.xml lists externalReference r:ids in order: [1] is the first
            wbrels = _rels(z, "xl/_rels/workbook.xml.rels")
            wbxml = z.read("xl/workbook.xml").decode("utf8", "replace")
            refs = re.findall(r"<(?:\w+:)?externalReference\b[^>]*?r:id=\"([^\"]+)\"", wbxml)
            for i, rid in enumerate(refs, 1):
                part = wbrels.get(rid)
                if not part:
                    continue
                target = _rels(z, posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels"))
                f = next(iter(target.values()), None) if target else None
                self.ext_books[str(i)] = basename(f) if f else "external workbook %d" % i
                if part in names:
                    xml = z.read(part).decode("utf8", "replace")
                    self.ext_sheets[str(i)] = [unescape(x) for x in re.findall(r'<(?:\w+:)?sheetName\b[^>]*\bval="([^"]*)"', xml)]

    def _header_row(self, ws):
        best = (None, {})
        for r_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row or 1, 15), values_only=True), 1):
            vals = [(i + 1, v) for i, v in enumerate(row) if v is not None and not (isinstance(v, str) and v.startswith("="))]
            texts = [(i, safe_text(v)) for i, v in vals if isinstance(v, str) and safe_text(v)]
            if len(texts) >= 2 and len(texts) >= 0.6 * len(vals):
                return (r_idx, dict(texts))
        return best

    def sheet_name(self, name):
        return self.lower.get((name or "").lower())

    def header(self, sheet, col):
        if col is None:
            return None
        if sheet in self.headers:
            h = self.headers[sheet][1].get(col)
            if h:
                return h
        return "column %s" % col_letter(col)

    # --- references
    def parse_ref(self, text, own):
        """A RANGE operand as a Ref (sheet, columns), resolving names and structured table references."""
        text = text.strip()
        m = STRUCT_RE.match(text)
        if m and "!" not in text:
            tname = (m.group("table") or "").upper()
            if tname in self.tables or not tname:
                sheet, tcols, c1 = self.tables.get(tname, (own, [], 1)) if tname else (own, [], 1)
                spec = [s for s in re.findall(r"\[@?([^\[\]#@]+)\]|@([^\[\]]+)", m.group("spec"))]
                cols = [safe_text(a or b) for a, b in spec if safe_text(a or b)]
                if not cols and m.group("spec").strip("[]") and "#" not in m.group("spec"):
                    cols = [safe_text(m.group("spec").strip("[]@"))]
                r = Ref(sheet=sheet, cols=[c for c in cols if c], table=tname or None)
                if cols and tcols and cols[0] in tcols:
                    r.c1 = c1 + tcols.index(cols[0])
                    r.c2 = c1 + tcols.index(cols[-1]) if cols[-1] in tcols else r.c1
                return r
        m = REF_SPLIT.match(text)
        if not m:
            return None
        sheet = (m.group("q") or m.group("u") or "").replace("''", "'") or None
        addr = m.group("addr")
        ext = None
        if sheet:
            em = re.match(r"^\[(\d+)\](.*)$", sheet)
            if em:
                ext, sheet = em.group(1), em.group(2)
            else:
                bm = re.match(r"^\[([^\]]+)\](.*)$", sheet)
                if bm:
                    ext, sheet = bm.group(1), bm.group(2)
        if not sheet and "!" not in text:
            up = addr.upper()
            if up in self.names:
                s, a = self.names[up]
                r = self.parse_ref("'%s'!%s" % (s.replace("'", "''"), a), own)
                if r:
                    r.name = addr
                return r
            sheet = own
        parts = addr.split(":")
        c, rws = [], []
        for p in parts:
            mm = CELL_RE.match(p)
            if mm:
                c.append(col_index(mm.group(1)))
                rws.append(int(mm.group(2)))
                continue
            mm = COL_RE.match(p)
            if mm:
                c.append(col_index(mm.group(1)))
                continue
            mm = ROW_RE.match(p)
            if mm:
                rws.append(int(mm.group(1)))
                continue
            return None            # not a cell address: an unknown name, a 3D ref, ...
        r = Ref(sheet=(sheet if ext else (self.sheet_name(sheet) or sheet)), ext=ext,
                c1=c[0] if c else None, c2=c[-1] if c else None, r1=rws[0] if rws else None, r2=rws[-1] if rws else None)
        return r

    def col_names(self, ref, max_cols=6):
        if ref is None:
            return []
        if ref.cols:
            return ref.cols[:max_cols]
        if ref.ext:
            return ["column %s" % col_letter(ref.c1)] if ref.c1 else []
        if ref.c1 is None:
            return []
        hi = min(ref.c2 or ref.c1, ref.c1 + max_cols - 1)
        return [self.header(ref.sheet, c) for c in range(ref.c1, hi + 1)]


def _rels(z, part):
    try:
        xml = z.read(part).decode("utf8", "replace")
    except KeyError:
        return {}
    base = posixpath.dirname(posixpath.dirname(part))
    out = {}
    for tag in re.findall(r"<(?:\w+:)?Relationship\b[^>]*>", xml):
        rid, tgt, mode = xml_attr(tag, "Id"), xml_attr(tag, "Target"), xml_attr(tag, "TargetMode")
        if not rid or not tgt:
            continue
        if mode == "External":
            out[rid] = tgt
        elif tgt.startswith("/"):
            out[rid] = tgt.lstrip("/")
        else:
            out[rid] = posixpath.normpath(posixpath.join(base, tgt))
    return out


# ----------------------------------------------------------------------------------------------- formula flows
def describe_value(book, arg, own):
    "What a lookup value / criterion is matched with: a column header, a text literal, or an expression. Never a number."
    r = single(arg, "RANGE")
    if r is not None:
        ref = book.parse_ref(r.value, own)
        if ref is not None:
            names = book.col_names(ref, 1)
            where = "" if ref.sheet == own and not ref.ext else " (%s)" % (ref.sheet if not ref.ext else "external")
            return (names[0] if names else r.value) + where
        return r.value
    t = single(arg, "TEXT")
    if t is not None:
        return "text " + redact_digits(t.value)[:40]
    if single(arg, "NUMBER") is not None:
        return "a number"
    return "expression"


def formula_flows(book, own, formula):
    """Flows into sheet `own` from one formula: list of dicts (source sheet / external book, mechanism, keys...).
    Also returns flags: dynamic (INDIRECT/OFFSET), example (numbers redacted)."""
    try:
        items = tokenize(formula)
    except Exception:
        return [], {"unparsed": True}
    tree = parse_tree(items)
    flows, used = [], set()

    def ref_of(tok):
        return book.parse_ref(tok.value, own) if tok is not None else None

    def add(mech, refs, **kw):
        for ref in refs:
            if ref is None or (ref.sheet == own and not ref.ext):
                continue
            flows.append(dict(kw, mechanism=mech, sheet=ref.sheet, ext=ref.ext))

    def mark(arg):
        for t in operands(arg, "RANGE"):
            used.add(id(t))

    flags = {}
    for c in calls(tree):
        f, a = c["func"], c["args"]
        if f in ("INDIRECT", "OFFSET"):
            flags["dynamic"] = sorted(set(flags.get("dynamic", [])) | {f})
        if f in ("VLOOKUP", "HLOOKUP") and len(a) >= 3:
            table = ref_of(single(a[1], "RANGE"))
            if table is not None:
                idx = single(a[2], "NUMBER")
                key_col = table.c1
                if f == "VLOOKUP":
                    ret = [book.header(table.sheet, table.c1 + int(float(idx.value)) - 1)] if (idx and table.c1 and not table.ext) else []
                    match_on = book.col_names(Ref(sheet=table.sheet, ext=table.ext, c1=key_col, c2=key_col, cols=table.cols[:1] if table.cols else None), 1)
                else:
                    ret, match_on = ["row offset"], ["first row"]
                add(f, [table], keys=[{"lookup_value": describe_value(book, a[0], own), "match_on": (match_on or ["?"])[0]}],
                    returned=ret, approximate=(len(a) > 3 and any(getattr(x, "value", "").upper() in ("TRUE", "1") for x in a[3] if not isinstance(x, dict))))
                mark(a[1])
        elif f == "XLOOKUP" and len(a) >= 3:
            look, ret = ref_of(single(a[1], "RANGE")), ref_of(single(a[2], "RANGE"))
            if look is not None:
                add(f, [look], keys=[{"lookup_value": describe_value(book, a[0], own), "match_on": (book.col_names(look, 1) or ["?"])[0]}],
                    returned=book.col_names(ret) if ret is not None else [])
                mark(a[1])
                mark(a[2])
        elif f == "INDEX" and len(a) >= 2:
            ret = ref_of(single(a[0], "RANGE"))
            match = next((x for x in a[1] if isinstance(x, dict) and x["func"] in ("MATCH", "XMATCH")), None)
            if ret is not None and match is not None and len(match["args"]) >= 2:
                look = ref_of(single(match["args"][1], "RANGE"))
                colsel = None
                if len(a) >= 3:
                    colsel = next((x for x in a[2] if isinstance(x, dict) and x["func"] in ("MATCH", "XMATCH")), None)
                returned = ["(column chosen by MATCH)"] if colsel else book.col_names(ret, 3)
                if len(a) >= 3 and not colsel and single(a[2], "NUMBER") is not None and ret.c1 and not ret.ext:
                    returned = [book.header(ret.sheet, ret.c1 + int(float(single(a[2], "NUMBER").value)) - 1)]
                add("INDEX/MATCH", [look if look is not None else ret],
                    keys=[{"lookup_value": describe_value(book, match["args"][0], own),
                           "match_on": (book.col_names(look, 1) or ["?"])[0] if look is not None else "?"}],
                    returned=returned)
                if look is not None and ret.sheet != look.sheet:
                    add("INDEX/MATCH", [ret], keys=[], returned=returned)
                mark(a[0])
                mark(match["args"][1])
        elif f in ("MATCH", "XMATCH") and len(a) >= 2:
            look = ref_of(single(a[1], "RANGE"))
            if look is not None and id(single(a[1], "RANGE")) not in used:
                add(f, [look], keys=[{"lookup_value": describe_value(book, a[0], own), "match_on": (book.col_names(look, 1) or ["?"])[0]}],
                    returned=["position"])
                mark(a[1])
        elif f in ("SUMIFS", "AVERAGEIFS", "MAXIFS", "MINIFS", "COUNTIFS", "SUMIF", "AVERAGEIF", "COUNTIF"):
            if f in ("COUNTIFS", "COUNTIF"):
                agg, pairs = None, [(a[i], a[i + 1]) for i in range(0, len(a) - 1, 2)]
            elif f in ("SUMIF", "AVERAGEIF"):
                agg = a[2] if len(a) >= 3 else a[0]
                pairs = [(a[0], a[1])] if len(a) >= 2 else []
            else:
                agg, pairs = a[0], [(a[i], a[i + 1]) for i in range(1, len(a) - 1, 2)]
            aggref = ref_of(single(agg, "RANGE")) if agg is not None else None
            crit = []
            refs = [aggref] if aggref is not None else []
            for rng, val in pairs:
                rr = ref_of(single(rng, "RANGE"))
                if rr is not None:
                    refs.append(rr)
                    crit.append({"criteria_column": (book.col_names(rr, 1) or ["?"])[0], "matched_to": describe_value(book, val, own)})
                mark(rng)
            if agg is not None:
                mark(agg)
            by_sheet = OrderedDict()
            for r in refs:
                if r.sheet == own and not r.ext:
                    continue
                by_sheet.setdefault((r.sheet, r.ext), r)
            for r in by_sheet.values():
                add(f, [r], criteria=crit, aggregated=book.col_names(aggref, 2) if aggref is not None else ["count of rows"])
        elif f == "SUMPRODUCT":
            refs = [ref_of(t) for arg in a for t in operands(arg, "RANGE")]
            seen = OrderedDict()
            for r in refs:
                if r is not None:
                    seen.setdefault((r.sheet, r.ext), r)
            for r in seen.values():
                add(f, [r], aggregated=[n for x in refs if x is not None and x.sheet == r.sheet for n in book.col_names(x, 1)][:MAX_LIST])
            for arg in a:
                mark(arg)
        elif f == "FILTER" and len(a) >= 2:
            arr = ref_of(single(a[0], "RANGE"))
            conds = [ref_of(t) for t in operands(a[1], "RANGE")]
            add(f, [arr] if arr is not None else [], criteria=[{"criteria_column": (book.col_names(r, 1) or ["?"])[0], "matched_to": "condition"}
                                                            for r in conds if r is not None and arr is not None and r.sheet == arr.sheet],
                returned=book.col_names(arr))
            mark(a[0])
            mark(a[1])
        elif f == "GETPIVOTDATA" and len(a) >= 2:
            pv = ref_of(single(a[1], "RANGE"))
            fields = [redact_digits(t.value.strip('"')) for arg in a[2::2] for t in arg if not isinstance(t, dict) and t.type == "OPERAND" and t.subtype == "TEXT"]
            field = single(a[0], "TEXT")
            add(f, [pv] if pv is not None else [], keys=[{"pivot_field": x} for x in fields],
                aggregated=[redact_digits(field.value.strip('"'))] if field is not None else [])
            mark(a[1])
    # plain references (anything not used by a mechanism above)
    for t in operands(tree["args"][0], "RANGE"):
        if id(t) in used:
            continue
        r = book.parse_ref(t.value, own)
        if r is None or (r.sheet == own and not r.ext):
            continue
        flows.append({"mechanism": "reference", "sheet": r.sheet, "ext": r.ext, "returned": book.col_names(r, 3)})
    flags["example"] = redacted_formula(items, book.ext_books)[:220]
    return flows, flags


# ----------------------------------------------------------------------------------------------- pivots, connections, queries
def package_parts(path):
    "Pivot tables, connections, query tables and Power Query packages straight from the xlsx/xlsm zip."
    out = {"pivots": [], "connections": {}, "query_tables": {}, "mashup": None, "vba_bin": None, "sheet_parts": {}}
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return out
    with z:
        names = set(z.namelist())
        wbrels = _rels(z, "xl/_rels/workbook.xml.rels")
        wbxml = z.read("xl/workbook.xml").decode("utf8", "replace")
        sheet_by_part = {}
        for tag in re.findall(r"<(?:\w+:)?sheet\b[^>]*>", wbxml):
            rid = xml_attr(tag, "r:id")
            if rid and rid in wbrels:
                sheet_by_part[wbrels[rid]] = xml_attr(tag, "name")
        out["sheet_parts"] = sheet_by_part
        caches = {}
        for tag in re.findall(r"<(?:\w+:)?pivotCache\b[^>]*>", wbxml):
            cid, rid = xml_attr(tag, "cacheId"), xml_attr(tag, "r:id")
            if rid in wbrels:
                caches[cid] = wbrels[rid]
        # connections
        if "xl/connections.xml" in names:
            xml = z.read("xl/connections.xml").decode("utf8", "replace")
            for m in re.finditer(r"<(?:\w+:)?connection\b([^>]*)>(.*?)</(?:\w+:)?connection>|<(?:\w+:)?connection\b([^>]*)/>", xml, re.S):
                attrs = m.group(1) or m.group(3) or ""
                body = m.group(2) or ""
                cid = xml_attr(attrs, "id")
                db = re.search(r"<(?:\w+:)?dbPr\b[^>]*>", body)
                txt = re.search(r"<(?:\w+:)?textPr\b[^>]*>", body)
                web = re.search(r"<(?:\w+:)?webPr\b[^>]*>", body)
                c = {"id": cid, "name": xml_attr(attrs, "name") or "connection %s" % cid, "type": xml_attr(attrs, "type"),
                     "description": None, "model": xml_attr(attrs, "model") == "1"}
                if db:
                    cs = xml_attr(db.group(0), "connection") or ""
                    c["mashup"] = "Microsoft.Mashup" in cs
                    loc = re.search(r"Location=(\"[^\"]*\"|[^;]*)", cs)
                    c["query"] = loc.group(1).strip('"') if (loc and c["mashup"]) else None
                    c["safe"] = safe_connection(cs) if not c["mashup"] else {}
                    cmd, ctype = xml_attr(db.group(0), "command"), xml_attr(db.group(0), "commandType")
                    c["command_type"] = {"1": "cube", "2": "sql", "3": "table", "4": "default", "5": "list"}.get(ctype or "", ctype)
                    if cmd and not c["mashup"]:
                        if c["command_type"] == "table":
                            c["tables"] = [cmd.strip('"[]')[:80]]
                        else:
                            c["tables"] = sorted(set(t.strip('"[]`') for t in re.findall(r"(?i)\b(?:from|join)\s+([\w.\[\]\"`]+)", cmd)))[:MAX_LIST]
                if txt:
                    c["file"] = basename(xml_attr(txt.group(0), "sourceFile") or "")
                if web:
                    c["url"] = safe_url(xml_attr(web.group(0), "url") or "")
                out["connections"][cid] = c
        # query tables -> sheet (sheet rels -> table -> table rels -> queryTable; or sheet rels -> queryTable)
        for spart, sname in sheet_by_part.items():
            srels = _rels(z, posixpath.join(posixpath.dirname(spart), "_rels", posixpath.basename(spart) + ".rels"))
            for tgt in srels.values():
                if "/tables/" in tgt and tgt in names:
                    txml = z.read(tgt).decode("utf8", "replace")
                    ttag = re.search(r"<(?:\w+:)?table\b[^>]*>", txml)
                    tname = xml_attr(ttag.group(0), "displayName") if ttag else None
                    trels = _rels(z, posixpath.join(posixpath.dirname(tgt), "_rels", posixpath.basename(tgt) + ".rels"))
                    for q in trels.values():
                        if "queryTable" in q and q in names:
                            qx = z.read(q).decode("utf8", "replace")
                            qt = re.search(r"<(?:\w+:)?queryTable\b[^>]*>", qx)
                            if qt:
                                out["query_tables"].setdefault(xml_attr(qt.group(0), "connectionId"), []).append({"sheet": sname, "table": tname})
                elif "queryTable" in tgt and tgt in names:
                    qx = z.read(tgt).decode("utf8", "replace")
                    qt = re.search(r"<(?:\w+:)?queryTable\b[^>]*>", qx)
                    if qt:
                        out["query_tables"].setdefault(xml_attr(qt.group(0), "connectionId"), []).append({"sheet": sname, "table": None})
                elif "pivotTable" in tgt and tgt in names:
                    out["pivots"].append(_pivot(z, tgt, sname, caches, names))
        # Power Query package
        for n in sorted(names):
            if n.startswith("customXml/item") and n.endswith(".xml") and "Props" not in n:
                x = z.read(n)
                try:
                    s = x.decode("utf-16") if x[:2] in (b"\xff\xfe", b"\xfe\xff") else x.decode("utf8", "replace")
                except UnicodeDecodeError:
                    s = x.decode("utf8", "replace")
                m = re.search(r"<DataMashup\b[^>]*>(.*?)</DataMashup>", s, re.S)
                if m:
                    out["mashup"] = m.group(1).strip()
        if "xl/vbaProject.bin" in names:
            out["vba_bin"] = z.read("xl/vbaProject.bin")
    return out


def _pivot(z, part, host, caches, names):
    xml = z.read(part).decode("utf8", "replace")
    tag = re.search(r"<(?:\w+:)?pivotTableDefinition\b[^>]*>", xml)
    pv = {"name": xml_attr(tag.group(0), "name") if tag else posixpath.basename(part), "host": host,
          "source_sheet": None, "source_ref": None, "source_name": None, "connection_id": None,
          "rows": [], "cols": [], "pages": [], "data": []}
    cid = xml_attr(tag.group(0), "cacheId") if tag else None
    fields = []
    cpart = caches.get(cid)
    if not cpart:      # older files: the pivot table's own rels point at the cache
        prels = _rels(z, posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels"))
        cpart = next((t for t in prels.values() if "pivotCacheDefinition" in t), None)
    if cpart and cpart in names:
        cx = z.read(cpart).decode("utf8", "replace")
        ws = re.search(r"<(?:\w+:)?worksheetSource\b[^>]*>", cx)
        if ws:
            pv["source_sheet"] = xml_attr(ws.group(0), "sheet")
            pv["source_ref"] = xml_attr(ws.group(0), "ref")
            pv["source_name"] = xml_attr(ws.group(0), "name")
        cs = re.search(r"<(?:\w+:)?cacheSource\b[^>]*>", cx)
        if cs and xml_attr(cs.group(0), "connectionId"):
            pv["connection_id"] = xml_attr(cs.group(0), "connectionId")
        fields = [safe_text(unescape(x)) or "field %d" % i for i, x in enumerate(re.findall(r"<(?:\w+:)?cacheField\b[^>]*\bname=\"([^\"]*)\"", cx))]

    def fld(i):
        try:
            i = int(i)
        except (TypeError, ValueError):
            return None
        return "values" if i == -2 else (fields[i] if 0 <= i < len(fields) else "field %d" % i)
    for grp, key in (("rowFields", "rows"), ("colFields", "cols"), ("pageFields", "pages")):
        m = re.search(r"<(?:\w+:)?%s\b[^>]*>(.*?)</(?:\w+:)?%s>" % (grp, grp), xml, re.S)
        if m:
            pv[key] = [f for f in (fld(x) for x in re.findall(r"\b(?:x|fld)=\"(-?\d+)\"", m.group(1))) if f and f != "values"]
    for d in re.findall(r"<(?:\w+:)?dataField\b[^>]*>", xml):
        f = fld(xml_attr(d, "fld"))
        pv["data"].append("%s of %s" % ((xml_attr(d, "subtotal") or "sum").title(), f))
    return pv


def mashup_queries(b64):
    "Section1.m from a DataMashup blob: {query name: M code}."
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", b64))
        size = struct.unpack_from("<i", raw, 4)[0]
        pkg = zipfile.ZipFile(io.BytesIO(raw[8:8 + size]))
        code = pkg.read("Formulas/Section1.m").decode("utf-8-sig", "replace")
    except Exception as e:  # a damaged or unusual package: report, never guess
        return None, "could not read the Power Query package (%s)" % type(e).__name__
    return split_section(code), None


def strip_m_comments(code):
    out, i, n = [], 0, len(code)
    while i < n:
        if code[i] == '"':
            j = i + 1
            while j < n:
                if code[j] == '"' and j + 1 < n and code[j + 1] == '"':
                    j += 2
                    continue
                if code[j] == '"':
                    break
                j += 1
            out.append(code[i:j + 1])
            i = j + 1
        elif code.startswith("//", i):
            j = code.find("\n", i)
            i = n if j < 0 else j
        elif code.startswith("/*", i):
            j = code.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(code[i])
            i += 1
    return "".join(out)


def split_section(code):
    code = strip_m_comments(code)
    out = OrderedDict()
    for m in re.finditer(r"(?:^|;)\s*shared\s+(#\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w.]*)\s*=", code):
        name = m.group(1)
        if name.startswith('#"'):
            name = name[2:-1].replace('""', '"')
        start = m.end()
        nxt = re.search(r";\s*shared\s+", code[start:])
        body = code[start:start + nxt.start()] if nxt else code[start:].rstrip().rstrip(";")
        out[name] = body.strip()
    return out


def split_args(s):
    "Top-level comma split of an M argument list (respecting strings and brackets)."
    out, depth, cur, i = [], 0, [], 0
    while i < len(s):
        ch = s[i]
        if ch == '"':
            j = i + 1
            while j < len(s) and not (s[j] == '"' and (j + 1 >= len(s) or s[j + 1] != '"')):
                j += 2 if s[j] == '"' else 1
            cur.append(s[i:j + 1])
            i = j + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def m_strings(s):
    return [x.replace('""', '"') for x in re.findall(r'"((?:[^"]|"")*)"', s)]


def call_args(code, fname):
    for m in re.finditer(r"(?<![\w.])%s\s*\(" % re.escape(fname), code):
        yield split_args(code[m.end():])


M_SOURCES = [
    # function, kind, how to describe the first args
    ("Sql.Database", "SQL Server"), ("Sql.Databases", "SQL Server"), ("Oracle.Database", "Oracle"),
    ("PostgreSQL.Database", "PostgreSQL"), ("MySQL.Database", "MySQL"), ("Teradata.Database", "Teradata"),
    ("Snowflake.Databases", "Snowflake"), ("GoogleBigQuery.Database", "Google BigQuery"), ("Databricks.Catalogs", "Databricks"),
    ("AnalysisServices.Database", "Analysis Services"), ("AnalysisServices.Databases", "Analysis Services"),
    ("Odbc.DataSource", "ODBC"), ("Odbc.Query", "ODBC"), ("OleDb.DataSource", "OLE DB"), ("OleDb.Query", "OLE DB"),
    ("SharePoint.Files", "SharePoint"), ("SharePoint.Contents", "SharePoint"), ("SharePoint.Tables", "SharePoint list"),
    ("OData.Feed", "OData"), ("Web.Contents", "Web"), ("Salesforce.Data", "Salesforce"), ("Salesforce.Reports", "Salesforce"),
    ("Folder.Files", "Folder"), ("Folder.Contents", "Folder"), ("File.Contents", "File"),
]


def analyse_query(name, code, all_names):
    q = {"name": name, "sources": [], "references": [], "merges": [], "appends": [], "current_workbook": [], "group_by": [],
         "steps": len(re.findall(r"(?m)^\s*(#\"(?:[^\"]|\"\")+\"|[A-Za-z_]\w*)\s*=", code))}
    for fn, kind in M_SOURCES:
        for args in call_args(code, fn):
            s = m_strings(",".join(args[:2]))
            if kind in ("Web", "OData", "SharePoint", "SharePoint list"):
                target = safe_url(s[0]) if s else "<url built in the query>"
            elif kind in ("File", "Folder"):
                target = basename(s[0]) if s else "<path built in the query>"
            elif kind in ("ODBC", "OLE DB"):
                sc = safe_connection(s[0]) if s else {}
                target = sc.get("dsn") or sc.get("server") or "<connection>"
                if sc.get("database"):
                    target += "/" + sc["database"]
            else:
                target = "/".join(x for x in s[:2] if x) or "<built in the query>"
            fmt = None
            low = code.lower()
            if kind == "File":
                ext = target.rsplit(".", 1)[-1].lower() if "." in target else ""
                fmt = {"csv": "csv", "txt": "text", "xlsx": "xlsx", "xlsm": "xlsm", "xls": "xls", "json": "json", "xml": "xml", "pdf": "pdf"}.get(ext)
                if kind == "File" and "excel.workbook(" in low and not fmt:
                    fmt = "xlsx"
            src = {"kind": kind, "target": target[:120], "function": fn}
            if fmt:
                src["format"] = fmt
            if re.search(r"\[\s*Query\s*=", ",".join(args)):
                src["native_query"] = True
            if src not in q["sources"]:
                q["sources"].append(src)
    # File.Contents inside Excel.Workbook / Csv.Document is the same file: keep one
    seen = set()
    q["sources"] = [s for s in q["sources"] if not ((s["kind"], s["target"]) in seen or seen.add((s["kind"], s["target"])))]
    for m in re.finditer(r"Excel\.CurrentWorkbook\(\)\s*\{\s*\[\s*Name\s*=\s*\"((?:[^\"]|\"\")*)\"", code):
        q["current_workbook"].append(m.group(1).replace('""', '"'))
    names_re = {n: re.compile(r"(?<![\w\"])%s(?![\w\"])" % re.escape(n) if re.fullmatch(r"[A-Za-z_]\w*", n) else re.escape('#"%s"' % n.replace('"', '""')))
                for n in all_names if n != name}
    nostr = re.sub(r'"(?:[^"]|"")*"', '""', code)
    for n, rx in names_re.items():
        if rx.search(nostr if re.fullmatch(r"[A-Za-z_]\w*", n) else code):
            q["references"].append(n)

    def which(expr):
        e = expr.strip()
        for n in q["references"]:
            if e == n or e == '#"%s"' % n.replace('"', '""'):
                return n
        return None
    for args in call_args(code, "Table.NestedJoin"):
        if len(args) >= 4:
            q["merges"].append({"left": which(args[0]), "left_keys": m_strings(args[1]), "right": which(args[2]),
                                "right_keys": m_strings(args[3]),
                                "kind": (re.search(r"JoinKind\.(\w+)", ",".join(args[4:])) or [None, "LeftOuter"])[1]})
    for args in call_args(code, "Table.Join"):
        if len(args) >= 4:
            q["merges"].append({"left": which(args[0]), "left_keys": m_strings(args[1]), "right": which(args[2]),
                                "right_keys": m_strings(args[3]),
                                "kind": (re.search(r"JoinKind\.(\w+)", ",".join(args[4:])) or [None, "Inner"])[1]})
    for args in call_args(code, "Table.Combine"):
        if args:
            inner = args[0].strip().lstrip("{").rstrip("}")
            q["appends"].append([w for w in (which(x) for x in split_args(inner)) if w])
    for args in call_args(code, "Table.Group"):
        if len(args) >= 2:
            q["group_by"] += [k for k in m_strings(args[1]) if k not in q["group_by"]]
    return q


# ----------------------------------------------------------------------------------------------- VBA
def vba_modules(path, vba_bin):
    """[(module name, code)] using oletools.olevba when installed, else the built-in reader (CFB + MS-OVBA)."""
    if not vba_bin:
        return [], None
    try:
        from oletools.olevba import VBA_Parser
        vp = VBA_Parser(str(path))
        try:
            mods = [(posixpath.basename(vba_filename).rsplit(".", 1)[0], code if isinstance(code, str) else code.decode("latin-1"))
                    for (_f, _s, vba_filename, code) in vp.extract_macros()]
        finally:
            vp.close()
        return mods, "oletools"
    except ImportError:
        pass
    except Exception as e:
        return [], "oletools failed (%s)" % type(e).__name__
    try:
        return read_vba_project(vba_bin), "built-in"
    except Exception as e:
        return [], "built-in reader failed (%s): install oletools (pip install oletools) for this workbook" % type(e).__name__


class Cfb:
    "Minimal read-only reader for the Compound File Binary format (the container of vbaProject.bin)."

    def __init__(self, data):
        if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise ValueError("not a compound file")
        self.d = data
        self.ss = 1 << struct.unpack_from("<H", data, 0x1E)[0]
        self.mss = 1 << struct.unpack_from("<H", data, 0x20)[0]
        nfat = struct.unpack_from("<I", data, 0x2C)[0]
        dir_start = struct.unpack_from("<I", data, 0x30)[0]
        self.cutoff = struct.unpack_from("<I", data, 0x38)[0]
        mfat_start, nmfat = struct.unpack_from("<II", data, 0x3C)
        difat_start, ndifat = struct.unpack_from("<II", data, 0x44)
        difat = list(struct.unpack_from("<109I", data, 0x4C))
        s = difat_start
        for _ in range(ndifat):
            if s >= 0xFFFFFFFA:
                break
            vals = struct.unpack_from("<%dI" % (self.ss // 4), self._sector(s))
            difat += list(vals[:-1])
            s = vals[-1]
        self.fat = []
        for s in difat[:nfat]:
            if s < 0xFFFFFFFA:
                self.fat += struct.unpack_from("<%dI" % (self.ss // 4), self._sector(s))
        self.entries = []
        dirdata = self._chain(dir_start)
        for i in range(len(dirdata) // 128):
            e = dirdata[i * 128:(i + 1) * 128]
            nlen = struct.unpack_from("<H", e, 0x40)[0]
            name = e[:max(0, nlen - 2)].decode("utf-16-le", "replace")
            typ = e[0x42]
            left, right, child = struct.unpack_from("<III", e, 0x44)
            start, size = struct.unpack_from("<IQ", e, 0x74)
            self.entries.append({"name": name, "type": typ, "left": left, "right": right, "child": child, "start": start, "size": size & 0xFFFFFFFF})
        root = self.entries[0]
        self.ministream = self._chain(root["start"])[:root["size"]] if root["start"] < 0xFFFFFFFA else b""
        self.minifat = []
        if mfat_start < 0xFFFFFFFA:
            mf = self._chain(mfat_start)
            self.minifat = list(struct.unpack_from("<%dI" % (len(mf) // 4), mf))

    def _sector(self, s):
        off = (s + 1) * self.ss
        return self.d[off:off + self.ss]

    def _chain(self, s):
        out, seen = [], set()
        while s < 0xFFFFFFFA and s not in seen and s < len(self.fat) + 1:
            seen.add(s)
            out.append(self._sector(s))
            s = self.fat[s] if s < len(self.fat) else 0xFFFFFFFE
        return b"".join(out)

    def _minichain(self, s, size):
        out, seen = [], set()
        while s < 0xFFFFFFFA and s not in seen:
            seen.add(s)
            out.append(self.ministream[s * self.mss:(s + 1) * self.mss])
            s = self.minifat[s] if s < len(self.minifat) else 0xFFFFFFFE
        return b"".join(out)[:size]

    def children(self, idx):
        out, stack = [], [self.entries[idx]["child"]]
        while stack:
            i = stack.pop()
            if i >= len(self.entries) or i >= 0xFFFFFFFA:
                continue
            e = self.entries[i]
            out.append(i)
            stack += [e["left"], e["right"]]
        return out

    def find(self, path):
        idx = 0
        for part in path.split("/"):
            idx = next((i for i in self.children(idx) if self.entries[i]["name"].lower() == part.lower()), None)
            if idx is None:
                raise KeyError(path)
        return idx

    def read(self, path):
        e = self.entries[self.find(path)]
        if e["size"] < self.cutoff:
            return self._minichain(e["start"], e["size"])
        return self._chain(e["start"])[:e["size"]]


def ovba_decompress(data):
    "MS-OVBA 2.4.1 decompression of a CompressedContainer."
    if not data or data[0] != 1:
        raise ValueError("not an MS-OVBA compressed container")
    out = bytearray()
    pos = 1
    while pos < len(data):
        header = struct.unpack_from("<H", data, pos)[0]
        size = (header & 0x0FFF) + 3
        compressed = header & 0x8000
        chunk_end = min(len(data), pos + size)
        pos += 2
        start = len(out)
        if not compressed:
            out += data[pos:pos + 4096]
            pos += 4096
            continue
        while pos < chunk_end:
            flags = data[pos]
            pos += 1
            for bit in range(8):
                if pos >= chunk_end:
                    break
                if not flags & (1 << bit):
                    out.append(data[pos])
                    pos += 1
                else:
                    token = struct.unpack_from("<H", data, pos)[0]
                    pos += 2
                    d = len(out) - start
                    bits = max(4, (d - 1).bit_length()) if d > 1 else 4
                    bits = min(bits, 12)
                    length_mask = 0xFFFF >> bits
                    offset = (token >> (16 - bits)) + 1
                    length = (token & length_mask) + 3
                    for _ in range(length):
                        out.append(out[-offset])
    return bytes(out)


def read_vba_project(vba_bin):
    cfb = Cfb(vba_bin)
    d = ovba_decompress(cfb.read("VBA/dir"))
    pos, codepage, mods, cur = 0, 1252, [], None
    while pos + 6 <= len(d):
        rid, size = struct.unpack_from("<HI", d, pos)
        pos += 6
        if rid == 0x0009:                 # PROJECTVERSION: its size field says 4, the record is 6 bytes
            pos += 6
            continue
        body = d[pos:pos + size]
        pos += size
        if rid == 0x0003 and size == 2:
            codepage = struct.unpack_from("<H", body)[0]
        elif rid == 0x0019:
            cur = {"name": body.decode("cp%d" % codepage, "replace"), "stream": None, "offset": 0}
            mods.append(cur)
        elif rid == 0x001A and cur is not None:
            cur["stream"] = body.decode("cp%d" % codepage, "replace")
        elif rid == 0x0031 and cur is not None and size == 4:
            cur["offset"] = struct.unpack_from("<I", body)[0]
        elif rid == 0x0047 and cur is not None:
            cur["name"] = body.decode("utf-16-le", "replace") or cur["name"]
    out = []
    for m in mods:
        try:
            raw = cfb.read("VBA/" + (m["stream"] or m["name"]))
            code = ovba_decompress(raw[m["offset"]:]).decode("cp%d" % codepage, "replace")
        except (KeyError, ValueError, IndexError, LookupError):
            continue
        out.append((m["name"], code))
    return out


VBA_SHEET = re.compile(r"(?:\b(?:ThisWorkbook|ActiveWorkbook)\s*\.\s*)?\b(?:Worksheets|Sheets)\s*\(\s*\"([^\"]+)\"\s*\)", re.I)


def analyse_vba(name, code, sheets, codenames):
    "Sheets a module reads and writes, workbooks it opens, connections it makes. Heuristic, statement by statement."
    text = re.sub(r" _\r?\n", " ", code.replace("\r\n", "\n"))
    lines = []
    for ln in text.split("\n"):
        out, q = [], False
        for ch in ln:
            if ch == '"':
                q = not q
            if ch == "'" and not q:
                break
            out.append(ch)
        s = "".join(out).strip()
        if s and not s.lower().startswith("attribute "):
            lines += [x.strip() for x in re.split(r":(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)(?!=)", s) if x.strip()]
    procs = [m.group(2) for ln in lines for m in [re.match(r"(?i)^(?:public\s+|private\s+|friend\s+)?(?:static\s+)?(sub|function|property\s+(?:get|let|set))\s+(\w+)", ln)] if m]
    if not procs and not any(VBA_SHEET.search(ln) for ln in lines):
        return None
    lower = {s.lower(): s for s in sheets}
    alias, withs = {}, []
    reads, writes, refreshes, files, notes, conns = Counter(), Counter(), Counter(), [], set(), []

    def sheets_in(stmt):
        found = []
        for m in VBA_SHEET.finditer(stmt):
            found.append((m.start(), lower.get(m.group(1).lower(), m.group(1))))
        for cn, sh in codenames.items():
            for m in re.finditer(r"(?<![\w.])%s\s*\." % re.escape(cn), stmt):
                found.append((m.start(), sh))
        for var, sh in alias.items():
            for m in re.finditer(r"(?<![\w.])%s\s*\." % re.escape(var), stmt, re.I):
                found.append((m.start(), sh))
        if withs and withs[-1]:
            for m in re.finditer(r"(?:^|[\s(=,])\.(?:Range|Cells|Rows|Columns|ListObjects|UsedRange|PivotTables|Value|Copy|ClearContents)\b", stmt):
                found.append((m.start(), withs[-1]))
        return sorted(found)
    for st in lines:
        low = st.lower()
        m = re.match(r"(?i)^set\s+(\w+)\s*=\s*(.+)$", st)
        if m:
            sh = [s for _, s in sheets_in(m.group(2))]
            if sh and re.match(r"(?i)^(?:(?:thisworkbook|activeworkbook)\.)?(?:worksheets|sheets)\s*\(|^\w+$", m.group(2).strip()):
                alias[m.group(1)] = sh[0]
                continue
        m = re.match(r"(?i)^with\s+(.+)$", st)
        if m:
            sh = [s for _, s in sheets_in(m.group(1))]
            withs.append(sh[0] if sh else None)
            continue
        if re.match(r"(?i)^end\s+with\b", st):
            if withs:
                withs.pop()
            continue
        for m in re.finditer(r"(?i)\bWorkbooks\.Open\s*\(?\s*(?:Filename\s*:=\s*)?(\"[^\"]*\"|[\w.]+)", st):
            arg = m.group(1)
            files.append(basename(arg.strip('"')) if arg.startswith('"') else "<path in variable %s>" % arg)
        if re.search(r"(?i)\bADODB\.Connection\b|\bCreateObject\s*\(\s*\"ADODB", st):
            conns.append("ADODB connection")
        if re.search(r"(?i)\bQueryTables\.Add\b", st):
            conns.append("QueryTables.Add")
        if re.search(r"(?i)\bRefreshAll\b|\.Refresh(Table)?\b", st):
            notes.add("refreshes queries or pivots")
        if re.search(r"(?i)\b(SaveAs|ExportAsFixedFormat|SaveCopyAs)\b", st):
            notes.add("saves or exports a file")
        if re.search(r"(?i)\.Send\b|\bOutlook\.Application\b|CreateItem\(", st):
            notes.add("sends email")
        refs = sheets_in(st)
        if not refs:
            continue
        cmp_start = re.match(r"(?i)^(if|elseif|do|loop|while|select|case|for|debug\.print|msgbox)\b", st)
        dest = re.search(r"(?i)Destination\s*:=", st)
        if dest:
            for p, s in refs:
                (writes if p > dest.start() else reads)[s] += 1
            continue
        if re.search(r"(?i)\.(RefreshTable|Refresh|PivotCache\(\)\.Refresh|Calculate)\b", st):
            for _, s in refs:
                refreshes[s] += 1
            continue
        if re.search(r"(?i)\.(PasteSpecial|Paste|ClearContents|Clear|Delete|Insert|AutoFill|Sort|RemoveDuplicates|FillDown)\b", st):
            for _, s in refs:
                writes[s] += 1
            continue
        eq = None
        depth, q = 0, False
        for i, ch in enumerate(st):
            if ch == '"':
                q = not q
            elif not q and ch == "(":
                depth += 1
            elif not q and ch == ")":
                depth -= 1
            elif not q and depth == 0 and ch == "=" and st[i - 1:i] not in ("<", ">", ":") and st[i + 1:i + 2] != ">":
                eq = i
                break
        if eq is not None and not cmp_start:
            for p, s in refs:
                (writes if p < eq else reads)[s] += 1
        else:
            for _, s in refs:
                reads[s] += 1
    return {"name": name, "procedures": procs[:30], "reads": dict(reads), "writes": dict(writes), "refreshes": dict(refreshes),
            "files_opened": sorted(set(files)), "connections": sorted(set(conns)), "notes": sorted(notes)}


# ----------------------------------------------------------------------------------------------- the map
def build_map(path, map_id=None, title=None):
    path = Path(path)
    book = Book(path)
    pk = package_parts(path)
    wb_key = "workbook"
    nodes, edges = OrderedDict(), OrderedDict()
    warnings = []

    def node(key, ntype, title_, parent=wb_key, **data):
        if key not in nodes:
            nodes[key] = {"key": key, "parent": parent, "type": ntype, "title": title_[:120], "data": data}
        return nodes[key]

    def edge(src, dst, mech, **kw):
        if src == dst:
            return
        e = edges.setdefault((src, dst, mech), {"source": src, "target": dst, "mechanism": mech, "formula_count": 0,
                                                "cells": [], "example": None, "keys": [], "criteria": [],
                                                "returned": [], "aggregated": [], "notes": []})
        e["formula_count"] += kw.get("count", 0)
        if kw.get("cell"):
            e["cells"].append(kw["cell"])
        if kw.get("example") and not e["example"]:
            e["example"] = kw["example"]
        for k in ("keys", "criteria", "returned", "aggregated", "notes"):
            for v in kw.get(k) or []:
                if v not in e[k] and len(e[k]) < MAX_LIST:
                    e[k].append(v)
        return e

    node(wb_key, "process", title or path.name, parent=None, kind="workbook", tool="Excel",
         file_name=path.name, sheets=len(book.sheets), has_macros="yes" if pk["vba_bin"] else "no",
         has_power_query="yes" if pk["mashup"] else "no")
    sheet_key = {s: "sheet:" + s for s in book.sheets}
    sheet_facts = {}
    ext_key = {}

    def ext_workbook(idx):
        nm = book.ext_books.get(idx, idx if not str(idx).isdigit() else "external workbook %s" % idx)
        k = "ext:workbook:" + nm.lower()
        if k not in nodes:
            fmt = nm.rsplit(".", 1)[-1].lower() if "." in nm else ""
            node(k, "input", "External workbook: " + nm, parent=None, kind="external_source", placeholder="yes",
                 source_kind_hint="workbook link", file_name=nm, external_sheets=", ".join(book.ext_sheets.get(idx, [])[:MAX_LIST]),
                 **_placeholder_fields(fmt or "xlsx"))
        ext_key[idx] = k
        return k

    # sheets and formula flows
    for ws in book.wb.worksheets:
        f_cells = c_cells = 0
        funcs = Counter()
        dyn = Counter()
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if v is None:
                    continue
                f = None
                if isinstance(v, str) and v.startswith("="):
                    f = v
                elif hasattr(v, "text") and isinstance(getattr(v, "text", None), str):
                    f = v.text if v.text.startswith("=") else "=" + v.text
                if f is None:
                    c_cells += 1
                    continue
                f_cells += 1
                flows, flags = formula_flows(book, ws.title, f)
                for d in flags.get("dynamic", []):
                    dyn[d] += 1
                funcs.update(re.findall(r"\b([A-Z][A-Z0-9.]+)\(", f.upper()))
                per = OrderedDict()
                for fl in flows:
                    if fl["ext"]:
                        src = ext_workbook(fl["ext"])
                    elif fl["sheet"] in sheet_key:
                        src = sheet_key[fl["sheet"]]
                    else:
                        warnings.append("%s!%s refers to an unknown sheet %r" % (ws.title, c.coordinate, fl["sheet"]))
                        continue
                    per.setdefault((src, fl["mechanism"]), []).append(fl)
                for (src, mech), fls in per.items():
                    kw = {"count": 1, "cell": c.coordinate, "example": "%s!%s: %s" % (ws.title, c.coordinate, flags["example"])}
                    for fl in fls:
                        for k, kk in (("keys", "keys"), ("criteria", "criteria"), ("returned", "returned"), ("aggregated", "aggregated")):
                            if fl.get(k):
                                kw.setdefault(kk, [])
                                kw[kk] += [x for x in fl[k] if x not in kw[kk]]
                        if fl.get("approximate"):
                            kw.setdefault("notes", []).append("approximate match")
                    edge(src, sheet_key[ws.title], mech, **kw)
        hdr = book.headers.get(ws.title, (None, {}))
        sheet_facts[ws.title] = {"formula_cells": f_cells, "constant_cells": c_cells, "dynamic": dict(dyn),
                                 "functions": ", ".join(k for k, _ in funcs.most_common(8)), "header_row": hdr[0],
                                 "columns": ", ".join(list(hdr[1].values())[:30]), "state": ws.sheet_state,
                                 "tables": ", ".join(t.name for t in ws.tables.values()),
                                 "charts": len(getattr(ws, "_charts", []) or [])}
        if dyn:
            warnings.append("%s uses %s: the sheets those formulas read cannot be known from the file; ask" % (
                ws.title, " and ".join(sorted(dyn))))

    # pivots
    pivot_hosts = Counter()
    for pv in pk["pivots"]:
        pivot_hosts[pv["host"]] += 1
        src = None
        if pv["source_sheet"]:
            src = sheet_key.get(book.sheet_name(pv["source_sheet"]) or pv["source_sheet"])
        elif pv["source_name"]:
            up = pv["source_name"].upper()
            if up in book.tables:
                src = sheet_key.get(book.tables[up][0])
            elif up in book.names:
                src = sheet_key.get(book.sheet_name(book.names[up][0]) or "")
        if src is None and pv["connection_id"] and pv["connection_id"] in pk["connections"]:
            c = pk["connections"][pv["connection_id"]]
            src = ("pq:" + c["query"]) if c.get("query") else _conn_placeholder(node, c)
        if src is None:
            warnings.append("pivot %s on %s: source not found" % (pv["name"], pv["host"]))
            continue
        edge(src, sheet_key[pv["host"]], "pivot table", count=0,
             keys=[{"row_field": f} for f in pv["rows"]] + [{"column_field": f} for f in pv["cols"]] + [{"filter_field": f} for f in pv["pages"]],
             aggregated=pv["data"], notes=["pivot %s" % pv["name"]])

    # Power Query
    queries = {}
    if pk["mashup"]:
        qs, err = mashup_queries(pk["mashup"])
        if err:
            warnings.append(err)
        for qn, code in (qs or {}).items():
            queries[qn] = analyse_query(qn, code, list(qs))
    loads = defaultdict(list)
    for cid, c in pk["connections"].items():
        if c.get("query"):
            for qt in pk["query_tables"].get(cid, []):
                loads[c["query"]].append(qt)
            if c.get("model"):
                loads[c["query"]].append({"sheet": None, "table": None, "model": True})
    for qn, q in queries.items():
        lt = loads.get(qn, [])
        node("pq:" + qn, "process", qn + " (Power Query)", kind="power_query", tool="Power Query", query=qn,
             steps=q["steps"], group_by=", ".join(q["group_by"]),
             load_to=", ".join(("%s (table %s)" % (x["sheet"], x["table"]) if x.get("table") else x["sheet"]) if x.get("sheet") else "data model"
                               for x in lt) or "connection only")
        for x in lt:
            if x.get("sheet"):
                edge("pq:" + qn, sheet_key[x["sheet"]], "Power Query load", notes=["loads to table %s" % x["table"]] if x.get("table") else [])
        for s in q["sources"]:
            pk_key = "ext:pq:%s:%s" % (s["kind"].lower(), s["target"].lower())
            if pk_key not in nodes:
                node(pk_key, "input", "%s: %s" % (s["kind"], s["target"]), parent=None, kind="external_source", placeholder="yes",
                     source_kind_hint=s["kind"], connector=s["function"], **_placeholder_fields(s.get("format") or _fmt_for(s["kind"])))
            edge(pk_key, "pq:" + qn, "Power Query source", notes=["native SQL query in the connection"] if s.get("native_query") else [])
        for nm in q["current_workbook"]:
            up = nm.upper()
            sh = book.tables.get(up, (None,))[0] or (book.sheet_name(book.names[up][0]) if up in book.names else None)
            if sh:
                edge(sheet_key[sh], "pq:" + qn, "Power Query reads workbook table", notes=["table or range %s" % nm])
        merged = set()
        for mg in q["merges"]:
            keys = [{"left_key": a, "right_key": b} for a, b in zip(mg["left_keys"], mg["right_keys"])] or [{"keys": "not readable"}]
            for side in ("left", "right"):
                other = mg[side]
                if other and other != qn:
                    merged.add(other)
                    edge("pq:" + other, "pq:" + qn, "Power Query merge", keys=keys,
                         notes=["%s side of a %s join" % (side, mg["kind"])])
        for grp in q["appends"]:
            for other in grp:
                merged.add(other)
                edge("pq:" + other, "pq:" + qn, "Power Query append")
        for other in q["references"]:
            if other not in merged:
                edge("pq:" + other, "pq:" + qn, "Power Query reference")

    # other connections (ODBC / OLE DB / text / web) that land on a sheet
    for cid, c in pk["connections"].items():
        if c.get("mashup"):
            continue
        k = _conn_placeholder(node, c)
        for qt in pk["query_tables"].get(cid, []):
            edge(k, sheet_key[qt["sheet"]], "data connection", notes=["%s connection %s" % (c.get("command_type") or "", c["name"])])

    # VBA
    vba_status = None
    if pk["vba_bin"]:
        mods, vba_status = vba_modules(path, pk["vba_bin"])
        if vba_status and "failed" in vba_status:
            warnings.append("VBA: " + vba_status)
        codenames = {}
        for ws in book.wb.worksheets:
            cn = getattr(ws.sheet_properties, "codeName", None)
            if cn:
                codenames[cn] = ws.title
        for mname, code in mods:
            a = analyse_vba(mname, code, book.sheets, codenames)
            if not a:
                continue
            k = "vba:" + mname
            node(k, "process", mname + " (VBA)", kind="vba_module", tool="VBA", module=mname,
                 procedures=", ".join(a["procedures"]), notes_from_code="; ".join(a["notes"]), reader=vba_status,
                 manual="Partly")
            for s, n in a["reads"].items():
                if s in sheet_key:
                    edge(sheet_key[s], k, "VBA reads", notes=["%d statement(s)" % n])
            for s, n in a["writes"].items():
                if s in sheet_key:
                    edge(k, sheet_key[s], "VBA writes", notes=["%d statement(s)" % n])
            for s, n in a["refreshes"].items():
                if s in sheet_key:
                    edge(k, sheet_key[s], "VBA refreshes", notes=["pivot / query refresh"])
            for f in a["files_opened"]:
                fk = "ext:vba:" + f.lower()
                node(fk, "input", "Workbook opened by VBA: " + f, parent=None, kind="external_source", placeholder="yes",
                     source_kind_hint="file opened by a macro", file_name=f, **_placeholder_fields(_fmt_from_name(f)))
                edge(fk, k, "VBA opens workbook")
            for cn in a["connections"]:
                ck = "ext:vba-db:" + slug(mname)
                node(ck, "input", "Database read by VBA (%s)" % mname, parent=None, kind="external_source", placeholder="yes",
                     source_kind_hint="database via VBA (%s)" % cn, **_placeholder_fields("SQL"))
                edge(ck, k, "VBA database read")

    # sheet nodes: role guess and type
    upstream = defaultdict(set)
    downstream = defaultdict(set)
    mechs_in = defaultdict(Counter)
    for (s, t, m) in edges:
        upstream[t].add(s)
        downstream[s].add(t)
        mechs_in[t][m] += 1
    for sname in book.sheets:
        k = sheet_key[sname]
        f = sheet_facts[sname]
        ins = {x for x in upstream[k] if x.startswith("sheet:") or x.startswith("ext:workbook:")}
        loaded = {x for x in upstream[k] if x.startswith("pq:") or x.startswith("vba:") or x.startswith("ext:")}
        outs = downstream[k]
        if f["formula_cells"] == 0 and f["constant_cells"] == 0 and not pivot_hosts.get(sname):
            role = "empty"
        elif pivot_hosts.get(sname) and f["formula_cells"] <= f["constant_cells"]:
            role = "pivot"
        elif not ins:
            role = "input"
        elif not outs:
            role = "report"
        elif sum(v for m, v in mechs_in[k].items() if m in LOOKUPS) >= max(1, sum(mechs_in[k].values()) // 2):
            role = "mapping"
        else:
            role = "calc"
        if role == "input" and outs and all(m in LOOKUPS for (s, t, m) in edges if s == k):
            sub = "lookup table"
        else:
            sub = None
        ntype = {"input": "input", "empty": "process", "mapping": "process", "calc": "process", "report": "output", "pivot": "output"}[role]
        data = {"kind": "sheet", "role": role, "sheet": sname, "state": f["state"], "formula_cells": f["formula_cells"],
                "constant_cells": f["constant_cells"], "functions": f["functions"], "columns": f["columns"],
                "header_row": f["header_row"], "tables": f["tables"]}
        if sub:
            data["input_kind"] = sub
        if loaded and role == "input":
            data["loaded_by"] = ", ".join(sorted(nodes[x]["title"] if x in nodes else x for x in loaded))
        if f["dynamic"]:
            data["dynamic_references"] = ", ".join("%s x%d" % kv for kv in sorted(f["dynamic"].items()))
        if ntype == "input":
            data.update({"format": "Excel sheet", "file_path": path.name, "sheet": sname})
        if ntype == "process":
            data["tool"] = "Excel"
        if ntype == "output":
            data["format"] = "Excel sheet"
        nodes[k] = {"key": k, "parent": wb_key, "type": ntype, "title": sname, "data": {kk: v for kk, v in data.items() if v not in (None, "")}}
        if role == "input" and not loaded and not ins:
            pk_key = "ext:sheet:" + sname.lower()
            node(pk_key, "input", "Source of %s" % sname, parent=None, kind="external_source", placeholder="yes",
                 source_kind_hint="unknown: typed, pasted or exported into the sheet", feeds_sheet=sname,
                 **_placeholder_fields(""))
            edge(pk_key, k, "supplies data")
    # keep node order: workbook, sheets, queries, modules, then placeholders
    order = [wb_key] + [sheet_key[s] for s in book.sheets] + [k for k in nodes if k.startswith("pq:")] + \
            [k for k in nodes if k.startswith("vba:")] + [k for k in nodes if k.startswith("ext:")]
    nodes = OrderedDict((k, nodes[k]) for k in order if k in nodes)
    # every placeholder also feeds the workbook node (the top-level view)
    for k, n in nodes.items():
        if n["parent"] is None and k != wb_key:
            feeds = sorted({nodes[t]["title"] for (s, t, m) in edges if s == k and t in nodes})
            edge(k, wb_key, "external source", notes=["feeds " + ", ".join(feeds)] if feeds else [])
    # Flow keeps one edge per pair of nodes: the mechanisms between the same two nodes travel together in data.flows
    pairs = OrderedDict()
    for (s, t, m), e in edges.items():
        if s not in nodes or t not in nodes:
            warnings.append("edge %s -> %s (%s) dropped: unknown node" % (s, t, m))
            continue
        pairs.setdefault((s, t), []).append(e)
    out_edges = []
    for (s, t), es in pairs.items():
        flows = [edge_data(e) for e in es]
        data = {"mechanism": " + ".join(f["mechanism"] for f in flows),
                "formula_count": sum(f.get("formula_count", 0) for f in flows), "flows": flows}
        if not data["formula_count"]:
            data.pop("formula_count")
        out_edges.append({"source": s, "target": t, "label": " + ".join(edge_label(e) for e in es)[:80], "data": data})
    layout(nodes, out_edges, wb_key)
    return {"format": FORMAT, "version": 1, "map_id": map_id or default_map_id(path.stem),
            "workbook": {"file": path.name, "sheets": len(book.sheets), "vba_reader": vba_status,
                         "power_query": bool(pk["mashup"]), "queries": len(queries), "pivots": len(pk["pivots"]),
                         "external_links": len(book.ext_books), "connections": len(pk["connections"])},
            "rule": "Structure only: sheet, header, query and module names, formula shapes and keys. No cell values, no figures.",
            "nodes": list(nodes.values()), "edges": out_edges, "warnings": warnings}


def _fmt_for(kind):
    return {"SQL Server": "SQL", "Oracle": "SQL", "PostgreSQL": "SQL", "MySQL": "SQL", "Teradata": "SQL", "Snowflake": "SQL",
            "Google BigQuery": "SQL", "Databricks": "SQL", "ODBC": "SQL", "OLE DB": "SQL", "Analysis Services": "cube",
            "SharePoint": "files on SharePoint", "SharePoint list": "SharePoint list", "Folder": "folder of files",
            "Web": "web", "OData": "OData feed", "Salesforce": "Salesforce"}.get(kind, "")


def _fmt_from_name(f):
    return f.rsplit(".", 1)[-1].lower() if "." in f else ""


def _placeholder_fields(fmt):
    d = {k: "" for k in FIELDS_TO_FILL}
    d["format"] = fmt or ""
    d["notes"] = ("Placeholder from the workbook map: fill source_system (system), owner, how_obtained (extract), "
                  "refresh (frequency) and format from the process documentation or the owner.")
    return d


def _conn_placeholder(node, c):
    k = "ext:conn:" + slug(c["name"])
    safe = c.get("safe") or {}
    target = c.get("file") or c.get("url") or "/".join(x for x in (safe.get("server") or safe.get("dsn"), safe.get("database")) if x)
    kind = {"1": "ODBC", "2": "DAO", "4": "Web query", "5": "OLE DB", "6": "Text file", "7": "ADO", "8": "DSP"}.get(c.get("type") or "", "connection")
    node(k, "input", "%s connection: %s" % (kind, c["name"]) + (" (%s)" % target if target else ""), parent=None,
         kind="external_source", placeholder="yes", source_kind_hint=kind, connection=c["name"],
         server=safe.get("server") or safe.get("dsn") or "", database=safe.get("database") or "",
         table_name=", ".join(c.get("tables") or []), **_placeholder_fields("SQL" if kind in ("ODBC", "OLE DB", "ADO", "DAO") else _fmt_from_name(target or "")))
    return k


def edge_label(e):
    m = e["mechanism"]
    keys = [k.get("lookup_value") or k.get("left_key") or k.get("row_field") or k.get("pivot_field") for k in e["keys"]]
    keys = [k for k in keys if k]
    if m in LOOKUPS and e["keys"]:
        lab = "%s on %s" % (m, ", ".join(dict.fromkeys(k.get("match_on", "?") for k in e["keys"])))
    elif e["criteria"]:
        lab = "%s by %s" % (m, ", ".join(dict.fromkeys(c["criteria_column"] for c in e["criteria"])))
    elif m in ("pivot table", "Power Query merge") and keys:
        lab = "%s on %s" % ("pivot by" if m == "pivot table" else "merge", ", ".join(dict.fromkeys(keys)))
        lab = lab.replace("pivot by on", "pivot by")
    elif m == "reference":
        lab = "reference"
    else:
        lab = m
    if e["formula_count"] > 1:
        lab += " (%d)" % e["formula_count"]
    return lab[:80]


def edge_data(e):
    d = {"mechanism": e["mechanism"]}
    if e["formula_count"]:
        d["formula_count"] = e["formula_count"]
        d["cells"] = cell_span(e["cells"])
    if e["example"]:
        d["example"] = e["example"]
    if e["keys"]:
        d["keys"] = e["keys"]
    if e["criteria"]:
        d["criteria"] = e["criteria"]
    if e["returned"]:
        d["returned_columns"] = e["returned"]
    if e["aggregated"]:
        d["aggregated_columns"] = e["aggregated"]
    if e["notes"]:
        d["notes"] = e["notes"]
    return d


def cell_span(cells):
    if not cells:
        return ""
    if len(cells) == 1:
        return cells[0]
    from openpyxl.utils.cell import coordinate_from_string
    cs = [coordinate_from_string(c) for c in cells]
    cols = sorted({c for c, _ in cs}, key=lambda x: (len(x), x))
    rows = [r for _, r in cs]
    return "%s%d:%s%d (%d cells)" % (cols[0], min(rows), cols[-1], max(rows), len(cells))


def layout(nodes, edges, wb_key):
    "Left-to-right layers inside the workbook; placeholders in a column on the left (also the top-level layout)."
    kids = [k for k, n in nodes.items() if n["parent"] == wb_key]
    preds = defaultdict(set)
    for e in edges:
        if e["source"] in kids and e["target"] in kids:
            preds[e["target"]].add(e["source"])
    layer = {}

    def depth(k, seen=()):
        if k in layer:
            return layer[k]
        if k in seen:
            return 0
        layer[k] = 0 if not preds[k] else 1 + max(depth(p, seen + (k,)) for p in preds[k])
        return layer[k]
    for k in kids:
        depth(k)
    cols = defaultdict(list)
    for k in kids:
        cols[layer[k]].append(k)
    X0, DX, DY = 400, 300, 150
    for L, ks in cols.items():
        for i, k in enumerate(ks):
            nodes[k]["x"], nodes[k]["y"] = X0 + L * DX, i * DY
    ext = [k for k, n in nodes.items() if n["parent"] is None and k != wb_key]
    first_target = {}
    for e in edges:
        if e["source"] in ext and e["target"] in nodes and e["target"] != wb_key and "y" in nodes[e["target"]]:
            first_target.setdefault(e["source"], nodes[e["target"]]["y"])
    ext.sort(key=lambda k: (first_target.get(k, 10 ** 6), k))
    for i, k in enumerate(ext):
        nodes[k]["x"], nodes[k]["y"] = 0, i * DY
    nodes[wb_key]["x"], nodes[wb_key]["y"] = X0, max(0, (len(ext) - 1) * DY // 2)


# ----------------------------------------------------------------------------------------------- output
def to_markdown(m):
    L = ["# Workbook map: %s" % m["workbook"]["file"], "",
         "map_id `%s`. %s" % (m["map_id"], m["rule"]), "",
         "Top level: the workbook node, fed by %d external-source placeholder(s). Inside it: %d sheet(s), %d Power Query "
         "quer(ies), %d VBA module(s)." % (sum(1 for n in m["nodes"] if n["parent"] is None and n["key"] != "workbook"),
                                         sum(1 for n in m["nodes"] if n["data"].get("kind") == "sheet"),
                                         sum(1 for n in m["nodes"] if n["data"].get("kind") == "power_query"),
                                         sum(1 for n in m["nodes"] if n["data"].get("kind") == "vba_module")), "",
         "## Sub-nodes (inside the workbook)", "", "| Node | Kind | Role | Flow type | Notes |", "|---|---|---|---|---|"]
    for n in m["nodes"]:
        if n["parent"] != "workbook":
            continue
        d = n["data"]
        extra = d.get("loaded_by") or d.get("load_to") or d.get("procedures") or d.get("input_kind") or ""
        if d.get("dynamic_references"):
            extra = (extra + "; " if extra else "") + "dynamic refs: " + d["dynamic_references"]
        L.append("| %s | %s | %s | %s | %s |" % (n["title"], d.get("kind"), d.get("role", ""), n["type"], extra))
    L += ["", "## External inputs (placeholders to fill from documentation)", "",
          "| Placeholder | Hint | Feeds | Fields to fill |", "|---|---|---|---|"]
    titles = {n["key"]: n["title"] for n in m["nodes"]}
    for n in m["nodes"]:
        if n["parent"] is None and n["key"] != "workbook":
            feeds = sorted({titles[e["target"]] for e in m["edges"] if e["source"] == n["key"] and e["target"] != "workbook"})
            L.append("| %s | %s | %s | %s |" % (n["title"], n["data"].get("source_kind_hint", ""), ", ".join(feeds),
                                                 ", ".join(k for k in FIELDS_TO_FILL if not n["data"].get(k))))
    L += ["", "## Data flows (edges)", "", "| From | To | Mechanism | Formulas | Keys / criteria | Returned / aggregated |",
          "|---|---|---|---|---|---|"]
    ex = []
    for e in m["edges"]:
        if e["target"] == "workbook":
            continue
        for d in e["data"]["flows"]:
            keys = "; ".join(" = ".join("%s" % v for v in k.values()) for k in d.get("keys", []))
            crit = "; ".join("%s = %s" % (c["criteria_column"], c["matched_to"]) for c in d.get("criteria", []))
            ret = ", ".join(d.get("returned_columns", []) + d.get("aggregated_columns", []))
            L.append("| %s | %s | %s | %s | %s | %s |" % (titles[e["source"]], titles[e["target"]], d["mechanism"],
                                                          d.get("formula_count", ""), "; ".join(x for x in (keys, crit) if x),
                                                          ret))
            if d.get("example"):
                ex.append("- %s -> %s (%s): `%s`" % (titles[e["source"]], titles[e["target"]], d["mechanism"], d["example"].replace("|", "\\|")))
    if ex:
        L += ["", "## Example formulas (numbers redacted)", ""] + ex
    L += ["", "## Warnings", ""] + (["- " + w for w in m["warnings"]] or ["- none"])
    L += ["", "Apply with the Flow MCP tool `apply_workbook_map` (dry_run first). Roles are hypotheses from structure: confirm "
          "them with the process owner."]
    return "\n".join(L) + "\n"


def write(out, m):
    """Write workbook_map.{json,md}. Under the data root only validation/ may be written (check_common.guard_write); outside
    a client repo (no check_common) the folder is the caller's choice, as for profile_workbook.py."""
    files = {"workbook_map.json": json.dumps(m, indent=2, ensure_ascii=False), "workbook_map.md": to_markdown(m)}
    try:
        import check_common as cc
        cfg, root = cc.load_cfg(__file__)
    except (ImportError, SystemExit):
        cc = cfg = root = None
    if cc:
        cc.safe_mkdir(out, cfg, root)
        for name, text in files.items():
            cc.safe_write_text(out / name, text, cfg, root)
        return
    out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf8")


def selftest():
    "Parser checks that need no workbook (run: python tools/map_workbook.py --selftest)."
    assert default_map_id("Sales Commission 202611") == "sales-commission"
    assert default_map_id("Claims Recon Oct 2026") == "claims-recon"
    assert redact_digits("Calc!D2 >= 100.5") == "Calc!D# >= #"
    assert safe_text("2026") is None and safe_text(" Product  Code ") == "Product Code"
    assert safe_connection("Provider=SQLOLEDB;Data Source=srv01;Initial Catalog=fin;User ID=a;Password=b") == \
        {"provider": "SQLOLEDB", "server": "srv01", "database": "fin"}
    assert safe_url("https://x.sharepoint.com/sites/f/a.xlsx?sig=abc&se=1") == "https://x.sharepoint.com/sites/f/a.xlsx"
    qs = split_section('section Section1;\r\nshared Sales = let Source = Csv.Document(File.Contents("C:\\\\d\\\\sales.csv")) in Source;\r\n'
                       'shared #"Product Map" = let S = Sql.Database("srv", "mart", [Query="select * from t where x = 5"]) in S;\r\n'
                       'shared Joined = let M = Table.NestedJoin(Sales, {"Code"}, #"Product Map", {"ProductCode"}, "PM", JoinKind.LeftOuter), '
                       'G = Table.Group(M, {"Region"}, {{"Total", each List.Sum([Amount]), type number}}) in G;')
    assert list(qs) == ["Sales", "Product Map", "Joined"], list(qs)
    j = analyse_query("Joined", qs["Joined"], list(qs))
    assert j["merges"][0]["right"] == "Product Map" and j["merges"][0]["left_keys"] == ["Code"], j
    assert j["group_by"] == ["Region"], j
    p = analyse_query("Product Map", qs["Product Map"], list(qs))
    assert p["sources"][0]["kind"] == "SQL Server" and p["sources"][0]["target"] == "srv/mart" and p["sources"][0]["native_query"]
    s = analyse_query("Sales", qs["Sales"], list(qs))
    assert s["sources"][0]["target"] == "sales.csv" and s["sources"][0]["format"] == "csv", s
    v = analyse_vba("Module1", 'Sub Go()\n  Dim ws As Worksheet\n  Set ws = Worksheets("Report")\n'
                    '  ws.Range("A1").Value = Sheets("Calc").Range("B2").Value\n'
                    '  With Sheets("Input")\n    .Range("A2:C9").ClearContents\n  End With\n'
                    '  Workbooks.Open "C:\\data\\extract.xlsx"\nEnd Sub\n', ["Report", "Calc", "Input"], {})
    assert v["writes"] == {"Report": 1, "Input": 1} and v["reads"] == {"Calc": 1} and v["files_opened"] == ["extract.xlsx"], v
    assert basename("file:///C:/Plans/Budget%202026.xlsx") == "Budget 2026.xlsx"
    assert ovba_decompress(b"\x01" + struct.pack("<H", 0xB000 | (2 + 9 - 3)) + b"\x00abcdefgh") == b"abcdefgh"
    print("map_workbook selftest: ok")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook", nargs="?")
    ap.add_argument("--out", help="output folder (default: <data_root>/<process>/<period>/validation)")
    ap.add_argument("--period", help="YYYYMM for the default output folder (see profile_workbook.py)")
    ap.add_argument("--map-id", help="stable id of this workbook in Flow (default: file name without its period)")
    ap.add_argument("--title", help="title of the workbook node (default: the file name)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        selftest()
        return
    if not a.workbook:
        ap.error("workbook is required")
    wb = Path(a.workbook)
    if not wb.is_file():
        sys.exit("Workbook not found: %s" % wb)
    import profile_workbook as pw
    out = Path(a.out) if a.out else pw.default_out(wb, a.period)
    m = build_map(wb, a.map_id, a.title)
    write(out, m)
    kinds = Counter(n["data"].get("kind") for n in m["nodes"])
    print("Mapped %s: %d sheet(s), %d Power Query, %d VBA module(s), %d external placeholder(s), %d edge(s). Written to %s" % (
        wb.name, kinds["sheet"], kinds["power_query"], kinds["vba_module"], kinds["external_source"], len(m["edges"]), out))
    for w in m["warnings"]:
        print("  warning: " + w)


if __name__ == "__main__":
    main()
