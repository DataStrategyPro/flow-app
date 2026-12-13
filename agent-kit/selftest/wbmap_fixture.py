"""Synthetic workbook for the map_workbook self-tests: three input sheets, a mapping sheet (VLOOKUP, INDEX/MATCH, XLOOKUP,
a structured table reference, a named range, an INDIRECT), a report (SUMIFS / COUNTIFS), a pivot table on the mapping
sheet, a VBA module, two Power Queries (a CSV source merged with a SQL Server table on a key, loaded to a sheet), an ODBC
connection landing on a sheet, and an external workbook link. Generic names and made-up values only.

The parts openpyxl cannot write (pivot, Power Query package, connections, query tables, external link, vbaProject.bin)
are added to the zip afterwards; vbaProject.bin is built here (compound file + MS-OVBA container) so no Office is needed.
"""
import base64
import io
import re
import struct
import zipfile

import openpyxl
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table, TableStyleInfo

VBA_CODE = '''Attribute VB_Name = "Module1"
Option Explicit

' Rebuilds the report header and stamps the run
Public Sub RefreshReport()
    Dim ws As Worksheet
    Set ws = Worksheets("Report")
    ws.Range("A1").Value = Sheets("Mapping").Range("A1").Value   ' reads Mapping, writes Report
    With Sheets("Pivot")
        .PivotTables(1).RefreshTable
    End With
    Workbooks.Open Filename:="\\\\server\\share\\Budget extract.xlsx"
    ThisWorkbook.RefreshAll
End Sub
'''

M_CODE = '''section Section1;

shared SalesCsv = let
    Source = Csv.Document(File.Contents("C:\\\\Exports\\\\sales_export.csv"), [Delimiter=",", Encoding=65001]),
    Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars=true])
in
    Promoted;

shared #"Product Master" = let
    Source = Sql.Database("sqlprod01", "finance_mart"),
    Products = Source{[Schema="dbo", Item="dim_product"]}[Data]
in
    Products;

shared SalesPQ = let
    Merged = Table.NestedJoin(SalesCsv, {"ProductCode"}, #"Product Master", {"product_code"}, "PM", JoinKind.LeftOuter),
    Expanded = Table.ExpandTableColumn(Merged, "PM", {"category"}, {"Category"}),
    Grouped = Table.Group(Expanded, {"Region", "Category"}, {{"Amount", each List.Sum([Amount]), type number}})
in
    Grouped;
'''


def build(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Invoice", "Region Code", "Product Code", "Amount"])
    for i in range(1, 7):
        ws.append(["INV-%03d" % i, ["N", "S"][i % 2], "P%d" % (i % 3 + 1), 100 * i])
    pr = wb.create_sheet("Products")
    pr.append(["Product Code", "Category", "Rate"])
    for i in range(1, 4):
        pr.append(["P%d" % i, ["Hardware", "Software", "Services"][i - 1], 0.05 * i])
    pr.add_table(Table(displayName="tblProducts", ref="A1:C4", tableStyleInfo=TableStyleInfo(name="TableStyleMedium2")))
    rg = wb.create_sheet("Regions")
    rg.append(["Region Code", "Region Name"])
    rg.append(["N", "North"])
    rg.append(["S", "South"])
    wb.defined_names["RegionList"] = DefinedName("RegionList", attr_text="Regions!$A$2:$B$3")
    mp = wb.create_sheet("Mapping")
    mp.append(["Invoice", "Product Code", "Category", "Region", "Amount", "Rate", "Budget", "Dynamic"])
    for r in range(2, 8):
        mp.append(["=Sales!A%d" % r, "=Sales!C%d" % r,
                   "=VLOOKUP(B%d,Products!$A$2:$C$4,2,FALSE)" % r,
                   "=INDEX(Regions!$B$2:$B$3,MATCH(Sales!B%d,Regions!$A$2:$A$3,0))" % r,
                   "=Sales!D%d*1.15" % r,
                   "=XLOOKUP(B%d,tblProducts[Product Code],tblProducts[Rate])" % r,
                   "=[1]Budget!$B$2",
                   '=INDIRECT("Sales!D"&ROW())'])
    rp = wb.create_sheet("Report")
    rp.append(["Category", "Amount", "Count"])
    for i, c in enumerate(["Hardware", "Software", "Services"], 2):
        rp.append([c, "=SUMIFS(Mapping!$E$2:$E$7,Mapping!$C$2:$C$7,A%d,Mapping!$D$2:$D$7,\"North\")" % i,
                   "=COUNTIFS(Mapping!$C$2:$C$7,A%d)" % i])
    rp.append(["Total", "=SUM(B2:B4)", None])
    pv = wb.create_sheet("Pivot")
    pv["A1"] = "Pivot of Mapping"
    ld = wb.create_sheet("PQ_Load")
    ld.append(["Region", "Category", "Amount"])
    ld.append(["North", "Hardware", 1])
    ld.add_table(Table(displayName="SalesPQ", ref="A1:C2", tableStyleInfo=TableStyleInfo(name="TableStyleLight1")))
    od = wb.create_sheet("GL_Extract")
    od.append(["Account", "Balance"])
    od.append(["4000", 1])
    od.add_table(Table(displayName="GLQuery", ref="A1:B2"))
    buf = io.BytesIO()
    wb.save(buf)
    inject(buf.getvalue(), path)
    return path


def _sheet_part(files, name):
    wbx = files["xl/workbook.xml"].decode()
    rels = files["xl/_rels/workbook.xml.rels"].decode()
    rid = re.search(r'<sheet[^>]*name="%s"[^>]*r:id="([^"]+)"' % re.escape(name), wbx).group(1)
    tgt = re.search(r'<Relationship[^>]*Id="%s"[^>]*Target="([^"]+)"' % rid, rels) or \
        re.search(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="%s"' % rid, rels)
    t = tgt.group(1).lstrip("/")
    return t if t.startswith("xl/") else "xl/" + t


def _add_rel(files, rels_part, rid, rtype, target, external=False):
    x = files.get(rels_part, b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>').decode()
    x = x.replace("</Relationships>", '<Relationship Id="%s" Type="%s" Target="%s"%s/></Relationships>' % (
        rid, rtype, target, ' TargetMode="External"' if external else ""))
    files[rels_part] = x.encode()


def _ct(files, part, ctype):
    x = files["[Content_Types].xml"].decode()
    x = x.replace("</Types>", '<Override PartName="/%s" ContentType="%s"/></Types>' % (part, ctype))
    files["[Content_Types].xml"] = x.encode()


def _table_part(files, display):
    for n, b in files.items():
        if n.startswith("xl/tables/table") and n.endswith(".xml") and ('displayName="%s"' % display) in b.decode():
            return n
    raise KeyError(display)


R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def inject(data, path):
    zin = zipfile.ZipFile(io.BytesIO(data))
    files = {n: zin.read(n) for n in zin.namelist()}
    wbx = files["xl/workbook.xml"].decode()
    # --- external link [1] -> Budget 2026.xlsx
    files["xl/externalLinks/externalLink1.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="%s"><externalBook r:id="rId1"><sheetNames><sheetName val="Budget"/></sheetNames></externalBook></externalLink>' % R).encode()
    _add_rel(files, "xl/externalLinks/_rels/externalLink1.xml.rels", "rId1", R + "/externalLinkPath", "file:///C:/Plans/Budget%202026.xlsx", True)
    _add_rel(files, "xl/_rels/workbook.xml.rels", "rIdExt1", R + "/externalLink", "externalLinks/externalLink1.xml")
    _ct(files, "xl/externalLinks/externalLink1.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml")
    # --- pivot cache on Mapping!A1:E7 and a pivot table on the Pivot sheet
    files["xl/pivotCache/pivotCacheDefinition1.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<pivotCacheDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="%s" refreshOnLoad="1" recordCount="0"><cacheSource type="worksheet"><worksheetSource ref="A1:E7" sheet="Mapping"/></cacheSource>'
        '<cacheFields count="5"><cacheField name="Invoice" numFmtId="0"><sharedItems/></cacheField>'
        '<cacheField name="Product Code" numFmtId="0"><sharedItems/></cacheField><cacheField name="Category" numFmtId="0"><sharedItems/></cacheField>'
        '<cacheField name="Region" numFmtId="0"><sharedItems/></cacheField><cacheField name="Amount" numFmtId="0"><sharedItems/></cacheField>'
        '</cacheFields></pivotCacheDefinition>' % R).encode()
    files["xl/pivotTables/pivotTable1.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<pivotTableDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'name="PivotByRegion" cacheId="1" dataCaption="Values" applyNumberFormats="0" applyBorderFormats="0" applyFontFormats="0" '
        'applyPatternFormats="0" applyAlignmentFormats="0" applyWidthHeightFormats="1" updatedVersion="6" minRefreshableVersion="3" '
        'createdVersion="6" indent="0" outline="1" outlineData="1"><location ref="A3:C6" firstHeaderRow="1" firstDataRow="1" firstDataCol="1"/>'
        '<pivotFields count="5"><pivotField showAll="0"/><pivotField showAll="0"/><pivotField axis="axisCol" showAll="0"/>'
        '<pivotField axis="axisRow" showAll="0"/><pivotField dataField="1" showAll="0"/></pivotFields>'
        '<rowFields count="1"><field x="3"/></rowFields><colFields count="1"><field x="2"/></colFields>'
        '<dataFields count="1"><dataField name="Sum of Amount" fld="4" baseField="0" baseItem="0"/></dataFields></pivotTableDefinition>').encode()
    _add_rel(files, "xl/pivotTables/_rels/pivotTable1.xml.rels", "rId1", R + "/pivotCacheDefinition", "../pivotCache/pivotCacheDefinition1.xml")
    _add_rel(files, "xl/_rels/workbook.xml.rels", "rIdPc1", R + "/pivotCacheDefinition", "pivotCache/pivotCacheDefinition1.xml")
    pv_part = _sheet_part(files, "Pivot")
    _add_rel(files, pv_part.replace("worksheets/", "worksheets/_rels/") + ".rels", "rIdPt1", R + "/pivotTable", "../pivotTables/pivotTable1.xml")
    _ct(files, "xl/pivotCache/pivotCacheDefinition1.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.pivotCacheDefinition+xml")
    _ct(files, "xl/pivotTables/pivotTable1.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.pivotTable+xml")
    # workbook.xml: externalReferences and pivotCaches go after definedNames / calcPr per the schema order
    extra = '<externalReferences><externalReference r:id="rIdExt1"/></externalReferences>'
    if "<definedNames>" in wbx:
        wbx = wbx.replace("<definedNames>", extra + "<definedNames>")
    else:
        wbx = wbx.replace("<calcPr", extra + "<calcPr")
    wbx = wbx.replace("</workbook>", '<pivotCaches><pivotCache cacheId="1" r:id="rIdPc1"/></pivotCaches></workbook>')
    if 'xmlns:r=' not in wbx.split(">", 2)[1] + wbx.split(">", 2)[0]:
        wbx = wbx.replace("<workbook ", '<workbook xmlns:r="%s" ' % R, 1)
    files["xl/workbook.xml"] = wbx.encode()
    # --- connections: Power Query (SalesPQ -> table SalesPQ on PQ_Load; Product Master and SalesCsv connection-only)
    #     and an ODBC query landing in table GLQuery on GL_Extract
    files["xl/connections.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<connections xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<connection id="1" keepAlive="1" name="Query - SalesPQ" type="5" refreshedVersion="8" background="1" saveData="1">'
        '<dbPr connection="Provider=Microsoft.Mashup.OleDb.1;Data Source=$Workbook$;Location=SalesPQ;Extended Properties=&quot;&quot;" command="SELECT * FROM [SalesPQ]"/></connection>'
        '<connection id="2" keepAlive="1" name="Query - SalesCsv" type="5" refreshedVersion="8" background="1">'
        '<dbPr connection="Provider=Microsoft.Mashup.OleDb.1;Data Source=$Workbook$;Location=SalesCsv;Extended Properties=&quot;&quot;" command="SELECT * FROM [SalesCsv]"/></connection>'
        '<connection id="3" name="GL balances" type="1" refreshedVersion="8" background="1" saveData="1">'
        '<dbPr connection="DSN=FinanceDW;UID=reporting;PWD=not-a-real-secret;DATABASE=gl_mart;" command="SELECT account, balance FROM gl.balances b JOIN gl.accounts a ON a.id = b.account_id" commandType="2"/></connection>'
        '</connections>').encode()
    _add_rel(files, "xl/_rels/workbook.xml.rels", "rIdConn", R + "/connections", "connections.xml")
    _ct(files, "xl/connections.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.connections+xml")
    for n, (tbl, cid) in enumerate((("SalesPQ", 1), ("GLQuery", 3)), 1):
        part = _table_part(files, tbl)
        tx = files[part].decode().replace("<table ", '<table tableType="queryTable" ', 1)
        files[part] = tx.encode()
        q = "xl/queryTables/queryTable%d.xml" % n
        files[q] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<queryTable xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'name="%s" connectionId="%d" autoFormatId="16" applyNumberFormats="0" applyBorderFormats="0" applyFontFormats="0" '
                    'applyPatternFormats="0" applyAlignmentFormats="0" applyWidthHeightFormats="0"/>' % (tbl, cid)).encode()
        _add_rel(files, part.replace("tables/", "tables/_rels/") + ".rels", "rId1", R + "/queryTable", "../queryTables/queryTable%d.xml" % n)
        _ct(files, q, "application/vnd.openxmlformats-officedocument.spreadsheetml.queryTable+xml")
    # --- Power Query package (DataMashup in customXml/item1.xml)
    pkg = io.BytesIO()
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="text/xml" /><Default Extension="m" ContentType="application/x-ms-m" /></Types>')
        z.writestr("Config/Package.xml", '<?xml version="1.0" encoding="utf-8"?><Package xmlns:xsd="http://www.w3.org/2001/XMLSchema"><Version>2.0</Version><MinVersion>2.0</MinVersion><Culture>en-NZ</Culture></Package>')
        z.writestr("Formulas/Section1.m", M_CODE)
    p = pkg.getvalue()
    blob = struct.pack("<i", 0) + struct.pack("<i", len(p)) + p + struct.pack("<i", 0) + struct.pack("<i", 0) + struct.pack("<i", 0)
    files["customXml/item1.xml"] = ('\ufeff<?xml version="1.0" encoding="utf-16"?><DataMashup xmlns="http://schemas.microsoft.com/DataMashup">%s</DataMashup>'
                                    % base64.b64encode(blob).decode()).encode("utf-16-le")
    files["customXml/itemProps1.xml"] = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n<ds:datastoreItem ds:itemID="{00000000-0000-0000-0000-000000000001}" '
                                         'xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml"><ds:schemaRefs/></ds:datastoreItem>').encode()
    _add_rel(files, "customXml/_rels/item1.xml.rels", "rId1", R + "/customXmlProps", "itemProps1.xml")
    _add_rel(files, "xl/_rels/workbook.xml.rels", "rIdCx1", R + "/customXml", "../customXml/item1.xml")
    _ct(files, "customXml/itemProps1.xml", "application/vnd.openxmlformats-officedocument.customXmlProperties+xml")
    # --- VBA project
    files["xl/vbaProject.bin"] = vba_project_bin({"Module1": VBA_CODE})
    _add_rel(files, "xl/_rels/workbook.xml.rels", "rIdVba", "http://schemas.microsoft.com/office/2006/relationships/vbaProject", "vbaProject.bin")
    ct = files["[Content_Types].xml"].decode()
    ct = ct.replace("</Types>", '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
    ct = ct.replace("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml", "application/vnd.ms-excel.sheet.macroEnabled.main+xml")
    files["[Content_Types].xml"] = ct.encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in files.items():
            z.writestr(n, b)


# ---------------------------------------------------------------------------------------------- vbaProject.bin
def ovba_compress(raw):
    "MS-OVBA CompressedContainer using uncompressed 4096-byte chunks and one literal-only last chunk."
    out = bytearray(b"\x01")
    full, rest = divmod(len(raw), 4096)
    for i in range(full):
        out += struct.pack("<H", 0x3000 | 0x0FFF) + raw[i * 4096:(i + 1) * 4096]
    tail = raw[full * 4096:]
    if tail:
        body = bytearray()
        for i in range(0, len(tail), 8):
            body.append(0)
            body += tail[i:i + 8]
        assert len(body) + 2 <= 4098, "last chunk too long for a literal-only chunk"
        out += struct.pack("<H", 0xB000 | (len(body) + 2 - 3)) + body
    return bytes(out)


def _rec(rid, data):
    return struct.pack("<HI", rid, len(data)) + data


def dir_stream(modules):
    d = bytearray()
    d += _rec(0x0001, struct.pack("<I", 1))                # SYSKIND win32
    d += _rec(0x0002, struct.pack("<I", 0x409))            # LCID
    d += _rec(0x0014, struct.pack("<I", 0x409))            # LCIDINVOKE
    d += _rec(0x0003, struct.pack("<H", 1252))             # CODEPAGE
    d += _rec(0x0004, b"VBAProject")                       # NAME
    d += _rec(0x0005, b"") + _rec(0x0040, b"")             # DOCSTRING
    d += _rec(0x0006, b"") + _rec(0x003D, b"")             # HELPFILEPATH
    d += _rec(0x0007, struct.pack("<I", 0))                # HELPCONTEXT
    d += _rec(0x0008, struct.pack("<I", 0))                # LIBFLAGS
    d += struct.pack("<HI", 0x0009, 4) + struct.pack("<IH", 1, 0)   # VERSION (size says 4, 6 bytes follow)
    d += _rec(0x000C, b"") + _rec(0x003C, b"")             # CONSTANTS
    d += _rec(0x000F, struct.pack("<H", len(modules)))     # PROJECTMODULES count
    d += _rec(0x0013, struct.pack("<H", 0xFFFF))           # PROJECTCOOKIE
    for name in modules:
        b, u = name.encode("cp1252"), name.encode("utf-16-le")
        d += _rec(0x0019, b) + _rec(0x0047, u)
        d += _rec(0x001A, b) + _rec(0x0032, u)
        d += _rec(0x001C, b"") + _rec(0x0048, b"")
        d += _rec(0x0031, struct.pack("<I", 0))            # MODULEOFFSET: source starts at 0 (no p-code)
        d += _rec(0x001E, struct.pack("<I", 0))
        d += _rec(0x002C, struct.pack("<H", 0xFFFF))
        d += _rec(0x0021, b"")                             # procedural module
        d += _rec(0x002B, b"")                             # module terminator
    d += _rec(0x0010, b"")                                 # dir terminator
    return bytes(d)


def vba_project_bin(modules):
    streams = [("PROJECT", ("ID=\"{00000000-0000-0000-0000-000000000000}\"\r\n" + "".join("Module=%s\r\n" % m for m in modules)
                            + "Name=\"VBAProject\"\r\nHelpContextID=\"0\"\r\nVersionCompatible32=\"393222000\"\r\n").encode("cp1252"), 0)]
    vba = [("dir", ovba_compress(dir_stream(modules))), ("_VBA_PROJECT", b"\xcc\x61\xff\xff\x00\x00\x00")]
    vba += [(n, ovba_compress(code.replace("\n", "\r\n").encode("cp1252"))) for n, code in modules.items()]
    return cfb_write(streams[0][1], vba)


def cfb_write(project, vba_streams):
    "A version-3 compound file: Root > PROJECT, VBA > (dir, _VBA_PROJECT, modules). Every stream is under 4096 bytes."
    SS, MS = 512, 64
    ENDC, FREE, FATS = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    entries = [{"name": "Root Entry", "type": 5}, {"name": "VBA", "type": 1}, {"name": "PROJECT", "type": 2, "data": project}]
    entries += [{"name": n, "type": 2, "data": b} for n, b in vba_streams]
    # mini stream
    mini, minifat = bytearray(), []
    for e in entries:
        if e["type"] != 2:
            continue
        assert len(e["data"]) < 4096
        n = max(1, -(-len(e["data"]) // MS))
        e["start"], e["size"] = len(mini) // MS, len(e["data"])
        mini += e["data"] + b"\x00" * (n * MS - len(e["data"]))
        minifat += [len(minifat) + i + 1 for i in range(n - 1)] + [ENDC]
    # tree: Root.child = VBA; VBA.right = PROJECT; VBA.child = dir, chained by right pointers
    for e in entries:
        e.setdefault("left", FREE)
        e.setdefault("right", FREE)
        e.setdefault("child", FREE)
    entries[0]["child"] = 1
    entries[1]["right"] = 2
    entries[1]["child"] = 3
    for i in range(3, len(entries) - 1):
        entries[i]["right"] = i + 1
    nsec = lambda b: -(-len(b) // SS)
    dir_secs = -(-len(entries) * 128 // SS)
    mfat_bytes = struct.pack("<%dI" % len(minifat), *minifat)
    mfat_secs, mini_secs = nsec(mfat_bytes), nsec(mini)
    fat_secs = 1
    while (fat_secs + dir_secs + mfat_secs + mini_secs) > fat_secs * (SS // 4):
        fat_secs += 1
    fat = [FATS] * fat_secs
    def chain(n):
        start = len(fat)
        fat.extend([start + i + 1 for i in range(n - 1)] + [ENDC])
        return start
    dir_start, mfat_start, mini_start = chain(dir_secs), chain(mfat_secs), chain(mini_secs)
    fat += [FREE] * (fat_secs * (SS // 4) - len(fat))
    entries[0]["start"], entries[0]["size"] = mini_start, len(mini)
    entries[1]["start"], entries[1]["size"] = 0, 0
    d = bytearray()
    for e in entries:
        nm = e["name"].encode("utf-16-le") + b"\x00\x00"
        d += nm + b"\x00" * (64 - len(nm)) + struct.pack("<HBB", len(nm), e["type"], 1)
        d += struct.pack("<III", e["left"], e["right"], e["child"]) + b"\x00" * 16 + struct.pack("<I", 0) + b"\x00" * 16
        d += struct.pack("<IQ", e.get("start", 0) if e["type"] != 1 else 0, e.get("size", 0))
    d += b"\x00" * (dir_secs * SS - len(d))
    for i in range(len(entries), dir_secs * 4):            # unused directory slots
        off = i * 128
        d[off + 0x44:off + 0x50] = struct.pack("<III", FREE, FREE, FREE)
    hdr = bytearray(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16)
    hdr += struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\x00" * 6
    hdr += struct.pack("<IIIIIIIII", 0, fat_secs, dir_start, 0, 4096, mfat_start, mfat_secs, ENDC, 0)
    difat = list(range(fat_secs)) + [FREE] * (109 - fat_secs)
    hdr += struct.pack("<109I", *difat)
    assert len(hdr) == SS
    body = struct.pack("<%dI" % len(fat), *fat) + bytes(d) + mfat_bytes + b"\x00" * (mfat_secs * SS - len(mfat_bytes)) + bytes(mini) + b"\x00" * (mini_secs * SS - len(mini))
    return bytes(hdr) + body


if __name__ == "__main__":
    import sys
    print(build(sys.argv[1] if len(sys.argv) > 1 else "wbmap_fixture.xlsm"))
