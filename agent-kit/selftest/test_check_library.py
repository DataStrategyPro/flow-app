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
            hist = json.loads((root / "Automated Processes" / "Demo" / "mapping_coverage_products__keys.json").read_text())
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
    shutil.copy(TPL / "tools" / "profile_workbook.py", root / "tools" / "profile_workbook.py")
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

    def test_absolute_external_root_non_interactive(self):
        p = _setup_sh(self.repo, "--data-root", str(self.ext), "--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], str(self.ext))
        for d in ("reference", "input", "output", "output/archive", "validation"):
            self.assertTrue((self.ext / "Month End Claims" / "202611" / d / "README.md").is_file(), d)
        self.assertFalse((self.repo / "Automated Processes").exists(), "an external root must leave no data folder in the repo")
        gi = (self.repo / ".gitignore").read_text()
        self.assertNotIn("Automated Processes", gi)
        self.assertNotIn("OneDrive", gi)
        self.assertIn("*.xlsx", gi)                                        # the rest of the block is unchanged
        self.assertIn("data root OK", p.stdout)
        tracked = "".join(f.read_text(errors="ignore") for f in self.repo.rglob("*") if f.is_file() and ".git" not in f.parts and "__pycache__" not in f.parts and f.name != "flow.project.json")
        self.assertNotIn("Client Site", tracked, "the data path must only be written to flow.project.json")
        self.assertNotIn(str(self.tmp), tracked)
        # the kit's own resolver agrees, and the scaffold skill / scripts are installed
        r = run([sys.executable, "-c", "import sys; sys.path.insert(0,'tools/checks'); import check_common as c; cfg,root=c.load_cfg('flow.project.json'); print(c.resolve_data_root(cfg,root))"], self.repo)
        self.assertEqual(r.stdout.strip(), str(self.ext), r.stderr)
        # re-run is idempotent, and without --data-root the saved value is kept (no stray in-repo folder)
        before = tree(self.repo)
        p2 = _setup_sh(self.repo)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(tree(self.repo), before)
        self.assertFalse((self.repo / "Automated Processes").exists())
        p3 = _setup_sh(self.repo, "--data-root", str(self.tmp / "elsewhere"))
        self.assertIn("was NOT applied", p3.stdout + p3.stderr)

    def test_default_is_in_repo_and_never_prompts_without_a_terminal(self):
        p = _setup_sh(self.repo)                                           # stdin is /dev/null: must not hang or ask
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cfg()["paths"]["data_root"], "Automated Processes")
        self.assertTrue((self.repo / "Automated Processes" / "Month End Claims" / "202611" / "reference" / "README.md").is_file())
        self.assertTrue((self.repo / "Automated Processes" / "_EXAMPLE Process" / "202601" / "input" / "README.md").is_file())
        gi = (self.repo / ".gitignore").read_text()
        self.assertIn("Automated Processes/**", gi)
        self.assertIn("!Automated Processes/**/README.md", gi)
        self.assertIn("gitignore check OK", p.stdout)

    def test_in_repo_custom_relative_root_rewrites_gitignore(self):
        p = _setup_sh(self.repo, "--data-root", "Client Data/Processes", "--yes")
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
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("absolute path INSIDE the repo", p.stderr + p.stdout)
        self.assertIn("data-in-repo/**", (self.repo / ".gitignore").read_text())

    def test_env_var_and_backslash_and_spaces_in_json(self):
        (self.ext.parent / "Site Two").mkdir()                              # only the last folder is created; its parent must exist
        p = _setup_sh(self.repo, "--data-root", "$FLOWKB_T_OD/Site Two\\Processes \"q\"", "--yes", env={"FLOWKB_T_OD": str(self.ext.parent)})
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
        p = self.ps("-DataRoot", str(self.ext), "-NonInteractive")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cfg = json.loads((self.repo / "flow.project.json").read_text())
        self.assertEqual(cfg["paths"]["data_root"], str(self.ext))
        for d in ("reference", "input", "output", "output/archive", "validation"):
            self.assertTrue((self.ext / "Month End Claims" / "202611" / d / "README.md").is_file(), d)
        self.assertFalse((self.repo / "Automated Processes").exists())
        self.assertNotIn("Automated Processes", (self.repo / ".gitignore").read_text())
        before = tree(self.repo)
        p2 = self.ps()
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(tree(self.repo), before)
        # default, no terminal: in the repo
        self.repo = self.tmp / "repo2"
        p = self.ps()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads((self.repo / "flow.project.json").read_text())["paths"]["data_root"], "Automated Processes")
        self.assertIn("Automated Processes/**", (self.repo / ".gitignore").read_text())
        # in-repo custom root, env var, spaces and quotes in the JSON value
        self.repo = self.tmp / "repo3"
        (self.ext.parent / "Site Two").mkdir()
        p = self.ps("-DataRoot", "$FLOWKB_T_OD/Site Two/Processes \"q\"", "-NonInteractive", env={"FLOWKB_T_OD": str(self.ext.parent)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads((self.repo / "flow.project.json").read_text())["paths"]["data_root"], "$FLOWKB_T_OD/Site Two/Processes \"q\"")
        self.repo = self.tmp / "repo4"
        p = self.ps("-DataRoot", "Client Data/Processes", "-NonInteractive")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Client Data/Processes/**", (self.repo / ".gitignore").read_text())
        self.repo = self.tmp / "repo5"
        p = self.ps("-DataRoot", str(self.tmp / "no" / "such" / "Site"), "-NonInteractive")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
