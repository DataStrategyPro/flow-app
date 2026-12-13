"""
Self-tests for drill-down sub-nodes, edge data and the workbook map (schema 8, app 3.6.0). Synthetic data only; every test
uses its own temporary database.

    python tests/test_workbook_map.py
"""
import copy
import glob
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import flowkb_core as core  # noqa: E402
import mcp_server  # noqa: E402


def new_db():
    d = tempfile.mkdtemp(prefix="flowkb-wbmap-")
    core.set_db_path(os.path.join(d, "flowkb.db"))
    core.init_db(seed=False)
    return d


def call(fn, g=(), q=None, b=None):
    r = core.call(fn, g, q or {}, b)
    return r[1] if isinstance(r, tuple) else r


def mk_process(name="P"):
    return call(core.h_create_project, (), {}, {"name": name, "start_from": "blank"})["id"]


def mk_node(pid, typ, title, **kw):
    return call(core.h_create_node, (str(pid),), {}, dict({"type": typ, "title": title}, **kw))["id"]


def agent(name="copilot-excel-decomposer"):
    return {"_actor": [name]}


SAMPLE_MAP = {
    "format": "flowkb-workbook-map", "version": 1, "map_id": "sales-commission",
    "nodes": [
        {"key": "workbook", "type": "process", "title": "Sales Commission.xlsx", "x": 380, "y": 0,
         "data": {"kind": "workbook", "tool": "Excel"}},
        {"key": "ext:crm", "type": "input", "title": "Source system for Sales_Transactions", "x": 0, "y": 0,
         "data": {"kind": "external_source", "placeholder": "yes", "source_system": "", "owner": ""}},
        {"key": "sheet:Sales", "parent": "workbook", "type": "input", "title": "Sales", "x": 380, "y": 0,
         "data": {"kind": "sheet", "role": "input", "sheet": "Sales"}},
        {"key": "sheet:Map", "parent": "workbook", "type": "input", "title": "Map", "x": 380, "y": 140,
         "data": {"kind": "sheet", "role": "input"}},
        {"key": "sheet:Calc", "parent": "workbook", "type": "process", "title": "Calc", "x": 680, "y": 0,
         "data": {"kind": "sheet", "role": "mapping"}},
        {"key": "sheet:Report", "parent": "workbook", "type": "output", "title": "Report", "x": 980, "y": 0,
         "data": {"kind": "sheet", "role": "report"}},
    ],
    "edges": [
        {"source": "ext:crm", "target": "workbook", "label": "feeds", "data": {"mechanism": "external source"}},
        {"source": "ext:crm", "target": "sheet:Sales", "label": "extract", "data": {"mechanism": "external source"}},
        {"source": "sheet:Sales", "target": "sheet:Calc", "label": "reference", "data": {"mechanism": "reference", "formula_count": 3}},
        {"source": "sheet:Map", "target": "sheet:Calc", "label": "VLOOKUP on Product",
         "data": {"mechanism": "VLOOKUP", "formula_count": 3, "keys": [{"lookup_value": "Product", "match_on": "Code"}],
                  "returned_columns": ["Category"], "example": "Calc!D2: =VLOOKUP(B2,Map!A:B,#,FALSE)"}},
        {"source": "sheet:Calc", "target": "sheet:Report", "label": "SUMIFS by Category",
         "data": {"mechanism": "SUMIFS", "formula_count": 4, "criteria": [{"column": "Category", "matched_to": "Category"}],
                  "aggregated_columns": ["Amount"]}},
    ],
}


def load_v7_core():
    "The schema-7 flowkb_core.py (app 3.5.0) from git history, so the v7 -> v8 migration starts from a real v7 database."
    try:
        src = subprocess.run(["git", "-C", ROOT, "show", "781878e:flowkb_core.py"], check=True, capture_output=True, text=True).stdout
    except Exception:
        return None
    mod = types.ModuleType("flowkb_core_v7")
    mod.__file__ = os.path.join(ROOT, "flowkb_core.py")
    exec(compile(src, "flowkb_core_v7.py", "exec"), mod.__dict__)
    return mod


class Migration(unittest.TestCase):
    def test_v7_to_v8_is_additive_backed_up_and_idempotent(self):
        v7 = load_v7_core()
        if v7 is None:
            self.skipTest("git history with 781878e not available")
        d = tempfile.mkdtemp(prefix="flowkb-wbmap-")
        path = os.path.join(d, "flowkb.db")
        v7.set_db_path(path)
        self.assertEqual(v7.SCHEMA_VERSION, 7)
        v7.init_db(seed=True)
        c7 = lambda fn, g=(), q=None, b=None: v7.call(fn, g, q or {}, b)
        p = c7(v7.h_create_project, (), {}, {"name": "P", "start_from": "skeleton"})[1]["id"]
        conn = sqlite3.connect(path)
        before = {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in ("projects", "nodes", "edges", "sources")}
        labels = sorted(r[0] for r in conn.execute("SELECT label FROM edges"))
        conn.close()
        core.set_db_path(path)
        rep = core.init_db(seed=True)
        self.assertEqual(rep["from_version"], 7)
        self.assertTrue(rep["backup"] and "pre-v8" in rep["backup"] and os.path.exists(rep["backup"]))
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()[0], "8")
        self.assertEqual(before, {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in before})
        self.assertEqual(labels, sorted(r[0] for r in conn.execute("SELECT label FROM edges")))
        self.assertEqual({r[0] for r in conn.execute("SELECT data FROM edges")}, {"{}"})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM nodes WHERE parent_node_id IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        conn.close()
        rep2 = core.init_db(seed=True)                       # second start: nothing to do, no second backup
        self.assertIsNone(rep2["backup"])
        self.assertEqual(len(glob.glob(os.path.join(d, "flowkb.pre-v8-*.db"))), 1)
        g = call(core.h_get_project, (str(p),))
        self.assertTrue(all(e["data"] == {} for e in g["edges"]))
        self.assertTrue(all(n.get("parent_node_id") is None for n in g["nodes"]))


class SubNodes(unittest.TestCase):
    def setUp(self):
        new_db()
        self.p = mk_process()

    def test_parent_is_validated_and_lifted_when_the_parent_goes(self):
        wb = mk_node(self.p, "process", "Book.xlsx")
        s1 = mk_node(self.p, "input", "Sheet1", parent_node_id=wb)
        s2 = mk_node(self.p, "process", "Calc", parent_node_id=wb)
        self.assertEqual(call(core.h_get_node, (s1,))["parent_node_id"], wb)
        other = mk_process("Other")
        o = mk_node(other, "process", "Elsewhere")
        with self.assertRaises(core.ApiError):
            mk_node(self.p, "input", "Bad", parent_node_id=o)              # another process
        with self.assertRaises(core.ApiError):
            call(core.h_update_node, (wb,), {}, {"parent_node_id": wb})     # itself
        with self.assertRaises(core.ApiError):
            call(core.h_update_node, (wb,), {}, {"parent_node_id": s2})     # its own child: a cycle
        call(core.h_update_node, (s2,), {}, {"parent_node_id": ""})          # lift to the top level
        self.assertIsNone(call(core.h_get_node, (s2,))["parent_node_id"])
        call(core.h_delete_node, (wb,))
        self.assertIsNone(call(core.h_get_node, (s1,))["parent_node_id"])    # never deleted with the parent

    def test_edge_data_round_trip_merge_and_guards(self):
        a, b = mk_node(self.p, "input", "Map"), mk_node(self.p, "process", "Calc")
        e = call(core.h_create_edge, (str(self.p),), agent(), {"source_id": a, "target_id": b, "label": "VLOOKUP",
                                                               "data": {"mechanism": "VLOOKUP", "keys": [{"lookup_value": "Code"}]}})
        self.assertEqual(e["data"]["keys"][0]["lookup_value"], "Code")
        e2 = call(core.h_update_edge, (e["id"],), {}, {"data": {"formula_count": 5, "mechanism": None}})
        self.assertEqual(e2["data"], {"keys": [{"lookup_value": "Code"}], "formula_count": 5})
        e3 = call(core.h_update_edge, (e["id"],), {}, {"data": {"x": 1}, "replace_data": True})
        self.assertEqual(e3["data"], {"x": 1})
        self.assertEqual(e3["label"], "VLOOKUP")
        with self.assertRaises(core.ApiError):
            call(core.h_update_edge, (e["id"],), {}, {"data": {"example": "Server=x;Password=hunter2"}})
        with self.assertRaises(core.ApiError):
            call(core.h_update_edge, (e["id"],), {}, {"data": {"big": "x" * (core.EDGE_DATA_MAX + 10)}})
        with self.assertRaises(core.ApiError):
            call(core.h_update_edge, (e["id"],), {}, {"data": [1, 2]})

    def test_export_import_and_duplicate_keep_parents_and_edge_data(self):
        call(core.h_apply_workbook_map, (str(self.p),), {}, {"map": SAMPLE_MAP})
        exp = core.call(core.h_export, (str(self.p),), {"format": ["json"]}, None)
        body = json.loads(exp.body)
        self.assertEqual(body["version"], 8)
        imp = call(core.h_import, (), {}, body)
        new_pid = imp["imported_project_ids"][0]
        dup = call(core.h_duplicate_project, (str(self.p),), {}, {"name": "Copy"})
        for pid in (new_pid, dup["id"]):
            g = call(core.h_get_project, (str(pid),))
            byt = {n["title"]: n for n in g["nodes"]}
            wb = byt["Sales Commission.xlsx"]["id"]
            self.assertEqual(byt["Calc"]["parent_node_id"], wb)
            self.assertIsNone(byt["Source system for Sales_Transactions"]["parent_node_id"])
            look = [e for e in g["edges"] if e["label"] == "VLOOKUP on Product"][0]
            self.assertEqual(look["data"]["keys"], [{"lookup_value": "Product", "match_on": "Code"}])

    def test_mermaid_shows_one_level(self):
        rep = call(core.h_apply_workbook_map, (str(self.p),), {}, {"map": SAMPLE_MAP})
        top = core.call(core.h_export, (str(self.p),), {"format": ["mermaid"]}, None).body
        self.assertIn("Sales Commission.xlsx", top)
        self.assertNotIn("Calc", top)
        inner = core.call(core.h_export, (str(self.p),), {"format": ["mermaid"], "parent": [rep["nodes"]["workbook"]]}, None).body
        for t in ("Sales", "Map", "Calc", "Report", "Source system for Sales_Transactions", "VLOOKUP on Product"):
            self.assertIn(t, inner)
        self.assertNotIn("Sales Commission.xlsx", inner)
        everything = core.call(core.h_export, (str(self.p),), {"format": ["mermaid"], "levels": ["all"]}, None).body
        self.assertIn("Calc", everything)
        self.assertIn("Sales Commission.xlsx", everything)


class WorkbookMap(unittest.TestCase):
    def setUp(self):
        new_db()
        self.p = mk_process()

    def apply(self, m, **kw):
        return call(core.h_apply_workbook_map, (str(self.p),), agent(), dict({"map": m}, **kw))

    def test_first_run_creates_the_drill_down_graph(self):
        r = self.apply(SAMPLE_MAP)
        self.assertEqual(len(r["created"]), 6)
        self.assertEqual(r["edges_created"], 5)
        g = call(core.h_get_project, (str(self.p),))
        top = [n for n in g["nodes"] if not n.get("parent_node_id")]
        self.assertEqual(sorted(n["title"] for n in top), ["Sales Commission.xlsx", "Source system for Sales_Transactions"])
        kids = [n for n in g["nodes"] if n.get("parent_node_id") == r["nodes"]["workbook"]]
        self.assertEqual(len(kids), 4)
        e = [x for x in g["edges"] if x["label"] == "SUMIFS by Category"][0]
        self.assertEqual(e["data"]["aggregated_columns"], ["Amount"])
        self.assertEqual(e["data"]["map_id"], "sales-commission")
        conn = sqlite3.connect(core.DB_PATH)
        states = {r[0] for r in conn.execute("SELECT review_state FROM lifecycle_events WHERE actor='copilot-excel-decomposer'")}
        conn.close()
        self.assertEqual(states, {"proposed"})

    def test_rerun_is_idempotent_and_keeps_peoples_changes(self):
        r = self.apply(SAMPLE_MAP)
        ph, calc = r["nodes"]["ext:crm"], r["nodes"]["sheet:Calc"]
        # the documentation step fills the placeholder; a person renames and moves a node and relabels an edge
        call(core.h_update_node, (ph,), {}, {"data": {"source_system": "Salesforce CRM", "owner": "Sales Ops", "refresh": "Monthly"}})
        call(core.h_update_node, (calc,), {}, {"title": "Calculation sheet", "x": 1234, "y": 55})
        g = call(core.h_get_project, (str(self.p),))
        e = [x for x in g["edges"] if x["label"] == "VLOOKUP on Product"][0]
        call(core.h_update_edge, (e["id"],), {}, {"label": "product category lookup"})
        r2 = self.apply(SAMPLE_MAP)
        self.assertEqual((r2["created"], r2["updated"], r2["edges_created"], r2["edges_updated"]), ([], [], 0, 0))
        self.assertEqual(r2["nodes"], r["nodes"])
        ph_node = call(core.h_get_node, (ph,))
        self.assertEqual(ph_node["data"]["source_system"], "Salesforce CRM")
        self.assertEqual(ph_node["data"]["owner"], "Sales Ops")
        c = call(core.h_get_node, (calc,))
        self.assertEqual((c["title"], c["x"], c["y"]), ("Calculation sheet", 1234, 55))
        g = call(core.h_get_project, (str(self.p),))
        self.assertTrue(any(x["label"] == "product category lookup" for x in g["edges"]))
        self.assertEqual(len(g["edges"]), 5)
        self.assertEqual(len(g["nodes"]), 6)

    def test_changed_workbook_updates_flags_stale_and_never_deletes(self):
        r = self.apply(SAMPLE_MAP)
        m = copy.deepcopy(SAMPLE_MAP)
        m["nodes"] = [n for n in m["nodes"] if n["key"] != "sheet:Map"]
        m["edges"] = [e for e in m["edges"] if "sheet:Map" not in (e["source"], e["target"])]
        m["nodes"].append({"key": "vba:Module1", "parent": "workbook", "type": "process", "title": "Module1 (VBA)",
                           "data": {"kind": "vba_module", "tool": "VBA"}})
        m["edges"].append({"source": "vba:Module1", "target": "sheet:Report", "label": "VBA writes",
                           "data": {"mechanism": "VBA write"}})
        m["edges"][2]["data"]["formula_count"] = 7
        r2 = self.apply(m)
        self.assertEqual(r2["created"], ["vba:Module1"])
        self.assertEqual(r2["stale"], ["sheet:Map"])
        self.assertEqual(r2["edges_created"], 1)
        self.assertEqual(r2["edges_updated"], 1)
        self.assertEqual(r2["edges_stale"], 1)
        stale = call(core.h_get_node, (r["nodes"]["sheet:Map"],))
        self.assertEqual(stale["data"]["map_stale"], "yes")
        self.assertEqual(stale["parent_node_id"], r["nodes"]["workbook"])
        r3 = self.apply(SAMPLE_MAP)                         # the sheet is back: no longer stale
        self.assertNotIn("map_stale", call(core.h_get_node, (r["nodes"]["sheet:Map"],))["data"])
        self.assertEqual(r3["stale"], ["vba:Module1"])

    def test_dry_run_writes_nothing(self):
        r = self.apply(SAMPLE_MAP, dry_run=True)
        self.assertTrue(r["dry_run"])
        self.assertEqual(len(r["created"]), 6)
        g = call(core.h_get_project, (str(self.p),))
        self.assertEqual((len(g["nodes"]), len(g["edges"])), (0, 0))

    def test_bad_maps_are_refused_whole(self):
        for bad in ({"format": "x"}, dict(SAMPLE_MAP, map_id=""),
                    dict(SAMPLE_MAP, nodes=SAMPLE_MAP["nodes"] + [SAMPLE_MAP["nodes"][0]]),
                    dict(SAMPLE_MAP, edges=[{"source": "workbook", "target": "nope"}]),
                    dict(SAMPLE_MAP, edges=SAMPLE_MAP["edges"] + [dict(SAMPLE_MAP["edges"][3], label="again")]),
                    dict(SAMPLE_MAP, nodes=[dict(SAMPLE_MAP["nodes"][0], data={"note": "Password=abc"})], edges=[])):
            with self.assertRaises(core.ApiError):
                self.apply(bad)
        g = call(core.h_get_project, (str(self.p),))
        self.assertEqual(len(g["nodes"]), 0)

    def test_type_conflict_is_reported_not_forced(self):
        r = self.apply(SAMPLE_MAP)
        call(core.h_update_node, (r["nodes"]["sheet:Calc"],), {}, {"type": "output"})
        r2 = self.apply(SAMPLE_MAP)
        self.assertEqual([c["key"] for c in r2["type_conflicts"]], ["sheet:Calc"])
        self.assertEqual(call(core.h_get_node, (r["nodes"]["sheet:Calc"],))["type"], "output")


    def test_existing_nodes_are_adopted_not_duplicated(self):
        sales = mk_node(self.p, "input", "Sales transactions", data={"sheet": "Sales", "source_system": "CRM export"})
        calc = mk_node(self.p, "process", "Convert and apply rates (Calc)", data={"business_rules": "BR-1 rate by product"})
        rpt = mk_node(self.p, "output", "Report")
        call(core.h_create_edge, (str(self.p),), {}, {"source_id": sales, "target_id": calc, "label": "rows"})
        with self.assertRaises(core.ApiError):
            self.apply(SAMPLE_MAP, adopt={"sheet:Nope": calc})
        with self.assertRaises(core.ApiError):
            self.apply(SAMPLE_MAP, adopt={"sheet:Calc": calc, "sheet:Report": calc})
        dry = self.apply(SAMPLE_MAP, adopt={"sheet:Calc": calc, "sheet:Report": rpt}, dry_run=True)
        self.assertEqual(sorted(a["key"] for a in dry["adopted"]), ["sheet:Calc", "sheet:Report", "sheet:Sales"])
        self.assertIsNone(call(core.h_get_node, (calc,))["parent_node_id"])            # dry run: nothing written
        r = self.apply(SAMPLE_MAP, adopt={"sheet:Calc": calc, "sheet:Report": rpt})
        self.assertEqual((r["nodes"]["sheet:Sales"], r["nodes"]["sheet:Calc"], r["nodes"]["sheet:Report"]), (sales, calc, rpt))
        self.assertEqual(sorted(r["created"]), ["ext:crm", "sheet:Map", "workbook"])
        c = call(core.h_get_node, (calc,))
        self.assertEqual((c["title"], c["parent_node_id"], c["data"]["business_rules"], c["data"]["role"]),
                         ("Convert and apply rates (Calc)", r["nodes"]["workbook"], "BR-1 rate by product", "mapping"))
        s_ = call(core.h_get_node, (sales,))
        self.assertEqual(s_["data"]["source_system"], "CRM export")
        g = call(core.h_get_project, (str(self.p),))
        self.assertEqual(len(g["nodes"]), 6)
        e = [x for x in g["edges"] if (x["source_id"], x["target_id"]) == (sales, calc)][0]
        self.assertEqual((e["label"], e["data"]["mechanism"]), ("rows", "reference"))     # a person's label is kept
        r2 = self.apply(SAMPLE_MAP)                                                         # later runs need no adopt
        self.assertEqual((r2["created"], r2["adopted"], r2["updated"]), ([], [], []))


class Mcp(unittest.TestCase):
    def test_tools_and_instructions(self):
        new_db()
        p = mk_process()
        names = {t["name"] for t in mcp_server.tool_defs()}
        self.assertIn("apply_workbook_map", names)
        edge = [t for t in mcp_server.tool_defs() if t["name"] == "create_edge"][0]
        self.assertIn("data", edge["inputSchema"]["properties"])
        node = [t for t in mcp_server.tool_defs() if t["name"] == "update_node"][0]
        self.assertIn("parent_node_id", node["inputSchema"]["properties"])
        r = mcp_server.run_tool("apply_workbook_map", {"process_id": p, "map": SAMPLE_MAP}, "copilot-excel-decomposer")
        r = r[1] if isinstance(r, tuple) else r
        self.assertEqual(len(r["created"]), 6)
        self.assertIn("apply_workbook_map", mcp_server.INSTRUCTIONS)


class FromExcel(unittest.TestCase):
    "End to end: the agent kit's map_workbook.py on its synthetic workbook, applied to Flow (needs openpyxl)."

    def test_kit_map_applies_and_reapplies(self):
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            self.skipTest("openpyxl not installed")
        kit = os.path.join(ROOT, "agent-kit")
        sys.path.insert(0, os.path.join(kit, "selftest"))
        sys.path.insert(0, os.path.join(kit, "template", "tools"))
        import wbmap_fixture
        import map_workbook
        d = new_db()
        book = os.path.join(d, "Book 202610.xlsm")
        wbmap_fixture.build(book)
        m = json.loads(json.dumps(map_workbook.build_map(book)))
        p = mk_process()
        r = call(core.h_apply_workbook_map, (str(p),), agent(), {"map": m})
        self.assertEqual(len(r["created"]), len(m["nodes"]))
        self.assertEqual(r["edges_created"], len(m["edges"]))
        g = call(core.h_get_project, (str(p),))
        wb = r["nodes"]["workbook"]
        top = [n for n in g["nodes"] if not n.get("parent_node_id")]
        self.assertEqual(sum(1 for n in top if n["data"].get("kind") == "workbook"), 1)
        self.assertTrue(all(n["data"].get("placeholder") == "yes" for n in top if n["id"] != wb))
        inside = [n for n in g["nodes"] if n.get("parent_node_id") == wb]
        self.assertEqual(len(inside), 12)
        e = [x for x in g["edges"] if x["data"].get("mechanism") == "SUMIFS + COUNTIFS"][0]
        self.assertEqual(e["data"]["flows"][0]["aggregated_columns"], ["Amount"])
        self.assertEqual(e["data"]["flows"][0]["criteria"][0], {"criteria_column": "Category", "matched_to": "Category"})
        top_mmd = core.call(core.h_export, (str(p),), {"format": ["mermaid"]}, None).body
        self.assertNotIn("Mapping", top_mmd)
        r2 = call(core.h_apply_workbook_map, (str(p),), agent(), {"map": m})
        self.assertEqual((r2["created"], r2["updated"], r2["edges_created"], r2["edges_updated"]), ([], [], 0, 0))


if __name__ == "__main__":
    unittest.main()
