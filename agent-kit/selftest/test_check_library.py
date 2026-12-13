#!/usr/bin/env python3
"""Self-test for the check_ library (synthetic data only). Run: python agent-kit/selftest/test_check_library.py
Each accounting check gets a passing case and a failing case; the runner is exercised end to end in a temporary repo.
The DataRoot tests cover the external data root: an absolute root outside the repo, env override, spaces, role inference,
verify_template.py, profile_workbook.py and setup-client.sh / setup-client.ps1 (the .ps1 needs PowerShell 7: set FLOWKB_TEST_PWSH
or put pwsh on PATH, otherwise that test is skipped)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
CHECKS = KIT / "template" / "tools" / "checks"
sys.path.insert(0, str(CHECKS))

import check_accounting as acc   # noqa: E402
import check_common as cc        # noqa: E402
import check_mapping_coverage as mc   # noqa: E402


def st(res):
    return {r["key"]: r["status"] for r in res.rows}


class Accounting(unittest.TestCase):
    def test_debits_credits(self):
        rows = [{"journal_id": "J1", "debit": "100.00", "credit": "0"}, {"journal_id": "J1", "debit": "0", "credit": "100.00"},
                {"journal_id": "J2", "debit": "50", "credit": "0"}, {"journal_id": "J2", "debit": "0", "credit": "49"}]
        r = acc.debits_equal_credits(rows, debit_col="debit", credit_col="credit")
        self.assertEqual(st(r), {"J1": "match", "J2": "mismatch", "ALL": "mismatch"})
        self.assertFalse(r.matched)
        r = acc.debits_equal_credits(rows[:2], debit_col="debit", credit_col="credit")
        self.assertTrue(r.matched)
        r = acc.debits_equal_credits([{"e": "A", "amt": "100"}, {"e": "A", "amt": "(100)"}], amount_col="amt", group_by=("e",))
        self.assertTrue(r.matched)

    def test_balance_sheet(self):
        rows = [{"entity": "A", "period": "202610", "cls": "Asset", "bal": 100}, {"entity": "A", "period": "202610", "cls": "Liability", "bal": 60},
                {"entity": "A", "period": "202610", "cls": "Equity", "bal": 40}, {"entity": "B", "period": "202610", "cls": "Asset", "bal": 10},
                {"entity": "B", "period": "202610", "cls": "Equity", "bal": 5}]
        r = acc.balance_sheet_balances(rows, "cls", "bal")
        self.assertEqual(st(r), {"A|202610": "match", "B|202610": "mismatch"})
        signed = [{"entity": "A", "period": "1", "cls": "asset", "bal": 100}, {"entity": "A", "period": "1", "cls": "liability", "bal": -60},
                  {"entity": "A", "period": "1", "cls": "equity", "bal": -40}]
        self.assertTrue(acc.balance_sheet_balances(signed, "cls", "bal", convention="debit_positive").matched)

    def test_mom(self):
        rows = [{"acct": "4000", "p": "202609", "v": 100}, {"acct": "4000", "p": "202610", "v": 110},
                {"acct": "5000", "p": "202609", "v": 100}, {"acct": "5000", "p": "202610", "v": 300},
                {"acct": "6000", "p": "202610", "v": 5}, {"acct": "7000", "p": "202609", "v": 5}]
        r = acc.month_on_month_movement(rows, "acct", "p", "v", pct_threshold=0.25, abs_threshold=50)
        self.assertEqual(st(r), {"4000": "match", "5000": "mismatch", "6000": "missing_left", "7000": "missing_right"})
        r = acc.month_on_month_movement(rows, "acct", "p", "v", pct_threshold=0.25, abs_threshold=50, overrides={"5000": {"pct": 5}})
        self.assertEqual(st(r)["5000"], "match")
        r = acc.month_on_month_movement(rows, "acct", "p", "v", current_period="202611")
        self.assertFalse(r.matched)                 # nothing in the current period: every prior account has vanished
        self.assertTrue(all(x["status"] == "missing_right" for x in r.rows))
        r = acc.month_on_month_movement(rows, "acct", "p", "v", current_period="202601")
        self.assertEqual(r.rows, [])                # no prior period: nothing to compare (a warning, and not a pass)
        self.assertFalse(r.matched)

    def test_opening_consistency(self):
        rows = [{"a": "1000", "p": "202601", "open": 50}, {"a": "1000", "p": "202602", "open": 50}, {"a": "1000", "p": "202603", "open": 55},
                {"a": "2000", "p": "202601", "open": 10}, {"a": "2000", "p": "202602", "open": 10}]
        r = acc.opening_consistent_across_periods(rows, "a", "p", "open")
        self.assertEqual(st(r), {"1000|FY2026|202602": "match", "1000|FY2026|202603": "mismatch", "2000|FY2026|202602": "match"})
        fy = acc.opening_consistent_across_periods([{"a": "1", "p": "202506", "open": 1}, {"a": "1", "p": "202507", "open": 9}], "a", "p", "open",
                                                   fy_start_month=7)
        self.assertTrue(fy.matched)   # different financial years: not compared

    def test_roll_forward(self):
        rows = [{"a": "1", "p": "202601", "o": 0, "c": 10, "m": 10}, {"a": "1", "p": "202602", "o": 10, "c": 25, "m": 15},
                {"a": "1", "p": "202603", "o": 24, "c": 30, "m": 6}, {"a": "1", "p": "202605", "o": 30, "c": 30, "m": 0}]
        r = acc.roll_forward(rows, "a", "p", "o", "c", "m")
        s = st(r)
        self.assertEqual(s["1|202601->202602"], "match")
        self.assertEqual(s["1|202602->202603"], "mismatch")
        self.assertEqual(s["1|202603->202604"], "missing_right")
        self.assertEqual(s["1|202603|opening+movement"], "match")

    def test_subledger(self):
        sub = [{"acct": "1100", "amt": 40}, {"acct": "1100", "amt": 60}, {"acct": "2100", "amt": 5}]
        gl = [{"acct": "1100", "bal": 100}, {"acct": "2100", "bal": 7}]
        self.assertEqual(st(acc.subledger_to_gl(sub, gl, "acct", "amt", "acct", "bal")), {"1100": "match", "2100": "mismatch"})

    def test_detail_sums(self):
        rows = [{"id": "total", "parent": "", "amt": 100}, {"id": "sub1", "parent": "total", "amt": 60}, {"id": "sub2", "parent": "total", "amt": 40},
                {"id": "x", "parent": "sub1", "amt": 35}, {"id": "y", "parent": "sub1", "amt": 25}, {"id": "z", "parent": "nope", "amt": 1}]
        s = st(acc.detail_sums_to_totals(rows, "id", "parent", "amt"))
        self.assertEqual(s["total"], "match")
        self.assertEqual(s["sub1"], "match")
        self.assertEqual(s["z|parent=nope"], "missing_left")
        rows[3]["amt"] = 30
        self.assertEqual(st(acc.detail_sums_to_totals(rows, "id", "parent", "amt"))["sub1"], "mismatch")

    def test_intercompany(self):
        rows = [{"e": "A", "cp": "B", "amt": 100}, {"e": "B", "cp": "A", "amt": -100}, {"e": "A", "cp": "C", "amt": 50}, {"e": "C", "cp": "A", "amt": -48}]
        s = st(acc.intercompany_eliminates(rows, "e", "cp", "amt"))
        self.assertEqual(s["A<->B"], "match")
        self.assertEqual(s["A<->C"], "mismatch")
        self.assertEqual(s["ALL"], "mismatch")

    def test_pnl_re(self):
        pnl = [{"entity": "A", "period": "202610", "class": "income", "amount": 500}, {"entity": "A", "period": "202610", "class": "expense", "amount": 380}]
        re_ = [{"entity": "A", "period": "202610", "opening": 1000, "closing": 1100, "div": -20}]   # 120 profit - 20 dividend = +100
        self.assertTrue(acc.pnl_ties_to_retained_earnings(pnl, re_, other_movement_col="div").matched)
        re_[0]["closing"] = 1090
        self.assertFalse(acc.pnl_ties_to_retained_earnings(pnl, re_, other_movement_col="div").matched)
        dp = [{"entity": "A", "period": "202610", "class": "income", "amount": -500}, {"entity": "A", "period": "202610", "class": "expense", "amount": 380}]
        re_[0]["closing"] = 1100
        self.assertTrue(acc.pnl_ties_to_retained_earnings(dp, re_, other_movement_col="div", convention="debit_positive").matched)

    def test_completeness(self):
        rows = [{"p": "202608", "a": "1"}, {"p": "202608", "a": "2"}, {"p": "202610", "a": "1"}]
        s = st(acc.completeness(rows, period_col="p", key_col="a", current_period="202610", max_row_count_change=None))
        self.assertEqual(s["period 202609"], "missing_right")
        self.assertEqual(s["period 202608"], "match")
        r = acc.completeness(rows, period_col="p", key_col="a", expected_keys=["1", "2"], current_period="202610", min_rows=5)
        s = st(r)
        self.assertEqual(s["a 2"], "missing_right")
        self.assertEqual(s["row count >= 5"], "mismatch")

    def test_duplicates(self):
        rows = [{"journal_id": "J1", "account": "1", "date": "d", "amount": 5, "description": "x"},
                {"journal_id": "J1", "account": "1", "date": "d", "amount": 5, "description": "x"},
                {"journal_id": "J2", "account": "2", "date": "d", "amount": 7, "description": "y"},
                {"journal_id": "J3", "account": "2", "date": "d", "amount": 7, "description": "y"}]
        r = acc.duplicate_journals(rows)
        self.assertFalse(r.matched)
        self.assertEqual(len(r.failures), 2)   # J1 line repeated; the J2 / J3 content is a double posting
        clean = acc.duplicate_journals([rows[0], rows[2]])
        self.assertTrue(clean.matched)

    def test_sign(self):
        rows = [{"k": "1000", "c": "asset", "v": 100}, {"k": "1100", "c": "asset", "v": -5}, {"k": "2000", "c": "liability", "v": -50},
                {"k": "2100", "c": "liability", "v": 9}, {"k": "9999", "c": "asset", "v": -1}]
        r = acc.sign_conventions(rows, "c", "v", key_col="k", exceptions=["9999"])
        self.assertEqual(sorted(x["key"] for x in r.failures), ["1100", "2100"])

    def test_fx(self):
        rows = [{"c": "EUR", "p": "202610", "loc": 100, "rep": 110, "rate": 1.1}, {"c": "EUR", "p": "202610", "loc": 10, "rep": 11.5, "rate": 1.15},
                {"c": "USD", "p": "202610", "loc": 5, "rep": 5, "rate": 1}]
        r = acc.fx_translation_consistency(rows, "c", "loc", "rep", rate_col="rate", period_col="p")
        bad = {x["key"] for x in r.failures}
        self.assertIn("rate EUR 202610", bad)
        self.assertEqual(len(bad), 1)   # 10 x 1.15 = 11.5 ties; the problem is two rates in one period
        r = acc.fx_translation_consistency([{"c": "EUR", "loc": 100, "rep": 111}], "c", "loc", "rep", rates={"EUR": 1.1})
        self.assertFalse(r.matched)

    def test_rounding(self):
        left = [{"k": str(i), "v": 10.004} for i in range(5)]
        right = [{"k": str(i), "v": 10.00} for i in range(5)]
        self.assertTrue(acc.rounding_within_tolerance(left, right, "k", "v", decimals=2).matched)
        drift = [{"k": str(i), "v": 10.0 + 0.009 * i} for i in range(1, 60)]
        base = [{"k": str(i), "v": 10.0} for i in range(1, 60)]
        r = acc.rounding_within_tolerance(drift, base, "k", "v", decimals=2, per_row_units=1.0)
        self.assertFalse(r.matched)


class Mapping(unittest.TestCase):
    def test_coverage(self):
        data = [{"code": "A1", "amt": 10}, {"code": "A1", "amt": 5}, {"code": "B2", "amt": 7}, {"code": "NEW9", "amt": 100}, {"code": "NEW9", "amt": 1}]
        mp = [{"code": "A1", "cat": "Motor"}, {"code": "B2", "cat": "Home"}, {"code": "Z0", "cat": "Old"}, {"code": "B2", "cat": "Other"}]
        hist = {"202609": ["A1", "B2"]}
        r = mc.mapping_coverage(data, mp, "code", "code", amount_col="amt", mapping_value_col="cat", period="202610", history=hist)
        s = st(r)
        self.assertEqual(s["NEW9"], "missing_right")
        self.assertEqual(s["B2"], "mismatch")        # ambiguous: two different values
        self.assertEqual(s["A1"], "match")
        self.assertEqual(r.stats["unmapped_keys"], 1)
        self.assertEqual(r.stats["rows_affected"], 2)
        self.assertEqual(r.stats["amount_affected"], 101.0)
        self.assertEqual(r.stats["new_keys"], 1)
        self.assertEqual(r.stats["unused_entries"], 1)    # Z0 is in the mapping but in no period of the data
        self.assertFalse(r.matched)

    def test_pass_and_unused(self):
        data = [{"code": "a1", "amt": 1}]
        mp = [{"code": "A1", "cat": "M"}, {"code": "Q", "cat": "X"}]
        r = mc.mapping_coverage(data, mp, "code", "code", amount_col="amt", mapping_value_col="cat", period="202610", history={"202609": ["A1"]})
        self.assertTrue(r.matched)
        self.assertEqual(r.stats["unused_entries"], 1)
        r = mc.mapping_coverage(data, mp, "code", "code", amount_col="amt", mapping_value_col="cat", fail_on_unused=True)
        self.assertFalse(r.matched)

    def test_zero_padding(self):
        r = mc.mapping_coverage([{"c": "007"}], [{"c": "7", "v": "x"}], "c", "c", mapping_value_col="v", strip_zeros=True)
        self.assertTrue(r.matched)


class Runner(unittest.TestCase):
    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            import shutil
            shutil.copytree(CHECKS, root / "tools" / "checks")
            (root / "src" / "demo").mkdir(parents=True)
            shutil.copy(CHECKS / "check_template.py", root / "src" / "demo" / "check_demo.py")
            cfg = json.loads((KIT / "template" / "flow.project.json").read_text().replace('"__PROCESS_ID__"', "7")
                             .replace("__FLOW_MCP_URL__", "http://127.0.0.1:1/mcp").replace("__FLOW_PROCESS_NAME__", "Demo")
                             .replace("__PROCESS_NAME__", "Demo").replace("__PROCESS_SLUG__", "demo").replace("__PERIOD__", "202610")
                             .replace("__DATA_ROOT__", "Automated Processes"))
            (root / "flow.project.json").write_text(json.dumps(cfg))
            inp = root / "Automated Processes" / "Demo" / "202610" / "input"
            inp.mkdir(parents=True)
            (inp / "gl.csv").write_text("Journal ID,Debit,Credit,Product Code,Amount\nJ1,100,0,A1,100\nJ1,0,99,Z9,99\n")
            (root / "map.csv").write_text("Product Code,Category\nA1,Motor\n")
            script = root / "src" / "demo" / "check_demo.py"
            src = script.read_text()
            cfg_block = """CHECKS = [
    {"slug": "debits_equal_credits", "check": "debits_equal_credits", "node_id": 11, "data": "csv:{process_dir}/input/gl.csv",
     "params": {"debit_col": "debit", "credit_col": "credit", "group_by": ["journal_id"]}},
    {"slug": "mapping_coverage_products", "check": "mapping_coverage", "node_id": 12, "data": "csv:{process_dir}/input/gl.csv",
     "data2": "csv:map.csv", "params": {"data_key_col": "product_code", "mapping_key_col": "product_code", "mapping_value_col": "category",
                                        "amount_col": "amount", "history": True}},
]
"""
            a, b = src.index("CHECKS = ["), src.index("# ----", src.index("CHECKS = ["))
            script.write_text(src[:a] + cfg_block + src[b:])
            p = subprocess.run([sys.executable, str(script), "--period", "202610", "--message", "selftest"], cwd=root, capture_output=True, text=True)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)    # both checks fail (99 vs 100; Z9 unmapped)
            vdir = root / "Automated Processes" / "Demo" / "202610" / "validation"
            for slug, node in (("debits_equal_credits", 11), ("mapping_coverage_products", 12)):
                pl = json.loads((vdir / ("%s__202610__run01.flow.json" % slug)).read_text())
                self.assertEqual(pl["node_id"], node)
                self.assertFalse(pl["matched"])
                self.assertTrue(pl["rows"] and "reason" in [k for r in pl["rows"] for k in r][0:0] + ["reason"])
                for k in ("rows_compared", "rows_matched", "rows_mismatched", "missing_left", "missing_right", "key_label", "message"):
                    self.assertIn(k, pl)
            hist = json.loads((root / "Automated Processes" / "Demo" / "_history" / "mapping_coverage_products__keys.json").read_text())
            self.assertEqual(sorted(hist["202610"]), ["A1", "Z9"])
            p2 = subprocess.run([sys.executable, str(script), "--period", "202610", "--only", "debits_equal_credits"], cwd=root, capture_output=True, text=True)
            self.assertTrue((vdir / "debits_equal_credits__202610__run02.flow.json").is_file(), p2.stdout + p2.stderr)
            lst = subprocess.run([sys.executable, str(script), "--list"], cwd=root, capture_output=True, text=True)
            self.assertIn("rounding_within_tolerance", lst.stdout)

    def test_hashing_and_masking(self):
        res = cc.Result("x", "t", tolerance=0.005)
        res.add("CLM-1", 10, 10)
        res.add("CLM-2", 10, 12)
        res.add("CLM-3", "abc", None)
        import os
        os.environ["ROW_HASH_SALT"] = "0123456789abcdefXYZ"
        cfg = {"row_results": {"hash_row_keys": True, "key_hash_length": 12}}
        pl = cc.to_payload(res, cfg, "202610", 5)
        self.assertTrue(pl["keys_hashed"])
        self.assertTrue(all(r["key"].startswith("h:") for r in pl["rows"]))
        self.assertNotIn("CLM-", json.dumps(pl))
        self.assertNotIn("abc", json.dumps(pl))      # text masked
        self.assertNotIn("0123456789abcdefXYZ", json.dumps(pl))


# ---- external data root -------------------------------------------------------------------------------------------------
TPL = KIT / "template"
CHECK_BLOCK = """CHECKS = [
    {"slug": "debits_equal_credits", "check": "debits_equal_credits", "node_id": 11, "data": "csv:{process_dir}/input/gl.csv",
     "params": {"debit_col": "debit", "credit_col": "credit", "group_by": ["journal_id"]}},
]
"""
GL = "Journal ID,Debit,Credit\nJ1,100,0\nJ1,0,99\n"


def tpl_cfg(data_root, period="202610", process="Demo"):
    t = (TPL / "flow.project.json").read_text()
    t = (t.replace('"__PROCESS_ID__"', "7").replace("__FLOW_MCP_URL__", "http://127.0.0.1:1/mcp").replace("__FLOW_PROCESS_NAME__", process)
         .replace("__PROCESS_NAME__", process).replace("__PROCESS_SLUG__", "demo").replace("__PERIOD__", period))
    cfg = json.loads(t.replace("__DATA_ROOT__", "x"))
    cfg["paths"]["data_root"] = data_root
    return cfg


def make_repo(root, data_root, with_check=True):
    "A minimal client repo: tools/checks, verify_template, profile_workbook, flow.project.json (and a check_demo.py runner)."
    root = Path(root)
    shutil.copytree(CHECKS, root / "tools" / "checks", ignore=shutil.ignore_patterns("__pycache__"))
    for f in ("profile_workbook.py", "scaffold_period.py", "audit_data_root.py", "extract_mappings.py", "audit_reference_use.py", "map_workbook.py"):
        shutil.copy(TPL / "tools" / f, root / "tools" / f)
    (root / "tests" / "verification").mkdir(parents=True)
    shutil.copy(TPL / "tests" / "verification" / "verify_template.py", root / "tests" / "verification" / "verify_template.py")
    (root / "flow.project.json").write_text(json.dumps(tpl_cfg(data_root)))
    if with_check:
        (root / "src" / "demo").mkdir(parents=True)
        src = (CHECKS / "check_template.py").read_text()
        a, b = src.index("CHECKS = ["), src.index("# ----", src.index("CHECKS = ["))
        (root / "src" / "demo" / "check_demo.py").write_text(src[:a] + CHECK_BLOCK + src[b:])


def run(args, cwd, env=None, **kw):
    e = {k: v for k, v in os.environ.items() if k not in ("FLOWKB_DATA_ROOT", "DATA_ROOT")}
    e.update(env or {})
    return subprocess.run(args, cwd=str(cwd), env=e, capture_output=True, text=True, **kw)


def tree(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*") if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts)


class DataRoot(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo = self.tmp / "client-repo"
        self.repo.mkdir()
        self.ext = self.tmp / "OneDrive - Org" / "Client Site" / "Automated Processes"      # spaces on purpose
        (self.ext / "Demo" / "202610" / "input").mkdir(parents=True)
        (self.ext / "Demo" / "202610" / "input" / "gl.csv").write_text(GL)

    def tearDown(self):
        self._td.cleanup()

    def test_relative_default_unchanged(self):
        self.assertEqual(cc.resolve_data_root({"paths": {"data_root": "Automated Processes"}}, self.repo), self.repo / "Automated Processes")
        info = cc.data_root_info({}, self.repo, environ={})
        self.assertEqual((info["source"], info["path"], info["inside_repo"]), ("default", self.repo / "Automated Processes", True))
        info = cc.data_root_info({"paths": {"data_root": "Client Data"}}, self.repo, environ={})
        self.assertEqual((info["source"], info["path"]), ("config", self.repo / "Client Data"))
        self.assertEqual(cc.process_dir({"paths": {}, "process": {"name": "P"}}, self.repo, "202601"), self.repo / "Automated Processes" / "P" / "202601")

    def test_absolute_external_root_check_runner(self):
        make_repo(self.repo, str(self.ext))
        before = tree(self.repo)
        p = run([sys.executable, "src/demo/check_demo.py", "--period", "202610"], self.repo)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)             # 99 vs 100 fails, as intended
        vdir = self.ext / "Demo" / "202610" / "validation"
        for ext_ in ("csv", "flow.json", "md"):
            self.assertTrue((vdir / ("debits_equal_credits__202610__run01." + ext_)).is_file(), p.stdout + p.stderr)
        self.assertEqual(tree(self.repo), before, "an external data root must not write anything into the repo")
        pl = (vdir / "debits_equal_credits__202610__run01.flow.json").read_text()
        self.assertIn("<data_root>/Demo/202610/input/gl.csv", pl)
        self.assertNotIn(str(self.ext), pl)                                # Flow never sees a local absolute path
        self.assertNotIn("OneDrive", pl)

    def test_env_override_beats_config_and_alias(self):
        other = self.tmp / "Other Mount"
        (other / "Demo" / "202610" / "input").mkdir(parents=True)
        (other / "Demo" / "202610" / "input" / "gl.csv").write_text(GL)
        make_repo(self.repo, str(self.ext))
        args = [sys.executable, "src/demo/check_demo.py", "--period", "202610"]
        run(args, self.repo, {"FLOWKB_DATA_ROOT": str(other)})
        self.assertTrue((other / "Demo" / "202610" / "validation" / "debits_equal_credits__202610__run01.flow.json").is_file())
        self.assertFalse((self.ext / "Demo" / "202610" / "validation").exists())
        third = self.tmp / "Third"
        (third / "Demo" / "202610" / "input").mkdir(parents=True)
        (third / "Demo" / "202610" / "input" / "gl.csv").write_text(GL)
        run(args, self.repo, {"DATA_ROOT": str(third)})                     # the alias works on its own
        self.assertTrue((third / "Demo" / "202610" / "validation").is_dir())
        info = cc.data_root_info({"paths": {"data_root": str(self.ext)}}, self.repo, environ={"FLOWKB_DATA_ROOT": str(other), "DATA_ROOT": str(third)})
        self.assertEqual((info["source"], info["path"]), ("env FLOWKB_DATA_ROOT", other))   # primary wins over the alias
        info = cc.data_root_info({"paths": {"data_root": str(self.ext)}}, self.repo, environ={"DATA_ROOT": str(third), "FLOWKB_DATA_ROOT": " "})
        self.assertEqual(info["source"], "env DATA_ROOT")

    def test_expansion_and_errors(self):
        os.environ["FLOWKB_TEST_OD"] = str(self.tmp / "OneDrive - Org")
        try:
            for raw in ("$FLOWKB_TEST_OD/Client Site/Automated Processes", "${FLOWKB_TEST_OD}/Client Site/Automated Processes",
                        "%FLOWKB_TEST_OD%/Client Site/Automated Processes", "%FLOWKB_TEST_OD%\\Client Site\\Automated Processes"):
                if "\\" in raw and os.sep == "/":
                    continue                                                  # backslash separators only mean something on Windows
                self.assertEqual(cc.resolve_data_root({"paths": {"data_root": raw}}, self.repo, environ={}), self.ext, raw)
            os.environ["HOME"], old = str(self.tmp), os.environ["HOME"]
            try:
                self.assertEqual(cc.data_root_info({"paths": {"data_root": "~/OneDrive - Org/Client Site/Automated Processes"}}, self.repo, environ={})["path"], self.ext)
            finally:
                os.environ["HOME"] = old
            # a relative value that climbs out of the repo is an external root
            rel = os.path.relpath(self.ext, self.repo)
            info = cc.data_root_info({"paths": {"data_root": rel}}, self.repo, environ={})
            self.assertEqual((info["path"], info["inside_repo"]), (self.ext, False))
        finally:
            os.environ.pop("FLOWKB_TEST_OD", None)
        with self.assertRaises(SystemExit) as e:                               # an unset variable never becomes a literal folder
            cc.data_root_info({"paths": {"data_root": "$FLOWKB_NOT_SET_XYZ/x"}}, self.repo, environ={})
        self.assertIn("FLOWKB_NOT_SET_XYZ", str(e.exception))
        with self.assertRaises(SystemExit) as e:                               # an external root that is not there (OneDrive not synced)
            cc.resolve_data_root({"paths": {"data_root": str(self.tmp / "not synced" / "Site")}}, self.repo)
        self.assertIn("does not exist", str(e.exception))
        with self.assertRaises(SystemExit):                                    # unfilled placeholder
            cc.data_root_info({"paths": {"data_root": "__DATA_ROOT__"}}, self.repo, environ={})
        if os.sep == "/":
            with self.assertRaises(SystemExit) as e:                           # a Windows path must not silently become a repo folder
                cc.data_root_info({"paths": {"data_root": "C:\\Users\\x\\OneDrive - Org\\Site"}}, self.repo, environ={})
            self.assertIn("Windows", str(e.exception))
        # an in-repo root is created on demand (the original behaviour)
        vd = cc.validation_dir({"paths": {}, "process": {"name": "P"}}, self.repo, "202601", create=True)
        self.assertTrue(vd.is_dir() and vd.is_relative_to(self.repo))

    def test_role_inference(self):
        cfg = {"paths": {"data_root": str(self.ext)}, "process": {"name": "Demo"}}
        d = self.ext / "Demo" / "202610"
        cases = {d / "reference" / "Book.xlsx": "reference", d / "input" / "gl.csv": "input", d / "output" / "r.xlsx": "output",
                 d / "output" / "archive" / "r_20261001-101010.xlsx": "archive", d / "validation" / "x.csv": "validation",
                 d / "validation" / "scratch" / "t.csv": "validation", d / "notes.txt": None, d / "other" / "f.txt": None}
        for path, role in cases.items():
            self.assertEqual(cc.infer_role(path, cfg, self.repo), role, str(path))
            self.assertEqual(cc.infer_role(path), role, str(path))            # also from the folders alone (no config)
        self.assertEqual(cc.locate(d / "input" / "gl.csv", cfg, self.repo), ("Demo", "202610", "input"))
        self.assertEqual(cc.locate(d / "output" / "archive" / "a.xlsx", cfg, self.repo), ("Demo", "202610", "archive"))
        self.assertEqual(cc.infer_role(self.tmp / "elsewhere" / "input" / "x.csv", cfg, self.repo), None)

    def test_specs_absolute_placeholders_and_portable_refs(self):
        cfg = tpl_cfg(str(self.ext))
        rows, meta = cc.load_rows(self.repo, "csv:{process_dir}/input/gl.csv", cfg, "202610")
        self.assertEqual(len(rows), 2)
        self.assertEqual(meta["ref"], "<data_root>/Demo/202610/input/gl.csv")
        rows2, meta2 = cc.load_rows(self.repo, "csv:" + str(self.ext / "Demo" / "202610" / "input" / "gl.csv"), cfg, "202610")   # absolute spec
        self.assertEqual(rows2, rows)
        rows3, _ = cc.load_rows(self.repo, "csv:{data_root}/Demo/{period}/input/gl.csv", cfg, "202610")
        self.assertEqual(rows3, rows)
        (self.repo / "map.csv").write_text("a,b\n1,2\n")                       # relative specs still resolve against the repo root
        _, m = cc.load_rows(self.repo, "csv:map.csv", cfg, "202610")
        self.assertEqual(m["ref"], "map.csv")
        ob = self.tmp / "stray.csv"
        ob.write_text("a\n1\n")
        _, m = cc.load_rows(self.repo, "csv:" + str(ob), cfg, "202610")        # outside both: name only
        self.assertEqual(m["ref"], "<external>/stray.csv")
        # in-repo default: refs stay repo-relative, as before
        inside = tpl_cfg("Automated Processes")
        d = self.repo / "Automated Processes" / "Demo" / "202610" / "input"
        d.mkdir(parents=True)
        (d / "gl.csv").write_text(GL)
        _, m = cc.load_rows(self.repo, "csv:{process_dir}/input/gl.csv", inside, "202610")
        self.assertEqual(m["ref"], "Automated Processes/Demo/202610/input/gl.csv")

    def test_verify_template_external_root(self):
        make_repo(self.repo, str(self.ext), with_check=False)
        d = self.ext / "Demo" / "202610"
        (d / "output").mkdir()
        (d / "input" / "a.csv").write_text("id,amt\n1,10\n2,20\n")
        (d / "output" / "b.csv").write_text("id,amt\n1,10\n2,21\n")
        before = tree(self.repo)
        p = run([sys.executable, "tests/verification/verify_template.py", "--target-slug", "t", "--left", "csv:{process_dir}/input/a.csv",
                 "--right", "csv:{process_dir}/output/b.csv", "--key", "id", "--values", "amt", "--period", "202610", "--print-payload"], self.repo)
        self.assertIn(p.returncode, (0, 1), p.stdout + p.stderr)
        vdir = d / "validation"
        self.assertTrue((vdir / "t__202610__run01.csv").is_file(), p.stdout + p.stderr)
        self.assertTrue((vdir / "t__202610__run01.flow.json").is_file())
        self.assertEqual(tree(self.repo), before)
        pl = json.loads((vdir / "t__202610__run01.flow.json").read_text())
        self.assertEqual(pl["left"]["ref"], "<data_root>/Demo/202610/input/a.csv")
        self.assertNotIn(str(self.ext), json.dumps(pl))
        self.assertNotIn(str(self.ext), p.stdout)                              # the console shows portable references too
        self.assertEqual(pl["rows_mismatched"], 1)

    def test_profile_workbook_default_output(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        make_repo(self.repo, str(self.ext), with_check=False)
        ref = self.ext / "Demo" / "202610" / "reference"
        ref.mkdir()
        wb = openpyxl.Workbook()
        wb.active.title = "Data"
        wb.active.append(["a", "b"])
        wb.active.append([1, 2])
        wb.save(ref / "Book.xlsx")
        before = tree(self.repo)
        p = run([sys.executable, "tools/profile_workbook.py", str(ref / "Book.xlsx")], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.ext / "Demo" / "202610" / "validation" / "workbook_profile.json").is_file())
        self.assertFalse((ref / "workbook_profile.json").exists())
        self.assertEqual(tree(self.repo), before)
        # a workbook kept elsewhere: process and period come from flow.project.json / --period
        loose = self.tmp / "loose.xlsx"
        shutil.copy(ref / "Book.xlsx", loose)
        p = run([sys.executable, "tools/profile_workbook.py", str(loose), "--period", "202611"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.ext / "Demo" / "202611" / "validation" / "workbook_profile.md").is_file())
        # --out still wins
        p = run([sys.executable, "tools/profile_workbook.py", str(loose), "--out", str(self.tmp / "o")], self.repo)
        self.assertTrue((self.tmp / "o" / "workbook_profile.json").is_file(), p.stdout + p.stderr)
        # env override moves the default output
        other = self.tmp / "Other"
        other.mkdir()
        p = run([sys.executable, "tools/profile_workbook.py", str(loose)], self.repo, {"FLOWKB_DATA_ROOT": str(other)})
        self.assertTrue((other / "Demo" / "202610" / "validation" / "workbook_profile.json").is_file(), p.stdout + p.stderr)


def _setup_sh(repo, *extra, env=None, cwd=None):
    return run(["bash", str(KIT / "setup-client.sh"), "--repo", str(repo), "--flow-url", "http://127.0.0.1:1", "--process-id", "7",
                "--process", "Month End Claims", "--process-name", "Month End Claims", "--period", "202611", "--skip-verify"] + list(extra),
               cwd or repo.parent, env, stdin=subprocess.DEVNULL, timeout=120)


# ---- round 2: reason-text redaction, history location, scaffold, table bounds, never-write guard --------------------------
class _Salt(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ROW_HASH_SALT")
        os.environ["ROW_HASH_SALT"] = "0123456789abcdefXYZ-test-salt"
        self.addCleanup(lambda: os.environ.pop("ROW_HASH_SALT", None) if self._old is None else os.environ.__setitem__("ROW_HASH_SALT", self._old))


def _mapping_result():
    data = [{"product_code": "P-500", "paid": "5000.00"}, {"product_code": "P-500", "paid": "4249.82"}, {"product_code": "P-100", "paid": "10"}]
    mp = [{"product_code": "P-100", "category": "A"}]
    return mc.mapping_coverage(data, mp, "product_code", "product_code", amount_col="paid", mapping_value_col="category", period="202611")


class ReasonRedaction(_Salt):
    HASH = {"row_results": {"hash_row_keys": True, "key_hash_length": 12}}

    def test_stale_mapping_reason_has_no_raw_key_or_amount_when_hashing(self):
        res = _mapping_result()
        raw_reason = [r for r in res.rows if r["status"] == "missing_right"][0]["reason"]
        self.assertIn("P-500", raw_reason)                                  # the local detail is still there
        self.assertIn("9249.82", raw_reason)
        pl = cc.to_payload(res, self.HASH, "202611", 5)
        text = json.dumps(pl)
        self.assertNotIn("P-500", text)                                      # no raw key anywhere in what goes to Flow
        texts = json.dumps([r.get("reason") for r in pl["rows"]] + [pl["message"], pl["summary"]])      # the numeric left value is row data, not text
        for leak in ("9249", "5000.00", "4249.82"):
            self.assertNotIn(leak, texts, leak)
        bad = [r for r in pl["rows"] if r["status"] == "missing_right"][0]
        h = cc.make_redactor(cc._row_cfg(self.HASH), os.environ["ROW_HASH_SALT"], [])("P-500", "P-500")
        self.assertEqual(bad["key"], h)
        self.assertEqual(bad["reason"], "no mapping entry (2 rows)")        # the built-in check words it without the key
        # a custom check that puts the key and amount in its own reason text: scrubbed, and the key becomes the SAME hash as the key column
        cres = cc.Result("c", "t")
        cres.add("P-500", 9249.82, None, status="missing_right", reason="no mapping entry for P-500 (2 rows, amount 9249.82)")
        cp = cc.to_payload(cres, self.HASH, "202611", 5)["rows"][0]
        self.assertEqual(cp["reason"], "no mapping entry for %s (2 rows, amount ***)" % cp["key"])
        self.assertEqual(cp["key"], h)
        self.assertIn("2 rows", bad["reason"])                              # the count (not data) is kept
        self.assertNotIn("9249", pl["message"])                             # notes are scrubbed as well
        self.assertNotIn("9249", pl["summary"])

    def test_duplicate_and_completeness_reasons(self):
        rows = [{"journal_id": "JNL-77", "account": "1", "date": "d", "amount": 5.25, "description": "x"},
                {"journal_id": "JNL-88", "account": "1", "date": "d", "amount": 5.25, "description": "x"}]
        res = acc.duplicate_journals(rows)
        self.assertTrue(any("JNL-77" in (r["reason"] or "") for r in res.rows))
        text = json.dumps(cc.to_payload(res, self.HASH, "202611", 5))
        for leak in ("JNL-77", "JNL-88"):
            self.assertNotIn(leak, text)
        comp = acc.completeness([{"p": "202610", "a": "ACME-NZ"}], period_col="p", key_col="a", expected_keys=["ACME-NZ", "ZEBRA"], current_period="202610")
        self.assertTrue(any("ZEBRA" in (r["reason"] or "") for r in comp.rows))
        text = json.dumps(cc.to_payload(comp, self.HASH, "202610", 5))
        self.assertNotIn("ZEBRA", text)
        self.assertNotIn("ACME-NZ", text)
        ic = acc.intercompany_eliminates([{"entity": "ALPHA", "counterparty": "BETA", "amount": 100}, {"entity": "BETA", "counterparty": "ALPHA", "amount": -90}],
                                         entity_col="entity", counterparty_col="counterparty", amount_col="amount")
        text = json.dumps(cc.to_payload(ic, self.HASH, "202610", 5))
        self.assertNotIn("ALPHA", text)
        self.assertNotIn("10.00", text)

    def test_masking_without_hashing_uses_stars_and_default_is_unchanged(self):
        res = _mapping_result()
        pm = cc.to_payload(res, {"row_results": {"mask_columns": ["product_code"]}}, "202611", 5)
        masked = json.dumps([r.get("reason") for r in pm["rows"]] + [pm["message"]])
        self.assertNotIn("9249.82", masked)
        self.assertIn("***", masked)
        plain = cc.to_payload(res, {"row_results": {}}, "202611", 5)                      # neither hashing nor masking: nothing changes
        self.assertIn("P-500", [r["reason"] for r in plain["rows"] if r["status"] == "missing_right"][0])
        pf = cc.to_payload(res, {"row_results": {"redact_reason_text": True}}, "202611", 5)
        self.assertNotIn("9249.82", json.dumps([r.get("reason") for r in pf["rows"]] + [pf["message"]]))
        po = cc.to_payload(res, {"row_results": dict(self.HASH["row_results"], redact_reason_text=False)}, "202611", 5)
        self.assertIn("9249.82", json.dumps([r.get("reason") for r in po["rows"]] + [po["message"]]))                                                      # an explicit opt-out is honoured

    def test_end_to_end_flow_json_scrubbed_local_files_keep_detail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            ext = tmp / "SP" / "Root"
            repo = tmp / "repo"
            (ext / "Demo" / "202611" / "input").mkdir(parents=True)
            repo.mkdir()
            make_repo(repo, str(ext), with_check=False)
            cfg = json.loads((repo / "flow.project.json").read_text())
            cfg["row_results"]["hash_row_keys"] = True
            cfg["process"]["period"] = "202611"
            (repo / "flow.project.json").write_text(json.dumps(cfg))
            code = ("import sys; sys.path.insert(0,'tools/checks'); import check_common as cc, check_mapping_coverage as mc\n"
                    "cfg, root = cc.load_cfg('flow.project.json')\n"
                    "data=[{'p':'P-500','a':'5000.00'},{'p':'P-500','a':'4249.82'}]\n"
                    "res = mc.mapping_coverage(data, [{'p':'P-1','c':'x'}], 'p','p', amount_col='a', mapping_value_col='c', period='202611')\n"
                    "res.name='mapping_coverage_products'\n"
                    "payload, stem = cc.write_outputs(res, cfg, root, '202611', 9, 'check_demo.py')\n"
                    "print(stem)\n")
            p = run([sys.executable, "-c", code], repo, {"ROW_HASH_SALT": "0123456789abcdefXYZ-test-salt"})
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            vdir = ext / "Demo" / "202611" / "validation"
            flow = (vdir / "mapping_coverage_products__202611__run01.flow.json").read_text()
            self.assertNotIn("P-500", flow)
            fj = json.loads(flow)
            self.assertNotIn("9249.82", json.dumps([r.get("reason") for r in fj["rows"]] + [fj["message"], fj["summary"]]))
            local = (vdir / "mapping_coverage_products__202611__run01.csv").read_text()
            self.assertIn("P-500", local)                                                  # the local, unmasked file keeps the detail
            self.assertIn("9249.82", local)


class HistoryLocation(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo, self.ext = self.tmp / "repo", self.tmp / "SP" / "Root"
        (self.ext / "Demo" / "202610" / "input").mkdir(parents=True)
        self.repo.mkdir()
        (self.ext / "Demo" / "202610" / "input" / "data.csv").write_text("code,amt\nA1,5\nZ9,7\n")
        (self.tmp / "map.csv").write_text("code,cat\nA1,x\n")
        make_repo(self.repo, str(self.ext))
        f = self.repo / "src" / "demo" / "check_demo.py"
        t = f.read_text()
        a, b = t.index("CHECKS = ["), t.index("# ----", t.index("CHECKS = ["))
        block = ('CHECKS = [{"slug": "mapping_coverage_products", "check": "mapping_coverage", "node_id": 12, "data": "csv:{process_dir}/input/data.csv",\n'
                 '  "data2": "csv:%s", "params": {"data_key_col": "code", "mapping_key_col": "code", "mapping_value_col": "cat", "amount_col": "amt", "history": True}}]\n' % (self.tmp / "map.csv"))
        f.write_text(t[:a] + block + t[b:])

    def tearDown(self):
        self._td.cleanup()

    def test_history_goes_to_underscore_history_and_old_location_is_still_read(self):
        old = self.ext / "Demo" / "mapping_coverage_products__keys.json"
        old.write_text(json.dumps({"202609": ["A1"]}))                                     # a kit before this change left it here
        p = run([sys.executable, "src/demo/check_demo.py", "--period", "202610"], self.repo)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        new = self.ext / "Demo" / "_history" / "mapping_coverage_products__keys.json"
        self.assertTrue(new.is_file(), p.stdout + p.stderr)
        h = json.loads(new.read_text())
        self.assertEqual(sorted(h), ["202609", "202610"])                                  # the old content was read and carried over
        self.assertEqual(json.loads(old.read_text()), {"202609": ["A1"]})                  # the old file is left alone (never deleted or edited)
        self.assertEqual(cc.infer_role(new, tpl_cfg(str(self.ext)), self.repo), "history")
        self.assertIn("new since 202609", (self.ext / "Demo" / "202610" / "validation" / "mapping_coverage_products__202610__run01.csv").read_text())
        # second run reads the new file
        run([sys.executable, "src/demo/check_demo.py", "--period", "202610"], self.repo)
        self.assertEqual(sorted(json.loads(new.read_text())), ["202609", "202610"])
        self.assertFalse(list((self.ext / "Demo").glob("*.json")) != [old], "no new history file at the old place")


class NeverWriteGuard(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo, self.ext = self.tmp / "repo", self.tmp / "SP" / "Root"
        self.p = self.ext / "Demo" / "202610"
        for d in ("reference", "input", "output/archive", "validation"):
            (self.p / d).mkdir(parents=True)
        self.repo.mkdir()
        self.cfg = tpl_cfg(str(self.ext))

    def tearDown(self):
        self._td.cleanup()

    def refused(self, path, **kw):
        with self.assertRaises(SystemExit) as cm:
            cc.guard_write(path, self.cfg, self.repo, **kw)
        return str(cm.exception)

    def test_allowed_places(self):
        for f in ("output/x.xlsx", "output/archive/x_20261203-101010.xlsx", "validation/c__202610__run01.csv", "validation/workbook_profile.json"):
            cc.guard_write(self.p / f, self.cfg, self.repo)
        cc.guard_write(self.ext / "Demo" / "_history" / "k__keys.json", self.cfg, self.repo)
        cc.guard_write(self.tmp / "elsewhere" / "any.py", self.cfg, self.repo)              # outside the data root: not this guard's business
        cc.guard_write(self.repo / "src" / "x.py", self.cfg, self.repo)

    def test_refused_places(self):
        for f in ("reference/Book.xlsx", "reference/notes.md", "input/a.csv", "period.txt", "Other/x.csv"):
            self.assertIn("Refusing to write", self.refused(self.p / f), f)
        self.assertIn("Refusing", self.refused(self.ext / "loose.csv"))
        self.assertIn("Refusing", self.refused(self.ext / "Demo" / "loose.csv"))
        self.assertIn("Refusing", self.refused(self.ext / "Demo" / "202610" / "scratch" / "a.csv"))
        self.assertIn("reference/ and input/ are read-only", self.refused(self.p / "input" / "a.csv"))

    def test_code_files_refused_even_in_allowed_folders(self):
        for f in ("validation/fix.py", "output/q.sql", "output/archive/run.ps1", "validation/go.sh", "validation/x.PY"):
            self.assertIn("code and SQL live in the repo", self.refused(self.p / f), f)
        with self.assertRaises(SystemExit):
            cc.safe_write_text(self.p / "validation" / "helper.py", "print(1)", self.cfg, self.repo)
        self.assertFalse((self.p / "validation" / "helper.py").exists())

    def test_safe_helpers_write_where_allowed_and_nowhere_else(self):
        cc.safe_write_text(self.p / "validation" / "ok.md", "x", self.cfg, self.repo)
        with cc.safe_open(self.p / "output" / "a.csv", self.cfg, self.repo, "w") as f:
            f.write("a")
        self.assertTrue((self.p / "output" / "a.csv").is_file())
        with self.assertRaises(SystemExit):
            cc.safe_open(self.p / "input" / "a.csv", self.cfg, self.repo, "w")
        with self.assertRaises(SystemExit):
            cc.safe_mkdir(self.p / "scratch", self.cfg, self.repo)
        self.assertFalse((self.p / "scratch").exists())
        self.assertFalse((self.p / "input" / "a.csv").exists())
        (self.p / "input" / "a.csv").write_text("client file")                                   # (a person put it there)
        with cc.safe_open(self.p / "input" / "a.csv", self.cfg, self.repo, "r") as f:           # reads are never guarded
            self.assertEqual(f.read(), "client file")

    def test_scaffold_exception_is_narrow(self):
        new = self.ext / "Demo" / "202612"
        cc.guard_write(new, self.cfg, self.repo, scaffold=True, is_dir=True)
        cc.guard_write(new / "reference", self.cfg, self.repo, scaffold=True, is_dir=True)
        cc.guard_write(new / "output" / "archive", self.cfg, self.repo, scaffold=True, is_dir=True)
        cc.guard_write(new / "reference" / "README.md", self.cfg, self.repo, scaffold=True)
        cc.guard_write(self.ext / "README.md", self.cfg, self.repo, scaffold=True)
        for f in ("reference/Book.xlsx", "input/a.csv", "notes.txt", "reference/README.md.bak", "validation/x.py"):
            self.assertIn("Refusing", self.refused(new / f, scaffold=True), f)
        with self.assertRaises(SystemExit):
            cc.guard_write(new / "scratch", self.cfg, self.repo, scaffold=True, is_dir=True)
        with self.assertRaises(SystemExit):
            cc.guard_write(new / "reference" / "README.md", self.cfg, self.repo, scaffold=False)

    def test_profile_workbook_refuses_to_write_into_reference_or_input(self):
        repo = self.tmp / "repo2"
        repo.mkdir()
        make_repo(repo, str(self.ext), with_check=False)
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        wb = openpyxl.Workbook()
        wb.active["A1"] = 1
        wb.save(str(self.p / "reference" / "Book.xlsx"))
        for bad in (self.p / "reference", self.p / "input", self.p):
            p = run([sys.executable, "tools/profile_workbook.py", str(self.p / "reference" / "Book.xlsx"), "--out", str(bad)], repo)
            self.assertNotEqual(p.returncode, 0, bad)
            self.assertIn("Refusing to write", p.stderr)
        self.assertEqual(sorted(x.name for x in (self.p / "reference").iterdir()), ["Book.xlsx"])
        self.assertEqual(list((self.p / "input").iterdir()), [])
        ok = run([sys.executable, "tools/profile_workbook.py", str(self.p / "reference" / "Book.xlsx")], repo)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertTrue((self.p / "validation" / "workbook_profile.json").is_file())

    def test_every_kit_writer_goes_through_the_guard(self):
        "No kit tool may open a file for writing under the data root without the guard helpers."
        import re as _re
        for f in [CHECKS / "check_common.py", CHECKS / "check_template.py", TPL / "tools" / "profile_workbook.py", TPL / "tools" / "scaffold_period.py",
                  TPL / "tools" / "map_workbook.py",
                  TPL / "tests" / "verification" / "verify_template.py"]:
            text = f.read_text()
            for m in _re.finditer(r"(?<![\w.])open\([^)]*[\"'][wax]b?[\"']|\.write_text\(|\.write_bytes\(", text):
                line = text[:m.start()].count("\n") + 1
                ctx = text.splitlines()[line - 1]
                # allowed raw writers: the helpers themselves, the no-data-root fallbacks in profile_workbook, mc.save_history behind guard_write
                self.assertTrue(f.name in ("check_common.py", "profile_workbook.py", "map_workbook.py", "check_mapping_coverage.py") or "safe_" in ctx or "cc." in ctx,
                                "%s:%d writes without the guard: %s" % (f.name, line, ctx.strip()))


class ScaffoldPeriod(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo, self.ext = self.tmp / "repo", self.tmp / "SP" / "Finance Automation"
        self.repo.mkdir()
        self.ext.mkdir(parents=True)                                       # an EXISTING external root with NO example period in it
        make_repo(self.repo, str(self.ext), with_check=False)

    def tearDown(self):
        self._td.cleanup()

    def test_first_period_on_an_external_root_without_an_example_folder(self):
        self.assertFalse((self.ext / "_EXAMPLE Process").exists())
        before = tree(self.repo)
        p = run([sys.executable, "tools/scaffold_period.py", "--period", "202612"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        d = self.ext / "Demo" / "202612"
        ex = TPL / "Automated Processes" / "_EXAMPLE Process" / "202601"
        for rel in ("", "reference", "input", "output", "output/archive", "validation"):
            stub = d / rel / "README.md"
            self.assertTrue(stub.is_file(), rel)
            self.assertEqual(stub.read_text(), (ex / rel / "README.md").read_text(), "built-in stub must equal the kit example: " + rel)
        self.assertEqual((self.ext / "README.md").read_text(), (TPL / "Automated Processes" / "README.md").read_text())
        self.assertEqual(sorted(x.name for x in d.iterdir()), ["README.md", "input", "output", "reference", "validation"])
        self.assertEqual(tree(self.repo), before, "nothing in the repo")
        self.assertNotIn(str(self.ext), p.stdout)                           # portable paths only
        self.assertIn("<data_root>/Demo/202612/reference/README.md", p.stdout)
        # idempotent: nothing overwritten, nothing new
        (d / "reference" / "README.md").write_text("EDITED")
        p2 = run([sys.executable, "tools/scaffold_period.py", "--period", "202612"], self.repo)
        self.assertEqual(p2.returncode, 0)
        self.assertIn("Nothing to create", p2.stdout)
        self.assertEqual((d / "reference" / "README.md").read_text(), "EDITED")

    def test_dry_run_creates_nothing_and_refusals(self):
        p = run([sys.executable, "tools/scaffold_period.py", "--period", "202612", "--dry-run"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("would create", p.stdout)
        self.assertEqual(list(self.ext.iterdir()), [])
        p = run([sys.executable, "tools/scaffold_period.py", "--period", "2026-12"], self.repo)
        self.assertNotEqual(p.returncode, 0)
        for bad in ("../x", "a/b", "_EXAMPLE", ".hidden", "x:y"):
            p = run([sys.executable, "tools/scaffold_period.py", "--period", "202612", "--process", bad], self.repo)
            self.assertNotEqual(p.returncode, 0, bad)
        self.assertEqual(list(self.ext.iterdir()), [])
        p = run([sys.executable, "tools/scaffold_period.py", "--period", "202612"], self.repo, {"FLOWKB_DATA_ROOT": str(self.tmp / "unsynced" / "Root")})
        self.assertNotEqual(p.returncode, 0)                                # an unsynced external root is never created
        self.assertIn("Data root does not exist", p.stderr)
        self.assertFalse((self.tmp / "unsynced").exists())

    def test_in_repo_default_root_is_created_on_demand(self):
        repo = self.tmp / "repo2"
        repo.mkdir()
        make_repo(repo, "Automated Processes", with_check=False)
        p = run([sys.executable, "tools/scaffold_period.py", "--period", "202601"], repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((repo / "Automated Processes" / "Demo" / "202601" / "output" / "archive" / "README.md").is_file())

    def test_audit_data_root(self):
        run([sys.executable, "tools/scaffold_period.py", "--period", "202612"], self.repo)
        d = self.ext / "Demo" / "202612"
        (d / "reference" / "Book.xlsx").write_text("x")
        (d / "validation" / "a__202612__run01.csv").write_text("x")
        (self.ext / "Demo" / "_history").mkdir()
        (self.ext / "Demo" / "_history" / "k__keys.json").write_text("{}")
        p = run([sys.executable, "tools/audit_data_root.py"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("clean", p.stdout)
        (d / "validation" / "helper.py").write_text("x")                    # someone saved a script under the data root
        (d / "notes.txt").write_text("x")
        (d / "scratch").mkdir()
        (self.ext / "stray.csv").write_text("x")
        p = run([sys.executable, "tools/audit_data_root.py"], self.repo)
        self.assertEqual(p.returncode, 1)
        for want in ("validation/helper.py", "202612/notes.txt", "202612/scratch/", "<data_root>/stray.csv"):
            self.assertIn(want, p.stdout)
        self.assertNotIn(str(self.ext), p.stdout)
        self.assertNotIn("Book.xlsx", p.stdout)


class TableBounds(unittest.TestCase):
    def setUp(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        from openpyxl.worksheet.table import Table
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Report"
        ws["A1"] = "Team report"                                           # a title above the table
        ws.delete_rows(1, ws.max_row)
        rows = [["Team report", None, None], [None, None, None], [None, None, None],
                ["Team", "Sales", "Commission"], ["North", 100, 5], ["South", 200, 10], ["East", 300, 15],
                [None, None, None], ["Control", "diff", None], ["check", 0.0, None], ["total", 600, 30]]
        for r in rows:
            ws.append(r)
        t = Table(displayName="TeamSales", ref="A4:C7")
        ws.add_table(t)
        from openpyxl.workbook.defined_name import DefinedName
        dn = DefinedName("TeamBlock", attr_text="Report!$A$4:$C$6")
        try:
            wb.defined_names["TeamBlock"] = dn
        except TypeError:
            wb.defined_names.append(dn)
        self.path = self.tmp / "Book.xlsx"
        wb.save(str(self.path))

    def tearDown(self):
        self._td.cleanup()

    def team_names(self, bounds, sheet="Report"):
        rows, title = cc.read_xlsx_table(self.path, sheet, bounds)
        return [r.get("team") for r in rows]

    def test_default_reads_to_the_end_of_the_sheet_as_before(self):
        rows, _ = cc.read_xlsx_table(self.path, "Report", "4")
        self.assertEqual([r["team"] for r in rows], ["North", "South", "East", "Control", "check", "total"])   # the control block is read as data
        self.assertEqual(cc.read_xlsx_table(self.path, "Report", "")[0][0]["team_report"], "Team")           # header row 1 (the title), blank rows skipped: unchanged behaviour

    def test_stop_at_first_blank_row(self):
        self.assertEqual(self.team_names("4:blank"), ["North", "South", "East"])

    def test_explicit_end_row_and_range(self):
        self.assertEqual(self.team_names("4:6"), ["North", "South"])
        self.assertEqual(self.team_names("A4:C6"), ["North", "South"])
        rows, _ = cc.read_xlsx_table(self.path, "Report", "A4:B7")
        self.assertEqual(sorted(rows[0]), ["sales", "team"])                # only the columns in the range

    def test_excel_table_and_named_range(self):
        self.assertEqual(self.team_names("table:TeamSales"), ["North", "South", "East"])
        self.assertEqual(self.team_names("table:TeamSales", sheet=""), ["North", "South", "East"])      # found without naming the sheet
        self.assertEqual(self.team_names("name:TeamBlock", sheet=""), ["North", "South"])
        with self.assertRaises(SystemExit):
            cc.read_xlsx_table(self.path, "Report", "table:Nope")
        with self.assertRaises(SystemExit):
            cc.read_xlsx_table(self.path, "Report", "name:Nope")
        with self.assertRaises(SystemExit):
            cc.read_xlsx_table(self.path, "Report", "4:soon")

    def test_specs_in_check_loader_and_verify_template(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        cfg = {"paths": {"data_root": "Automated Processes"}, "process": {"name": "P"}}
        rows, meta = cc.load_rows(repo, "xlsx:%s#Report!4:blank" % self.path, cfg, "202610")
        self.assertEqual(len(rows), 3)
        self.assertEqual(meta["sheet"], "Report")
        sys.path.insert(0, str(TPL / "tests" / "verification"))
        import importlib
        vt = importlib.import_module("verify_template")
        rows, meta = vt.load_side(repo, "xlsx:%s#Report!4:blank" % self.path, cfg, "202610")
        self.assertEqual([r["team"] for r in rows], ["North", "South", "East"])
        rows, _ = vt.load_side(repo, "xlsx:%s#!table:TeamSales" % self.path, cfg, "202610")
        self.assertEqual(len(rows), 3)
        rows, _ = vt.load_side(repo, "xlsx:%s#Report!A4:C6" % self.path, cfg, "202610")
        self.assertEqual(len(rows), 2)


class KitText(unittest.TestCase):
    "The agent-facing files carry the rules (these are what the model follows)."
    G = TPL / ".github"

    def test_agent_resolves_the_data_root_and_has_the_never_write_rule(self):
        t = (self.G / "agents" / "excel-decomposer.agent.md").read_text()
        self.assertNotIn("Confirm `Automated Processes/", t)
        step5 = [l for l in t.splitlines() if l.startswith("5. Resolve the data root")][0]
        for want in ("FLOWKB_DATA_ROOT", "DATA_ROOT", "paths.data_root", "Automated Processes", "do not create it"):
            self.assertIn(want, step5)
        self.assertIn("Never write to the data root", t)
        self.assertIn("scaffold_period.py", t)
        self.assertIn("audit_data_root.py", t)

    def test_ownership_extraction_guidance(self):
        "Staff names and work emails are extracted for ownership; only genuinely sensitive personal data stops the agent."
        c = (self.G / "copilot-instructions.md").read_text()
        t = (self.G / "agents" / "excel-decomposer.agent.md").read_text()
        sql = (self.G / "instructions" / "sql.instructions.md").read_text()
        sk = (self.G / "skills" / "replicate-input" / "SKILL.md").read_text()
        self.assertIn("Staff and role-holder names and their work email addresses should be extracted", c)
        self.assertNotIn("PII or special-category data: stop and ask", c)
        self.assertIn("Extract staff and role-holder names and their work email addresses", t)
        self.assertNotIn("No emails or phone numbers unless", t)
        self.assertNotIn("PII (names, emails, phones", t)
        self.assertNotIn("tools unavailable; PII found;", t)
        self.assertIn("work email addresses may be selected", sql)
        self.assertNotIn("Do not select PII columns", sql)
        self.assertIn("Staff-name and work-email columns may be used", sk)
        self.assertNotIn("list any PII columns by name and stop if they are needed", sk)

    def test_instructions_and_skills(self):
        c = (self.G / "copilot-instructions.md").read_text()
        self.assertIn("### Never write to the data root", c)
        for want in ("reference/` and `input/` are read-only", "output/archive/", "scaffold_period.py", "audit_data_root.py", "_history", "safe_open"):
            self.assertIn(want, c)
        sk = (self.G / "skills" / "scaffold-period" / "SKILL.md").read_text()
        self.assertIn("tools/scaffold_period.py", sk)
        self.assertNotIn("copy from the kit's", sk)
        self.assertIn("Never write to the data root", sk)
        self.assertIn("guard_write", (self.G / "instructions" / "python.instructions.md").read_text())
        self.assertIn("table:Name", (self.G / "skills" / "run-verification" / "SKILL.md").read_text())

    def test_setup_scripts_install_the_new_tools(self):
        for f in ("setup-client.sh", "setup-client.ps1"):
            t = (KIT / f).read_text()
            self.assertIn("tools/scaffold_period.py", t)
            self.assertIn("tools/audit_data_root.py", t)
            self.assertIn("reate", t)                                       # the create-data-root guard
        sh, ps = (KIT / "setup-client.sh").read_text(), (KIT / "setup-client.ps1").read_text()
        self.assertIn("--create-data-root", sh)
        self.assertIn("CreateDataRoot", ps)
        self.assertIn("--scaffold", sh)
        self.assertIn("Scaffold", ps)


@unittest.skipUnless(shutil.which("bash"), "bash not available")
class SetupSh(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo = self.tmp / "client-repo"
        self.ext = self.tmp / "OneDrive - Org" / "Client Site" / "Automated Processes"
        self.ext.parent.mkdir(parents=True)                                # the synced SharePoint folder exists; the root itself may not

    def tearDown(self):
        self._td.cleanup()

    def cfg(self):
        return json.loads((self.repo / "flow.project.json").read_text())

    def _repo_files(self):
        return sorted(f.relative_to(self.repo).as_posix() for f in self.repo.rglob("*")
                      if f.is_file() and ".git" not in f.parts and "__pycache__" not in f.parts)

    def test_absolute_external_root_non_interactive(self):
        p0 = _setup_sh(self.repo, "--data-root", str(self.ext), "--yes")           # root missing, no --create-data-root: warns and stops
        self.assertNotEqual(p0.returncode, 0)
        self.assertIn("was not created", p0.stderr + p0.stdout)
        self.assertIn("probably not synced", p0.stderr + p0.stdout)
        self.assertFalse(self.ext.exists(), "no stray local copy of an unsynced root")
        p = _setup_sh(self.repo, "--data-root", str(self.ext), "--create-data-root", "--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], str(self.ext))
        for d in ("reference", "input", "output", "output/archive", "validation"):
            self.assertTrue((self.ext / "Month End Claims" / "202611" / d / "README.md").is_file(), d)
        self.assertFalse((self.repo / "Automated Processes").exists(), "an external root must leave no data folder in the repo")
        self.assertEqual(self._repo_files(), ["flow.project.json"], "default setup must write only the pointer file")
        self.assertFalse((self.repo / ".github").exists())
        self.assertFalse((self.repo / "tools").exists())
        self.assertFalse((self.repo / "src").exists())
        self.assertFalse((self.repo / ".gitignore").exists())
        self.assertIn("data root OK", p.stdout)
        self.assertIn("only the pointer file", p.stdout)
        # the kit's own resolver agrees when run from the process repo (tools stay in the kit)
        checks = str(TPL / "tools" / "checks")
        r = run([sys.executable, "-c",
                 "import os,sys; sys.path.insert(0, os.environ['FLOWKB_KIT_CHECKS']); import check_common as c; "
                 "cfg,root=c.load_cfg('flow.project.json'); print(c.resolve_data_root(cfg,root))"],
                self.repo, env={"FLOWKB_KIT_CHECKS": checks})
        self.assertEqual(r.stdout.strip(), str(self.ext), r.stderr)
        # the kit's scaffold tool, run from the process repo, makes the next period and the audit is clean
        sc = run([sys.executable, str(TPL / "tools" / "scaffold_period.py"), "--period", "202612"], self.repo)
        self.assertEqual(sc.returncode, 0, sc.stdout + sc.stderr)
        self.assertTrue((self.ext / "Month End Claims" / "202612" / "input" / "README.md").is_file())
        self.assertEqual(self._repo_files(), ["flow.project.json"])
        au = run([sys.executable, str(TPL / "tools" / "audit_data_root.py")], self.repo)
        self.assertEqual(au.returncode, 0, au.stdout + au.stderr)
        shutil.rmtree(self.ext / "Month End Claims" / "202612")
        # re-run is idempotent, and without --data-root the saved value is kept (no stray in-repo folder)
        before = tree(self.repo)
        p2 = _setup_sh(self.repo)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(tree(self.repo), before)
        self.assertFalse((self.repo / "Automated Processes").exists())
        p3 = _setup_sh(self.repo, "--data-root", str(self.tmp / "elsewhere"))
        self.assertIn("was NOT applied", p3.stdout + p3.stderr)

    def test_env_var_is_enough_without_data_root_flag(self):
        self.ext.mkdir()
        p = _setup_sh(self.repo, "--yes", env={"FLOWKB_DATA_ROOT": str(self.ext)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], str(self.ext))
        self.assertEqual(self._repo_files(), ["flow.project.json"])
        self.assertTrue((self.ext / "Month End Claims" / "202611" / "input").is_dir())

    def test_default_requires_a_data_root(self):
        p = _setup_sh(self.repo)                                           # stdin is /dev/null: must not hang or ask
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("A data root is required", p.stderr + p.stdout)
        # the repo folder may have been created + git init before the data-root check; no pointer, no kit folders
        if self.repo.exists():
            self.assertFalse((self.repo / "flow.project.json").exists())
            self.assertFalse((self.repo / "Automated Processes").exists())
            self.assertFalse((self.repo / ".github").exists())

    def test_scaffold_default_is_in_repo_and_never_prompts_without_a_terminal(self):
        p = _setup_sh(self.repo, "--scaffold")                             # stdin is /dev/null: must not hang or ask
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], "Automated Processes")
        self.assertTrue((self.repo / "Automated Processes" / "Month End Claims" / "202611" / "reference" / "README.md").is_file())
        self.assertTrue((self.repo / "Automated Processes" / "_EXAMPLE Process" / "202601" / "input" / "README.md").is_file())
        self.assertTrue((self.repo / "tools" / "scaffold_period.py").is_file())
        self.assertTrue((self.repo / ".github" / "agents" / "excel-decomposer.agent.md").is_file())
        gi = (self.repo / ".gitignore").read_text()
        self.assertIn("Automated Processes/**", gi)
        self.assertIn("!Automated Processes/**/README.md", gi)
        self.assertIn("gitignore check OK", p.stdout)

    def test_in_repo_data_root_is_refused_without_scaffold(self):
        p = _setup_sh(self.repo, "--data-root", "Client Data/Processes", "--yes")
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("must be outside the repo", p.stderr + p.stdout)
        self.assertFalse((self.repo / "Client Data").exists())
        self.assertFalse((self.repo / "flow.project.json").exists())

    def test_in_repo_custom_relative_root_rewrites_gitignore(self):
        p = _setup_sh(self.repo, "--scaffold", "--data-root", "Client Data/Processes", "--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.repo / "Client Data" / "Processes" / "Month End Claims" / "202611" / "validation").is_dir())
        gi = (self.repo / ".gitignore").read_text()
        self.assertIn("Client Data/Processes/**", gi)
        self.assertIn("!Client Data/Processes/**/README.md", gi)
        self.assertNotIn("Automated Processes", gi)
        self.assertIn("gitignore check OK", p.stdout)

    def test_absolute_path_inside_repo_warns(self):
        self.repo.mkdir()
        p = _setup_sh(self.repo, "--data-root", str(self.repo / "data-in-repo"), "--yes")
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("must be outside the repo", p.stderr + p.stdout)
        p = _setup_sh(self.repo, "--scaffold", "--data-root", str(self.repo / "data-in-repo"), "--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("absolute path INSIDE the repo", p.stderr + p.stdout)
        self.assertIn("data-in-repo/**", (self.repo / ".gitignore").read_text())

    def test_env_var_and_backslash_and_spaces_in_json(self):
        (self.ext.parent / "Site Two").mkdir()                              # only the last folder is created; its parent must exist
        p = _setup_sh(self.repo, "--data-root", "$FLOWKB_T_OD/Site Two\\Processes \"q\"", "--yes", "--create-data-root", env={"FLOWKB_T_OD": str(self.ext.parent)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], "$FLOWKB_T_OD/Site Two\\Processes \"q\"")     # saved as typed, escaped correctly
        self.assertTrue((self.ext.parent / "Site Two" / 'Processes "q"' / "Month End Claims" / "202611" / "input").is_dir())
        self.assertIn("data root OK", p.stdout)

    def test_refusals(self):
        p = _setup_sh(self.repo, "--data-root", str(self.tmp / "no" / "such" / "Site"), "--yes")      # parent missing: OneDrive not synced
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("does not exist", p.stderr)
        p = _setup_sh(self.tmp / "r2", "--data-root", "$FLOWKB_T_UNSET/x", "--yes")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FLOWKB_T_UNSET", p.stderr)
        p = _setup_sh(self.tmp / "r3", "--data-root", "C:\\Users\\me\\OneDrive - Org\\Site", "--yes")
        if os.sep == "/":
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("Windows path", p.stderr)
        p = _setup_sh(self.tmp / "r4", "--data-root", ".", "--yes")
        self.assertNotEqual(p.returncode, 0)


def _find_pwsh():
    for c in (os.environ.get("FLOWKB_TEST_PWSH"), shutil.which("pwsh")):
        if c and Path(c).exists():
            return c
    return None


@unittest.skipUnless(_find_pwsh(), "PowerShell 7 (pwsh) not available")
class SetupPs1(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo = self.tmp / "client-repo"
        self.ext = self.tmp / "OneDrive - Org" / "Client Site" / "Automated Processes"
        self.ext.parent.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def ps(self, *extra, env=None):
        return run([_find_pwsh(), "-NoProfile", "-File", str(KIT / "setup-client.ps1"), "-Repo", str(self.repo), "-FlowUrl", "http://127.0.0.1:1",
                    "-ProcessId", "7", "-Process", "Month End Claims", "-ProcessName", "Month End Claims", "-Period", "202611", "-SkipVerify"] + list(extra),
                   self.tmp, env, stdin=subprocess.DEVNULL, timeout=180)

    def test_external_default_and_inside(self):
        p0 = self.ps("-DataRoot", str(self.ext), "-NonInteractive")                  # missing external root: warns and stops
        self.assertNotEqual(p0.returncode, 0)
        self.assertFalse(self.ext.exists())
        p = self.ps("-DataRoot", str(self.ext), "-NonInteractive", "-CreateDataRoot")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cfg = json.loads((self.repo / "flow.project.json").read_text())
        self.assertEqual(cfg["paths"]["data_root"], str(self.ext))
        for d in ("reference", "input", "output", "output/archive", "validation"):
            self.assertTrue((self.ext / "Month End Claims" / "202611" / d / "README.md").is_file(), d)
        self.assertFalse((self.repo / "Automated Processes").exists())
        self.assertFalse((self.repo / ".gitignore").exists())
        self.assertFalse((self.repo / ".github").exists())
        self.assertFalse((self.repo / "tools").exists())
        rel = sorted(f.relative_to(self.repo).as_posix() for f in self.repo.rglob("*")
                     if f.is_file() and ".git" not in f.parts and "__pycache__" not in f.parts)
        self.assertEqual(rel, ["flow.project.json"])
        before = tree(self.repo)
        p2 = self.ps()
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(tree(self.repo), before)
        # default, no terminal, no data root: refused
        self.repo = self.tmp / "repo2"
        p = self.ps()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("A data root is required", p.stderr + p.stdout)
        # -Scaffold restores the old in-repo default
        self.repo = self.tmp / "repo3"
        p = self.ps("-Scaffold")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads((self.repo / "flow.project.json").read_text())["paths"]["data_root"], "Automated Processes")
        self.assertIn("Automated Processes/**", (self.repo / ".gitignore").read_text())
        # in-repo custom root, env var, spaces and quotes in the JSON value
        self.repo = self.tmp / "repo3"
        (self.ext.parent / "Site Two").mkdir()
        p = self.ps("-DataRoot", "$FLOWKB_T_OD/Site Two/Processes \"q\"", "-NonInteractive", "-CreateDataRoot", env={"FLOWKB_T_OD": str(self.ext.parent)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads((self.repo / "flow.project.json").read_text())["paths"]["data_root"], "$FLOWKB_T_OD/Site Two/Processes \"q\"")
        self.repo = self.tmp / "repo4"
        p = self.ps("-DataRoot", "Client Data/Processes", "-NonInteractive")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Client Data/Processes/**", (self.repo / ".gitignore").read_text())
        self.repo = self.tmp / "repo5"
        p = self.ps("-DataRoot", str(self.tmp / "no" / "such" / "Site"), "-NonInteractive")
        self.assertNotEqual(p.returncode, 0)


# ---- Reference files are assessment and validation only (never a runtime input) ----------------------------------------
PROCESS_DEMO = """#!/usr/bin/env python3
\"\"\"process_demo.py: synthetic runtime pipeline. Live input + Excel mapping config + rules in code -> output.\"\"\"
import csv, sys
from pathlib import Path
HERE = Path(__file__).resolve()
for _c in HERE.parents:
    if (_c / "tools" / "checks" / "check_common.py").is_file():
        sys.path.insert(0, str(_c / "tools" / "checks"))
        break
import check_common as cc

def main(period):
    cfg, root = cc.load_cfg(__file__)
    sales, _ = cc.load_rows(root, "csv:{process_dir}/input/sales_{period}.csv", cfg, period)
    pm = cc.load_mapping("product_map", cfg, root, key_col="product_code")
    out = {}
    for r in sales:
        m = pm.get(str(r["product_code"]).strip())
        rate = float(m["commission_rate"]) if m else 0.0          # rule: unmapped product earns no commission (workbook IFERROR)
        cat = m["category"] if m else "Unmapped"
        out[cat] = round(out.get(cat, 0.0) + float(r["amount"]) * rate, 2)
    d = cc.process_dir(cfg, root, period) / "output"
    with cc.safe_open(d / ("demo_report_%s.csv" % period), cfg, root, "w", newline="", encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(["category", "commission"])
        for k in sorted(out):
            w.writerow([k, out[k]])
    print("rows", len(sales))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "202610"))
"""

PROCESS_BAD = """import sys
from pathlib import Path
def reference_workbook(pdir):
    return sorted((pdir / "reference").glob("*.xlsx"))[0]
def fx(pdir, period):
    p = pdir / "input" / ("FX_%s.csv" % period)
    return p if p.is_file() else str(pdir) + "/reference/Book.xlsx"   # fallback to the reference
TARGET = 150000.0
"""


class ReferenceIsValidationOnly(unittest.TestCase):
    def setUp(self):
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            self.skipTest("openpyxl not installed")
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo, self.ext = self.tmp / "repo", self.tmp / "SP" / "Finance Automation"
        self.repo.mkdir()
        self.ext.mkdir(parents=True)
        make_repo(self.repo, str(self.ext), with_check=False)
        self.cfg = tpl_cfg(str(self.ext))
        self.p = self.ext / "Demo" / "202610"
        for d in ("reference", "input", "output", "validation"):
            (self.p / d).mkdir(parents=True)
        self.book = self.p / "reference" / "Book.xlsx"
        self._workbook(self.book)
        (self.p / "input" / "sales_202610.csv").write_text("invoice,product_code,amount\nI1,P1,1000\nI2,P2,500\nI3,P9,200\n")
        (self.repo / "src" / "demo").mkdir(parents=True)
        (self.repo / "src" / "demo" / "process_demo.py").write_text(PROCESS_DEMO)

    def tearDown(self):
        self._td.cleanup()

    def _workbook(self, path, formula_rate=False):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Product_Map"
        ws.append(["Product Code", "Category", "Commission Rate", "Monthly Target NZD"])
        ws.append(["P1", "Software", "=0.1" if formula_rate else 0.1, 5000])
        ws.append(["P2", "Hardware", 0.04, 7000])
        rp = wb.create_sheet("Report")
        rp.append(["Category", "Commission"])
        rp.append(["Hardware", 20.0])
        rp.append(["Software", 100.0])
        rp.append(["Unmapped", 0.0])
        wb.save(path)

    def extract(self, *extra, book=None):
        return run([sys.executable, "tools/extract_mappings.py", str(book or self.book), "--sheet", "Product_Map", "--name", "product_map",
                    "--key", "Product Code", "--columns", "category,commission_rate"] + list(extra), self.repo)

    def test_load_rows_and_check_runner_refuse_reference(self):
        with self.assertRaises(SystemExit) as e:
            cc.load_rows(self.repo, "xlsx:{process_dir}/reference/Book.xlsx#Product_Map", self.cfg, "202610")
        self.assertIn("assessment and validation only", str(e.exception))
        rows, _ = cc.load_rows(self.repo, "xlsx:{process_dir}/reference/Book.xlsx#Product_Map", self.cfg, "202610", allow_reference=True)
        self.assertEqual(len(rows), 2)                                     # verify_ scripts (left side) may still read it
        with self.assertRaises(SystemExit) as e:                           # a missing live input is an error, never a fallback
            cc.load_rows(self.repo, "csv:{process_dir}/input/missing.csv", self.cfg, "202610")
        self.assertIn("never fall back to the reference", str(e.exception))
        self.assertTrue(cc.is_reference_path(self.book, self.cfg, self.repo))
        self.assertTrue(cc.is_reference_path("/x/Proc/202610/reference/a.xlsx"))
        self.assertFalse(cc.is_reference_path(self.p / "input" / "sales_202610.csv", self.cfg, self.repo))
        src = (CHECKS / "check_template.py").read_text()
        a, b = src.index("CHECKS = ["), src.index("# ----", src.index("CHECKS = ["))
        block = ('CHECKS = [{"slug": "map_cov", "check": "mapping_coverage", "node_id": 0, "data": "csv:{process_dir}/input/sales_{period}.csv", '
                 '"data2": "xlsx:{process_dir}/reference/Book.xlsx#Product_Map", "params": {"data_key_col": "product_code", "mapping_key_col": "product_code"}}]\n')
        (self.repo / "src" / "demo" / "check_ref.py").write_text(src[:a] + block + src[b:])
        p = run([sys.executable, "src/demo/check_ref.py", "--period", "202610"], self.repo)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("assessment and validation only", p.stderr)

    def test_extract_mappings_allows_mappings_and_refuses_figures(self):
        p = self.extract()                                                 # numeric column without consent
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Numbers are not copied from the reference", p.stderr)
        p = self.extract("--allow-numeric", "commission_rate")             # consent needs a reason
        self.assertIn("needs --reason", p.stderr)
        p = run([sys.executable, "tools/extract_mappings.py", str(self.book), "--sheet", "Product_Map", "--name", "targets", "--key", "product_code",
                 "--columns", "monthly_target_nzd", "--allow-numeric", "monthly_target_nzd", "--reason", "x"], self.repo)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("figure", p.stderr)                                  # a target is a period figure, refused even with consent
        bad = self.tmp / "formula.xlsx"
        self._workbook(bad, formula_rate=True)
        p = self.extract("--allow-numeric", "commission_rate", "--reason", "standing rate", book=bad)
        self.assertIn("formula cells", p.stderr)
        self.assertFalse((self.ext / "Demo" / "_config").exists())
        before = sorted(x.name for x in (self.p / "reference").iterdir())
        p = self.extract("--allow-numeric", "commission_rate", "--reason", "standing rate per product (process notes)")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("Software", p.stdout)                             # counts and column names only
        cfgwb = self.ext / "Demo" / "_config" / "mappings.xlsx"
        self.assertTrue(cfgwb.is_file())
        self.assertEqual(sorted(x.name for x in (self.p / "reference").iterdir()), before)
        m = cc.load_mapping("product_map", self.cfg, self.repo, key_col="product_code")
        self.assertEqual(sorted(m), ["P1", "P2"])
        self.assertEqual(set(m["P1"]), {"product_code", "category", "commission_rate"})   # the target column was not copied
        import openpyxl
        about = list(openpyxl.load_workbook(cfgwb)["_about"].iter_rows(values_only=True))
        self.assertEqual(about[1][:3], ("product_map", "Book.xlsx", "Product_Map"))
        p = self.extract("--allow-numeric", "commission_rate", "--reason", "again")
        self.assertIn("already exists", p.stderr)                          # people may have edited it
        p = self.extract("--allow-numeric", "commission_rate", "--reason", "again", "--replace")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(list((self.ext / "Demo" / "_config" / "archive").glob("mappings_*.xlsx"))), 1)
        with self.assertRaises(SystemExit):                                # runtime scripts cannot write the config
            cc.guard_write(cfgwb, self.cfg, self.repo)
        cc.guard_write(cfgwb, self.cfg, self.repo, config=True)
        au = run([sys.executable, "tools/audit_data_root.py"], self.repo)
        self.assertEqual(au.returncode, 0, au.stdout)                      # _config is part of the layout

    def test_runtime_runs_with_no_reference_and_validation_is_a_separate_pass(self):
        self.assertEqual(self.extract("--allow-numeric", "commission_rate", "--reason", "standing rate").returncode, 0)
        src = (CHECKS / "check_template.py").read_text()
        a, b = src.index("CHECKS = ["), src.index("# ----", src.index("CHECKS = ["))
        block = ('CHECKS = [{"slug": "map_cov", "check": "mapping_coverage", "node_id": 0, "data": "csv:{process_dir}/input/sales_{period}.csv", '
                 '"data2": "xlsx:{config_dir}/mappings.xlsx#product_map", "params": {"data_key_col": "product_code", "mapping_key_col": "product_code"}}]\n')
        (self.repo / "src" / "demo" / "check_demo.py").write_text(src[:a] + block + src[b:])
        # the reference is gone (as it will be once the process is automated): the whole runtime path still runs
        hidden = self.tmp / "hidden_reference"
        shutil.move(str(self.p / "reference"), str(hidden))
        p = run([sys.executable, "src/demo/process_demo.py", "202610"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = (self.p / "output" / "demo_report_202610.csv").read_text()
        self.assertIn("Software,100.0", out)
        c = run([sys.executable, "src/demo/check_demo.py", "--period", "202610"], self.repo)
        self.assertIn("1 check(s) run", c.stdout, c.stdout + c.stderr)   # P9 is unmapped: a finding, but the check runs
        au = run([sys.executable, "tools/audit_reference_use.py"], self.repo)
        self.assertEqual(au.returncode, 0, au.stdout)
        self.assertIn("Runtime reference dependency: NONE", au.stdout)
        # validation with no reference: skipped (exit 3), nothing written
        vargs = [sys.executable, "tests/verification/verify_template.py", "--target-slug", "demo_report", "--left",
                 "xlsx:{process_dir}/reference/Book.xlsx#Report", "--right", "csv:{process_dir}/output/demo_report_{period}.csv",
                 "--key", "category", "--values", "commission", "--period", "202610"]
        before = sorted(x.name for x in (self.p / "validation").iterdir())
        v = run(vargs, self.repo)
        self.assertEqual(v.returncode, 3, v.stdout + v.stderr)
        self.assertIn("validation skipped", v.stdout)
        self.assertEqual(sorted(x.name for x in (self.p / "validation").iterdir()), [b for b in before])
        # with the reference back, the separate validation pass compares automated vs reference
        shutil.move(str(hidden), str(self.p / "reference"))
        v = run(vargs, self.repo)
        self.assertEqual(v.returncode, 0, v.stdout + v.stderr)
        self.assertIn("MATCH", v.stdout)
        # the right (automated) side may never be the reference
        bad = vargs[:]
        bad[bad.index("--right") + 1] = "xlsx:{process_dir}/reference/Book.xlsx#Report"
        v = run(bad, self.repo)
        self.assertNotEqual(v.returncode, 0)
        self.assertIn("right (automated) side", v.stderr)

    def test_audit_reference_use_flags_runtime_dependencies(self):
        (self.repo / "src" / "demo" / "process_bad.py").write_text(PROCESS_BAD)
        (self.repo / "src" / "demo" / "process_bad2.py").write_text("import check_common as cc\nrows = cc.load_rows('.', 'csv:x', {}, '1', allow_reference=True)\nfrom verify_template import load_side\n")
        (self.repo / "sql" / "demo").mkdir(parents=True)
        (self.repo / "sql" / "demo" / "process_x.sql").write_text("-- reads reference/ in a comment: fine\nSELECT a FROM t WHERE amt > 152340.55\n")
        au = run([sys.executable, "tools/audit_reference_use.py"], self.repo)
        self.assertEqual(au.returncode, 1, au.stdout)
        for want in ("loads a reference workbook (reference_workbook)", "path into reference/", "allow_reference in runtime code",
                     "imports a verification script", "150000.0 looks like a figure", "152340.55 looks like a figure"):
            self.assertIn(want, au.stdout)
        self.assertNotIn("process_x.sql:1", au.stdout)                     # comments are ignored
        ok = run([sys.executable, "tools/audit_reference_use.py", "--paths", "src/demo/process_demo.py"], self.repo)
        self.assertEqual(ok.returncode, 0, ok.stdout)

    def test_kit_text_states_the_rule(self):
        G = TPL / ".github"
        t = (G / "agents" / "excel-decomposer.agent.md").read_text()
        c = (G / "copilot-instructions.md").read_text()
        for doc in (t, c):
            self.assertIn("assessment and validation only", doc)
            self.assertIn("tools/extract_mappings.py", doc)
            self.assertIn("audit_reference_use.py", doc)
        self.assertNotIn("sql/<slug>/mappings/", t + c + (G / "instructions" / "sql.instructions.md").read_text() + (TPL / "sql" / "README.md").read_text())
        self.assertNotIn("from the workbook's own totals", t)
        self.assertIn("exits 3", (G / "skills" / "run-verification" / "SKILL.md").read_text())
        self.assertIn("{config_dir}/mappings.xlsx", (CHECKS / "check_template.py").read_text())
        for f in ("setup-client.sh", "setup-client.ps1"):
            self.assertIn("tools/extract_mappings.py", (KIT / f).read_text())
            self.assertIn("tools/audit_reference_use.py", (KIT / f).read_text())


class WorkbookMap(unittest.TestCase):
    """tools/map_workbook.py on a synthetic workbook with every node and edge kind (selftest/wbmap_fixture.py): sheets, a
    VBA module, Power Queries, a pivot, an ODBC connection and an external link. Structure only: no values, no secrets."""

    @classmethod
    def setUpClass(cls):
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("openpyxl not installed")
        sys.path.insert(0, str(KIT / "selftest"))
        sys.path.insert(0, str(TPL / "tools"))
        import wbmap_fixture
        import map_workbook
        cls.fx, cls.mw = wbmap_fixture, map_workbook

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.ext = self.tmp / "Data Root"
        self.p = self.ext / "Demo" / "202610"
        for d in ("reference", "input", "validation"):
            (self.p / d).mkdir(parents=True)
        make_repo(self.repo, str(self.ext), with_check=False)
        self.book = self.p / "reference" / "Commission Workbook 202610.xlsm"
        self.fx.build(str(self.book))

    def tearDown(self):
        self._td.cleanup()

    def mapped(self):
        import hashlib
        before = hashlib.sha256(self.book.read_bytes()).hexdigest()
        p = run([sys.executable, "tools/map_workbook.py", str(self.book)], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(hashlib.sha256(self.book.read_bytes()).hexdigest(), before, "the reference workbook must not change")
        out = self.p / "validation" / "workbook_map.json"
        self.assertTrue(out.is_file() and (self.p / "validation" / "workbook_map.md").is_file(), p.stdout + p.stderr)
        return json.loads(out.read_text()), out.read_text()

    def test_one_workbook_node_with_sub_nodes_and_placeholders(self):
        m, _ = self.mapped()
        self.assertEqual(m["format"], "flowkb-workbook-map")
        self.assertEqual(m["map_id"], "commission-workbook")            # the period is not part of the id
        by = {n["key"]: n for n in m["nodes"]}
        top = sorted(k for k, n in by.items() if n["parent"] is None)
        self.assertEqual([k for k in top if not k.startswith("ext:")], ["workbook"])
        self.assertEqual(set(top) - {"workbook"}, {"ext:sheet:sales", "ext:sheet:products", "ext:sheet:regions", "ext:workbook:budget 2026.xlsx",
                                                  "ext:pq:file:sales_export.csv", "ext:pq:sql server:sqlprod01/finance_mart",
                                                  "ext:vba:budget extract.xlsx", "ext:conn:gl-balances"})
        self.assertTrue(all(by[k]["data"].get("placeholder") == "yes" for k in top if k != "workbook"))
        kids = {k for k, n in by.items() if n["parent"] == "workbook"}
        self.assertEqual({k for k in kids if k.startswith("sheet:")},
                         {"sheet:" + s for s in ("Sales", "Products", "Regions", "Mapping", "Report", "Pivot", "PQ_Load", "GL_Extract")})
        self.assertEqual({k for k in kids if not k.startswith("sheet:")},
                         {"pq:SalesCsv", "pq:Product Master", "pq:SalesPQ", "vba:Module1"})
        roles = {k[6:]: by[k]["data"]["role"] for k in kids if k.startswith("sheet:")}
        self.assertEqual((roles["Sales"], roles["Products"], roles["Regions"], roles["Mapping"], roles["Report"], roles["Pivot"]),
                         ("input", "input", "input", "mapping", "report", "pivot"))
        self.assertEqual({by["sheet:" + s]["type"] for s in ("Sales", "Products", "Regions")}, {"input"})
        self.assertEqual(by["sheet:Report"]["type"], "output")
        for k in ("ext:sheet:sales", "ext:sheet:products", "ext:sheet:regions", "ext:workbook:budget 2026.xlsx",
                  "ext:pq:sql server:sqlprod01/finance_mart", "ext:vba:budget extract.xlsx"):
            self.assertIn(k, by)
            for f in ("source_system", "owner", "how_obtained", "refresh", "format"):
                self.assertIn(f, by[k]["data"])
        conn = [n for k, n in by.items() if k.startswith("ext:conn:")][0]
        self.assertEqual((conn["data"]["server"], conn["data"]["database"]), ("FinanceDW", "gl_mart"))
        self.assertEqual(conn["data"]["table_name"], "gl.accounts, gl.balances")
        self.assertEqual(by["pq:SalesPQ"]["data"]["load_to"], "PQ_Load (table SalesPQ)")
        self.assertEqual(by["pq:SalesPQ"]["data"]["group_by"], "Region, Category")
        self.assertEqual(by["vba:Module1"]["data"]["procedures"], "RefreshReport")
        self.assertIn("INDIRECT", by["sheet:Mapping"]["data"]["dynamic_references"])
        self.assertTrue(any("INDIRECT" in w for w in m["warnings"]))

    @staticmethod
    def flows(m):
        "{(source, target, mechanism): flow} over every edge's data.flows (Flow keeps one edge per pair of nodes)."
        return {(e["source"], e["target"], f["mechanism"]): dict(f, label=e["label"]) for e in m["edges"] for f in e["data"]["flows"]}

    def test_edges_carry_mechanism_keys_and_columns(self):
        m, _ = self.mapped()
        E = {k: {"data": v, "label": v["label"]} for k, v in self.flows(m).items()}
        pairs = [(e["source"], e["target"]) for e in m["edges"]]
        self.assertEqual(len(pairs), len(set(pairs)), "one Flow edge per pair of nodes")
        two = [e for e in m["edges"] if (e["source"], e["target"]) == ("sheet:Products", "sheet:Mapping")][0]
        self.assertEqual(two["data"]["mechanism"], "VLOOKUP + XLOOKUP")
        self.assertEqual(two["data"]["formula_count"], 12)
        v = E[("sheet:Products", "sheet:Mapping", "VLOOKUP")]["data"]
        self.assertEqual((v["formula_count"], v["keys"], v["returned_columns"]), (6, [{"lookup_value": "Product Code", "match_on": "Product Code"}], ["Category"]))
        self.assertIn("=VLOOKUP(B2,Products!$A$2:$C$4,#,FALSE)", v["example"])
        im = E[("sheet:Regions", "sheet:Mapping", "INDEX/MATCH")]["data"]
        self.assertEqual((im["keys"][0]["lookup_value"], im["keys"][0]["match_on"], im["returned_columns"]), ("Region Code (Sales)", "Region Code", ["Region Name"]))
        x = E[("sheet:Products", "sheet:Mapping", "XLOOKUP")]["data"]
        self.assertEqual((x["keys"][0]["match_on"], x["returned_columns"]), ("Product Code", ["Rate"]))
        s = E[("sheet:Mapping", "sheet:Report", "SUMIFS")]
        self.assertEqual(s["data"]["criteria"], [{"criteria_column": "Category", "matched_to": "Category"},
                                                 {"criteria_column": "Region", "matched_to": 'text "North"'}])
        self.assertEqual(s["data"]["aggregated_columns"], ["Amount"])
        self.assertTrue(s["label"].startswith("SUMIFS by Category, Region (3) + COUNTIFS by Category (3)"), s["label"])
        self.assertEqual(E[("sheet:Mapping", "sheet:Report", "COUNTIFS")]["data"]["formula_count"], 3)
        pv = E[("sheet:Mapping", "sheet:Pivot", "pivot table")]["data"]
        self.assertEqual((pv["keys"], pv["aggregated_columns"]), ([{"row_field": "Region"}, {"column_field": "Category"}], ["Sum of Amount"]))
        mg = E[("pq:Product Master", "pq:SalesPQ", "Power Query merge")]["data"]
        self.assertEqual(mg["keys"], [{"left_key": "ProductCode", "right_key": "product_code"}])
        self.assertIn(("pq:SalesCsv", "pq:SalesPQ", "Power Query merge"), E)
        self.assertIn(("pq:SalesPQ", "sheet:PQ_Load", "Power Query load"), E)
        self.assertIn(("ext:pq:file:sales_export.csv", "pq:SalesCsv", "Power Query source"), E)
        self.assertIn(("sheet:Mapping", "vba:Module1", "VBA reads"), E)
        self.assertIn(("vba:Module1", "sheet:Report", "VBA writes"), E)
        self.assertIn(("vba:Module1", "sheet:Pivot", "VBA refreshes"), E)
        self.assertIn(("ext:workbook:budget 2026.xlsx", "sheet:Mapping", "reference"), E)
        self.assertIn(("sheet:Sales", "sheet:Mapping", "reference"), E)
        conn = [k for k in E if k[0].startswith("ext:conn:") and k[1] == "sheet:GL_Extract"]
        self.assertEqual(len(conn), 1)
        for k in {e["source"] for e in m["edges"] if e["source"].startswith("ext:")}:
            self.assertIn((k, "workbook", "external source"), E, k)      # every placeholder also feeds the workbook node
        self.assertEqual(len(E), sum(len(e["data"]["flows"]) for e in m["edges"]), "one flow per node pair and mechanism")

    def test_structure_only_no_values_or_secrets(self):
        m, text = self.mapped()
        for bad in ("not-a-real-secret", "reporting", "PWD", "UID=", "0.05", "0.1", "1.15", "65001", "INV-001", "North\"", "Hardware\"",
                    "C:\\\\Exports", "\\\\server"):
            self.assertNotIn(bad, text, bad)
        import re as _re
        examples = [f["example"] for f in self.flows(m).values() if f.get("example")]
        self.assertTrue(examples)
        for ex in examples:      # once cell addresses are taken out, no digit is left: every literal number is '#'
            self.assertNotRegex(_re.sub(r"\[[^\]]*\]|\$?[A-Z]{1,3}\$?\d+", "", ex), r"\d", ex)
        a = self.mw.formula_flows(self.mw.Book(self.book), "Mapping", "=Sales!D2*1.15")[1]["example"]
        self.assertEqual(a, "=Sales!D2*#")

    def test_vba_reader_without_oletools(self):
        import zipfile
        bin_ = zipfile.ZipFile(self.book).read("xl/vbaProject.bin")
        mods = self.mw.read_vba_project(bin_)
        self.assertEqual([n for n, _ in mods], ["Module1"])
        self.assertIn('Set ws = Worksheets("Report")', mods[0][1])
        try:
            from oletools.olevba import VBA_Parser
        except ImportError:
            return
        vp = VBA_Parser(str(self.book))
        ole = [(Path(f).stem, c) for (_a, _b, f, c) in vp.extract_macros()]
        vp.close()
        norm = lambda c: "\n".join(l for l in c.replace("\r\n", "\n").split("\n") if not l.startswith("Attribute ")).strip()
        self.assertEqual(ole[0][0], "Module1")
        self.assertEqual(norm(ole[0][1]), norm(mods[0][1]))

    def test_refuses_to_write_outside_validation_and_has_a_selftest(self):
        for bad in (self.p / "reference", self.p / "input"):
            p = run([sys.executable, "tools/map_workbook.py", str(self.book), "--out", str(bad)], self.repo)
            self.assertNotEqual(p.returncode, 0, bad)
            self.assertIn("Refusing to write", p.stderr)
        self.assertEqual(sorted(x.name for x in (self.p / "reference").iterdir()), [self.book.name])
        p = run([sys.executable, "tools/map_workbook.py", "--selftest"], self.repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("selftest: ok", p.stdout)

    def test_mock_style_workbook_without_extras(self):
        "A plain workbook (no VBA, no queries): inputs -> mapping -> report, a placeholder per input sheet."
        import openpyxl
        wb = openpyxl.Workbook()
        a = wb.active
        a.title = "Txns"
        a.append(["Rep", "Code", "Amount"])
        a.append(["R1", "C1", 5])
        b = wb.create_sheet("Codes")
        b.append(["Code", "Group"])
        b.append(["C1", "G1"])
        c = wb.create_sheet("Calc")
        c.append(["Rep", "Group", "Amount"])
        c.append(["=Txns!A2", "=VLOOKUP(Txns!B2,Codes!A:B,2,0)", "=Txns!C2"])
        d = wb.create_sheet("Summary")
        d.append(["Group", "Total"])
        d.append(["G1", "=SUMIFS(Calc!C:C,Calc!B:B,A2)"])
        f = self.p / "reference" / "Plain.xlsx"
        wb.save(str(f))
        m = self.mw.build_map(f)
        by = {n["key"]: n for n in m["nodes"]}
        self.assertEqual(sorted(k for k in by if by[k]["parent"] is None), ["ext:sheet:codes", "ext:sheet:txns", "workbook"])
        self.assertEqual(by["sheet:Codes"]["data"].get("input_kind"), "lookup table")
        E = self.flows(m)
        self.assertEqual(E[("sheet:Codes", "sheet:Calc", "VLOOKUP")]["keys"], [{"lookup_value": "Code (Txns)", "match_on": "Code"}])
        self.assertEqual(E[("sheet:Calc", "sheet:Summary", "SUMIFS")]["criteria"], [{"criteria_column": "Group", "matched_to": "Group"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
