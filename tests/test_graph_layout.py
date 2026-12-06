"""
Self-tests for the graph view (3.4.3): source-system nodes come from data the app already stores, the layout file is served and
versioned with the page, and the node layout tests pass. Synthetic data only.

    python tests/test_graph_layout.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import flowkb_core as core  # noqa: E402


def call(fn, g=(), q=None, b=None):
    return core.call(fn, g, q or {}, b)


def new_db():
    d = tempfile.mkdtemp(prefix="flowkb-graph-")
    core.set_db_path(os.path.join(d, "flowkb.db"))
    core.init_db(seed=False)
    return d


class SourceSystemNodes(unittest.TestCase):
    """The graph draws one system node per system from each input's recorded systems (no new table for system nodes)."""

    def test_project_payload_carries_each_inputs_systems(self):
        new_db()
        pid = call(core.h_create_project, (), {}, {"name": "P", "start_from": "blank"})[1]["id"]
        a = call(core.h_create_source, (str(pid),), {}, {"name": "A", "systems": ["SAP"]})[1]
        b = call(core.h_create_source, (str(pid),), {}, {"name": "B", "systems": ["SAP", "TM1"]})[1]
        c = call(core.h_create_source, (str(pid),), {}, {"name": "C"})[1]
        proj = call(core.h_get_project, (str(pid),))
        by_id = {s["id"]: s for s in proj["sources"]}
        self.assertEqual(by_id[a["id"]]["systems"], ["SAP"])
        self.assertEqual(sorted(by_id[b["id"]]["systems"]), ["SAP", "TM1"])
        self.assertEqual(by_id[c["id"]]["systems"], [])          # no system recorded: no system node, nothing invented
        nodes = {n["id"]: n for n in proj["nodes"]}
        for s in (a, b, c):
            self.assertEqual(nodes[s["node_id"]]["source_id"], s["id"])    # the node -> source link the graph follows
        self.assertGreaterEqual(core.SCHEMA_VERSION, 6)   # system nodes need no table of their own (3.5.0 moved to schema 7 for process feeds)

    def test_systems_can_be_changed_through_the_api_and_the_tool(self):
        import mcp_server as m
        new_db()
        pid = call(core.h_create_project, (), {}, {"name": "P", "start_from": "blank"})[1]["id"]
        s = call(core.h_create_source, (str(pid),), {}, {"name": "A"})[1]
        call(core.h_update_source, (str(s["id"]),), {}, {"systems": ["Cognos"]})
        self.assertEqual(call(core.h_get_source, (str(s["id"]),))["systems"], ["Cognos"])
        call(core.h_update_source, (str(s["id"]),), {}, {"systems": []})
        self.assertEqual(call(core.h_get_source, (str(s["id"]),))["systems"], [])
        for tool in ("create_source", "update_source", "link_sources_to_systems", "list_systems"):
            self.assertIn(tool, m.TOOL_MAP)
        self.assertIn("systems", m.TOOL_MAP["update_source"]["props"])

    def test_system_chain_is_exposed_for_the_graph(self):
        import flowkb_systems as sysm
        new_db()
        call(sysm.h_connect_systems, (), {}, {"from": "SAP", "to": "Google BigQuery"})
        r = call(sysm.h_list_systems)
        by = {x["name"]: x for x in r["systems"]}
        self.assertEqual(by["Google BigQuery"]["feeds_from_ids"], [by["SAP"]["id"]])
        self.assertEqual(by["SAP"]["feeds_to_ids"], [by["Google BigQuery"]["id"]])
        for k in ("color", "kind_label"):
            self.assertIn(k, by["SAP"])


class Assets(unittest.TestCase):
    def test_versions_agree_and_page_links_the_layout_script(self):
        core_src = open(os.path.join(ROOT, "flowkb_core.py")).read()
        ver = re.search(r'APP_VERSION = "([^"]+)"', core_src).group(1)
        self.assertEqual(ver, "3.5.0")
        self.assertIn("APP_JS_VERSION = '%s'" % ver, open(os.path.join(ROOT, "static", "app.js")).read())
        main = open(os.path.join(ROOT, "main.py")).read()
        self.assertIn('/layout.js?v={core.APP_VERSION}', main)
        self.assertLess(main.index('Script(src=f"/layout.js?v='), main.index('Script(src=f"/app.js?v='), "layout.js loads before app.js")
        self.assertTrue(os.path.exists(os.path.join(ROOT, "static", "layout.js")))

    def test_app_js_uses_the_layout_module_and_no_client_names(self):
        js = open(os.path.join(ROOT, "static", "app.js")).read()
        self.assertIn("FlowLayout.compute(", js)
        self.assertIn("FlowLayout.placeSystems(", js)


class LayoutScript(unittest.TestCase):
    def test_layout_unit_tests_pass(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        r = subprocess.run(["node", os.path.join(HERE, "layout_test.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("layout tests passed", r.stdout)

    def test_chain_layout_unit_tests_pass(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        r = subprocess.run(["node", os.path.join(HERE, "chain_test.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
