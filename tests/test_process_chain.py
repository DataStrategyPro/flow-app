"""
Self-tests for cross-process lineage and the process chain (schema 7, app 3.5.0). Synthetic data only; every test uses its own
temporary database.

    python tests/test_process_chain.py
"""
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
import flowkb_chain as chain  # noqa: E402
import flowkb_insights as ins  # noqa: E402
import flowkb_systems as sysm  # noqa: E402
import mcp_server  # noqa: E402


def new_db():
    d = tempfile.mkdtemp(prefix="flowkb-chain-")
    core.set_db_path(os.path.join(d, "flowkb.db"))
    core.init_db(seed=False)
    return d


def call(fn, g=(), q=None, b=None):
    r = core.call(fn, g, q or {}, b)
    return r[1] if isinstance(r, tuple) else r


def mk_process(name):
    return call(core.h_create_project, (), {}, {"name": name, "start_from": "blank"})["id"]


def mk_node(pid, typ, title):
    return call(core.h_create_node, (str(pid),), {}, {"type": typ, "title": title})["id"]


def mk_source(pid, name, **kw):
    r = call(core.h_create_source, (str(pid),), {}, dict({"name": name}, **kw))
    return r["id"], r["node_id"]


def chain3():
    "Extract -> Model -> Dashboard: three processes, each with an input and an output (generic names)."
    e, m, d = mk_process("Extract"), mk_process("Model"), mk_process("Dashboard")
    e_in = mk_source(e, "Source sheet")
    e_out = mk_node(e, "output", "Cleaned")
    m_src, m_in = mk_source(m, "Assumptions")
    m_out = mk_node(m, "output", "Results")
    d_src, d_in = mk_source(d, "Feed")
    d_out = mk_node(d, "output", "Dashboard output")
    return dict(e=e, m=m, d=d, e_out=e_out, m_src=m_src, m_in=m_in, m_out=m_out, d_src=d_src, d_in=d_in, e_in=e_in, d_out=d_out)


def load_v6_core():
    "The schema-6 flowkb_core.py (app 3.4.3) from git history, so the v6 -> v7 migration is tested from a real v6 database."
    try:
        src = subprocess.run(["git", "-C", ROOT, "show", "a48c62b:flowkb_core.py"], check=True, capture_output=True, text=True).stdout
    except Exception:
        return None
    mod = types.ModuleType("flowkb_core_v6")
    mod.__file__ = os.path.join(ROOT, "flowkb_core.py")
    exec(compile(src, "flowkb_core_v6.py", "exec"), mod.__dict__)
    return mod


class Migration(unittest.TestCase):
    def test_v6_to_v7_is_additive_backed_up_and_idempotent(self):
        v6 = load_v6_core()
        if v6 is None:
            self.skipTest("git history with a48c62b not available")
        d = tempfile.mkdtemp(prefix="flowkb-chain-")
        path = os.path.join(d, "flowkb.db")
        v6.set_db_path(path)
        self.assertEqual(v6.SCHEMA_VERSION, 6)
        v6.init_db(seed=True)
        c6 = lambda fn, g=(), q=None, b=None: v6.call(fn, g, q or {}, b)
        p = c6(v6.h_create_project, (), {}, {"name": "P", "start_from": "blank"})[1]["id"]
        c6(v6.h_create_source, (str(p),), {}, {"name": "Extract.xlsx", "systems": ["SAP"]})
        conn = sqlite3.connect(path)
        before = {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in ("projects", "nodes", "edges", "sources", "source_origins")}
        conn.close()
        core.set_db_path(path)
        rep = core.init_db(seed=True)
        self.assertEqual(rep["from_version"], 6)
        self.assertTrue(rep["backup"] and "pre-v%d" % core.SCHEMA_VERSION in rep["backup"] and os.path.exists(rep["backup"]))   # v6 -> current
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()[0], str(core.SCHEMA_VERSION))
        after = {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in before}
        self.assertEqual(before, after)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_feeds").fetchone()[0], 0)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.close()
        rep2 = core.init_db(seed=True)          # second start: nothing to do, no second backup
        self.assertIsNone(rep2["backup"])
        self.assertEqual(len(glob.glob(os.path.join(d, "flowkb.pre-v%d-*.db" % core.SCHEMA_VERSION))), 1)


class Lineage(unittest.TestCase):
    def setUp(self):
        new_db()
        self.c = chain3()

    def test_link_by_rest_handler_and_chain_view(self):
        c = self.c
        r = call(core.h_link_process_feed, (str(c["m_src"]),), {}, {"from_process_id": c["e"], "from_node_id": c["e_out"], "note": "values pasted"})
        self.assertEqual([(f["process_id"], f["node_id"], f["node_title"]) for f in r["fed_by"]], [(c["e"], c["e_out"], "Cleaned")])
        call(core.h_link_process_feed, (), {}, {"input_node_id": c["d_in"], "from_node_id": c["m_out"]})     # process inferred from the node
        ch = call(chain.h_process_chain)
        pairs = sorted((l["from_process_id"], l["to_process_id"]) for l in ch["links"])
        self.assertEqual(pairs, sorted([(c["e"], c["m"]), (c["m"], c["d"])]))
        self.assertEqual(ch["cycles"], [])
        self.assertEqual(ch["orphans"], [])
        link = next(l for l in ch["links"] if l["to_process_id"] == c["d"])
        self.assertEqual(link["feeds"][0]["input_node_ids"], [c["d_in"]])
        self.assertEqual(link["feeds"][0]["from_node_id"], c["m_out"])
        m = next(p for p in ch["processes"] if p["id"] == c["m"])
        self.assertEqual(m["inputs"], {"total": 1, "from_process": 1, "with_system": 0, "unresolved": 0})
        self.assertIn(c["m_out"], [o["id"] for o in m["outputs"]])

    def test_validation(self):
        c = self.c
        with self.assertRaises(core.ApiError) as e:      # own process
            call(core.h_link_process_feed, (str(c["m_src"]),), {}, {"from_process_id": c["m"]})
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(core.ApiError):           # node of another process
            call(core.h_link_process_feed, (str(c["m_src"]),), {}, {"from_process_id": c["e"], "from_node_id": c["m_out"]})
        with self.assertRaises(core.ApiError):           # an input is not an upstream node
            call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_node_id": c["m_in"]})
        with self.assertRaises(core.ApiError):           # unknown process
            call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": 9999})
        with self.assertRaises(core.ApiError):           # nothing to link to
            call(core.h_link_process_feed, (str(c["d_src"]),), {}, {})

    def test_update_source_fed_by_replace_clear_and_by_name(self):
        c = self.c
        r = call(core.h_update_source, (str(c["d_src"]),), {}, {"fed_by": [{"process_id": "Model", "node_id": c["m_out"]}]})
        self.assertEqual([f["process_id"] for f in r["fed_by"]], [c["m"]])
        self.assertTrue(r["origin_resolved"])
        r = call(core.h_update_source, (str(c["d_src"]),), {}, {"fed_by": [c["e"], {"process_id": c["m"]}]})
        self.assertEqual(sorted(f["process_id"] for f in r["fed_by"]), sorted([c["e"], c["m"]]))
        r = call(core.h_update_source, (str(c["d_src"]),), {}, {"from_process_id": None})
        self.assertEqual(r["fed_by"], [])
        self.assertFalse(r["origin_resolved"])
        s, n = mk_source(c["d"], "Second feed", from_process_id=c["m"], from_node_id=c["m_out"])
        self.assertEqual(call(core.h_get_source, (str(s),))["fed_by"][0]["node_title"], "Results")
        with self.assertRaises(core.ApiError):
            call(core.h_update_source, (str(c["d_src"]),), {}, {"fed_by": [c["m"], c["m"]]})

    def test_add_again_updates_and_remove(self):
        c = self.c
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"]})
        r = call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "from_node_id": c["m_out"]})
        self.assertEqual(len(r["fed_by"]), 1)
        self.assertEqual(r["fed_by"][0]["node_id"], c["m_out"])
        r = call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "mode": "remove"})
        self.assertEqual(r["fed_by"], [])

    def test_agent_changes_go_to_review_queue(self):
        c = self.c
        call(core.h_link_process_feed, (str(c["d_src"]),), {"_actor": ["agent-x"]}, {"from_process_id": c["m"]})
        conn = core.connect()
        ev = conn.execute("SELECT event, review_state, project_id FROM lifecycle_events WHERE event='source_feeds_changed'").fetchall()
        conn.close()
        self.assertEqual([(e["review_state"], e["project_id"]) for e in ev], [("proposed", c["d"])])

    def test_counts_as_resolved_origin_in_system_rollup(self):
        c = self.c
        roll = call(sysm.h_system_rollup)
        before = roll["summary"]["without_system"]
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "from_node_id": c["m_out"]})
        roll = call(sysm.h_system_rollup)
        self.assertEqual(roll["summary"]["without_system"], before - 1)
        self.assertEqual(roll["summary"]["from_process"], 1)
        self.assertIn("Model", roll["from_processes"]["upstream_processes"])
        usage = call(ins.h_source_usage)
        g = next(x for x in usage["groups"] if any(m["source_id"] == c["d_src"] for m in x["members"]))
        self.assertTrue(g["origin_resolved"])
        self.assertEqual(g["fed_by"][0]["process_name"], "Model")

    def test_cycle_and_orphan(self):
        c = self.c
        o = mk_process("Standalone")
        call(core.h_link_process_feed, (str(c["m_src"]),), {}, {"from_process_id": c["e"]})
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"]})
        e_src = call(core.h_get_project, (str(c["e"]),))["sources"][0]["id"]
        call(core.h_link_process_feed, (str(e_src),), {}, {"from_process_id": c["d"]})      # Dashboard feeds Extract: a loop
        ch = call(chain.h_process_chain)
        self.assertEqual(len(ch["cycles"]), 1)
        self.assertEqual(sorted(ch["cycles"][0]), sorted([c["e"], c["m"], c["d"]]))
        self.assertTrue(all(l["cycle"] for l in ch["links"]))
        self.assertEqual(ch["orphans"], [o])

    def test_project_payload_and_feeds_out(self):
        c = self.c
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "from_node_id": c["m_out"]})
        p = call(core.h_get_project, (str(c["d"]),))
        s = next(x for x in p["sources"] if x["id"] == c["d_src"])
        self.assertEqual(s["fed_by"][0]["process_name"], "Model")
        m = call(core.h_get_project, (str(c["m"]),))
        self.assertEqual([(f["to_process_name"], f["node_id"]) for f in m["feeds_out"]], [("Dashboard", c["m_out"])])

    def test_deleting_upstream_node_or_process(self):
        c = self.c
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "from_node_id": c["m_out"]})
        call(core.h_delete_node, (c["m_out"],), {}, {})
        f = call(core.h_get_source, (str(c["d_src"]),))["fed_by"]
        self.assertEqual((f[0]["process_id"], f[0]["node_id"]), (c["m"], None))          # still fed by the process
        call(core.h_delete_project, (str(c["m"]),), {}, {})
        self.assertEqual(call(core.h_get_source, (str(c["d_src"]),))["fed_by"], [])

    def test_export_import_backup_and_duplicate_keep_lineage(self):
        c = self.c
        call(core.h_link_process_feed, (str(c["m_src"]),), {}, {"from_process_id": c["e"], "from_node_id": c["e_out"]})
        call(core.h_link_process_feed, (str(c["d_src"]),), {}, {"from_process_id": c["m"], "from_node_id": c["m_out"]})
        doc = json.loads(core.call(core.h_export_all, (), {}, None).body)
        new_db()
        ids = call(core.h_import, (), {}, doc)["imported_project_ids"]
        self.assertEqual(len(ids), 3)
        ch = call(chain.h_process_chain)
        names = {p["id"]: p["name"] for p in ch["processes"]}
        self.assertEqual(sorted((names[l["from_process_id"]], names[l["to_process_id"]]) for l in ch["links"]),
                         [("Extract", "Model"), ("Model", "Dashboard")])
        self.assertTrue(all(f["from_node_title"] for l in ch["links"] for f in l["feeds"]))
        dash = next(i for i in ids if names[i] == "Dashboard")
        dup = call(core.h_duplicate_project, (str(dash),), {}, {"name": "Dashboard copy"})["id"]
        s = call(core.h_get_project, (str(dup),))["sources"][0]
        self.assertEqual(s["fed_by"][0]["process_name"], "Model")


class Mcp(unittest.TestCase):
    def setUp(self):
        new_db()
        self.c = chain3()

    def test_tools_listed_and_working(self):
        names = {t["name"] for t in mcp_server.tool_defs()}
        for t in ("get_process_chain", "link_input_to_process"):
            self.assertIn(t, names)
        cs = next(t for t in mcp_server.tool_defs() if t["name"] == "create_source")
        self.assertIn("fed_by", cs["inputSchema"]["properties"])
        c = self.c
        r = mcp_server.run_tool("link_input_to_process", {"input_node_id": c["m_in"], "from_process_id": str(c["e"]),
                                                          "from_node_id": c["e_out"]}, "agent")
        self.assertEqual(r["fed_by"][0]["node_title"], "Cleaned")
        mcp_server.run_tool("update_source", {"source_id": c["d_src"], "fed_by": [{"process_id": c["m"], "node_id": c["m_out"]}]}, "agent")
        ch = mcp_server.run_tool("get_process_chain", {}, "agent")
        self.assertEqual(len(ch["links"]), 2)
        self.assertIn("link_input_to_process", mcp_server.INSTRUCTIONS)


class Version(unittest.TestCase):
    def test_versions_match(self):
        self.assertEqual(core.APP_VERSION, "3.6.0")
        self.assertEqual(core.SCHEMA_VERSION, 8)
        import re
        with open(os.path.join(ROOT, "static", "app.js")) as f:
            js = re.search(r"APP_JS_VERSION = '([^']+)'", f.read()).group(1)
        self.assertEqual(js, core.APP_VERSION)


if __name__ == "__main__":
    unittest.main()
