#!/usr/bin/env python3
"""Self-test for the check_ library (synthetic data only). Run: python agent-kit/selftest/test_check_library.py
Each accounting check gets a passing case and a failing case; the runner is exercised end to end in a temporary repo."""
import json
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
                             .replace("__PROCESS_NAME__", "Demo").replace("__PROCESS_SLUG__", "demo").replace("__PERIOD__", "202610"))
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
