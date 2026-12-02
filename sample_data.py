"""
Generic multi-process sample data for trying Flow KB's cross-process views (overview map, data-input ranking,
reusable mappings). All names are made up; nothing here is client data.

    FLOWKB_DB=/tmp/demo/flowkb.db python sample_data.py          # refuses to touch a database that is not empty

Four processes share inputs on purpose:
  * the claims extract is a database table in one process and the same table, still pasted into Excel, in another;
  * the policy master is an Excel file in two processes (different file names per period);
  * a "product category mapping" lookup is used by two processes and looks the same in a third;
  * the GL trial balance feeds two processes from one database table.
"""
import sys

import flowkb_core as core
import flowkb_insights as ins
import flowkb_systems as sysm


def _call(fn, groups=(), body=None, actor="user"):
    res = core.call(fn, groups, {"_actor": [actor]}, body)
    return res[1] if isinstance(res, tuple) else res


class Builder(object):
    def __init__(self, name, phase="automation"):
        p = _call(core.h_create_project, (), {"name": name, "phase": phase, "description": "Sample process (generic data)."})
        self.pid, self.name, self.ids, self.x = p["id"], name, {}, {"input": 40, "process": 360, "output": 700, "check": 700,
                                                                      "verification": 360, "delivery": 960}
        self.row = {}

    def node(self, key, ntype, title, data=None, source=None, **cols):
        r = self.row.get(ntype, 0)
        self.row[ntype] = r + 1
        body = {"type": ntype, "title": title, "x": self.x.get(ntype, 360), "y": 40 + 150 * r, "data": data or {}}
        if source:
            body["source"] = source
        body.update(cols)
        n = _call(core.h_create_node, (str(self.pid),), body)
        self.ids[key] = n["id"]
        return n["id"]

    def edge(self, a, b, label=""):
        _call(core.h_create_edge, (str(self.pid),), {"source_id": self.ids[a], "target_id": self.ids[b], "label": label})

    def origin(self, key, systems, team=None, method=None, contact=None):
        "Say which upstream system(s) an input comes from, who supplies the extract and how."
        body = {"node_ids": [self.ids[key]], "systems": systems, "mode": "replace" if systems else "add"}
        for k, v in (("provided_by", team), ("extract_method", method), ("provider_contact", contact)):
            if v:
                body[k] = v
        _call(sysm.h_link_sources, (), body)

    def link(self, key, kind, **kw):
        _call(core.h_add_link, (self.ids[key],), dict(kind=kind, **kw))


def build(verbose=False):
    out = {}
    # Upstream systems: SAP, TM1, Cognos ... are seeded; lineage is site knowledge. SAP is loaded nightly into BigQuery.
    _call(sysm.h_update_system, ("SAP",), {"owning_team": "Group finance systems", "contact": "sap-support@example.com"})
    _call(sysm.h_connect_systems, (), {"from": "SAP", "to": "Google BigQuery", "method": "Nightly load (finance_mart)"})
    # ---------------------------------------------------------------- A. claims reporting (all-database claims)
    a = Builder("Monthly claims reporting")
    a.node("claims", "input", "Claims paid extract", {"platform": "GCP BigQuery", "server": "example-analytics-prod",
           "database": "finance_mart", "table_name": "vw_claims_paid", "format": "DB connection", "owner": "Claims data team",
           "refresh": "Monthly"}, source={"source_kind": "db_connection", "db_target": "finance_mart.vw_claims_paid",
                                          "upstream_system": "Claims admin system", "frequency": "monthly"})
    a.origin("claims", ["Google BigQuery"], team="Claims data team")
    a.node("policy", "input", "Policy master 202610.xlsx", {"format": "xlsx", "file_path": "Automated Processes/Claims reporting/202610/input/Policy master 202610.xlsx",
           "owner": "Underwriting", "refresh": "Monthly", "how_obtained": "Emailed by Underwriting"},
           source={"source_kind": "manual_excel", "manual_hours_month": 3, "file_name": "Policy master 202610.xlsx", "frequency": "monthly"})
    a.node("catmap", "input", "Product category mapping.xlsx", {"format": "xlsx", "file_path": "Reference/Product category mapping.xlsx",
           "owner": "Finance reporting", "how_obtained": "Shared drive"},
           source={"source_kind": "manual_excel", "manual_hours_month": 1, "file_name": "Product category mapping.xlsx"})
    a.origin("policy", ["Cognos"], team="Underwriting", method="emailed_file")
    a.origin("catmap", [], team="Finance reporting", method="shared_drive")
    a.node("map", "process", "Map product codes to categories", {"description": "Look up each claim's product code in the product category "
           "mapping and add the reporting category. Unmapped codes go to 'Unclassified'.", "tool": "Python / SQL", "manual": "N",
           "business_rules": "BR-01 Every product code must map to exactly one category."})
    a.node("agg", "process", "Aggregate claims by category", {"description": "Sum paid claims by category and month.", "tool": "SQL", "manual": "N"})
    a.node("rpt", "output", "Claims summary report", {"format": "Excel workbook", "frequency": "Monthly", "consumers": "Finance"})
    a.node("chk", "check", "Claims total ties to ledger", {"description": "Total paid claims equals the ledger movement.", "frequency": "Monthly"},
           tolerance=1.0, against_ref="Ledger claims expense")
    a.node("cov", "check", "Unmapped product codes", {"description": "Every product code in the claims has an entry in the category mapping; "
           "lists new codes and entries no longer used.", "frequency": "Monthly"})
    for e in (("claims", "map"), ("catmap", "map"), ("map", "agg"), ("policy", "agg"), ("agg", "rpt"), ("agg", "chk")):
        a.edge(*e)
    a.link("map", "code", repo="example-org/finance-automation", repo_path="python/process_map_product_category.py")
    a.link("chk", "code", repo="example-org/finance-automation", repo_path="python/check_claims_vs_ledger.py")
    a.link("rpt", "code", repo="example-org/finance-automation", repo_path="python/report_claims_summary.py")
    a.link("agg", "code", repo="example-org/finance-automation", repo_path="sql/aggregate_claims.sql")      # deliberately off-convention
    out["a"] = a

    # ---------------------------------------------------------------- B. reinsurance recoveries (claims still in Excel)
    b = Builder("Reinsurance recoveries")
    b.node("claims", "input", "Claims paid 202610.xlsx", {"format": "xlsx", "file_path": "Automated Processes/Reinsurance/202610/input/Claims paid 202610.xlsx",
           "owner": "Reinsurance analyst", "how_obtained": "Exported from the claims system and pasted"},
           source={"source_kind": "manual_excel", "manual_hours_month": 6, "db_target": "finance_mart.vw_claims_paid",
                   "file_name": "Claims paid 202610.xlsx", "frequency": "monthly"})
    b.origin("claims", ["SAP"], team="Reinsurance analyst", method="manual_export")
    b.node("treaty", "input", "Reinsurance treaty terms", {"format": "xlsx", "file_path": "Reference/Reinsurance treaty terms.xlsx", "owner": "Reinsurance"},
           source={"source_kind": "manual_excel", "manual_hours_month": 2, "file_name": "Reinsurance treaty terms.xlsx"})
    b.node("catmap", "input", "Product category mapping", {"format": "xlsx", "file_path": "Reference/Product category mapping.xlsx"},
           source={"source_kind": "manual_excel", "manual_hours_month": 1, "file_name": "Product category mapping.xlsx"})
    b.node("map", "process", "Map product codes to categories", {"description": "Look up each claim's product code in the product "
           "category mapping and add the reporting category.", "tool": "Python", "manual": "N",
           "business_rules": "Every product code must map to exactly one category."})
    b.node("rec", "process", "Calculate recoverable amount", {"description": "Apply treaty share and limits to each claim category.", "tool": "Excel", "manual": "Y"})
    b.node("rpt", "output", "Recoveries schedule", {"format": "Excel workbook", "frequency": "Monthly", "consumers": "Reinsurance, Finance"})
    b.node("chk", "check", "Recoveries within treaty limits", {"description": "No category recovers more than the treaty limit.", "frequency": "Monthly"})
    for e in (("claims", "map"), ("catmap", "map"), ("map", "rec"), ("treaty", "rec"), ("rec", "rpt"), ("rec", "chk")):
        b.edge(*e)
    b.link("map", "code", repo="example-org/finance-automation", repo_path="python/process_map_product_category.py")
    out["b"] = b

    # ---------------------------------------------------------------- C. premium accrual
    c = Builder("Premium accrual", phase="discovery")
    c.node("policy", "input", "Policy master 202609.xlsx", {"format": "xlsx", "file_path": "Automated Processes/Premium accrual/202609/input/Policy master 202609.xlsx",
           "owner": "Underwriting"}, source={"source_kind": "manual_excel", "manual_hours_month": 4, "file_name": "Policy master 202609.xlsx"})
    c.origin("policy", ["Cognos"], team="Underwriting", method="emailed_file")
    c.node("ledger", "input", "Ledger movements 202609.xlsx", {"format": "xlsx", "file_path": "Automated Processes/Premium accrual/202609/input/Ledger movements 202609.xlsx",
           "owner": "Group finance"}, source={"source_kind": "manual_excel", "manual_hours_month": 3, "file_name": "Ledger movements 202609.xlsx"})
    c.origin("ledger", ["SAP"], team="Group finance", method="manual_export")
    c.node("gl", "input", "GL trial balance", {"platform": "GCP BigQuery", "server": "example-analytics-prod", "database": "finance_mart",
           "table_name": "vw_gl_balances", "format": "DB connection"},
           source={"source_kind": "db_connection", "db_target": "finance_mart.vw_gl_balances"})
    c.origin("gl", ["Google BigQuery"], team="Data platform team")
    c.node("catmap", "input", "Product category mapping", {"format": "xlsx", "file_path": "Reference/Product category mapping.xlsx"},
           source={"source_kind": "manual_excel", "manual_hours_month": 1, "file_name": "Product category mapping.xlsx"})
    c.origin("catmap", [], team="Finance reporting", method="shared_drive")
    c.node("lk", "process", "Product category lookup", {"description": "Lookup the reporting category for each policy product code "
           "in the category mapping table.", "tool": "Excel", "manual": "Y"})
    c.node("acc", "process", "Calculate unearned premium", {"description": "Spread written premium over the policy period.", "tool": "Excel", "manual": "Y"})
    c.node("rpt", "output", "Premium accrual journal", {"format": "Excel workbook", "frequency": "Monthly", "consumers": "Finance"})
    c.node("chk", "check", "Journal debits equal credits", {"description": "Total debits equal total credits.", "frequency": "Monthly"}, tolerance=0.01)
    for e in (("policy", "lk"), ("ledger", "acc"), ("catmap", "lk"), ("lk", "acc"), ("gl", "acc"), ("acc", "rpt"), ("acc", "chk")):
        c.edge(*e)
    out["c"] = c

    # ---------------------------------------------------------------- D. management accounts
    d = Builder("Management accounts")
    d.node("gl", "input", "GL trial balance extract", {"platform": "GCP BigQuery", "database": "finance_mart", "table_name": "vw_gl_balances",
           "format": "DB connection"}, source={"source_kind": "db_connection", "db_target": "finance_mart.vw_gl_balances"})
    d.origin("gl", ["Google BigQuery"], team="Data platform team")
    d.node("cc", "input", "Cost centre hierarchy.xlsx", {"format": "xlsx", "file_path": "Reference/Cost centre hierarchy.xlsx"},
           source={"source_kind": "manual_excel", "manual_hours_month": 1.5, "file_name": "Cost centre hierarchy.xlsx"})
    d.origin("cc", ["TM1"], team="Finance planning", method="scheduled_report")
    d.node("jnl", "input", "Journal lines 202610.xlsx", {"format": "xlsx", "file_path": "Automated Processes/Management accounts/202610/input/Journal lines 202610.xlsx",
           "owner": "Group finance"}, source={"source_kind": "manual_excel", "manual_hours_month": 2, "file_name": "Journal lines 202610.xlsx"})
    d.origin("jnl", ["SAP"], team="Group finance", method="manual_export")
    d.node("alloc", "process", "Allocate cost centres", {"description": "Roll cost centres up to departments using the hierarchy.", "tool": "SQL", "manual": "N"})
    d.node("pack", "output", "Management accounts pack", {"format": "Power BI report", "frequency": "Monthly", "consumers": "Executive team"})
    d.node("chk", "check", "Balance sheet balances", {"description": "Assets equal liabilities plus equity.", "frequency": "Monthly"}, tolerance=0.01)
    for e in (("gl", "alloc"), ("cc", "alloc"), ("jnl", "alloc"), ("alloc", "pack"), ("alloc", "chk")):
        d.edge(*e)
    out["d"] = d

    # ---------------------------------------------------------------- a labelled mapping + its stale-mapping check
    m = _call(ins.h_create_mapping, (), {"name": "Product code to reporting category", "kind": "lookup",
              "description": "Maps each product code to the reporting category used in finance reports.",
              "definition": "product_code -> category (one row per code; unmapped codes are 'Unclassified')",
              "reference": "Reference/Product category mapping.xlsx", "labels": ["product", "category", "finance"],
              "node_ids": [a.ids["map"], b.ids["map"]], "coverage_check_node_ids": [a.ids["cov"]]})
    out["mapping"] = m
    # Stale-mapping check, one run per period. Row convention: left = amount in the data, right = the mapped value;
    # a key with no mapping entry is missing_right (unmapped), an entry nothing used is missing_left (a warning).
    for period, rows, summ, matched in (
            ("202608", [("P-100", 1200.0, "Motor"), ("P-200", 800.0, "Home")], "all 2 product codes mapped", True),
            ("202609", [("P-100", 1300.0, "Motor"), ("P-200", 700.0, "Home"), ("P-050", None, "Marine")],
             "all 2 product codes mapped; 1 mapping entry no longer used (P-050)", True),
            ("202610", [("P-100", 1250.0, "Motor"), ("P-200", 710.0, "Home"), ("P-900", 95.5, None), ("P-050", None, "Marine")],
             "1 unmapped product code (P-900), amount 95.50; 1 new since 202609; 1 mapping entry no longer used (P-050)", False)):
        out_rows = []
        for k, amt, cat in rows:
            if cat is None:
                out_rows.append({"key": k, "left": amt, "right": None, "status": "missing_right", "reason": "new key since 202609: no mapping entry"})
            elif amt is None:
                out_rows.append({"key": k, "left": None, "right": cat, "status": "missing_left", "reason": "mapping entry not used this period"})
            else:
                out_rows.append({"key": k, "left": amt, "right": cat, "status": "match"})
        _call(core.h_add_run, (a.ids["cov"],), {"period": period, "summary": summ, "run_by": "check_mapping_coverage.py",
                                                 "matched": matched, "rows": out_rows})
    return out





def stage_sample_inputs():
    "Input maturity for the demo: database inputs are green, one Excel file has moved to SharePoint (amber), the rest stay red."
    import flowkb_maturity as mat
    rows = core.call(lambda conn, g, q, b: [dict(r) for r in conn.execute(
        "SELECT id, name, source_kind, db_target FROM sources ORDER BY id")])
    amber_done = False
    for r in rows:
        if r["source_kind"] == "db_connection":
            body = {"source_id": r["id"], "stage": "green", "note": "Read straight from the warehouse (sample)."}
            if r["db_target"]:
                body["table"] = r["db_target"]
            _call(mat.h_set_maturity, (), body)
        elif not amber_done and r["source_kind"] == "manual_excel":
            _call(mat.h_set_maturity, (), {"source_id": r["id"], "stage": "amber", "note": "Saved to SharePoint (sample).",
                                           "url": "https://example.sharepoint.com/sites/finance/Automation/Inputs/" + r["name"]})
            amber_done = True


def main():
    core.init_db(seed=False)
    n = core.call(lambda conn, g, q, b: conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0])
    if n:
        sys.exit("sample_data.py only loads into an empty database (this one has %d processes). Set FLOWKB_DB to a new file." % n)
    res = build()
    stage_sample_inputs()
    print("Loaded sample processes:", ", ".join(v.name for k, v in res.items() if k != "mapping"))


if __name__ == "__main__":
    main()
