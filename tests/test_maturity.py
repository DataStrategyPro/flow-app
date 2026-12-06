"""
Self-tests for input maturity (schema 6). Synthetic data only; every test uses its own temporary database.

    python tests/test_maturity.py
"""
import glob
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import flowkb_core as core  # noqa: E402
import flowkb_insights as ins  # noqa: E402
import flowkb_maturity as mat  # noqa: E402
import flowkb_systems as sysm  # noqa: E402


def new_db():
    d = tempfile.mkdtemp(prefix="flowkb-mat-")
    core.set_db_path(os.path.join(d, "flowkb.db"))
    return d


def call(fn, g=(), q=None, b=None):
    return core.call(fn, g, q or {}, b)


def mk_process(name="P"):
    return call(core.h_create_project, (), {}, {"name": name, "start_from": "blank"})[1]["id"]


def mk_source(pid, name, **kw):
    r = call(core.h_create_source, (str(pid),), {}, dict({"name": name}, **kw))[1]
    return r["id"], r["node_id"]


V5_COMMIT = "f9f051b"       # the last commit before schema 6 (app 3.3.0, schema 5)


def load_v5_core():
    "The schema-5 flowkb_core.py, straight from git history, so the migration is tested from a real v5 database."
    import subprocess
    import types
    try:
        src = subprocess.run(["git", "-C", ROOT, "show", V5_COMMIT + ":flowkb_core.py"], check=True, capture_output=True,
                             text=True).stdout
    except Exception:
        return None
    mod = types.ModuleType("flowkb_core_v5")
    mod.__file__ = os.path.join(ROOT, "flowkb_core.py")
    exec(compile(src, "flowkb_core_v5.py", "exec"), mod.__dict__)
    return mod


class Migration(unittest.TestCase):
    def test_v5_to_v6_backfill_is_conservative_and_idempotent(self):
        v5 = load_v5_core()
        if v5 is None:
            self.skipTest("git history with %s not available" % V5_COMMIT)
        d = tempfile.mkdtemp(prefix="flowkb-mat-")
        v5.set_db_path(os.path.join(d, "flowkb.db"))
        self.assertEqual(v5.SCHEMA_VERSION, 5)
        v5.init_db(seed=False)
        call5 = lambda fn, g=(), q=None, b=None: v5.call(fn, g, q or {}, b)
        p = call5(v5.h_create_project, (), {}, {"name": "P", "start_from": "blank"})[1]["id"]
        src = lambda name, **kw: call5(v5.h_create_source, (str(p),), {}, dict({"name": name}, **kw))[1]
        a = src("Plain extract.xlsx")["id"]
        b = src("On SharePoint", file_location="https://x.sharepoint.com/sites/F/Inputs/")["id"]
        c_ = src("Already DB", source_kind="db_connection", db_target="fin.gl")["id"]
        e = src("SAP export", upstream_system="SAP S/4HANA GL", extract_method="database_query")["id"]
        n_loc = src("Node on SP")["id"]
        gone = src("Gone")["id"]
        conn = v5.connect()
        conn.execute("UPDATE nodes SET location = 'SharePoint / Finance / Inputs' WHERE source_id = ?", (n_loc,))
        conn.execute("UPDATE sources SET source_kind='eliminated', eliminated_reason='x' WHERE id = ?", (gone,))
        conn.commit()
        conn.close()
        raw = sqlite3.connect(v5.DB_PATH)
        self.assertEqual(raw.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()[0], "5")
        self.assertNotIn("maturity", [r[1] for r in raw.execute("PRAGMA table_info(sources)")])
        before_sources = raw.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        before_nodes = raw.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        raw.close()
        core.set_db_path(v5.DB_PATH)
        r1 = core.init_db(seed=False)
        self.assertEqual(r1["from_version"], 5)
        self.assertTrue(r1["backup"] and os.path.exists(r1["backup"]) and "pre-v%d-" % core.SCHEMA_VERSION in os.path.basename(r1["backup"]))
        rep = r1["maturity"]
        self.assertEqual((rep["red"], rep["amber"], rep["green"]), (2, 2, 1))     # 'Gone' is eliminated and not counted
        self.assertEqual((rep["inferred_amber"], rep["inferred_green"]), (2, 1))
        conn = core.connect()
        st = {r["id"]: r["maturity"] for r in conn.execute("SELECT id, maturity FROM sources")}
        self.assertEqual(st[a], "red")
        self.assertEqual(st[b], "amber")
        self.assertEqual(st[c_], "green")
        self.assertEqual(st[e], "red", "an SAP export or an extract method is not evidence of a database")
        self.assertEqual(st[n_loc], "amber")
        self.assertEqual(conn.execute("SELECT maturity_url FROM sources WHERE id = ?", (b,)).fetchone()[0],
                         "https://x.sharepoint.com/sites/F/Inputs/")
        self.assertEqual(conn.execute("SELECT db_target FROM sources WHERE id = ?", (c_,)).fetchone()[0], "fin.gl")
        nh = conn.execute("SELECT COUNT(*) FROM source_maturity_history").fetchone()[0]
        self.assertEqual(nh, before_sources)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0], before_sources)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], before_nodes)
        why = conn.execute("SELECT note FROM source_maturity_history WHERE source_id = ?", (a,)).fetchone()[0]
        self.assertIn("Defaulted to red", why)
        conn.close()
        # second start: nothing changes, no new backup
        r2 = core.init_db(seed=False)
        self.assertIsNone(r2["backup"])
        self.assertNotIn("maturity", r2)
        conn = core.connect()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_maturity_history").fetchone()[0], nh)
        self.assertEqual(len(glob.glob(os.path.join(d, "flowkb.pre-v%d-*.db" % core.SCHEMA_VERSION))), 1)
        self.assertEqual(conn.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()[0], str(core.SCHEMA_VERSION))   # schema 6 or later (3.5.0 is schema 7)
        conn.close()

    def test_fresh_database_starts_at_current_schema(self):
        new_db()
        r = core.init_db(seed=True)
        self.assertIsNone(r["from_version"])
        conn = core.connect()
        self.assertEqual(conn.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()[0], str(core.SCHEMA_VERSION))   # schema 6 or later (3.5.0 is schema 7)
        n = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        self.assertGreater(n, 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sources WHERE maturity = 'red'").fetchone()[0], n)
        self.assertEqual(conn.execute("SELECT COUNT(DISTINCT source_id) FROM source_maturity_history").fetchone()[0], n)
        conn.close()


class Behaviour(unittest.TestCase):
    def setUp(self):
        new_db()
        core.init_db(seed=False)
        self.pid = mk_process()
        self.sid, self.nid = mk_source(self.pid, "GL extract.xlsx")

    def test_new_input_is_red_and_has_history(self):
        r = call(mat.h_get_maturity, (str(self.sid),))
        self.assertEqual(r["maturity"], "red")
        self.assertEqual([h["kind"] for h in r["history"]], ["added"])
        self.assertFalse(r["maturity_incomplete"])

    def test_set_stage_with_location_history_and_node_lookup(self):
        r = call(mat.h_set_maturity, (), {}, {"node_id": self.nid, "stage": "amber", "url": "https://x.sharepoint.com/a.xlsx",
                                             "note": "Saved to SharePoint"})
        self.assertEqual((r["result"], r["maturity"], r["from"]), ("moved", "amber", "red"))
        self.assertEqual(r["maturity_location"], "https://x.sharepoint.com/a.xlsx")
        self.assertEqual(r["warnings"], [])
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green", "table": "fin.gl", "connection": "prod-ds"})
        self.assertEqual(r["maturity"], "green")
        self.assertEqual(r["maturity_location"], "fin.gl · prod-ds")
        h = call(mat.h_get_maturity, (str(self.sid),))["history"]
        self.assertEqual([(x["from"], x["to"]) for x in h], [("amber", "green"), ("red", "amber"), (None, "red")])
        self.assertEqual(h[1]["note"], "Saved to SharePoint")
        self.assertEqual(h[1]["direction"], "forward")
        # going back is allowed and recorded
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "amber", "note": "warehouse load failed"})
        self.assertEqual(call(mat.h_get_maturity, (str(self.sid),))["history"][0]["direction"], "back")
        self.assertEqual(r["maturity_location"], "https://x.sharepoint.com/a.xlsx", "locations are kept when moving")

    def test_unchanged_and_details_update(self):
        call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "red", "workbook": "Ref.xlsx", "sheet": "TB"})
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "red", "workbook": "Ref.xlsx", "sheet": "TB"})
        self.assertEqual(r["result"], "unchanged")
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"sheet": "TB 2"})
        self.assertEqual(r["result"], "updated")
        self.assertEqual(r["maturity_location"], "Ref.xlsx › TB 2")

    def test_validation(self):
        for bad in ({"stage": "purple"}, {"stage": ""}, {"stage": "green", "system": "No Such System"}):
            with self.assertRaises(core.ApiError) as cm:
                call(mat.h_set_maturity, (str(self.sid),), {}, bad)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "SharePoint"})["maturity"], "amber")
        with self.assertRaises(core.ApiError):
            call(mat.h_get_maturity, (), {}, {})
        with self.assertRaises(core.ApiError) as cm:
            call(mat.h_get_maturity, ("9999",))
        self.assertEqual(cm.exception.status, 404)

    def test_incomplete_flag(self):
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "amber"})
        self.assertTrue(r["maturity_incomplete"])
        self.assertTrue(r["warnings"])
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green"})
        self.assertTrue(r["maturity_incomplete"])
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"table": "a.b"})
        self.assertFalse(r["maturity_incomplete"])

    def test_agent_change_is_proposed_user_change_is_not(self):
        call(mat.h_set_maturity, (str(self.sid),), {"_actor": ["copilot-excel-decomposer"]}, {"stage": "amber", "url": "u"})
        call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green", "table": "a.b"})
        ev = [(e["actor"], e["review_state"]) for e in core.connect().execute(
            "SELECT actor, review_state FROM lifecycle_events WHERE event = 'source_maturity_changed' ORDER BY id")]
        self.assertEqual(ev, [("copilot-excel-decomposer", "proposed"), ("user", None)])
        h = call(mat.h_get_maturity, (str(self.sid),))["history"]
        self.assertEqual(h[1]["by"], "copilot-excel-decomposer")

    def test_green_picks_up_the_warehouse_the_input_is_supplied_from(self):
        call(sysm.h_create_system, (), {}, {"name": "BigQ", "kind": "data_warehouse"})
        call(core.h_update_source, (str(self.sid),), {}, {"systems": ["BigQ"]})
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green", "table": "ds.t"})
        self.assertEqual(r["maturity_system"], "BigQ")
        r = call(mat.h_set_maturity, (str(self.sid),), {}, {"system": "BigQ"})
        self.assertEqual(r["maturity_system"], "BigQ")

    def test_eliminated_has_no_stage(self):
        call(core.h_eliminate_source, (str(self.sid),), {}, {"reason": "not needed"})
        with self.assertRaises(core.ApiError) as cm:
            call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "amber"})
        self.assertEqual(cm.exception.status, 409)
        s = call(mat.h_maturity_summary)
        self.assertEqual((s["overall"]["total"], s["overall"]["eliminated"]), (0, 1))

    def test_update_source_route_keeps_history_and_db_connection_turns_green(self):
        call(core.h_update_source, (str(self.sid),), {"_actor": ["bot"]}, {"maturity": "amber", "maturity_url": "p/q.xlsx",
                                                                          "maturity_note": "moved"})
        h = call(mat.h_get_maturity, (str(self.sid),))["history"]
        self.assertEqual((h[0]["to"], h[0]["note"], h[0]["by"]), ("amber", "moved", "bot"))
        call(core.h_update_source, (str(self.sid),), {}, {"source_kind": "db_connection"})
        r = call(mat.h_get_maturity, (str(self.sid),))
        self.assertEqual(r["maturity"], "green")
        self.assertEqual(r["history"][0]["note"], "Source is now a DB connection")

    def test_summary_lists_and_filters(self):
        s2, _ = mk_source(self.pid, "Second")
        s3, _ = mk_source(self.pid, "Third")
        call(mat.h_set_maturity, (str(s2),), {}, {"stage": "amber", "url": "u"})
        call(mat.h_set_maturity, (str(s3),), {}, {"stage": "green"})
        o = call(mat.h_maturity_summary)["overall"]
        self.assertEqual((o["red"], o["amber"], o["green"], o["total"], o["incomplete"]), (1, 1, 1, 3, 1))
        self.assertEqual(o["progress_pct"], 50)
        p2 = mk_process("Q")
        mk_source(p2, "Other process input")
        by = {x["process"]: x for x in call(mat.h_maturity_summary)["by_process"]}
        self.assertEqual((by["P"]["total"], by["Q"]["total"], by["Q"]["red"]), (3, 1, 1))
        one = call(mat.h_maturity_summary, (), {"process_id": [str(p2)]})["overall"]
        self.assertEqual(one["total"], 1)
        self.assertEqual([x["name"] for x in call(mat.h_list_maturity, (), {"stage": ["green"]})["inputs"]], ["Third"])
        self.assertEqual([x["name"] for x in call(mat.h_list_maturity, (), {"incomplete": ["1"]})["inputs"]], ["Third"])
        m = call(core.h_migration, (str(self.pid),))
        self.assertEqual(m["summary"]["maturity"]["by_process"][0]["total"], 3)
        self.assertTrue(all("maturity" in r and "maturity_short" in r for r in m["sources"]))

    def test_shared_input_is_as_mature_as_its_least_mature_copy(self):
        p2 = mk_process("Q")
        s2, _ = mk_source(p2, "GL extract.xlsx", file_name="gl_extract.xlsx")
        call(core.h_update_source, (str(self.sid),), {}, {"file_name": "gl_extract.xlsx"})
        call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green"})
        groups = ins.compute_source_usage(core.connect())["groups"]
        g = next(x for x in groups if len(x["members"]) == 2)
        self.assertEqual(g["maturity"], "red")
        call(mat.h_set_maturity, (str(s2),), {}, {"stage": "amber", "url": "u"})
        g = next(x for x in ins.compute_source_usage(core.connect())["groups"] if len(x["members"]) == 2)
        self.assertEqual(g["maturity"], "amber")
        ov = call(ins.h_overview)
        self.assertEqual(ov["summary"]["maturity"]["total"], 2)
        self.assertIn("maturity", ov["processes"][0])
        roll = call(sysm.h_system_rollup, (), {"all": ["1"]})
        self.assertIn("red", roll["unassigned"])

    def test_copy_import_and_structure_copy(self):
        call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "amber", "url": "https://x.sharepoint.com/f.xlsx", "note": "up"})
        full = call(core.h_duplicate_project, (str(self.pid),), {}, {"name": "Full copy"})[1]["id"]
        r = call(mat.h_list_maturity, (), {"process_id": [str(full)]})["inputs"][0]
        self.assertEqual((r["stage"], r["location"]), ("amber", "https://x.sharepoint.com/f.xlsx"))
        hist = call(mat.h_get_maturity, (str(r["source_id"]),))["history"]
        self.assertEqual([x["to"] for x in hist], ["amber", "red"], "history comes with a full copy")
        struct = call(core.h_duplicate_project, (str(self.pid),), {}, {"name": "Structure", "copy_mode": "structure"})[1]["id"]
        r = call(mat.h_list_maturity, (), {"process_id": [str(struct)]})["inputs"][0]
        self.assertEqual((r["stage"], r["location"]), ("red", ""), "a structure copy starts red with no locations")
        # export document carries the stage and the system by name
        conn = core.connect()
        sources, _, _, _ = core.load_extras(conn, self.pid)
        self.assertEqual(sources[0]["maturity"], "amber")
        self.assertEqual(len(sources[0]["maturity_history"]), 2)
        self.assertIn("maturity_system", sources[0])

    def test_graph_is_untouched(self):
        conn = core.connect()
        n = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        call(mat.h_set_maturity, (str(self.sid),), {}, {"stage": "green", "table": "a.b"})
        self.assertEqual(core.connect().execute("SELECT COUNT(*) FROM nodes").fetchone()[0], n)


class AppFixes(unittest.TestCase):
    "Changes after the end-to-end mock run: no server file paths to agents; approving an agent's system clears 'added by agent'."
    def setUp(self):
        new_db()
        core.init_db(seed=False)
        self.pid = mk_process()

    def test_schema_and_health_do_not_expose_the_database_path(self):
        import mcp_server as m
        db = core.DB_PATH
        for out in (m.run_tool("get_schema", {}, "copilot-excel-decomposer"), m.run_tool("health", {}, "copilot-excel-decomposer"),
                    call(core.h_schema), call(core.h_health)):
            text = json.dumps(out)
            self.assertNotIn("db_path", text)
            self.assertNotIn(db, text)
            self.assertNotIn(os.path.basename(db), text)
            self.assertNotIn(os.path.dirname(db), text)
        self.assertIn("node_types", m.run_tool("get_schema", {}, "x"))         # the rest of the schema is untouched
        self.assertNotIn("Automated Processes", json.dumps(m.TOOL_MAP["add_link"], default=str) + json.dumps(core.SOURCE_FIELDS, default=str))

    def test_approving_an_agent_proposed_system_clears_the_added_by_agent_flag(self):
        agent = {"_actor": ["copilot-excel-decomposer"]}
        call(sysm.h_create_system, (), agent, {"name": "Salesforce", "kind": "other", "process_id": self.pid})
        call(sysm.h_create_system, (), agent, {"name": "Anaplan", "process_id": self.pid})
        call(sysm.h_create_system, (), {}, {"name": "Workday", "kind": "other"})                  # a person's own: never flagged
        mine = ("Anaplan", "Salesforce", "Workday")
        flags = lambda: {x["name"]: x["agent_added"] for x in call(sysm.h_list_systems)["systems"] if x["name"] in mine}      # noqa: E731
        self.assertEqual(flags(), {"Anaplan": True, "Salesforce": True, "Workday": False})
        self.assertFalse(any(x["agent_added"] for x in call(sysm.h_list_systems)["systems"] if x["name"] not in mine))    # seeded ones never
        ev = core.connect().execute("SELECT id, detail FROM lifecycle_events WHERE event='system_added' AND review_state='proposed' ORDER BY id").fetchall()
        self.assertEqual(len(ev), 2)
        sf = [e["id"] for e in ev if "Salesforce" in e["detail"]][0]
        call(core.h_approve_event, (str(sf),), {}, {})
        self.assertEqual(flags(), {"Anaplan": True, "Salesforce": False, "Workday": False})       # only the approved one is cleared
        sf_id = [x["id"] for x in call(sysm.h_list_systems)["systems"] if x["name"] == "Salesforce"][0]
        self.assertFalse(call(sysm.h_get_system, (str(sf_id),))["system"]["agent_added"])
        call(core.h_approve_all, (str(self.pid),), {}, {})
        self.assertEqual(flags(), {"Anaplan": False, "Salesforce": False, "Workday": False})
        got = {x["name"]: x["created_by"] for x in call(sysm.h_list_systems)["systems"]}
        self.assertEqual(got["Salesforce"], "copilot-excel-decomposer")                        # provenance is kept

    def test_a_system_with_no_review_item_stays_flagged(self):
        call(sysm.h_create_system, (), {"_actor": ["copilot-excel-decomposer"]}, {"name": "Orphan"})     # no process context: nothing to approve
        self.assertTrue([x for x in call(sysm.h_list_systems)["systems"] if x["name"] == "Orphan"][0]["agent_added"])


class Mcp(unittest.TestCase):
    def test_tools_registered_and_kit_allowlists_in_sync(self):
        import mcp_server as m
        names = {t["name"] for t in m.TOOLS}
        for n in ("get_input_maturity", "set_input_maturity", "list_input_maturity", "maturity_summary"):
            self.assertIn(n, names)
        self.assertTrue(m.TOOL_MAP["get_input_maturity"]["read"])
        self.assertFalse(m.TOOL_MAP["set_input_maturity"]["read"])
        kit = os.path.join(ROOT, "agent-kit", "template")
        mcp = json.load(open(os.path.join(kit, ".mcp.json")))["mcpServers"]["flowKb"]["tools"]
        gh = json.load(open(os.path.join(kit, "docs", "github-coding-agent-mcp.json")))["mcpServers"]["flowKb"]["tools"]
        agent = open(os.path.join(kit, ".github", "agents", "excel-decomposer.agent.md")).read()
        head = agent.split("\n---\n")[0]
        ag = re.findall(r"flowKb/([a-z_]+)", head)
        self.assertEqual(sorted(mcp), sorted(gh))
        self.assertEqual(sorted(mcp), sorted(ag))
        self.assertEqual(len(mcp), len(set(mcp)))
        self.assertLessEqual(set(mcp), names, "every allowed tool exists on the server")
        self.assertNotIn("maturity_summary", mcp)       # cross-process: withheld from the agent

    def test_mcp_instructions_allow_ownership_emails(self):
        import mcp_server as m
        self.assertIn("work email addresses", m.INSTRUCTIONS)
        self.assertIn("owner, contact, email, recipient or address fields", m.INSTRUCTIONS)
        self.assertIn("Never send credentials", m.INSTRUCTIONS)
        self.assertNotIn("PII means stop", m.INSTRUCTIONS)

    def test_mcp_calls_go_through_the_same_handlers(self):
        import mcp_server as m
        new_db()
        core.init_db(seed=False)
        pid = mk_process()
        sid, nid = mk_source(pid, "X")
        r = m.run_tool("set_input_maturity", {"node_id": nid, "stage": "amber", "url": "u", "note": "n"}, "copilot-excel-decomposer")
        self.assertEqual(r["maturity"], "amber")
        g = m.run_tool("get_input_maturity", {"source_id": sid}, "x")
        self.assertEqual(g["history"][0]["by"], "copilot-excel-decomposer")
        ls = m.run_tool("list_input_maturity", {"process_id": pid, "stage": "amber"}, "x")
        self.assertEqual(len(ls["inputs"]), 1)
        self.assertEqual(m.run_tool("maturity_summary", {}, "x")["overall"]["amber"], 1)
        ev = core.connect().execute("SELECT review_state FROM lifecycle_events WHERE event='source_maturity_changed'").fetchone()
        self.assertEqual(ev[0], "proposed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
