#!/usr/bin/env python3
"""
Flow KB core - domain model, SQLite schema, seed data, exports and API handlers.

Framework-agnostic (stdlib sqlite3 only). The FastHTML web layer lives in main.py.
Each handler has the signature  fn(conn, path_groups, query_dict_of_lists, json_body).
"""
import csv
import datetime
import io
import json
import os
import sys
import pathlib
import re
import sqlite3
import threading
import uuid

APP_NAME = "Flow KB"
APP_VERSION = "3.6.0"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(APP_DIR, "data")          # local SQLite database lives here
DB_PATH = os.environ.get("FLOWKB_DB") or os.path.join(DATA_DIR, "flowkb.db")
LOCK = threading.RLock()


# --------------------------------------------------------------------------
# Published-example and obvious placeholder secrets (never accept as real ones)
# --------------------------------------------------------------------------
_OBVIOUS_PLACEHOLDERS = frozenset({
    "changeme", "change-me", "change_me", "changeme123",
    "password", "password123", "secret", "token",
    "choose-a-long-password", "your-long-password",
    "a-long-random-passphrase", "a-long-random-token",
    "another-long-random-string",
})
_EXAMPLE_SECRET_KEYS = ("FLOWKB_PASSWORD", "FLOWKB_MCP_TOKEN", "FLOWKB_SESSION_SECRET")


def placeholders_from_example(app_dir=None):
    """Secret values in plash.env.example, including commented lines."""
    path = os.path.join(app_dir or APP_DIR, "plash.env.example")
    found = set()
    try:
        raw = open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return found
    for line in raw:
        s = line.strip()
        if s.startswith("#"):
            s = s.lstrip("#").strip()
        if s.startswith("export "):
            s = s[7:]
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() in _EXAMPLE_SECRET_KEYS:
            val = v.strip().strip("'").strip('"').lower()
            if val:
                found.add(val)
    return found


def is_placeholder_secret(value, app_dir=None):
    "True if value is a published example or an obvious placeholder (empty is not)."
    if value is None:
        return False
    v = str(value).strip().strip("'").strip('"').lower()
    if not v:
        return False
    return v in _OBVIOUS_PLACEHOLDERS or v in placeholders_from_example(app_dir)


def refuse_placeholder_secret(name, value, app_dir=None):
    """Exit if `value` is a published example or obvious placeholder. Empty is left to the caller."""
    if is_placeholder_secret(value, app_dir):
        sys.exit(
            "\n  Flow KB refuses to start: %s is a published example or placeholder value.\n"
            "  Set a unique secret (or unset it to use the generated data/mcp-token), not a published example\n"
            "  or a common placeholder such as 'changeme' or 'password'.\n" % name
        )


# --------------------------------------------------------------------------
# Domain schema (single source of truth - also served to the browser)
# --------------------------------------------------------------------------
RESPONSIBILITIES = ["Process walkthrough", "Validator", "Sign-off owner",
                    "Data source SME", "Controls reviewer", "Other"]

TYPE_ALIASES = {"validator": "human_validation"}   # schema 1 name -> schema 2 name (accepted on input)
PHASES = ["discovery", "automation", "production"]
SOURCE_KINDS = ["manual_excel", "pending", "db_connection", "eliminated"]
SOURCE_KIND_LABELS = {"manual_excel": "Excel / manual", "pending": "Moving to DB", "db_connection": "DB connection",
                      "eliminated": "Eliminated"}
OPEN_SOURCE_KINDS = ("manual_excel", "pending")     # still produced by hand each period
# Input maturity (schema 6): how far an input has come from "a sheet in the reference Excel workbook" to "a database table".
#   red   = a sheet inside the reference Excel workbook the client sent (the process is built straight off it)
#   amber = a standalone file saved to SharePoint, where the automations pick it up
#   green = a table read straight from a database / warehouse
MATURITY_STAGES = ["red", "amber", "green"]
MATURITY_RANK = {"red": 0, "amber": 1, "green": 2}
MATURITY_LABELS = {"red": "Sheet in the reference Excel workbook", "amber": "Standalone file on SharePoint",
                   "green": "Database table"}
MATURITY_SHORT = {"red": "Reference Excel", "amber": "SharePoint file", "green": "Database"}
MATURITY_ALIASES = {"reference": "red", "reference_excel": "red", "reference_workbook": "red", "workbook": "red", "sheet": "red",
                    "excel": "red", "r": "red", "sharepoint": "amber", "file": "amber", "standalone": "amber", "a": "amber",
                    "yellow": "amber", "orange": "amber", "database": "green", "db": "green", "table": "green", "warehouse": "green",
                    "g": "green"}
MATURITY_LOCATION_FIELDS = ["maturity_workbook", "maturity_sheet", "maturity_url", "maturity_connection", "maturity_system_id",
                            "db_target"]
FREQUENCIES = ["daily", "weekly", "monthly", "quarterly", "ad_hoc"]
NODE_STATUSES = ["active", "signed_off", "archived", "superseded"]
RETIRED_STATUSES = ("archived", "superseded")       # hidden from the graph unless "show retired" is on
DELIVERY_CHANNELS = ["email", "shared_folder", "teams", "sharepoint", "portal", "other"]
TRIGGERS = ["on_run", "on_signoff", "schedule"]
RECIPIENT_KINDS = ["person", "team", "list"]
DEFAULT_REQUIRED_PERIODS = 3
DEFAULT_TOLERANCE = 0.005
# Typed links on any node (code, files in the client folder structure, documents)
LINK_KINDS = ["code", "input_file", "reference_file", "validation_file", "output_file", "doc", "other"]
LINK_KIND_LABELS = {"code": "Code", "input_file": "Input file", "reference_file": "Reference file",
                    "validation_file": "Validation file", "output_file": "Output file", "doc": "Document", "other": "Other"}
# Row-level results of a check / verification run
ROW_STATUSES = ["match", "mismatch", "missing_left", "missing_right"]
ROW_STATUS_ALIASES = {"pass": "match", "ok": "match", "matched": "match", "fail": "mismatch", "failed": "mismatch",
                      "different": "mismatch", "missing_in_left": "missing_left", "missing_in_right": "missing_right"}
MAX_RUN_ROWS = 200000          # hard limit on rows in one request
DEFAULT_MAX_RUN_ROWS = 5000    # rows STORED per run unless FLOWKB_MAX_RUN_ROWS says otherwise
MASKABLE_FIELDS = ["left", "right", "diff", "reason"]
MASK_TEXT = "[masked]"
DEFAULT_SETTINGS = {"mask_fields": [], "mask_keys": False}
# This site is deployed for one client. The name is shown in the header only; it is never used to group or filter.
SITE_CLIENT = (os.environ.get("FLOWKB_CLIENT_NAME") or "").strip()[:80]
# Reusable mappings (schema 5): a labelled lookup / field mapping / join rule that can be attached to nodes in many processes
MAPPING_KINDS = ["lookup", "field_mapping", "join_rule", "calculation", "filter_rule", "other"]
MAPPING_KIND_LABELS = {"lookup": "Code / category lookup", "field_mapping": "Field mapping", "join_rule": "Join rule",
                       "calculation": "Calculation / business rule", "filter_rule": "Filter / exclusion rule",
                       "other": "Other"}


# Upstream systems (schema 5): the systems data really comes from (SAP, TM1, a data warehouse...). One node per site, shared by
# every process. A system can be fed by other systems (SAP -> BigQuery), so lineage chains can be any depth.
SYSTEM_KINDS = ["erp", "planning", "reporting", "data_warehouse", "legacy", "other"]
SYSTEM_KIND_LABELS = {"erp": "ERP", "planning": "Planning / consolidation", "reporting": "BI / reporting",
                      "data_warehouse": "Data warehouse", "legacy": "Legacy system", "other": "Other"}
EXTRACT_METHODS = ["manual_export", "scheduled_report", "emailed_file", "shared_drive", "database_query", "api_feed", "other"]
EXTRACT_METHOD_LABELS = {"manual_export": "Manual export", "scheduled_report": "Scheduled report", "emailed_file": "Emailed file",
                         "shared_drive": "Dropped on a shared drive", "database_query": "Database query / view",
                         "api_feed": "API / connector feed", "other": "Other"}
SYSTEM_COLORS = ["#2563eb", "#16a34a", "#d97706", "#9333ea", "#dc2626", "#0891b2", "#be185d", "#4d7c0f", "#7c3aed", "#b45309"]
SYSTEM_SEEDS = [   # name, kind, aliases (matched against the older free-text "upstream system" field), colour
    ("SAP", "erp", "SAP ECC, SAP S/4HANA, SAP BW, S/4HANA", "#2563eb"),
    ("TM1", "planning", "IBM TM1, Planning Analytics, Cognos TM1", "#16a34a"),
    ("Cognos", "reporting", "IBM Cognos, Cognos Analytics", "#d97706"),
    ("Oracle EBS", "erp", "Oracle E-Business Suite, EBS", "#dc2626"),
    ("Hyperion/HFM", "planning", "Hyperion, HFM, Oracle Hyperion", "#9333ea"),
    ("Google BigQuery", "data_warehouse", "GCP BigQuery, BigQuery", "#0891b2"),
    ("Other", "other", "", "#6b7280"),
]


def max_run_rows():
    "Rows stored per run (env FLOWKB_MAX_RUN_ROWS, default 5000, clamped to 1..MAX_RUN_ROWS). Read on every call."
    raw = os.getenv("FLOWKB_MAX_RUN_ROWS", "").strip()
    if raw:
        try:
            return max(1, min(MAX_RUN_ROWS, int(raw)))
        except ValueError:
            pass
    return DEFAULT_MAX_RUN_ROWS


def norm_settings(v):
    "Project settings (JSON column) with defaults filled in; unknown keys dropped."
    v = v if isinstance(v, dict) else {}
    f = v.get("mask_fields")
    f = [x for x in MASKABLE_FIELDS if isinstance(f, list) and x in f]
    return {"mask_fields": f, "mask_keys": bool(v.get("mask_keys"))}


def masking_on(st):
    return bool(st["mask_fields"] or st["mask_keys"])


def mask_descriptor(st):
    return ",".join(st["mask_fields"] + (["keys"] if st["mask_keys"] else [])) or None


def mask_row_tuple(r, st):
    "r = (seq, key, left, right, diff, status, reason). Missing sides stay NULL (that reveals no data)."
    seq, key, lv, rv, diff, status, reason = r
    if st["mask_keys"]:
        key = "row-%d" % seq
    if "left" in st["mask_fields"] and lv is not None:
        lv = MASK_TEXT
    if "right" in st["mask_fields"] and rv is not None:
        rv = MASK_TEXT
    if "diff" in st["mask_fields"]:
        diff = None
    if "reason" in st["mask_fields"] and reason is not None:
        reason = MASK_TEXT
    return (seq, key, lv, rv, diff, status, reason)
DB_PLATFORMS = ["GCP BigQuery", "SQL Server", "Azure SQL", "PostgreSQL", "Oracle", "Snowflake", "Databricks",
                "Excel / file", "Other"]
# Connection details are descriptive only. Credentials are rejected on every write.
CREDENTIALS_MSG = ("Flow KB never stores credentials (passwords, keys, tokens, secrets or signed URLs). Remove them and "
                   "keep only the platform, server/project, database, table, SQL or file path; sign-in stays in the "
                   "platform's own secret store.")


def norm_type(t):
    return TYPE_ALIASES.get(t, t)


NODE_TYPES = {
    "input": {
        "label": "Input data", "short": "Input data", "color": "#2563eb", "shape": "parallelogram",
        "title_label": "Input name",
        "title_placeholder": "e.g. Claims extract.xlsx",
        "summary": ["source_system", "format", "refresh"],
        "fields": [
            {"key": "source_system", "label": "Original source system", "placeholder": "e.g. Claims admin system (table/view), SAP GL, manual"},
            {"key": "how_obtained", "label": "How it's obtained today", "placeholder": "Emailed by Claims team / manual export / copy-paste"},
            {"key": "owner", "label": "Owner", "placeholder": "Who owns / provides this data?"},
            {"key": "format", "label": "Format", "placeholder": "xlsx / csv / SQL view / PDF"},
            {"key": "refresh", "label": "Refresh / timing", "placeholder": "e.g. Monthly, available BD+2"},
            {"key": "access", "label": "Access granted?", "kind": "select", "options": ["", "Y", "N", "Requested"]},
            {"key": "notes", "label": "Notes", "kind": "textarea", "placeholder": "Where did the number come from before it reached the spreadsheet? Hard-coded values? Unknown origins?"},
            {"key": "platform", "label": "Platform", "kind": "select", "options": [""] + DB_PLATFORMS,
             "section": "Where the data lives",
             "section_help": "Connection details only. Never store passwords, keys or tokens: Flow KB rejects them."},
            {"key": "server", "label": "Server / project", "placeholder": "e.g. example-analytics-prod (GCP project) or sqlprod01"},
            {"key": "database", "label": "Database / dataset", "placeholder": "e.g. finance_mart"},
            {"key": "table_name", "label": "Table / view", "placeholder": "e.g. vw_claims_paid"},
            {"key": "sql", "label": "SQL query", "kind": "code", "placeholder": "SELECT ... FROM ... WHERE period = @period"},
            {"key": "file_path", "label": "File path / URL (Excel and file inputs)", "placeholder": "e.g. <data_root>/<process>/<YYYYMM>/input/extract.xlsx"},
            {"key": "sheet", "label": "Sheet / range", "placeholder": "e.g. Claims!A1:H5000"},
        ],
    },
    "process": {
        "label": "Process step", "short": "Step", "color": "#059669", "shape": "rect",
        "title_label": "Step name",
        "title_placeholder": "e.g. Paste extract into 'Raw' tab",
        "summary": ["performed_by", "tool", "time_taken"],
        "fields": [
            {"key": "description", "label": "Step description", "kind": "textarea", "placeholder": "Walk me through this step as if I were covering for you."},
            {"key": "performed_by", "label": "Performed by", "placeholder": "Name / role"},
            {"key": "tool", "label": "Tool / system", "placeholder": "Excel, SQL, SAP, Power Query..."},
            {"key": "time_taken", "label": "Time taken", "placeholder": "e.g. 3 hours per cycle"},
            {"key": "manual", "label": "Manual?", "kind": "select", "options": ["", "Y", "N", "Partly"]},
            {"key": "business_rules", "label": "Business rules / calculations", "kind": "textarea", "placeholder": "BR-01 Exclude cancelled policies (Status <> 'CANC')..."},
            {"key": "risk", "label": "Risk / pain point", "placeholder": "What has gone wrong here before?"},
            {"key": "notes", "label": "Notes", "kind": "textarea", "placeholder": "Judgement calls, workarounds, key-person risk"},
        ],
    },
    "output": {
        "label": "Output / artifact", "short": "Output", "color": "#d97706", "shape": "document",
        "title_label": "Artifact name",
        "title_placeholder": "e.g. Monthly Claims Reconciliation.xlsx",
        "summary": ["frequency", "effort", "consumers"],
        "fields": [
            {"key": "location", "label": "Location", "placeholder": "SharePoint / network drive path / system"},
            {"key": "format", "label": "Format", "placeholder": "Excel workbook / CSV / Power BI report"},
            {"key": "frequency", "label": "Frequency", "placeholder": "Monthly - produced by business day X"},
            {"key": "consumers", "label": "Consumers / audience", "placeholder": "CFO, Board pack, Regulator (RBNZ), Reinsurer"},
            {"key": "effort", "label": "Manual effort per cycle", "placeholder": "X hours / Y people"},
            {"key": "pain_points", "label": "Pain points", "kind": "textarea", "placeholder": "Errors, delays, key-person risk, version control"},
            {"key": "downstream", "label": "Downstream uses", "placeholder": "What decision or report is blocked if this is late or wrong?"},
            {"key": "notes", "label": "Notes / key tabs & KPIs", "kind": "textarea", "placeholder": "Tabs, tables or KPIs on the artifact; what does 'done' look like?"},
        ],
    },
    "check": {
        "label": "Check", "short": "Check", "color": "#7c3aed", "shape": "rounded",
        "title_label": "Check name",
        "title_placeholder": "e.g. Claims total vs GL 5100-5199",
        "summary": ["frequency", "performed_by"],
        "help": "A reconciliation or compare that is part of the monthly process (permanent; never archived).",
        "fields": [
            {"key": "description", "label": "What is compared", "kind": "textarea", "placeholder": "e.g. Team B reconciles Team A's claims total against the GL; a match means nothing dropped out."},
            {"key": "compares_node_id", "label": "Compares (left side)", "kind": "node", "col": True, "node_types": ["input", "process", "output"]},
            {"key": "against_node_id", "label": "Against (right side, a node)", "kind": "node", "col": True, "node_types": ["input", "process", "output"]},
            {"key": "against_ref", "label": "Against (outside the flow)", "col": True, "placeholder": "e.g. GL trial balance in SAP"},
            {"key": "tolerance", "label": "Tolerance (absolute difference)", "kind": "number", "col": True, "placeholder": "e.g. 1000"},
            {"key": "performed_by", "label": "Performed by", "placeholder": "Team, person or script"},
            {"key": "frequency", "label": "Frequency", "placeholder": "e.g. Monthly, BD+3"},
            {"key": "notes", "label": "Notes", "kind": "textarea"},
        ],
    },
    "verification": {
        "label": "Verification", "short": "Verification", "color": "#7c3aed", "shape": "dashed",
        "title_label": "Verification name",
        "title_placeholder": "e.g. Old vs new month-end report",
        "summary": ["method"],
        "help": "Proves the automation matches the old Excel process, on an output or on an input being replaced. "
                "Runs each parallel-run period, is signed off, then archived (hidden, results kept).",
        "fields": [
            {"key": "verifies_node_id", "label": "Verifies (an input or an output)", "kind": "node", "col": True, "node_types": ["input", "output"]},
            {"key": "required_periods", "label": "Periods that must match before sign-off", "placeholder": "3"},
            {"key": "tolerance", "label": "Tolerance (absolute difference)", "kind": "number", "col": True, "placeholder": "e.g. 0.01"},
            {"key": "method", "label": "How old and new are compared", "kind": "textarea", "placeholder": "e.g. Totals and row counts: old Excel file vs automated output"},
            {"key": "notes", "label": "Notes", "kind": "textarea"},
        ],
    },
    "human_validation": {
        "label": "Human validation", "short": "Human validation", "color": "#c026d3", "shape": "stadium",
        "title_label": "Person or team",
        "title_placeholder": "e.g. Jane Smith",
        "summary": ["role", "organisation", "email", "phone"],
        "help": "A person or team who reviews the output and does their piece each month (permanent).",
        "fields": [
            {"key": "role", "label": "Role / team", "placeholder": "e.g. Finance Manager"},
            {"key": "organisation", "label": "Organisation", "placeholder": "e.g. Example Client A"},
            {"key": "responsibility", "label": "Responsibility", "kind": "select", "options": [""] + RESPONSIBILITIES},
            {"key": "email", "label": "Email", "kind": "email", "placeholder": "name@client.co.nz"},
            {"key": "phone", "label": "Phone", "kind": "tel", "placeholder": "+64 ..."},
            {"key": "availability", "label": "Availability", "placeholder": "e.g. Tue/Thu mornings"},
            {"key": "validation_tests", "label": "Validation tests", "kind": "textarea", "placeholder": "T-01 Completeness: row counts match source\nT-02 Reconciliation: totals tie to GL"},
            {"key": "tolerance", "label": "Tolerance / sign-off criteria", "placeholder": "e.g. within $1,000 or 0.01%; N parallel-run months"},
            {"key": "notes", "label": "Notes", "kind": "textarea", "placeholder": "Who would notice first if a number were wrong? What evidence do they need?"},
        ],
    },
    "delivery": {
        "label": "Delivery", "short": "Delivery", "color": "#0f766e", "shape": "tab",
        "title_label": "Delivery name",
        "title_placeholder": "e.g. Finance month-end pack",
        "summary": ["channel", "trigger", "payload"],
        "help": "Who is informed or receives the outputs when they are run. Hangs off an output (permanent).",
        "fields": [
            {"key": "payload", "label": "What is delivered", "placeholder": "e.g. Month-end pack (xlsx + pdf)"},
            {"key": "channel", "label": "Channel", "kind": "select", "options": [""] + DELIVERY_CHANNELS},
            {"key": "trigger", "label": "Trigger", "kind": "select", "options": [""] + TRIGGERS},
            {"key": "schedule", "label": "Schedule (if the trigger is a schedule)", "placeholder": "e.g. BD+5 09:00"},
            {"key": "notes", "label": "Notes", "kind": "textarea"},
        ],
    },
}


PROJECT_META_FIELDS = [
    {"key": "business_unit", "label": "Business unit / team", "placeholder": "e.g. Finance - Actuarial Reporting"},
    {"key": "engagement_lead", "label": "Engagement lead (DSL)", "placeholder": "Name"},
    {"key": "client_sponsor", "label": "Client sponsor", "placeholder": "Name, role"},
    {"key": "start_date", "label": "Start date", "kind": "date"},
    {"key": "target_date", "label": "Target delivery date", "kind": "date"},
    {"key": "objective", "label": "One-line objective", "kind": "textarea", "placeholder": "Automate production of [artifact], reducing effort from X hours to Y hours..."},
    {"key": "in_scope", "label": "In scope", "kind": "textarea"},
    {"key": "out_of_scope", "label": "Out of scope", "kind": "textarea"},
    {"key": "risks", "label": "Risks / assumptions / issues", "kind": "textarea", "placeholder": "One per line"},
    {"key": "next_steps", "label": "Next steps", "kind": "textarea", "placeholder": "One per line, e.g. Schedule process walkthrough with producer"},
]

KNOWN_CLIENTS = ["Example Client A", "Example Client B"]

# Denormalised, indexed columns on `nodes` (copied from the JSON data on every save)
KEY_COLUMNS = ["source_system", "owner", "format", "refresh", "performed_by", "tool", "manual",
               "frequency", "location", "role", "organisation", "email", "phone", "responsibility"]

# --------------------------------------------------------------------------
# SQLite schema (version 2)
# --------------------------------------------------------------------------
SCHEMA_VERSION = 8
V1_NODE_COLS = ["id", "project_id", "type", "title", "x", "y", "data"] + KEY_COLUMNS + ["created_at", "updated_at"]
# Relationship columns on nodes (point at another node, or at a source row)
NODE_REF_COLS = ["source_id", "replaces_node_id", "verifies_node_id", "compares_node_id", "against_node_id",
                 "signed_off_by_node_id", "parent_node_id"]
NODE_SCALAR_COLS = ["verifies_target", "tolerance", "against_ref", "status", "phase_from", "phase_to",
                    "signed_off_by", "signed_off_at", "archived_at"]
NODE_EXTRA_COLS = NODE_REF_COLS + NODE_SCALAR_COLS
# Settable with PATCH /api/nodes/{id}. status / sign-off / archive change only through the lifecycle endpoints.
NODE_EDITABLE_COLS = ["source_id", "replaces_node_id", "verifies_node_id", "verifies_target", "tolerance",
                      "compares_node_id", "against_node_id", "against_ref", "phase_from", "phase_to", "parent_node_id"]
# Schema 8: drill-down. A node with parent_node_id is a sub-node of that node (e.g. the sheets, VBA modules and Power
# Queries inside one Excel workbook node). The top level of a process shows nodes without a parent; opening a node
# shows its children. Edges may carry structured `data` (e.g. lookup keys of a VLOOKUP / SUMIFS / pivot flow).
EDGE_DATA_MAX = 20000      # bytes of JSON per edge


def _sql_list(vals):
    return ",".join("'%s'" % v for v in vals)


def nodes_table_sql(name):
    return """CREATE TABLE IF NOT EXISTS {name} (
    id             TEXT PRIMARY KEY,
    project_id     INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    type           TEXT NOT NULL CHECK (type IN ({types})),
    title          TEXT NOT NULL DEFAULT '',
    x              REAL NOT NULL DEFAULT 0,
    y              REAL NOT NULL DEFAULT 0,
    data           TEXT NOT NULL DEFAULT '{{}}',      -- JSON: all fields for the node type
    source_system  TEXT, owner TEXT, format TEXT, refresh TEXT,
    performed_by   TEXT, tool TEXT, manual TEXT,
    frequency      TEXT, location TEXT,
    role           TEXT, organisation TEXT, email TEXT, phone TEXT, responsibility TEXT,
    -- input <-> data source; a DB input points at the Excel input it replaces
    source_id        INTEGER REFERENCES sources(id) ON DELETE SET NULL,
    replaces_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    -- verification: proves an output OR an input that is being replaced
    verifies_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    verifies_target  TEXT CHECK (verifies_target IN ('input','output')),
    tolerance        REAL,
    -- check (permanent monthly compare): left side vs right side
    compares_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    against_node_id  TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    against_ref      TEXT,
    -- lifecycle: only verification is signed_off / archived; only input is superseded
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ({statuses})),
    phase_from     TEXT NOT NULL DEFAULT 'discovery' CHECK (phase_from IN ({phases})),
    phase_to       TEXT CHECK (phase_to IN ({phases})),
    signed_off_by  TEXT,
    signed_off_by_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    signed_off_at  TEXT,
    archived_at    TEXT,
    -- schema 8: drill-down (sub-node of another node; the parent going away lifts it to the top level)
    parent_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);""".format(name=name, types=_sql_list(NODE_TYPES), statuses=_sql_list(NODE_STATUSES), phases=_sql_list(PHASES))


TABLES_SQL = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS schema_info (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS projects (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    client            TEXT NOT NULL DEFAULT '',
    name              TEXT NOT NULL DEFAULT '',
    description       TEXT NOT NULL DEFAULT '',
    meta              TEXT NOT NULL DEFAULT '{}',   -- JSON: snapshot, scope, risks, next steps
    source_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,  -- seeded from
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    phase             TEXT NOT NULL DEFAULT 'discovery' CHECK (phase IN (%(phases)s)),
    phase_changed_at  TEXT,
    settings          TEXT NOT NULL DEFAULT '{}'   -- JSON (schema 4): mask_fields, mask_keys
);
-- Schema 5: a data source that feeds several processes, confirmed by a person (the match itself is computed)
CREATE TABLE IF NOT EXISTS canonical_sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',
    notes       TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
-- Schema 5: reusable, labelled mappings (code lookups, field mappings, join rules) attached to nodes in many processes
CREATE TABLE IF NOT EXISTS mappings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'other' CHECK (kind IN (%(mkinds)s)),
    description TEXT, definition TEXT, reference TEXT,
    labels      TEXT NOT NULL DEFAULT '[]',          -- JSON array of lower-case tags
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mapping_uses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mapping_id  INTEGER NOT NULL REFERENCES mappings(id) ON DELETE CASCADE,
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT 'use' CHECK (role IN ('use','coverage_check')),   -- a check node that tests the mapping for stale / unmapped keys
    note        TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE (mapping_id, node_id)
);
-- Schema 5: nodes a person said should not be suggested as a reusable mapping
CREATE TABLE IF NOT EXISTS mapping_dismissed (node_id TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE, created_at TEXT NOT NULL);
-- Schema 5: upstream systems (shared by all processes), the feeds between them, and which systems each input comes from
CREATE TABLE IF NOT EXISTS systems (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL COLLATE NOCASE UNIQUE,
    kind        TEXT NOT NULL DEFAULT 'other' CHECK (kind IN (%(skinds)s)),
    aliases     TEXT NOT NULL DEFAULT '',            -- comma-separated other names, matched against free-text "upstream system"
    owning_team TEXT, contact TEXT, description TEXT, color TEXT, notes TEXT,
    created_by  TEXT NOT NULL DEFAULT 'user',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS system_edges (          -- from_id feeds to_id (SAP -> BigQuery)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id     INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    to_id       INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    method      TEXT, note TEXT,
    created_by  TEXT NOT NULL DEFAULT 'user',
    created_at  TEXT NOT NULL,
    UNIQUE (from_id, to_id),
    CHECK (from_id <> to_id)
);
CREATE TABLE IF NOT EXISTS source_origins (        -- an input (source) is supplied from this system
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    created_by  TEXT NOT NULL DEFAULT 'user',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (source_id, system_id)
);
-- One row per logical data source. Input nodes point at it with nodes.source_id.
CREATE TABLE IF NOT EXISTS sources (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id           INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name                 TEXT NOT NULL DEFAULT '',
    process_name         TEXT,
    source_kind          TEXT NOT NULL DEFAULT 'manual_excel' CHECK (source_kind IN (%(kinds)s)),
    provided_by          TEXT, provider_contact TEXT, upstream_system TEXT,
    file_name            TEXT, file_location TEXT,          -- e.g. input/ in the client folder
    frequency            TEXT CHECK (frequency IN (%(freqs)s)),
    manual_hours_month   REAL NOT NULL DEFAULT 0,
    baseline_hours_month REAL,                              -- hours before it moved off Excel
    db_target            TEXT, db_target_confirmed INTEGER NOT NULL DEFAULT 0,
    replaced_by_node_id  TEXT REFERENCES nodes(id) ON DELETE SET NULL,   -- the DB input node
    replaced_at          TEXT, eliminated_reason TEXT,
    priority_override    INTEGER,
    notes                TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    canonical_id         INTEGER REFERENCES canonical_sources(id) ON DELETE SET NULL,   -- schema 5: confirmed same data source across processes
    match_separate       INTEGER NOT NULL DEFAULT 0,                                    -- schema 5: confirmed NOT the same as an auto-match
    extract_method       TEXT,                                                          -- schema 5: how the extract is produced (manual export, scheduled report...)
    maturity             TEXT NOT NULL DEFAULT 'red' CHECK (maturity IN ('red','amber','green')),   -- schema 6: red sheet in reference Excel / amber file on SharePoint / green database table
    maturity_workbook    TEXT, maturity_sheet TEXT,                                     -- red: the reference workbook and the sheet in it
    maturity_url         TEXT,                                                          -- amber: SharePoint path or URL of the standalone file
    maturity_connection  TEXT,                                                          -- green: connection / database / dataset (the table itself is db_target, schema.table)
    maturity_system_id   INTEGER REFERENCES systems(id) ON DELETE SET NULL,             -- green: the system the table lives in (e.g. Google BigQuery)
    maturity_changed_at  TEXT, maturity_changed_by TEXT
);
-- Schema 6: the stage history of an input (who moved it, when, why)
CREATE TABLE IF NOT EXISTS source_maturity_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    from_stage  TEXT CHECK (from_stage IN ('red','amber','green')),
    to_stage    TEXT NOT NULL CHECK (to_stage IN ('red','amber','green')),
    note        TEXT,
    location    TEXT,                               -- JSON snapshot of the location fields at that time
    changed_by  TEXT NOT NULL DEFAULT 'user',
    changed_at  TEXT NOT NULL
);
%(nodes)s
-- Schema 7: cross-process lineage. An input (source) is fed by another process: by one of its output (or step) nodes, or by the
-- process in general (from_node_id NULL). One row per upstream process per input.
CREATE TABLE IF NOT EXISTS source_feeds (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id        INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    from_project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_node_id     TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    note             TEXT,
    created_by       TEXT NOT NULL DEFAULT 'user',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE (source_id, from_project_id)
);
CREATE TABLE IF NOT EXISTS edges (
    id          TEXT PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_id   TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    target_id   TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    label       TEXT NOT NULL DEFAULT '',
    data        TEXT NOT NULL DEFAULT '{}',          -- schema 8: JSON, e.g. mechanism, lookup keys, formula count
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
-- Delivery: who receives an output (rows hang off a delivery node)
CREATE TABLE IF NOT EXISTS delivery_recipients (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id        TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    recipient      TEXT NOT NULL,
    recipient_kind TEXT NOT NULL DEFAULT 'person' CHECK (recipient_kind IN (%(rkinds)s)),
    channel        TEXT NOT NULL DEFAULT 'email',
    address        TEXT,
    created_at     TEXT NOT NULL
);
-- Runs: checks run every period forever; verifications run per parallel-run period
CREATE TABLE IF NOT EXISTS check_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    period      TEXT NOT NULL,                       -- YYYYMM
    run_no      INTEGER NOT NULL DEFAULT 1,
    old_value   REAL, new_value REAL,
    matched     INTEGER NOT NULL CHECK (matched IN (0,1)),
    superseded  INTEGER NOT NULL DEFAULT 0,          -- a later run of the same period replaced it
    summary     TEXT, run_at TEXT NOT NULL, run_by TEXT,
    UNIQUE (node_id, period, run_no)
);
-- Row-level results of a run (schema 3). One row per compared key.
CREATE TABLE IF NOT EXISTS check_run_rows (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES check_runs(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    row_key     TEXT NOT NULL,
    left_value  TEXT, right_value TEXT,
    diff        REAL,
    status      TEXT NOT NULL CHECK (status IN (%(rstat)s)),
    reason      TEXT
);
-- Typed links on any node (schema 3): code, input / reference / validation / output files, documents
CREATE TABLE IF NOT EXISTS node_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL DEFAULT 'other' CHECK (kind IN (%(lkinds)s)),
    label       TEXT NOT NULL DEFAULT '',
    url         TEXT,                               -- http(s) URL, or a file path in the client folder structure
    repo        TEXT, repo_path TEXT, commit_sha TEXT,   -- code links (e.g. owner/repo, sql/x.sql, a1b2c3d)
    period      TEXT,                               -- YYYYMM the file belongs to (optional)
    notes       TEXT,
    created_at  TEXT NOT NULL, updated_at TEXT NOT NULL
);
-- Audit trail; agent changes land with review_state='proposed' until approved
CREATE TABLE IF NOT EXISTS lifecycle_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    node_id      TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    source_id    INTEGER REFERENCES sources(id) ON DELETE SET NULL,
    event        TEXT NOT NULL,
    detail       TEXT,                               -- JSON
    actor        TEXT,
    review_state TEXT CHECK (review_state IN ('proposed','approved')),
    reviewed_by  TEXT, reviewed_at TEXT,
    at           TEXT NOT NULL
);
""" % {"phases": _sql_list(PHASES), "kinds": _sql_list(SOURCE_KINDS), "freqs": _sql_list(FREQUENCIES),
       "rkinds": _sql_list(RECIPIENT_KINDS), "nodes": nodes_table_sql("nodes"),
       "rstat": _sql_list(ROW_STATUSES), "lkinds": _sql_list(LINK_KINDS), "mkinds": _sql_list(MAPPING_KINDS), "skinds": _sql_list(SYSTEM_KINDS)}

# check_runs columns added in schema 3 (ALTER TABLE ... ADD COLUMN; all nullable so the upgrade is additive)
RUN_SIDE_FIELDS = ["node_id", "label", "ref", "sheet", "hash", "modified"]
RUN_EXTRA_COLS = ([("%s_%s" % (side, f), "TEXT") for side in ("left", "right") for f in RUN_SIDE_FIELDS]
                  + [("key_label", "TEXT"), ("value_label", "TEXT"), ("rows_compared", "INTEGER"),
                     ("rows_matched", "INTEGER"), ("rows_mismatched", "INTEGER"), ("missing_left", "INTEGER"),
                     ("missing_right", "INTEGER"), ("tolerance_used", "REAL"), ("message", "TEXT")]
                  # schema 4: rows dropped by the per-run cap, hashed keys, which fields were masked before storage
                  + [("rows_dropped", "INTEGER"), ("keys_hashed", "INTEGER"), ("key_hash_alg", "TEXT"),
                     ("masked", "TEXT")])

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_nodes_project ON nodes(project_id);
CREATE INDEX IF NOT EXISTS idx_nodes_type ON nodes(type);
CREATE INDEX IF NOT EXISTS idx_nodes_source_system ON nodes(source_system);
CREATE INDEX IF NOT EXISTS idx_nodes_email ON nodes(email);
CREATE INDEX IF NOT EXISTS idx_nodes_status ON nodes(project_id, status);
CREATE INDEX IF NOT EXISTS idx_nodes_source ON nodes(source_id);
CREATE INDEX IF NOT EXISTS idx_nodes_verifies ON nodes(verifies_node_id);
CREATE INDEX IF NOT EXISTS idx_edges_project ON edges(project_id);
CREATE INDEX IF NOT EXISTS idx_nodes_parent ON nodes(parent_node_id);
CREATE INDEX IF NOT EXISTS idx_sources_project ON sources(project_id, source_kind);
CREATE INDEX IF NOT EXISTS idx_delivery_node ON delivery_recipients(node_id);
CREATE INDEX IF NOT EXISTS idx_runs_node ON check_runs(node_id, period);
CREATE INDEX IF NOT EXISTS idx_events_project ON lifecycle_events(project_id, review_state);
CREATE INDEX IF NOT EXISTS idx_runs_project ON check_runs(project_id);
CREATE INDEX IF NOT EXISTS idx_run_rows_run ON check_run_rows(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_run_rows_status ON check_run_rows(run_id, status, seq);
CREATE INDEX IF NOT EXISTS idx_links_node ON node_links(node_id);
CREATE INDEX IF NOT EXISTS idx_links_project ON node_links(project_id, kind);
CREATE INDEX IF NOT EXISTS idx_sources_canonical ON sources(canonical_id);
CREATE INDEX IF NOT EXISTS idx_mapuses_mapping ON mapping_uses(mapping_id);
CREATE INDEX IF NOT EXISTS idx_mapuses_node ON mapping_uses(node_id);
CREATE INDEX IF NOT EXISTS idx_mapuses_project ON mapping_uses(project_id);
CREATE INDEX IF NOT EXISTS idx_origins_system ON source_origins(system_id);
CREATE INDEX IF NOT EXISTS idx_sysedges_to ON system_edges(to_id);
CREATE INDEX IF NOT EXISTS idx_maturity_hist_source ON source_maturity_history(source_id, id);
CREATE INDEX IF NOT EXISTS idx_feeds_from ON source_feeds(from_project_id);
CREATE INDEX IF NOT EXISTS idx_feeds_node ON source_feeds(from_node_id);

-- Rule: only verification nodes are signed off / archived; only input nodes are superseded.
CREATE TRIGGER IF NOT EXISTS trg_nodes_lifecycle_ins BEFORE INSERT ON nodes
WHEN (NEW.status IN ('signed_off','archived') AND NEW.type <> 'verification')
  OR (NEW.status = 'superseded' AND NEW.type <> 'input')
BEGIN SELECT RAISE(ABORT, 'only verification nodes can be signed off or archived, and only input nodes superseded'); END;
CREATE TRIGGER IF NOT EXISTS trg_nodes_lifecycle_upd BEFORE UPDATE ON nodes
WHEN (NEW.status IN ('signed_off','archived') AND NEW.type <> 'verification')
  OR (NEW.status = 'superseded' AND NEW.type <> 'input')
BEGIN SELECT RAISE(ABORT, 'only verification nodes can be signed off or archived, and only input nodes superseded'); END;
"""

PRIORITY_SQL = """CASE WHEN s.source_kind IN ('manual_excel','pending') THEN COALESCE(s.priority_override, CAST(ROUND(100 * (
        0.4 * MIN(s.manual_hours_month / 10.0, 1)
      + 0.3 * MIN(COALESCE(r.downstream_nodes, 0) / 7.0, 1)
      + 0.2 * MIN(COALESCE(r.downstream_outputs, 0) / 2.0, 1)
      + 0.1 * (s.db_target IS NOT NULL AND s.db_target <> ''))) AS INTEGER)) END"""

VIEWS = [
    ("v_nodes", "SELECT p.client, p.name AS project, n.* FROM nodes n JOIN projects p ON p.id = n.project_id"),
    ("v_inputs", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS input, n.source_system, n.owner, "
                 "n.format, n.refresh, n.data, n.status, n.source_id, s.source_kind, s.manual_hours_month, s.db_target, s.maturity "
                 "FROM nodes n JOIN projects p ON p.id = n.project_id LEFT JOIN sources s ON s.id = n.source_id "
                 "WHERE n.type = 'input'"),
    ("v_processes", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS step, n.performed_by, n.tool, "
                    "n.manual, n.data FROM nodes n JOIN projects p ON p.id = n.project_id WHERE n.type = 'process'"),
    ("v_outputs", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS artifact, n.location, n.format, "
                  "n.frequency, n.data FROM nodes n JOIN projects p ON p.id = n.project_id WHERE n.type = 'output'"),
    # v_validators keeps its schema-1 name and columns so saved queries still work
    ("v_validators", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS name, n.role, n.organisation, "
                     "n.responsibility, n.email, n.phone, n.data FROM nodes n JOIN projects p ON p.id = n.project_id "
                     "WHERE n.type = 'human_validation'"),
    ("v_human_validation", "SELECT * FROM v_validators"),
    ("v_checks", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS check_name, n.performed_by, "
                 "n.frequency, c.title AS compares, a.title AS against, n.against_ref, n.tolerance, n.data "
                 "FROM nodes n JOIN projects p ON p.id = n.project_id LEFT JOIN nodes c ON c.id = n.compares_node_id "
                 "LEFT JOIN nodes a ON a.id = n.against_node_id WHERE n.type = 'check'"),
    ("v_verifications", "SELECT p.client, p.name AS project, n.project_id, n.id, n.title AS verification, n.status, "
                        "n.verifies_target, t.title AS verifies, n.tolerance, n.signed_off_by, n.signed_off_at, "
                        "n.archived_at, (SELECT COUNT(DISTINCT period) FROM check_runs cr WHERE cr.node_id = n.id "
                        "AND cr.superseded = 0) AS periods_run, (SELECT SUM(1 - matched) FROM check_runs cr "
                        "WHERE cr.node_id = n.id AND cr.superseded = 0) AS failing_runs "
                        "FROM nodes n JOIN projects p ON p.id = n.project_id LEFT JOIN nodes t ON t.id = n.verifies_node_id "
                        "WHERE n.type = 'verification'"),
    ("v_edges", "SELECT p.client, p.name AS project, e.project_id, e.id, s.type AS source_type, s.title AS source, "
                "e.label, t.type AS target_type, t.title AS target FROM edges e JOIN projects p ON p.id = e.project_id "
                "JOIN nodes s ON s.id = e.source_id JOIN nodes t ON t.id = e.target_id"),
    ("v_source_reach", "WITH RECURSIVE reach(src, node_id) AS ("
                       " SELECT n.source_id, e.target_id FROM nodes n JOIN edges e ON e.source_id = n.id"
                       " WHERE n.type = 'input' AND n.source_id IS NOT NULL AND n.status = 'active'"
                       " UNION SELECT r.src, e.target_id FROM reach r JOIN edges e ON e.source_id = r.node_id) "
                       "SELECT r.src AS source_id, COUNT(DISTINCT r.node_id) AS downstream_nodes, "
                       "COUNT(DISTINCT CASE WHEN n.type = 'output' THEN n.id END) AS downstream_outputs "
                       "FROM reach r JOIN nodes n ON n.id = r.node_id GROUP BY r.src"),
    ("v_sources", "SELECT p.client, p.name AS project, s.*, COALESCE(r.downstream_nodes, 0) AS downstream_nodes, "
                  "COALESCE(r.downstream_outputs, 0) AS downstream_outputs, " + PRIORITY_SQL + " AS priority "
                  "FROM sources s JOIN projects p ON p.id = s.project_id LEFT JOIN v_source_reach r ON r.source_id = s.id"),
    ("v_source_systems", "SELECT p.name AS project, s.id AS source_id, s.name AS source, s.source_kind, s.provided_by AS supplying_team, "
                         "s.extract_method, y.id AS system_id, y.name AS system, y.kind AS system_kind, y.owning_team AS system_team "
                         "FROM source_origins o JOIN sources s ON s.id = o.source_id JOIN projects p ON p.id = s.project_id "
                         "JOIN systems y ON y.id = o.system_id"),
    ("v_process_feeds", "SELECT fp.name AS from_process, f.from_project_id, fn.title AS from_node, f.from_node_id, "
                        "tp.name AS to_process, s.project_id AS to_project_id, s.id AS source_id, s.name AS source, f.note, "
                        "f.created_by, f.created_at FROM source_feeds f JOIN sources s ON s.id = f.source_id "
                        "JOIN projects tp ON tp.id = s.project_id JOIN projects fp ON fp.id = f.from_project_id "
                        "LEFT JOIN nodes fn ON fn.id = f.from_node_id"),
    ("v_maturity_history", "SELECT p.name AS project, s.id AS source_id, s.name AS source, h.id, h.from_stage, h.to_stage, h.note, "
                           "h.changed_by, h.changed_at, h.location FROM source_maturity_history h JOIN sources s ON s.id = h.source_id "
                           "JOIN projects p ON p.id = s.project_id"),
    ("v_outputs_missing_delivery", "SELECT p.client, p.name AS project, n.id, n.project_id, n.title FROM nodes n "
                                   "JOIN projects p ON p.id = n.project_id WHERE n.type = 'output' AND n.status = 'active' "
                                   "AND NOT EXISTS (SELECT 1 FROM edges e JOIN nodes d ON d.id = e.target_id "
                                   "WHERE e.source_id = n.id AND d.type = 'delivery')"),
    ("v_live_nodes", "SELECT * FROM nodes WHERE status IN ('active','signed_off')"),
    ("v_check_runs", "SELECT p.client, p.name AS project, n.type AS node_type, n.title AS node, cr.* FROM check_runs cr "
                     "JOIN nodes n ON n.id = cr.node_id JOIN projects p ON p.id = cr.project_id"),
    ("v_review_queue", "SELECT p.client, p.name AS project, ev.* FROM lifecycle_events ev "
                       "JOIN projects p ON p.id = ev.project_id WHERE ev.review_state = 'proposed'"),
    ("v_node_links", "SELECT p.client, p.name AS project, n.type AS node_type, n.title AS node, l.* FROM node_links l "
                     "JOIN nodes n ON n.id = l.node_id JOIN projects p ON p.id = l.project_id"),
    ("v_run_rows", "SELECT p.client, p.name AS project, n.type AS node_type, n.title AS node, cr.period, cr.run_no, "
                   "cr.superseded, rr.* FROM check_run_rows rr JOIN check_runs cr ON cr.id = rr.run_id "
                   "JOIN nodes n ON n.id = cr.node_id JOIN projects p ON p.id = cr.project_id"),
    ("v_run_failures", "SELECT p.client, p.name AS project, n.title AS node, cr.period, cr.run_no, rr.row_key, "
                       "rr.left_value, rr.right_value, rr.diff, rr.status, rr.reason FROM check_run_rows rr "
                       "JOIN check_runs cr ON cr.id = rr.run_id JOIN nodes n ON n.id = cr.node_id "
                       "JOIN projects p ON p.id = cr.project_id WHERE rr.status <> 'match' AND cr.superseded = 0"),
]


def now():
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def new_id():
    return uuid.uuid4().hex[:12]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class Raw(object):
    def __init__(self, body, content_type, filename=None):
        self.body = body
        self.content_type = content_type
        self.filename = filename


def connect(path=None):
    conn = sqlite3.connect(path or DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _table_sql(conn, name):
    r = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return r[0] if r else None


def _cols(conn, table):
    return [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)]


def backup_db(conn, tag):
    "Copy the whole database next to itself (online backup API) before a schema change."
    d = os.path.dirname(os.path.abspath(DB_PATH))
    dst = os.path.join(d, "flowkb.%s-%s.db" % (tag, datetime.datetime.now().strftime("%Y%m%d-%H%M%S")))
    b = sqlite3.connect(dst)
    try:
        conn.backup(b)
    finally:
        b.close()
    return dst


def _rebuild_nodes_v2(conn):
    """Schema 1 -> 2. SQLite cannot change a CHECK constraint in place, so `nodes` is rebuilt:
    every row and column is copied, 'validator' becomes 'human_validation', edges are untouched."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
            conn.execute('DROP VIEW IF EXISTS "%s"' % name)
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='nodes'").fetchall():
            conn.execute('DROP TRIGGER IF EXISTS "%s"' % name)
        conn.execute("DROP TABLE IF EXISTS nodes_v2")
        conn.execute(nodes_table_sql("nodes_v2"))
        old = _cols(conn, "nodes")
        keep = [c for c in V1_NODE_COLS if c in old]
        sel = ", ".join("CASE type WHEN 'validator' THEN 'human_validation' ELSE type END" if c == "type" else c
                        for c in keep)
        conn.execute("INSERT INTO nodes_v2 (%s) SELECT %s FROM nodes" % (", ".join(keep), sel))
        n_old = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        n_new = conn.execute("SELECT COUNT(*) FROM nodes_v2").fetchone()[0]
        if n_old != n_new:
            raise RuntimeError("node count changed during migration (%d -> %d)" % (n_old, n_new))
        conn.execute("DROP TABLE nodes")
        conn.execute("ALTER TABLE nodes_v2 RENAME TO nodes")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError("foreign key check failed after migration: %r" % [tuple(r) for r in bad[:5]])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _recreate_views(conn):
    for name, _ in reversed(VIEWS):
        conn.execute('DROP VIEW IF EXISTS "%s"' % name)
    for name, sql in VIEWS:
        conn.execute('CREATE VIEW "%s" AS %s' % (name, sql))


def ensure_schema(conn):
    """Create or upgrade the database to schema 2. Additive and idempotent: safe to run on every start.
    Returns a dict describing what changed."""
    report = {"backup": None, "rebuilt_nodes": False, "validators_converted": 0, "sources_backfilled": 0,
              "from_version": None, "run_columns_added": 0}
    existing = _table_sql(conn, "nodes") is not None
    if existing:
        old = None
        if _table_sql(conn, "schema_info") is not None:
            r = conn.execute("SELECT value FROM schema_info WHERE key='schema_version'").fetchone()
            old = int(r[0]) if r and str(r[0]).isdigit() else None
        if old is None:
            old = 2 if "status" in _cols(conn, "nodes") else 1
        report["from_version"] = old
        if old < SCHEMA_VERSION:      # back up once, before any change
            report["backup"] = backup_db(conn, "pre-v%d" % SCHEMA_VERSION)
        elif _table_sql(conn, "systems") is None:      # a schema-5 database from before upstream systems existed
            report["backup"] = backup_db(conn, "pre-systems")
    conn.executescript(TABLES_SQL)          # IF NOT EXISTS: creates schema-2 tables, leaves existing ones alone
    pcols = _cols(conn, "projects")
    if "phase" not in pcols:
        conn.execute("ALTER TABLE projects ADD COLUMN phase TEXT NOT NULL DEFAULT 'discovery' "
                     "CHECK (phase IN (%s))" % _sql_list(PHASES))
    if "phase_changed_at" not in pcols:
        conn.execute("ALTER TABLE projects ADD COLUMN phase_changed_at TEXT")
    if "settings" not in pcols:
        conn.execute("ALTER TABLE projects ADD COLUMN settings TEXT NOT NULL DEFAULT '{}'")
    conn.commit()
    scols = _cols(conn, "sources")      # schema 5: additive columns on sources (new tables were created above)
    if "canonical_id" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN canonical_id INTEGER REFERENCES canonical_sources(id) ON DELETE SET NULL")
    if "match_separate" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN match_separate INTEGER NOT NULL DEFAULT 0")
    if "extract_method" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN extract_method TEXT")
    for c, ddl in (("maturity", "TEXT NOT NULL DEFAULT 'red' CHECK (maturity IN ('red','amber','green'))"),
                   ("maturity_workbook", "TEXT"), ("maturity_sheet", "TEXT"), ("maturity_url", "TEXT"),
                   ("maturity_connection", "TEXT"),
                   ("maturity_system_id", "INTEGER REFERENCES systems(id) ON DELETE SET NULL"),
                   ("maturity_changed_at", "TEXT"), ("maturity_changed_by", "TEXT")):     # schema 6
        if c not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN %s %s" % (c, ddl))
    conn.commit()
    if "status" not in _cols(conn, "nodes"):
        report["validators_converted"] = conn.execute("SELECT COUNT(*) FROM nodes WHERE type='validator'").fetchone()[0]
        _rebuild_nodes_v2(conn)
        report["rebuilt_nodes"] = True
    if "parent_node_id" not in _cols(conn, "nodes"):          # schema 8: drill-down sub-nodes
        conn.execute("ALTER TABLE nodes ADD COLUMN parent_node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL")
    if "data" not in _cols(conn, "edges"):                    # schema 8: structured edge data
        conn.execute("ALTER TABLE edges ADD COLUMN data TEXT NOT NULL DEFAULT '{}'")
    rcols = _cols(conn, "check_runs")
    for c, typ in RUN_EXTRA_COLS:
        if c not in rcols:
            conn.execute("ALTER TABLE check_runs ADD COLUMN %s %s" % (c, typ))
            report["run_columns_added"] += 1
    conn.commit()
    conn.executescript(INDEX_SQL)
    _recreate_views(conn)
    if not conn.execute("SELECT 1 FROM schema_info WHERE key='sources_backfilled'").fetchone():
        report["sources_backfilled"] = backfill_sources(conn)
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('sources_backfilled', ?)", (now(),))
    if not conn.execute("SELECT 1 FROM schema_info WHERE key='systems_seeded'").fetchone():
        if not conn.execute("SELECT 1 FROM systems LIMIT 1").fetchone():
            seed_systems(conn)
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('systems_seeded', ?)", (now(),))
    if not conn.execute("SELECT 1 FROM schema_info WHERE key='origins_backfilled'").fetchone():
        report["origins_linked"] = backfill_source_origins(conn)
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('origins_backfilled', ?)", (now(),))
    if not conn.execute("SELECT 1 FROM schema_info WHERE key='maturity_backfilled'").fetchone():
        report["maturity"] = backfill_maturity(conn)
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('maturity_backfilled', ?)", (now(),))
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('maturity_backfill_report', ?)",
                     (json.dumps(report["maturity"]),))
    conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    if report["rebuilt_nodes"]:
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('migrated_v1_to_v2', ?)",
                     (json.dumps(dict(report, at=now())),))
    if report["from_version"] is not None and report["from_version"] < SCHEMA_VERSION:
        conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('migrated_to_v%d', ?)" % SCHEMA_VERSION,
                     (json.dumps(dict(report, at=now())),))
    conn.commit()
    return report


def init_db(seed=True):
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with LOCK:
        conn = connect()
        try:
            report = ensure_schema(conn)
            if report["from_version"] is not None and report["from_version"] < SCHEMA_VERSION:
                print("Flow KB: upgraded database from schema %d to %d (backup: %s, validators -> human_validation: "
                      "%d, sources created: %d, run columns added: %d)" % (
                          report["from_version"], SCHEMA_VERSION, report["backup"], report["validators_converted"],
                          report["sources_backfilled"], report["run_columns_added"]), flush=True)
            if report.get("maturity"):
                m = report["maturity"]
                print("Flow KB: input maturity backfilled: %d red, %d amber, %d green (inferred: %d amber, %d green; "
                      "everything else defaulted to red)" % (m["red"], m["amber"], m["green"], m["inferred_amber"],
                                                              m["inferred_green"]), flush=True)
            seeded = conn.execute("SELECT value FROM schema_info WHERE key='seeded'").fetchone()
            if seed and not seeded:
                seed_example(conn)
                conn.execute("INSERT OR REPLACE INTO schema_info(key, value) VALUES ('seeded', ?)", (now(),))
                conn.commit()
            return report
        finally:
            conn.close()


# --------------------------------------------------------------------------
# Row helpers
# --------------------------------------------------------------------------
def loads(s, default=None):
    try:
        v = json.loads(s) if s else default
        return v if v is not None else default
    except (ValueError, TypeError):
        return default


def project_dict(row, counts=None):
    d = {k: row[k] for k in row.keys()}
    d["meta"] = loads(d.get("meta"), {})
    d["settings"] = norm_settings(loads(d.get("settings"), {}))
    if counts is not None:
        d["counts"] = counts
    return d


def node_dict(row):
    d = {"id": row["id"], "project_id": row["project_id"], "type": row["type"], "title": row["title"],
         "x": row["x"], "y": row["y"], "data": loads(row["data"], {})}
    keys = row.keys()
    for c in NODE_EXTRA_COLS:
        if c in keys:
            d[c] = row[c]
    d["created_at"], d["updated_at"] = row["created_at"], row["updated_at"]
    return d


def edge_dict(row):
    return {"id": row["id"], "project_id": row["project_id"], "source_id": row["source_id"],
            "target_id": row["target_id"], "label": row["label"],
            "data": loads(row["data"], {}) if "data" in row.keys() else {},
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def clean_edge_data(data):
    """Edge data (schema 8): a JSON object of structure facts about the flow (mechanism, lookup keys, columns, counts).
    Unlike node data, values may be lists / objects. Keys starting with '_' and null values are dropped; credentials are
    refused anywhere in it."""
    if data in (None, ""):
        return {}
    if isinstance(data, str):
        data = loads(data, None)
    if not isinstance(data, dict):
        raise ApiError(400, "edge data must be a JSON object")
    out = {k: v for k, v in data.items() if isinstance(k, str) and not k.startswith("_") and v is not None}
    text = json.dumps(out, ensure_ascii=False)
    if len(text.encode("utf8")) > EDGE_DATA_MAX:
        raise ApiError(400, "edge data is larger than %d bytes: keep examples short" % EDGE_DATA_MAX)

    def strings(v):
        if isinstance(v, str):
            yield v
        elif isinstance(v, dict):
            for x in v.values():
                yield from strings(x)
        elif isinstance(v, list):
            for x in v:
                yield from strings(x)
    reject_credentials(list(strings(out)), "Edge data", strict=True)
    return out


def row_dict(row):
    return {k: row[k] for k in row.keys()} if row is not None else None


def clean_data(data):
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        if not isinstance(k, str) or k.startswith("_"):
            continue
        if v is None:
            continue
        out[k] = v if isinstance(v, (str, int, float, bool)) else json.dumps(v)
    return out


def key_values(data):
    vals = []
    for k in KEY_COLUMNS:
        v = data.get(k)
        vals.append(str(v).strip() if v not in (None, "") else None)
    return vals


def get_project_row(conn, pid):
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if not row:
        raise ApiError(404, "Process %s not found" % pid)
    return row


def touch_project(conn, pid):
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now(), pid))


def insert_project(conn, client, name, description="", meta=None, source_project_id=None, phase=None, settings=None):
    ts = now()
    phase = phase if phase in PHASES else "discovery"
    cur = conn.execute(
        "INSERT INTO projects(client, name, description, meta, source_project_id, created_at, updated_at, phase, settings) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (client or "", name or "Untitled process", description or "", json.dumps(meta or {}),
         source_project_id, ts, ts, phase, json.dumps(norm_settings(settings))))
    return cur.lastrowid


def insert_node(conn, pid, ntype, title="", x=0, y=0, data=None, nid=None, fields=None, auto_source=True):
    """Insert a node. `fields` holds schema-2 columns (already validated). Input nodes get a sources row
    unless one is given or auto_source is False."""
    ntype = norm_type(ntype)
    if ntype not in NODE_TYPES:
        raise ApiError(400, "Unknown node type %r (one of: %s)" % (ntype, ", ".join(NODE_TYPES)))
    data = clean_data(data or {})
    nid = nid or new_id()
    ts = now()
    f = {k: v for k, v in (fields or {}).items() if k in NODE_EXTRA_COLS}
    f.setdefault("status", "active")
    f.setdefault("phase_from", "automation" if ntype == "verification" else "discovery")
    cols = KEY_COLUMNS + list(f)
    conn.execute(
        "INSERT INTO nodes(id, project_id, type, title, x, y, data, %s, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?, %s, ?, ?)" % (", ".join(cols), ", ".join("?" for _ in cols)),
        [nid, pid, ntype, title or "", float(x or 0), float(y or 0), json.dumps(data)] + key_values(data)
        + [f[k] for k in f] + [ts, ts])
    if ntype == "input" and auto_source and not f.get("source_id"):
        sid = insert_source(conn, pid, source_fields_from_node(title, data))
        conn.execute("UPDATE nodes SET source_id = ? WHERE id = ?", (sid, nid))
    return nid


def insert_edge(conn, pid, source_id, target_id, label="", eid=None, data=None):
    if source_id == target_id:
        raise ApiError(400, "An edge cannot connect a node to itself")
    for nid in (source_id, target_id):
        r = conn.execute("SELECT project_id FROM nodes WHERE id = ?", (nid,)).fetchone()
        if not r or r["project_id"] != pid:
            raise ApiError(400, "Node %s is not in process %s" % (nid, pid))
    dup = conn.execute("SELECT id FROM edges WHERE project_id=? AND source_id=? AND target_id=?",
                       (pid, source_id, target_id)).fetchone()
    if dup:
        raise ApiError(409, "Those nodes are already connected")
    eid = eid or new_id()
    ts = now()
    conn.execute("INSERT INTO edges(id, project_id, source_id, target_id, label, data, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", (eid, pid, source_id, target_id, label or "",
                                              json.dumps(clean_edge_data(data), ensure_ascii=False), ts, ts))
    return eid


def load_graph(conn, pid):
    nodes = [node_dict(r) for r in conn.execute(
        "SELECT * FROM nodes WHERE project_id = ? ORDER BY created_at, rowid", (pid,))]
    edges = [edge_dict(r) for r in conn.execute(
        "SELECT * FROM edges WHERE project_id = ? ORDER BY created_at, rowid", (pid,))]
    return nodes, edges


def load_extras(conn, pid):
    "Sources, delivery recipients, check runs and lifecycle events of one project (for export / copy)."
    sources = [row_dict(r) for r in conn.execute("SELECT * FROM sources WHERE project_id=? ORDER BY id", (pid,))]
    SG = load_system_graph(conn)
    FB = feeds_by_source(conn, pid)
    for s in sources:      # system names (not ids) so a copy or an import into another site finds the same systems
        s["systems"] = [SG["systems"][i]["name"] for i in SG["links"].get(s["id"], [])]
        ms = SG["systems"].get(s.get("maturity_system_id"))
        s["maturity_system"] = ms["name"] if ms else None
        s["fed_by"] = [_feed_view(f) for f in FB.get(s["id"], [])]      # schema 7: upstream processes (by id and name)
        s["maturity_history"] = [dict(row_dict(h), location=loads(h["location"], None)) for h in conn.execute(
            "SELECT from_stage, to_stage, note, location, changed_by, changed_at FROM source_maturity_history "
            "WHERE source_id = ? ORDER BY id", (s["id"],))]
    recipients = [row_dict(r) for r in conn.execute(
        "SELECT r.* FROM delivery_recipients r JOIN nodes n ON n.id = r.node_id WHERE n.project_id=? ORDER BY r.id", (pid,))]
    runs = [row_dict(r) for r in conn.execute("SELECT * FROM check_runs WHERE project_id=? ORDER BY id", (pid,))]
    events = [row_dict(r) for r in conn.execute("SELECT * FROM lifecycle_events WHERE project_id=? ORDER BY id", (pid,))]
    for e in events:
        e["detail"] = loads(e.get("detail"), e.get("detail"))
    return sources, recipients, runs, events


def load_links_and_rows(conn, pid):
    "Node links and row-level run results of one project (for export / copy)."
    links = [row_dict(r) for r in conn.execute("SELECT * FROM node_links WHERE project_id=? ORDER BY id", (pid,))]
    rows = [row_dict(r) for r in conn.execute(
        "SELECT rr.run_id, rr.seq, rr.row_key, rr.left_value, rr.right_value, rr.diff, rr.status, rr.reason "
        "FROM check_run_rows rr JOIN check_runs cr ON cr.id = rr.run_id WHERE cr.project_id=? ORDER BY rr.run_id, rr.seq",
        (pid,))]
    return links, rows


# --------------------------------------------------------------------------
# Data sources
# --------------------------------------------------------------------------
SOURCE_FIELDS = ["name", "process_name", "source_kind", "provided_by", "provider_contact", "upstream_system",
                 "file_name", "file_location", "frequency", "manual_hours_month", "baseline_hours_month", "db_target",
                 "db_target_confirmed", "replaced_by_node_id", "replaced_at", "eliminated_reason", "priority_override",
                 "notes", "extract_method", "maturity", "maturity_workbook", "maturity_sheet", "maturity_url",
                 "maturity_connection", "maturity_system_id"]
_EXCELISH = re.compile(r"xls|excel|csv|manual|e-?mail|sheet|copy|paste|pdf|hand", re.I)
_DBISH = re.compile(r"\b(sql|view|table|database|db|odbc|jdbc|api|connector|query|warehouse|lakehouse)\b", re.I)
_FILEISH = re.compile(r"\.(xlsx|xlsm|xlsb|xls|csv|txt|pdf|json|xml)\s*$", re.I)


def norm_frequency(v):
    s = (v or "").strip().lower()
    if not s:
        return None
    for f in FREQUENCIES:
        if s == f or s.replace(" ", "_").replace("-", "_") == f:
            return f
    for word, f in (("daily", "daily"), ("week", "weekly"), ("month", "monthly"), ("quarter", "quarterly"),
                    ("ad hoc", "ad_hoc"), ("adhoc", "ad_hoc"), ("ad-hoc", "ad_hoc")):
        if word in s:
            return f
    return None


def source_fields_from_node(title, data):
    "Best guess at a source row from an input node's fields (used for backfill and new input nodes)."
    data = data or {}
    fmt, how = str(data.get("format") or ""), str(data.get("how_obtained") or "")
    system = str(data.get("source_system") or "")
    is_db = bool(_DBISH.search(fmt)) and not _EXCELISH.search(fmt + " " + how)
    title = (title or "").strip()
    return {"name": title, "source_kind": "db_connection" if is_db else "manual_excel",
            "provided_by": data.get("owner") or None, "upstream_system": system or None,
            "file_name": title if _FILEISH.search(title) else None,
            "frequency": norm_frequency(str(data.get("refresh") or "")),
            "db_target": (system or None) if is_db else None}


def _opt_str(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def clean_source(conn, pid, b, partial=False, lenient=False):
    "Validate source fields from a request body. lenient=True drops bad values instead of raising (imports)."
    out = {}

    def bad(msg):
        if not lenient:
            raise ApiError(400, msg)

    for k in SOURCE_FIELDS:
        if k not in b:
            continue
        v = b[k]
        if k == "source_kind":
            if v not in SOURCE_KINDS:
                bad("source_kind must be one of: " + ", ".join(SOURCE_KINDS))
                continue
        elif k == "maturity":
            if v in (None, ""):
                continue
            m = norm_maturity(v)
            if not m:
                bad("maturity must be one of: " + ", ".join(MATURITY_STAGES))
                continue
            v = m
        elif k == "maturity_system_id":
            if v in (None, ""):
                v = None
            else:
                r = conn.execute("SELECT id FROM systems WHERE id = ?", (int(v),)).fetchone() if str(v).strip().isdigit() else \
                    conn.execute("SELECT id FROM systems WHERE name = ?", (str(v).strip(),)).fetchone()
                if not r:
                    bad("maturity_system_id %r is not a known system (list_systems shows them)" % (v,))
                    continue
                v = r["id"]
        elif k == "extract_method":
            if v in (None, ""):
                v = None
            else:
                m = str(v).strip().lower().replace(" ", "_").replace("-", "_")
                if m not in EXTRACT_METHODS:
                    bad("extract_method must be one of: " + ", ".join(EXTRACT_METHODS))
                    continue
                v = m
        elif k == "frequency":
            if v in (None, ""):
                v = None
            else:
                f = norm_frequency(str(v))
                if not f:
                    bad("frequency must be one of: " + ", ".join(FREQUENCIES))
                    continue
                v = f
        elif k in ("manual_hours_month", "baseline_hours_month"):
            if v in (None, ""):
                v = 0.0 if k == "manual_hours_month" else None
            else:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    bad("%s must be a number" % k)
                    continue
                if v < 0:
                    bad("%s cannot be negative" % k)
                    continue
        elif k == "priority_override":
            if v in (None, ""):
                v = None
            else:
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    bad("priority_override must be an integer 0-100")
                    continue
                if not 0 <= v <= 100:
                    bad("priority_override must be an integer 0-100")
                    continue
        elif k == "db_target_confirmed":
            v = 1 if v in (True, 1, "1", "true", "Y", "y", "yes") else 0
        elif k == "replaced_by_node_id":
            if v in (None, ""):
                v = None
            else:
                try:
                    v = check_node_ref(conn, pid, v, ("input",), "replaced_by_node_id")
                except ApiError:
                    if not lenient:
                        raise
                    continue
        else:
            v = _opt_str(v)
            if k == "name":
                v = v or ""
        out[k] = v
    if not partial:
        out.setdefault("name", "")
        out.setdefault("source_kind", "manual_excel")
    return out


def norm_maturity(v):
    "red / amber / green from a stage name or a common word for it; None when it is not one of them."
    t = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
    if t in MATURITY_RANK:
        return t
    return MATURITY_ALIASES.get(t)


def _location_snapshot(row):
    return {k: row[k] for k in MATURITY_LOCATION_FIELDS if row[k] not in (None, "")}


def add_maturity_history(conn, sid, from_stage, to_stage, actor, note=None, location=None, at=None):
    conn.execute("INSERT INTO source_maturity_history(source_id, from_stage, to_stage, note, location, changed_by, changed_at) "
                 "VALUES (?,?,?,?,?,?,?)", (sid, from_stage, to_stage, note, json.dumps(location) if location else None,
                                            actor or "user", at or now()))


def maturity_view(s, SG=None):
    """The maturity of a sources row as the UI and API show it: stage, where it lives, and whether the stage's location is
    still missing (an amber input without a SharePoint path, a green one without a table)."""
    st = s["maturity"] or "red"
    sysr = ((SG or {}).get("systems") or {}).get(s["maturity_system_id"]) if s["maturity_system_id"] else None
    if st == "red":
        loc = " › ".join(x for x in (s["maturity_workbook"], s["maturity_sheet"]) if x)
        miss = False       # a reference workbook is often shared by the whole process, so a missing name is not flagged
    elif st == "amber":
        loc = s["maturity_url"] or ""
        miss = not loc
    else:
        parts = [s["db_target"], s["maturity_connection"]]
        loc = " · ".join(x for x in [s["db_target"], (sysr or {}).get("name") or s["maturity_connection"]] if x)
        miss = not s["db_target"]
    return {"maturity": st, "maturity_label": MATURITY_LABELS[st], "maturity_short": MATURITY_SHORT[st],
            "maturity_location": loc, "maturity_incomplete": bool(miss) and s["source_kind"] != "eliminated",
            "maturity_active": s["source_kind"] != "eliminated",
            "maturity_system": (sysr or {}).get("name"), "maturity_system_color": (sysr or {}).get("color"),
            "maturity_changed_at": s["maturity_changed_at"], "maturity_changed_by": s["maturity_changed_by"]}


def maturity_counts(rows):
    """Counts of live (not eliminated) inputs per stage, with a progress figure: 0% = everything red, 100% = everything green."""
    c = {"red": 0, "amber": 0, "green": 0, "incomplete": 0, "eliminated": 0}
    for r in rows:
        if not r.get("maturity_active", r.get("source_kind") != "eliminated"):
            c["eliminated"] += 1
            continue
        c[r["maturity"]] += 1
        if r.get("maturity_incomplete"):
            c["incomplete"] += 1
    t = c["red"] + c["amber"] + c["green"]
    c["total"] = t
    c["progress_pct"] = int(round(100.0 * (c["amber"] + 2 * c["green"]) / (2 * t))) if t else 0
    return c


def lowest_stage(stages):
    "The least mature stage among several (a data input shared by processes is only as mature as its weakest copy)."
    st = [x for x in stages if x in MATURITY_RANK]
    return min(st, key=lambda x: MATURITY_RANK[x]) if st else None


_SHAREPOINT = re.compile(r"sharepoint", re.I)


def backfill_maturity(conn):
    """Schema 6 backfill (run once). Conservative: every input starts RED (a sheet in the reference workbook) unless the
    record itself says otherwise.
      green  <- the source is already a DB connection (the app's own status; a table or view named in db_target is carried over)
      amber  <- its file location (or its input node's location) explicitly names SharePoint
    Nothing is guessed from free text such as 'SAP export' or an extract method. Every input gets a history row saying how
    its stage was set so the inference can be reviewed. Returns counts and the inferred sources."""
    ts = now()
    rep = {"red": 0, "amber": 0, "green": 0, "inferred_amber": 0, "inferred_green": 0, "eliminated_left_red": 0,
           "inferred": []}
    SG = load_system_graph(conn)
    for s in conn.execute("SELECT * FROM sources WHERE maturity_changed_at IS NULL ORDER BY id").fetchall():
        stage, why, sets = "red", "Defaulted to red (sheet in the reference Excel workbook): nothing recorded says otherwise.", {}
        if s["source_kind"] == "db_connection":
            stage, why = "green", "Inferred green: the source is already a DB connection" + (
                " (table %s)." % s["db_target"] if s["db_target"] else ".")
            wh = [i for i in SG["links"].get(s["id"], []) if SG["systems"][i]["kind"] == "data_warehouse"]
            if wh:
                sets["maturity_system_id"] = wh[0]
        elif s["source_kind"] != "eliminated":
            locs = [s["file_location"] or ""] + [r[0] or "" for r in conn.execute(
                "SELECT location FROM nodes WHERE source_id = ? AND type = 'input'", (s["id"],))]
            hit = next((x for x in locs if _SHAREPOINT.search(x)), None)
            if hit:
                stage, why = "amber", "Inferred amber: the file location names SharePoint."
                sets["maturity_url"] = hit.strip()
        if s["source_kind"] == "eliminated":
            rep["eliminated_left_red"] += 1
            why = "Eliminated input, left at red (not counted)."
        conn.execute("UPDATE sources SET maturity = ?, maturity_changed_at = ?, maturity_changed_by = ? %s WHERE id = ?"
                     % "".join(", %s = ?" % k for k in sets), [stage, ts, "system", *sets.values(), s["id"]])
        add_maturity_history(conn, s["id"], None, stage, "system", why,
                             _location_snapshot(conn.execute("SELECT * FROM sources WHERE id = ?", (s["id"],)).fetchone()), ts)
        if s["source_kind"] != "eliminated":
            rep[stage] += 1
        if stage != "red":
            rep["inferred_" + stage] += 1
            rep["inferred"].append({"source_id": s["id"], "name": s["name"], "stage": stage, "why": why})
    return rep


def insert_source(conn, pid, fields, lenient=True, actor="user", history=None, note=None):
    """Insert a data source. Its stage history starts with a row saying how it was added, unless `history` (an exported list of
    rows) is given, in which case that is restored."""
    f = clean_source(conn, pid, fields or {}, lenient=lenient)
    ts = now()
    f["maturity"] = f.get("maturity") or "red"
    f["maturity_changed_at"], f["maturity_changed_by"] = ts, actor
    cols = list(f) + ["project_id", "created_at", "updated_at"]
    cur = conn.execute("INSERT INTO sources (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" for _ in cols)),
                       [f[k] for k in f] + [pid, ts, ts])
    sid = cur.lastrowid
    rows = [h for h in (history or []) if isinstance(h, dict) and h.get("to_stage") in MATURITY_RANK]
    if rows:
        for h in rows:
            conn.execute("INSERT INTO source_maturity_history(source_id, from_stage, to_stage, note, location, changed_by, changed_at) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (sid, h.get("from_stage") if h.get("from_stage") in MATURITY_RANK else None, h["to_stage"],
                          _opt_str(h.get("note")), json.dumps(h["location"]) if isinstance(h.get("location"), dict) else None,
                          _opt_str(h.get("changed_by")) or "import", _opt_str(h.get("changed_at")) or ts))
    else:
        add_maturity_history(conn, sid, None, f["maturity"], actor, note or "Added", _location_snapshot(
            conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()), ts)
    return sid


MATURITY_COLS = ["maturity", "maturity_workbook", "maturity_sheet", "maturity_url", "maturity_connection", "maturity_system_id"]


def set_maturity(conn, s, upd, actor, note=None):
    """Change an input's maturity stage and / or where it lives. `upd` holds cleaned column values (maturity, maturity_*, db_target).
    Moving to green without a system picks up the data warehouse the input is already supplied from. Records a history row (who,
    when, note), and an event for the review queue when an agent did it. Returns None when nothing changed."""
    if s["source_kind"] == "eliminated":
        raise ApiError(409, "This input is eliminated; it has no maturity stage")
    cur = s["maturity"] or "red"
    upd = {k: v for k, v in upd.items() if k in MATURITY_COLS + ["db_target"]}
    stage = upd.get("maturity") or cur
    upd["maturity"] = stage
    if stage == "green" and "maturity_system_id" not in upd and not s["maturity_system_id"]:
        SG = load_system_graph(conn)
        wh = [i for i in SG["links"].get(s["id"], []) if SG["systems"][i]["kind"] == "data_warehouse"]
        if wh:
            upd["maturity_system_id"] = wh[0]
    changed = {k: v for k, v in upd.items() if s[k] != v}
    note = _opt_str(note)
    if not changed and not note:
        return None
    ts = now()
    sets = dict(changed)
    if stage != cur:
        sets["maturity_changed_at"], sets["maturity_changed_by"] = ts, actor
    if sets:
        conn.execute("UPDATE sources SET %s, updated_at=? WHERE id=?" % ", ".join("%s=?" % k for k in sets),
                     list(sets.values()) + [ts, s["id"]])
    new = conn.execute("SELECT * FROM sources WHERE id = ?", (s["id"],)).fetchone()
    add_maturity_history(conn, s["id"], cur, stage, actor, note, _location_snapshot(new), ts)
    log_event(conn, s["project_id"], "source_maturity_changed", actor, source_id=s["id"],
              detail={"name": s["name"], "from": cur, "to": stage, "note": note,
                      "location": maturity_view(new, load_system_graph(conn))["maturity_location"]})
    return {"from": cur, "to": stage, "changed": sorted(changed)}


def backfill_sources(conn):
    "One sources row per input node that has none (run once, when a schema-1 database is upgraded)."
    n = 0
    for r in conn.execute("SELECT id, project_id, title, data FROM nodes WHERE type='input' AND source_id IS NULL "
                          "ORDER BY project_id, created_at, rowid").fetchall():
        sid = insert_source(conn, r["project_id"], source_fields_from_node(r["title"], loads(r["data"], {})))
        conn.execute("UPDATE nodes SET source_id = ? WHERE id = ?", (sid, r["id"]))
        n += 1
    return n


def seed_systems(conn):
    ts = now()
    for name, kind, aliases, color in SYSTEM_SEEDS:
        conn.execute("INSERT OR IGNORE INTO systems(name, kind, aliases, color, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                     (name, kind, aliases, color, "system", ts, ts))
    # no feeds are seeded: lineage (SAP -> data warehouse -> ...) is knowledge about the site


def _alias_list(row):
    return [x.strip() for x in str(row["aliases"] or "").split(",") if x.strip()]


def match_system(conn, text):
    """The system a free-text name (the older 'upstream system' field) refers to: the longest system name or alias that appears in
    the text as whole words (case-insensitive). Returns a systems row or None."""
    t = (text or "").strip()
    if not t or t.lower() in ("excel / file", "excel", "manual"):
        return None
    best, best_len = None, 0
    for r in conn.execute("SELECT * FROM systems ORDER BY id").fetchall():
        for nm in [r["name"]] + _alias_list(r):
            if len(nm) < 2 or nm.lower() == "other":
                continue
            if re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(nm), t, re.I) and len(nm) > best_len:
                best, best_len = r, len(nm)
    return best


def backfill_source_origins(conn):
    "Link sources whose free-text upstream system names a known system (run once; later edits are never overwritten)."
    n, ts = 0, now()
    for r in conn.execute("SELECT id, upstream_system FROM sources WHERE upstream_system IS NOT NULL AND upstream_system <> '' "
                          "AND id NOT IN (SELECT source_id FROM source_origins) ORDER BY id").fetchall():
        sysr = match_system(conn, r["upstream_system"])
        if sysr:
            conn.execute("INSERT OR IGNORE INTO source_origins(source_id, system_id, created_by, created_at) VALUES (?,?,?,?)",
                         (r["id"], sysr["id"], "system", ts))
            n += 1
    return n


def load_system_graph(conn):
    "All systems, feeds and source links in memory (small): up / down adjacency and source -> [system ids]."
    sysd = {r["id"]: row_dict(r) for r in conn.execute("SELECT * FROM systems ORDER BY name COLLATE NOCASE")}
    up, down = {i: set() for i in sysd}, {i: set() for i in sysd}
    edges = []
    for e in conn.execute("SELECT * FROM system_edges ORDER BY id"):
        if e["from_id"] in sysd and e["to_id"] in sysd:
            up[e["to_id"]].add(e["from_id"])
            down[e["from_id"]].add(e["to_id"])
            edges.append(row_dict(e))
    links = {}
    for r in conn.execute("SELECT source_id, system_id FROM source_origins ORDER BY created_at, system_id"):
        if r["system_id"] in sysd:
            links.setdefault(r["source_id"], []).append(r["system_id"])
    return {"systems": sysd, "up": up, "down": down, "edges": edges, "links": links}


def _closure(adj, start):
    seen, stack = set(), list(start)
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        stack.extend(adj.get(i, ()))
    return seen


def system_ancestors(G, ids):
    "ids plus every system upstream of them (any depth)."
    return _closure(G["up"], ids)


def system_descendants(G, ids):
    return _closure(G["down"], ids)


def system_depths(G):
    "Column for each system: 0 = nothing feeds it; otherwise 1 + the deepest system feeding it (cycles cannot exist)."
    memo = {}

    def d(i, trail=()):
        if i in memo:
            return memo[i]
        if i in trail:
            return 0
        memo[i] = 0 if not G["up"][i] else 1 + max(d(p, trail + (i,)) for p in G["up"][i])
        return memo[i]
    return {i: d(i) for i in G["systems"]}


def get_source_row(conn, sid):
    try:
        sid = int(sid)
    except (TypeError, ValueError):
        raise ApiError(404, "Source %s not found" % sid)
    row = conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()
    if not row:
        raise ApiError(404, "Source %s not found" % sid)
    return row


def check_no_parent_cycle(conn, nid, parent):
    "A node may not sit (directly or further down) inside itself."
    seen, cur = set(), parent
    while cur:
        if cur == nid:
            raise ApiError(400, "parent_node_id: a node cannot sit inside itself or one of its own sub-nodes")
        if cur in seen:
            break
        seen.add(cur)
        r = conn.execute("SELECT parent_node_id FROM nodes WHERE id=?", (cur,)).fetchone()
        cur = r["parent_node_id"] if r else None


def check_node_ref(conn, pid, nid, types=None, label="node", not_id=None):
    "Validate that `nid` is a node in process `pid` (optionally of given types). Returns the id or None."
    if nid in (None, ""):
        return None
    r = conn.execute("SELECT id, project_id, type FROM nodes WHERE id = ?", (str(nid),)).fetchone()
    if not r or r["project_id"] != pid:
        raise ApiError(400, "%s: %s is not a node in process %s" % (label, nid, pid))
    if types and r["type"] not in types:
        raise ApiError(400, "%s must point at a node of type %s (got %s)" % (label, " or ".join(types), r["type"]))
    if not_id is not None and r["id"] == not_id:
        raise ApiError(400, "%s cannot point at the node itself" % label)
    return r["id"]


# --------------------------------------------------------------------------
# Credentials guard (schema 3): connection details are descriptive only
# --------------------------------------------------------------------------
_CRED_STRICT = (r"\b(?:password|passwd|pwd)\s*[=:]\s*\S|\baccountkey\s*=|-----BEGIN [A-Z ]*PRIVATE KEY"
                r"|\"private_key\"\s*:|\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")
_CRED_FULL = _CRED_STRICT + (r"|\b(?:secret|client_secret|api[_-]?key|access[_-]?key|token|access_token|"
                             r"refresh_token|sig|sas|signature)\s*[=:]\s*\S")
CRED_STRICT_RE = re.compile(_CRED_STRICT, re.I)
CRED_FULL_RE = re.compile(_CRED_FULL, re.I)
# Fields where anything token-like is refused; other free text (SQL, notes) gets the strict check only.
CONNECTION_KEYS = ("server", "database", "table_name", "file_path", "sheet")


def reject_credentials(values, where, strict=False):
    rx = CRED_STRICT_RE if strict else CRED_FULL_RE
    for v in values:
        if isinstance(v, str) and rx.search(v):
            raise ApiError(400, "%s: %s" % (where, CREDENTIALS_MSG))


def check_node_data_credentials(data, before=None):
    "Check only keys that are new or changed, so older free text never blocks unrelated edits."
    before = before or {}
    for k, v in (data or {}).items():
        if not isinstance(v, str) or before.get(k) == v:
            continue
        reject_credentials([v], "Field '%s'" % k, strict=k not in CONNECTION_KEYS)


# --------------------------------------------------------------------------
# Links on nodes (schema 3)
# --------------------------------------------------------------------------
_HTTP = re.compile(r"^https?://", re.I)
_GH_REPO = re.compile(r"^(?:https?://github\.com/)?([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I)
LINK_FIELDS = ("kind", "label", "url", "repo", "repo_path", "commit_sha", "period", "notes")


def link_href(d):
    "A clickable URL for a link, if there is one (file paths in the client folder are shown, not linked)."
    url = (d.get("url") or "").strip()
    if url and _HTTP.match(url):
        return url
    repo = (d.get("repo") or "").strip()
    if repo:
        m = _GH_REPO.match(repo)
        if m:
            base = "https://github.com/" + m.group(1)
            if d.get("repo_path"):
                return "%s/blob/%s/%s" % (base, d.get("commit_sha") or "HEAD", d["repo_path"].lstrip("/"))
            if d.get("commit_sha"):
                return "%s/commit/%s" % (base, d["commit_sha"])
            return base
        if _HTTP.match(repo):
            return repo
    return None


# --------------------------------------------------------------------------
# Script naming convention (shown as a non-blocking warning on code links)
# --------------------------------------------------------------------------
SCRIPT_PREFIXES = {"process": "process_", "check": "check_", "output": "report_", "delivery": "report_",
                   "verification": "verify_"}
ALL_PREFIXES = ("process_", "check_", "report_", "verify_")


def script_naming_warning(link, node_type):
    """None when fine. A code link whose file name does not start with the prefix of its node type
    (process_ / check_ / report_ / verify_). Only code links are judged; never blocks anything."""
    if (link.get("kind") or "") != "code":
        return None
    want = SCRIPT_PREFIXES.get(node_type)
    if not want:
        return None
    path = link.get("repo_path") or link.get("url") or ""
    base = re.split(r"[\\/]", str(path).strip().rstrip("/\\"))[-1].lower()
    if not base or "." not in base:
        return None          # a folder or a URL without a file: nothing to judge
    if base.startswith(want):
        return None
    other = next((p for p in ALL_PREFIXES if base.startswith(p)), None)
    if other:
        return "%s starts with %s but a %s node expects %s" % (base, other, node_type, want)
    return "%s does not start with %s (naming convention for %s nodes)" % (base, want, node_type)


def link_dict(row):
    d = row_dict(row)
    d["href"] = link_href(d)
    d["kind_label"] = LINK_KIND_LABELS.get(d.get("kind"), d.get("kind"))
    return d


def clean_link(b, current=None, lenient=False):
    b = b or {}
    f = {}
    for k in LINK_FIELDS:
        if k in b:
            v = b[k]
            f[k] = (str(v).strip() or None) if v is not None else None
    m = dict(current or {}, **f)
    kind = m.get("kind") or "other"
    if kind not in LINK_KINDS:
        if lenient:
            kind = "other"
        else:
            raise ApiError(400, "kind must be one of: " + ", ".join(LINK_KINDS))
    f["kind"] = kind
    if m.get("period") and not _PERIOD.match(m["period"]):
        if lenient:
            f["period"] = None
        else:
            raise ApiError(400, "period must be YYYYMM, e.g. 202610")
    if not (m.get("url") or m.get("repo") or m.get("repo_path")):
        raise ApiError(400, "Give a url (a web link or a file path), or for code a repo and/or path")
    for k in ("url", "repo", "repo_path", "label", "notes"):
        if m.get(k) and len(m[k]) > 4000:
            raise ApiError(400, "%s is too long" % k)
    reject_credentials([m.get("url"), m.get("repo"), m.get("repo_path")], "Link")
    reject_credentials([m.get("label"), m.get("notes")], "Link", strict=True)
    if "label" in f or current is None:
        f["label"] = f.get("label") or ""
    return f


def insert_link(conn, pid, nid, fields):
    ts = now()
    cols = list(fields)
    cur = conn.execute("INSERT INTO node_links(project_id, node_id, %s, created_at, updated_at) VALUES (?,?,%s,?,?)"
                       % (", ".join(cols), ", ".join("?" for _ in cols)), [pid, nid] + [fields[c] for c in cols] + [ts, ts])
    return cur.lastrowid


def get_link_row(conn, lid):
    try:
        lid = int(lid)
    except (TypeError, ValueError):
        raise ApiError(404, "Link %s not found" % lid)
    r = conn.execute("SELECT * FROM node_links WHERE id=?", (lid,)).fetchone()
    if not r:
        raise ApiError(404, "Link %s not found" % lid)
    return r


def h_list_links(conn, g, q, b):
    row = get_node_row(conn, g[0])
    return [dict(link_dict(r), naming_warning=script_naming_warning(row_dict(r), row["type"]))
            for r in conn.execute("SELECT * FROM node_links WHERE node_id=? ORDER BY kind, period DESC, id", (row["id"],))]


def h_add_link(conn, g, q, b):
    row = get_node_row(conn, g[0])
    f = clean_link(b)
    lid = insert_link(conn, row["project_id"], row["id"], f)
    touch_project(conn, row["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, row["project_id"], "link_added", actor, node_id=row["id"],
                  detail={"link_id": lid, "kind": f["kind"], "label": f.get("label"), "url": f.get("url")})
    return 201, link_dict(get_link_row(conn, lid))


def h_update_link(conn, g, q, b):
    r = get_link_row(conn, g[0])
    f = clean_link(b, current=row_dict(r))
    f.pop("kind", None) if "kind" not in (b or {}) else None
    if f:
        conn.execute("UPDATE node_links SET %s, updated_at=? WHERE id=?" % ", ".join("%s=?" % k for k in f),
                     list(f.values()) + [now(), r["id"]])
    touch_project(conn, r["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, r["project_id"], "link_updated", actor, node_id=r["node_id"],
                  detail={"link_id": r["id"], "fields": sorted(f)})
    return link_dict(get_link_row(conn, r["id"]))


def h_delete_link(conn, g, q, b):
    r = get_link_row(conn, g[0])
    conn.execute("DELETE FROM node_links WHERE id=?", (r["id"],))
    touch_project(conn, r["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, r["project_id"], "link_deleted", actor, node_id=r["node_id"],
                  detail={"link_id": r["id"], "kind": r["kind"], "label": r["label"], "url": r["url"]})
    return {"deleted": r["id"]}


# --------------------------------------------------------------------------
# Lifecycle events (audit trail and the agent-changes review queue)
# --------------------------------------------------------------------------
def actor_of(q, b=None):
    "Who made the change: body 'actor', X-FlowKB-Actor header (passed as _actor) or ?actor=. Default 'user'."
    a = (b or {}).get("actor") if isinstance(b, dict) else None
    a = a or ((q or {}).get("_actor") or [""])[0] or ((q or {}).get("actor") or [""])[0]
    a = str(a or "").strip()[:80]
    return a or "user"


def log_event(conn, pid, event, actor="user", node_id=None, source_id=None, detail=None):
    review = "proposed" if actor and actor != "user" else None
    conn.execute("INSERT INTO lifecycle_events(project_id, node_id, source_id, event, detail, actor, review_state, at) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (pid, node_id, source_id, event, json.dumps(detail) if detail is not None else None, actor, review,
                  now()))


# --------------------------------------------------------------------------
# Copying graphs (duplicate, seed-from, import)
# --------------------------------------------------------------------------
STRUCTURE_KEEP = {"human_validation": ["role", "responsibility"], "input": ["source_system", "format"],
                  "process": ["tool", "manual"], "output": ["format", "frequency"],
                  "check": ["description", "frequency", "performed_by"], "verification": ["method", "required_periods"],
                  "delivery": ["payload", "channel", "trigger"]}
SOURCE_PEOPLE_FIELDS = ("provided_by", "provider_contact", "manual_hours_month", "baseline_hours_month", "notes",
                        "priority_override", "replaced_at", "eliminated_reason",
                        "maturity", "maturity_workbook", "maturity_sheet", "maturity_url", "maturity_connection")


def _clean_scalar_fields(ntype, n):
    "Schema-2 scalar columns from an exported node dict; invalid values are dropped (import leniency)."
    f = {}
    if n.get("status") in NODE_STATUSES:
        st = n["status"]
        if (st in ("signed_off", "archived") and ntype == "verification") or (st == "superseded" and ntype == "input") \
                or st == "active":
            f["status"] = st
    for c in ("phase_from", "phase_to"):
        if n.get(c) in PHASES:
            f[c] = n[c]
    if n.get("verifies_target") in ("input", "output"):
        f["verifies_target"] = n["verifies_target"]
    if n.get("tolerance") not in (None, ""):
        try:
            f["tolerance"] = float(n["tolerance"])
        except (TypeError, ValueError):
            pass
    for c in ("against_ref", "signed_off_by", "signed_off_at", "archived_at"):
        if n.get(c):
            f[c] = str(n[c])
    return f


def copy_graph(conn, nodes, edges, dst_pid, mode="full", dx=0, dy=0, sources=None, recipients=None, runs=None,
               links=None, run_rows=None, settings=None, pending_feeds=None):
    """Copy nodes/edges (dicts) into dst project with fresh ids. mode: full | structure.
    Sources, delivery recipients and check runs are copied too when given (runs for imports and full copies)."""
    srcmap = {}
    for s in sources or []:
        if not isinstance(s, dict) or s.get("id") is None:
            continue
        f = {k: s.get(k) for k in SOURCE_FIELDS if k in s and k != "replaced_by_node_id" and k != "maturity_system_id"}
        if mode == "structure":
            for k in SOURCE_PEOPLE_FIELDS:
                f.pop(k, None)
        if mode == "full" and s.get("maturity_system") and not f.get("maturity_system_id"):
            f["maturity_system_id"] = s["maturity_system"]       # by name: ids differ between sites
        srcmap[s["id"]] = insert_source(conn, dst_pid, f, lenient=True, actor="import",
                                        history=s.get("maturity_history") if mode == "full" else None,
                                        note="Copied" if mode != "full" else "Imported")
        if s.get("systems"):
            try:
                link_source_systems(conn, srcmap[s["id"]], list(s["systems"]), actor="import", mode="add", create_missing=True)
            except ApiError:
                pass
        if s.get("fed_by"):          # schema 7: the upstream processes (resolved now, or by the caller once every process exists)
            if pending_feeds is not None:
                pending_feeds.append((srcmap[s["id"]], s["fed_by"]))
            else:
                relink_feeds(conn, [(srcmap[s["id"]], s["fed_by"])])
    idmap, types = {}, {}
    for n in nodes:
        t = norm_type(n.get("type"))
        if t not in NODE_TYPES or not n.get("id"):
            continue
        data = dict(n.get("data") or {})
        title = n.get("title") or ""
        fields = _clean_scalar_fields(t, n)
        if mode == "structure":
            keep = STRUCTURE_KEEP.get(t, [])
            data = {k: v for k, v in data.items() if k in keep}
            if t == "human_validation":
                title = ""  # people differ per client; keep the role, blank the name
            if t == "verification":
                for c in ("status", "signed_off_by", "signed_off_at", "archived_at", "phase_to"):
                    fields.pop(c, None)
        idmap[n["id"]] = insert_node(conn, dst_pid, t, title, float(n.get("x") or 0) + dx,
                                     float(n.get("y") or 0) + dy, data, fields=fields, auto_source=False)
        types[n["id"]] = t
    for n in nodes:
        new = idmap.get(n.get("id"))
        if not new:
            continue
        sets = {}
        for c in NODE_REF_COLS:
            v = n.get(c)
            if v in (None, ""):
                continue
            mapped = srcmap.get(v) if c == "source_id" else idmap.get(v)
            if mapped and not (c == "source_id" and types[n["id"]] != "input"):
                sets[c] = mapped
        if sets:
            conn.execute("UPDATE nodes SET %s WHERE id = ?" % ", ".join("%s = ?" % c for c in sets),
                         list(sets.values()) + [new])
    for r in conn.execute("SELECT id, title, data FROM nodes WHERE project_id=? AND type='input' AND source_id IS NULL",
                          (dst_pid,)).fetchall():
        sid = insert_source(conn, dst_pid, source_fields_from_node(r["title"], loads(r["data"], {})))
        conn.execute("UPDATE nodes SET source_id = ? WHERE id = ?", (sid, r["id"]))
    for s in sources or []:
        if isinstance(s, dict) and srcmap.get(s.get("id")) and idmap.get(s.get("replaced_by_node_id")):
            conn.execute("UPDATE sources SET replaced_by_node_id=? WHERE id=?",
                         (idmap[s["replaced_by_node_id"]], srcmap[s["id"]]))
    count = 0
    for e in edges:
        s, t = idmap.get(e.get("source_id")), idmap.get(e.get("target_id"))
        if s and t and s != t:
            try:
                insert_edge(conn, dst_pid, s, t, e.get("label") or "", data=e.get("data") or None)
                count += 1
            except ApiError:
                pass
    if mode == "full":
        for r in recipients or []:
            nid = idmap.get((r or {}).get("node_id"))
            if nid and types.get(r["node_id"]) == "delivery" and _opt_str(r.get("recipient")):
                insert_recipient(conn, nid, r, lenient=True)
    for lk in links or []:
        nid = idmap.get((lk or {}).get("node_id"))
        if not nid:
            continue
        try:
            insert_link(conn, dst_pid, nid, clean_link(lk, lenient=True))
        except ApiError:
            pass
    runmap = {}
    for r in runs or []:
        nid = idmap.get((r or {}).get("node_id"))
        if not nid or types.get(r["node_id"]) not in ("check", "verification"):
            continue
        cols = {"project_id": dst_pid, "node_id": nid, "period": str(r.get("period") or ""),
                "run_no": r.get("run_no") or 1, "old_value": r.get("old_value"), "new_value": r.get("new_value"),
                "matched": 1 if r.get("matched") else 0, "superseded": 1 if r.get("superseded") else 0,
                "summary": r.get("summary"), "run_at": r.get("run_at") or now(), "run_by": r.get("run_by")}
        for c, _t in RUN_EXTRA_COLS:
            v = r.get(c)
            if v in (None, ""):
                continue
            if c in ("left_node_id", "right_node_id"):
                v = idmap.get(v)
                if not v:
                    continue
            cols[c] = v
        try:
            cur = conn.execute("INSERT INTO check_runs(%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" for _ in cols)),
                               list(cols.values()))
            if r.get("id") is not None:
                runmap[r["id"]] = cur.lastrowid
        except (sqlite3.IntegrityError, TypeError, ValueError):
            pass
    batch = []
    st = norm_settings(settings)
    for x in run_rows or []:
        rid = runmap.get((x or {}).get("run_id"))
        if rid and x.get("status") in ROW_STATUSES and x.get("row_key") not in (None, ""):
            t = (int(x.get("seq") or 0), str(x["row_key"]), x.get("left_value"), x.get("right_value"),
                 _num_or_none(x.get("diff")), x["status"], x.get("reason"))
            batch.append((rid,) + (mask_row_tuple(t, st) if masking_on(st) else t))   # never store unmasked
    if batch:
        conn.executemany("INSERT INTO check_run_rows(run_id, seq, row_key, left_value, right_value, diff, status, reason) "
                         "VALUES (?,?,?,?,?,?,?,?)", batch)
    return idmap


# --------------------------------------------------------------------------
# Seed data
# --------------------------------------------------------------------------
def seed_example(conn):
    pid = insert_project(
        conn, "Example Insurer (sample data)", "Example \u2013 Month-end claims reconciliation",
        "Sample process showing a typical manual month-end claims reconciliation. "
        "Use it as a template: New process \u2192 start from this process.",
        {
            "business_unit": "Finance \u2013 Claims Reporting",
            "engagement_lead": "Jonathan Ng (DSL)",
            "client_sponsor": "Chief Financial Officer",
            "objective": "Automate production of the Monthly Claims Reconciliation workbook, currently "
                         "produced manually each month-end, reducing effort from ~16 hours to ~2 hours while "
                         "improving accuracy and auditability.",
            "in_scope": "Claims paid & outstanding reconciliation to GL; product mapping; variance report.",
            "out_of_scope": "Actuarial reserving (IBNR) calculations; reinsurance recoveries.",
            "risks": "Source system access delayed\nUndocumented business rules held by one person",
            "next_steps": "Schedule process walkthrough with producer\nObtain redacted sample of artifact\n"
                          "Request read-only access to source systems\nValidate current-state diagram with client",
        })
    N = {}

    def add(key, t, title, x, y, **data):
        N[key] = insert_node(conn, pid, t, title, x, y, data)

    add("claims", "input", "Claims extract.xlsx", 40, 40,
        source_system="Claims admin system (ClaimCenter) \u2013 vw_claims_paid", how_obtained="Manual export, emailed by Claims Ops",
        owner="Claims Operations", format="xlsx", refresh="Monthly, BD+1", access="Requested",
        notes="Export filters are applied by hand; occasionally the wrong date range is selected.")
    add("gl", "input", "GL trial balance", 620, 250,
        source_system="SAP S/4HANA GL", how_obtained="Exported from SAP report FBL3N",
        owner="Financial Accounting", format="csv", refresh="Monthly, BD+2", access="N")
    add("map", "input", "Product mapping lookup", 330, 250,
        source_system="Manual Excel lookup (no system of record)", how_obtained="Static sheet maintained by producer",
        owner="Financial Accountant", format="xlsx", refresh="Ad hoc", access="Y",
        notes="Hand-maintained mapping of product codes to reporting lines. Gap: new products are added late.")
    add("paste", "process", "Paste extracts into 'Raw' tabs", 330, 40,
        description="Copy the claims extract and TB into the Raw tabs of the workbook and refresh pivots.",
        performed_by="Financial Accountant", tool="Excel", time_taken="2 hours", manual="Y",
        risk="Copy-paste ranges truncated when row counts grow.")
    add("rules", "process", "Apply mappings & business rules", 620, 40,
        description="VLOOKUP product mapping; exclude cancelled claims; convert FX.",
        performed_by="Financial Accountant", tool="Excel (VLOOKUP, pivots)", time_taken="4 hours", manual="Y",
        business_rules="BR-01 Exclude cancelled claims (Status <> 'CANC')\nBR-02 Map product codes via lookup\n"
                       "BR-03 Convert AUD claims at month-end FX rate",
        risk="Unmapped product codes silently drop out of totals.")
    add("recon", "process", "Reconcile to GL & investigate variances", 910, 40,
        description="Compare claims totals to GL accounts 5100-5199; investigate and journal variances.",
        performed_by="Financial Accountant", tool="Excel + SAP", time_taken="8 hours", manual="Y",
        business_rules="BR-04 Variance > $1,000 must be explained", risk="Judgement-heavy; key-person risk.")
    add("out", "output", "Monthly Claims Reconciliation.xlsx", 1200, 40,
        location="SharePoint > Finance > Month-End > Claims", format="Excel workbook",
        frequency="Monthly \u2013 by BD+5", consumers="Finance Manager, CFO, Board pack",
        effort="~16 hours / 1 person", pain_points="Late when producer is away; multiple versions in circulation; no audit trail.",
        downstream="Board pack claims section; RBNZ quarterly return")
    add("producer", "human_validation", "Alex Producer", 40, 470,
        role="Financial Accountant", organisation="Example Insurer", responsibility="Process walkthrough",
        email="alex.producer@example.co.nz", phone="+64 21 000 0001", availability="Tue/Thu",
        notes="Currently produces the artifact; can walk through last month's run.")
    add("fm", "human_validation", "Sam Reviewer", 910, 470,
        role="Finance Manager", organisation="Example Insurer", responsibility="Validator",
        email="sam.reviewer@example.co.nz", phone="+64 21 000 0002",
        validation_tests="T-01 Completeness: claim row counts match ClaimCenter\n"
                         "T-02 Reconciliation: totals tie to GL 5100-5199\nT-06 Uniqueness: no duplicate claim IDs",
        tolerance="Within $1,000 or 0.01% of GL")
    add("cfo", "human_validation", "Chris Approver", 1200, 470,
        role="Chief Financial Officer", organisation="Example Insurer", responsibility="Sign-off owner",
        email="chris.approver@example.co.nz",
        validation_tests="T-08 Parallel run: automated output equals manual output",
        tolerance="3 consecutive months matching within tolerance")

    for s, t, label in [("claims", "paste", ""), ("paste", "rules", ""),
                        ("map", "rules", "lookup"), ("rules", "recon", ""), ("gl", "recon", "GL balances"),
                        ("recon", "out", "reconciled"), ("producer", "paste", "walkthrough"), ("producer", "rules", "walkthrough"),
                        ("fm", "recon", "validates"), ("cfo", "out", "signs off")]:
        insert_edge(conn, pid, N[s], N[t], label)
    add("deliv", "delivery", "Month-end pack to Finance", 1490, 40,
        payload="Monthly Claims Reconciliation.xlsx + variance commentary", channel="email", trigger="on_signoff",
        notes="Sent once the CFO signs off.")
    insert_edge(conn, pid, N["out"], N["deliv"], "sent to")
    for who, kind, addr in [("Finance Manager", "person", "sam.reviewer@example.co.nz"),
                            ("Board pack team", "team", "boardpack@example.co.nz")]:
        insert_recipient(conn, N["deliv"], {"recipient": who, "recipient_kind": kind, "channel": "email", "address": addr})
    seed_automation_demo(conn, pid, N)
    return pid


def seed_automation_demo(conn, pid, N):
    """Schema-3 demo on the sample project: the Excel claims extract is being replaced by a GCP BigQuery view,
    with a parallel-run verification (row results), a permanent check with several runs (one failing), and links
    to code and to the client folder structure Automated Processes/<process>/<YYYYMM>/input|reference|validation|output.
    All names are generic sample data."""
    import hashlib
    folder = "Automated Processes/Claims reconciliation/%s/%s/%s"
    repo = "example-org/claims-recon-automation"
    h_update_node(conn, (N["claims"],), {}, {"data": {
        "platform": "Excel / file", "file_path": folder % ("{YYYYMM}", "input", "Claims extract.xlsx"),
        "sheet": "Claims!A1:H5000"}})
    sid = conn.execute("SELECT source_id FROM nodes WHERE id=?", (N["claims"],)).fetchone()[0]
    conn.execute("UPDATE sources SET manual_hours_month=6, frequency='monthly', file_name='Claims extract.xlsx', "
                 "file_location='Automated Processes/Claims reconciliation/<YYYYMM>/input' WHERE id=?", (sid,))
    sql = ("SELECT claim_id, SUM(paid_amount) AS paid_amount\n"
           "FROM `example-analytics-prod.finance_mart.vw_claims_paid`\n"
           "WHERE paid_period = @period\n  AND claim_status <> 'CANC'\nGROUP BY claim_id")
    _st, rep = h_replace_source(conn, (str(sid),), {}, {
        "db_target": "example-analytics-prod.finance_mart.vw_claims_paid", "title": "Paid claims (GCP BigQuery)",
        "upstream_system": "GCP BigQuery", "required_periods": 3, "tolerance": 0.01,
        "verification_title": "Parallel run: GCP claims vs Excel extract",
        "data": {"platform": "GCP BigQuery", "server": "example-analytics-prod", "database": "finance_mart",
                 "table_name": "vw_claims_paid", "sql": sql, "format": "BigQuery view", "refresh": "Daily 06:00"}})
    gcp, ver = rep["db_node"]["id"], rep["verification"]["id"]
    links = [
        (N["claims"], "input_file", "Claims extract (Sep)", folder % ("202609", "input", "Claims extract.xlsx"), "202609"),
        (N["claims"], "input_file", "Claims extract (Oct)", folder % ("202610", "input", "Claims extract.xlsx"), "202610"),
        (N["out"], "output_file", "Automated reconciliation (Oct)", folder % ("202610", "output", "Monthly Claims Reconciliation.xlsx"), "202610"),
        (N["out"], "reference_file", "Manual reconciliation (Oct, reference)", folder % ("202610", "reference", "Monthly Claims Reconciliation (manual).xlsx"), "202610"),
        (N["out"], "doc", "Runbook", "https://example.com/runbooks/claims-reconciliation", None),
        (ver, "validation_file", "Parallel-run results (Oct)", folder % ("202610", "validation", "claims_parallel_run_202610.csv"), "202610"),
    ]
    for nid, kind, label, url, period in links:
        insert_link(conn, pid, nid, clean_link({"kind": kind, "label": label, "url": url, "period": period}))
    for nid, label, path in [(gcp, "Extract query", "sql/claims_paid.sql"),
                             (N["rules"], "Mapping rules", "sql/apply_mappings.sql"),
                             (ver, "Parallel-run comparison", "tests/test_claims_parallel_run.py")]:
        insert_link(conn, pid, nid, clean_link({"kind": "code", "label": label, "repo": repo, "repo_path": path,
                                                "commit_sha": "4f9c2ab"}))

    # Verification: GCP (left) vs the Excel extract (right), claim by claim
    claims = ["CLM-%06d" % (100001 + i) for i in range(60)]
    amount = lambda i, per: round(250 + ((i * 7919 + int(per) * 31) % 48000) / 3.0, 2)
    fake_hash = lambda t: "sha256:" + hashlib.sha256(t.encode()).hexdigest()

    def ver_run(per, excel_rows, msg=None, summary=None, modified="T09:12:00+13:00"):
        xl = folder % (per, "input", "Claims extract.xlsx")
        h_add_run(conn, (ver,), {}, {
            "period": per, "rows": excel_rows, "key_label": "Claim ID", "value_label": "Paid amount (NZD)",
            "left_ref": sql.replace("@period", "'%s'" % per), "right_ref": xl, "right_sheet": "Claims",
            "right_hash": fake_hash(xl + (msg or "")), "right_modified": "%s-%s-03%s" % (per[:4], per[4:], modified),
            "message": msg, "summary": summary, "run_by": "parallel-run script"})

    def rows_for(per, tweak=None):
        out = []
        for i, c in enumerate(claims):
            v = amount(i, per)
            out.append({"key": c, "left": v, "right": v})
        for f in (tweak or []):
            f(out)
        return out

    def late_payment(rows):
        rows[16]["right"] = round(rows[16]["left"] - 297.0, 2)
        rows[16]["reason"] = "Excel extract taken before a late payment was posted (GCP is correct)"

    def fx_rounding(rows):
        rows[41]["right"] = round(rows[41]["left"] + 0.37, 2)
        rows[41]["reason"] = "AUD claim converted at a different FX rate in Excel (BR-03)"

    def cancelled(rows):
        rows.append({"key": "CLM-100061", "left": None, "right": 1820.0,
                     "reason": "Cancelled claim still in the Excel extract; GCP excludes CANC (BR-01)"})
    ver_run("202609", rows_for("202609", [late_payment, fx_rounding, cancelled]),
            msg="3 of 61 claims differ: Excel extract was taken before month-end close and includes a cancelled claim",
            summary="First parallel run", modified="T07:40:00+13:00")
    ver_run("202609", rows_for("202609"), summary="Rerun after re-extracting Excel post close")
    ver_run("202610", rows_for("202610"), summary="Second parallel run")

    # Check: claims by reporting line (after mappings) vs GL 5100-5199 (permanent, every month)
    ck = h_create_node(conn, (str(pid),), {}, {
        "type": "check", "title": "Claims by reporting line vs GL 5100-5199", "x": 910, "y": -190,
        "compares_node_id": N["rules"], "against_node_id": N["gl"], "tolerance": 1000,
        "data": {"description": "Claims paid per reporting line (after product mapping) must tie to the GL accounts "
                                "within $1,000.", "performed_by": "Reconciliation script, reviewed by Finance Manager",
                 "frequency": "Monthly, BD+3"}})[1]["id"]
    insert_link(conn, pid, ck, clean_link({"kind": "code", "label": "Check query", "repo": repo,
                                           "repo_path": "sql/check_claims_vs_gl.sql", "commit_sha": "4f9c2ab"}))
    lines = [("5110", "Motor"), ("5120", "Home"), ("5130", "Contents"), ("5140", "Travel"), ("5150", "Liability"),
             ("5160", "Marine"), ("5170", "Pet"), ("5180", "Other")]
    for per in ("202606", "202607", "202608", "202609", "202610"):
        rows = []
        for i, (acct, name) in enumerate(lines):
            v = float(1250000 + i * 137500 + (int(per) % 7) * 9100)
            rows.append({"key": "%s %s" % (acct, name), "left": v, "right": v + (i % 3) * 120.0})
        msg = None
        if per == "202608":
            rows[4]["right"] = rows[4]["left"] - 13450.0
            rows[4]["reason"] = "Late journal for a liability claims batch posted after cut-off"
            rows[7]["right"] = None
            rows[7]["reason"] = "New product code not mapped to a GL reporting line"
            msg = "2 of 8 reporting lines outside tolerance ($1,000): see the failed rows"
        tb = folder % (per, "input", "GL_TB_%s.csv" % per)
        h_add_run(conn, (ck,), {}, {
            "period": per, "rows": rows, "key_label": "GL account / reporting line", "value_label": "Claims paid (NZD)",
            "left_label": "Claims after mappings", "left_ref": folder % (per, "output", "Monthly Claims Reconciliation.xlsx"),
            "left_sheet": "Summary", "right_ref": tb, "right_hash": fake_hash(tb),
            "right_modified": "%s-%s-02T18:05:00+13:00" % (per[:4], per[4:]), "message": msg,
            "run_by": "reconciliation script"})
    for nid, x, y in ((gcp, 40, 250), (ver, 40, -190)):
        conn.execute("UPDATE nodes SET x=?, y=? WHERE id=?", (x, y, nid))
    conn.execute("UPDATE nodes SET y=? WHERE id=?", (470, N["map"]))  # keep the lookup clear of the GCP input
    conn.execute("UPDATE nodes SET x=?, y=? WHERE id=?", (330, 470, N["map"]))


STARTER_SKELETON = {
    "nodes": [
        {"id": "i1", "type": "input", "title": "", "x": 40, "y": 60},
        {"id": "i2", "type": "input", "title": "", "x": 40, "y": 260},
        {"id": "p1", "type": "process", "title": "", "x": 330, "y": 60},
        {"id": "p2", "type": "process", "title": "", "x": 330, "y": 260},
        {"id": "o1", "type": "output", "title": "", "x": 620, "y": 160},
        {"id": "d1", "type": "delivery", "title": "", "x": 910, "y": 160},
        {"id": "v1", "type": "human_validation", "title": "", "x": 330, "y": 470, "data": {"responsibility": "Process walkthrough"}},
        {"id": "v2", "type": "human_validation", "title": "", "x": 620, "y": 470, "data": {"responsibility": "Sign-off owner"}},
    ],
    "edges": [
        {"source_id": "i1", "target_id": "p1"}, {"source_id": "i2", "target_id": "p2"},
        {"source_id": "p1", "target_id": "p2"}, {"source_id": "p2", "target_id": "o1"},
        {"source_id": "o1", "target_id": "d1", "label": "sent to"},
        {"source_id": "v1", "target_id": "p1", "label": "walkthrough"},
        {"source_id": "v2", "target_id": "o1", "label": "signs off"},
    ],
}


# --------------------------------------------------------------------------
# Exports
# --------------------------------------------------------------------------
FLOW_TYPES = ("input", "process", "output", "check")      # types that define the process order


def export_project(conn, pid):
    p = project_dict(get_project_row(conn, pid))
    nodes, edges = load_graph(conn, pid)
    sources, recipients, runs, events = load_extras(conn, pid)
    links, run_rows = load_links_and_rows(conn, pid)
    return {"format": "flowkb", "version": SCHEMA_VERSION, "exported_at": now(), "node_links": links,
            "check_run_rows": run_rows,
            "project": {k: p.get(k) for k in ("id", "client", "name", "description", "meta", "phase", "settings",
                                               "created_at", "updated_at")},
            "nodes": nodes, "edges": edges, "sources": sources, "delivery_recipients": recipients,
            "check_runs": runs, "lifecycle_events": events, "systems": export_systems(conn, sources)}


def export_systems(conn, sources):
    "Definitions of the systems the sources use (and the feeds between them), by name, so an import can recreate them."
    SG = load_system_graph(conn)
    names = {n for s in sources for n in (s.get("systems") or []) + ([s["maturity_system"]] if s.get("maturity_system") else [])}
    ids = {i for i, r in SG["systems"].items() if r["name"] in names}
    ids = system_ancestors(SG, ids)
    return {"systems": [{k: SG["systems"][i][k] for k in ("name", "kind", "aliases", "owning_team", "contact", "description", "color")}
                        for i in sorted(ids)],
            "feeds": [{"from": SG["systems"][e["from_id"]]["name"], "to": SG["systems"][e["to_id"]]["name"], "method": e["method"]}
                      for e in SG["edges"] if e["from_id"] in ids and e["to_id"] in ids]}


def import_systems(conn, doc, actor="import"):
    "Create systems and feeds named in an export when this site lacks them (never changes existing ones)."
    ts = now()
    for s in (doc or {}).get("systems") or []:
        name = _opt_str(s.get("name"))
        if not name or conn.execute("SELECT 1 FROM systems WHERE name = ?", (name,)).fetchone():
            continue
        kind = s.get("kind") if s.get("kind") in SYSTEM_KINDS else "other"
        conn.execute("INSERT INTO systems(name, kind, aliases, owning_team, contact, description, color, created_by, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", (name, kind, str(s.get("aliases") or ""), _opt_str(s.get("owning_team")),
                                                      _opt_str(s.get("contact")), _opt_str(s.get("description")),
                                                      _opt_str(s.get("color")), actor, ts, ts))
    for f in (doc or {}).get("feeds") or []:
        a = conn.execute("SELECT id FROM systems WHERE name = ?", (f.get("from"),)).fetchone()
        b = conn.execute("SELECT id FROM systems WHERE name = ?", (f.get("to"),)).fetchone()
        if a and b and a["id"] != b["id"]:
            G = load_system_graph(conn)
            if a["id"] not in system_descendants(G, [b["id"]]):
                conn.execute("INSERT OR IGNORE INTO system_edges(from_id, to_id, method, created_by, created_at) VALUES (?,?,?,?,?)",
                             (a["id"], b["id"], _opt_str(f.get("method")), actor, ts))


def link_source_systems(conn, sid, names_or_ids, actor="user", mode="add", create_missing=False):
    """Set / add to / remove from the systems an input is supplied from. Items are system ids or names (case-insensitive).
    mode: add | replace | remove. Returns the list of system ids now linked."""
    ids = []
    for it in names_or_ids or []:
        r = None
        if isinstance(it, int) or (isinstance(it, str) and it.strip().isdigit()):
            r = conn.execute("SELECT * FROM systems WHERE id = ?", (int(it),)).fetchone()
        elif it not in (None, ""):
            r = conn.execute("SELECT * FROM systems WHERE name = ?", (str(it).strip(),)).fetchone()
            if not r:
                r = match_system(conn, str(it))
            if not r and create_missing:
                ts = now()
                cur = conn.execute("INSERT INTO systems(name, kind, color, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                   (str(it).strip()[:80], "other", SYSTEM_COLORS[conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0] % len(SYSTEM_COLORS)],
                                    actor, ts, ts))
                r = conn.execute("SELECT * FROM systems WHERE id = ?", (cur.lastrowid,)).fetchone()
        if not r:
            raise ApiError(400, "Unknown system %r. Use list_systems for the names, or create it first." % (it,))
        ids.append(r["id"])
    ts = now()
    if mode == "replace":
        conn.execute("DELETE FROM source_origins WHERE source_id = ?", (sid,))
    if mode == "remove":
        for i in ids:
            conn.execute("DELETE FROM source_origins WHERE source_id = ? AND system_id = ?", (sid, i))
    else:
        for i in ids:
            conn.execute("INSERT OR IGNORE INTO source_origins(source_id, system_id, created_by, created_at) VALUES (?,?,?,?)",
                         (sid, i, actor, ts))
    return [r[0] for r in conn.execute("SELECT system_id FROM source_origins WHERE source_id = ? ORDER BY created_at, system_id", (sid,))]


# --------------------------------------------------------------------------
# Cross-process lineage (schema 7): an input fed by another process's output
# --------------------------------------------------------------------------
FEED_NODE_TYPES = ("output", "process")      # what an upstream node may be: an output, or an intermediate step / sheet


def load_feeds(conn, where="", args=()):
    "Rows of source_feeds with names: [{source_id, to_project_id, from_project_id, from_project_name, from_node_id, ...}]."
    sql = ("SELECT f.*, s.project_id AS to_project_id, s.name AS source_name, fp.name AS from_project_name, "
           "fn.title AS from_node_title, fn.type AS from_node_type, fn.status AS from_node_status "
           "FROM source_feeds f JOIN sources s ON s.id = f.source_id JOIN projects fp ON fp.id = f.from_project_id "
           "LEFT JOIN nodes fn ON fn.id = f.from_node_id %s ORDER BY f.source_id, f.created_at, f.id" % where)
    return [{"source_id": r["source_id"], "to_project_id": r["to_project_id"], "source_name": r["source_name"],
             "from_project_id": r["from_project_id"], "process_id": r["from_project_id"], "process_name": r["from_project_name"],
             "node_id": r["from_node_id"], "node_title": r["from_node_title"], "node_type": r["from_node_type"],
             "note": r["note"], "created_by": r["created_by"], "created_at": r["created_at"]}
            for r in conn.execute(sql, args)]


def feeds_by_source(conn, pid=None):
    "{source_id: [feed, ...]} for one process (pid) or the whole site."
    out = {}
    rows = load_feeds(conn, "WHERE s.project_id = ?", (pid,)) if pid is not None else load_feeds(conn)
    for f in rows:
        out.setdefault(f["source_id"], []).append(f)
    return out


def _feed_view(f):
    return {k: f[k] for k in ("process_id", "process_name", "node_id", "node_title", "node_type", "note", "created_by")}


def _process_ref(conn, ref):
    "A process by id or exact name (case-insensitive). Returns the row or raises 400."
    r = None
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        r = conn.execute("SELECT * FROM projects WHERE id = ?", (int(ref),)).fetchone()
    elif isinstance(ref, str) and ref.strip():
        rows = conn.execute("SELECT * FROM projects WHERE name = ? COLLATE NOCASE", (ref.strip(),)).fetchall()
        if len(rows) > 1:
            raise ApiError(400, "More than one process is called %r: use its id (list_processes)" % ref)
        r = rows[0] if rows else None
    if not r:
        raise ApiError(400, "Unknown process %r. Use list_processes for the ids." % (ref,))
    return r


def _feed_items(v):
    """Normalise what an API caller sends as the upstream of an input into [{process, node, note}]. Accepts a list (or one) of:
    a process id or name; a dict {process_id | process | from_process_id, node_id | from_node_id | output_id, note}."""
    if v in (None, "", []):
        return []
    items = v if isinstance(v, list) else [v]
    out = []
    for it in items:
        if isinstance(it, dict):
            proc = next((it[k] for k in ("process_id", "from_process_id", "project_id", "process", "process_name") if it.get(k) not in (None, "")), None)
            node = next((it[k] for k in ("node_id", "from_node_id", "output_id", "output_node_id") if it.get(k) not in (None, "")), None)
            out.append({"process": proc, "node": node, "note": _opt_str(it.get("note"))})
        elif it not in (None, ""):
            out.append({"process": it, "node": None, "note": None})
    return out


def resolve_feed(conn, s, proc=None, node=None):
    """Check one upstream for source row `s`: returns (from_project_id, from_node_id). The node, when given, must be an output or a
    step of the upstream process; the process can be left out when the node is given. A process cannot feed itself."""
    nrow = None
    if node not in (None, ""):
        nrow = conn.execute("SELECT id, project_id, type, title FROM nodes WHERE id = ?", (str(node),)).fetchone()
        if not nrow:
            raise ApiError(400, "from_node_id: node %s not found" % node)
        if nrow["type"] not in FEED_NODE_TYPES:
            raise ApiError(400, "from_node_id must be an output (or a step) of the upstream process, not a %s" % nrow["type"])
    if proc in (None, ""):
        if not nrow:
            raise ApiError(400, "Say which process feeds the input: from_process_id (and optionally from_node_id)")
        prow = conn.execute("SELECT * FROM projects WHERE id = ?", (nrow["project_id"],)).fetchone()
    else:
        prow = _process_ref(conn, proc)
    if nrow and nrow["project_id"] != prow["id"]:
        raise ApiError(400, "from_node_id %s is not a node of process %s" % (node, prow["id"]))
    if prow["id"] == s["project_id"]:
        raise ApiError(400, "An input cannot be fed by its own process; connect the nodes with an edge instead")
    return prow["id"], (nrow["id"] if nrow else None)


def link_source_process(conn, s, proc=None, node=None, note=None, actor="user", mode="add"):
    """Record (mode add, the default), drop (remove) or set as the only one (replace) the process feeding input source `s`.
    Adding again for the same upstream process updates its node / note. Returns the source's feeds."""
    ts = now()
    if mode == "replace":
        conn.execute("DELETE FROM source_feeds WHERE source_id = ?", (s["id"],))
        if proc in (None, "") and node in (None, ""):
            return [_feed_view(f) for f in load_feeds(conn, "WHERE f.source_id = ?", (s["id"],))]
    fp, fn = resolve_feed(conn, s, proc, node)
    if mode == "remove":
        conn.execute("DELETE FROM source_feeds WHERE source_id = ? AND from_project_id = ?", (s["id"], fp))
    else:
        cur = conn.execute("SELECT id FROM source_feeds WHERE source_id = ? AND from_project_id = ?", (s["id"], fp)).fetchone()
        if cur:
            conn.execute("UPDATE source_feeds SET from_node_id = COALESCE(?, from_node_id), note = COALESCE(?, note), updated_at = ? "
                         "WHERE id = ?", (fn, note, ts, cur["id"]))
        else:
            conn.execute("INSERT INTO source_feeds(source_id, from_project_id, from_node_id, note, created_by, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?)", (s["id"], fp, fn, note, actor, ts, ts))
    return [_feed_view(f) for f in load_feeds(conn, "WHERE f.source_id = ?", (s["id"],))]


def set_source_feeds(conn, s, value, actor="user"):
    "Replace the upstream processes of input source `s` with `value` (see _feed_items). Validates everything before changing."
    items = _feed_items(value)
    checked, seen = [], set()
    for it in items:
        fp, fn = resolve_feed(conn, s, it["process"], it["node"])
        if fp in seen:
            raise ApiError(400, "Process %s is listed twice for this input" % fp)
        seen.add(fp)
        checked.append((fp, fn, it["note"]))
    before = [(f["process_id"], f["node_id"]) for f in load_feeds(conn, "WHERE f.source_id = ?", (s["id"],))]
    conn.execute("DELETE FROM source_feeds WHERE source_id = ?", (s["id"],))
    ts = now()
    for fp, fn, note in checked:
        conn.execute("INSERT INTO source_feeds(source_id, from_project_id, from_node_id, note, created_by, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (s["id"], fp, fn, note, actor, ts, ts))
    after = [(fp, fn) for fp, fn, _n in checked]
    return before != after


def _feeds_event(conn, s, actor):
    fs = load_feeds(conn, "WHERE f.source_id = ?", (s["id"],))
    log_event(conn, s["project_id"], "source_feeds_changed", actor, source_id=s["id"],
              detail={"name": s["name"], "fed_by": [{"process": f["process_name"], "node": f["node_title"]} for f in fs]})


def relink_feeds(conn, pending, id_map=None):
    """After a copy or import: pending = [(new_source_id, [exported feed dicts])]. Each upstream is found by the old process id in
    id_map (a backup import), else by the same id when that process still has the same name (a copy on this site), else by a
    unique process name; its node by id, else by title. Upstreams that cannot be found are skipped. Returns the number linked."""
    n = 0
    for sid, feeds in pending:
        s = conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()
        if not s:
            continue
        for f in feeds or []:
            if not isinstance(f, dict):
                continue
            pid, old = None, f.get("process_id")
            if id_map and old in id_map:
                pid = id_map[old]
            if pid is None and old is not None:
                r = conn.execute("SELECT id, name FROM projects WHERE id = ?", (old,)).fetchone()
                if r and (not f.get("process_name") or r["name"] == f.get("process_name")):
                    pid = r["id"]
            if pid is None and f.get("process_name"):
                rows = conn.execute("SELECT id FROM projects WHERE name = ?", (f["process_name"],)).fetchall()
                pid = rows[0]["id"] if len(rows) == 1 else None
            if pid is None or pid == s["project_id"]:
                continue
            nid = None
            if f.get("node_id"):
                r = conn.execute("SELECT id FROM nodes WHERE id = ? AND project_id = ?", (f["node_id"], pid)).fetchone()
                nid = r["id"] if r else None
            if nid is None and f.get("node_title"):
                r = conn.execute("SELECT id FROM nodes WHERE project_id = ? AND title = ? AND type IN (%s) ORDER BY created_at LIMIT 1"
                                 % _sql_list(FEED_NODE_TYPES), (pid, f["node_title"])).fetchone()
                nid = r["id"] if r else None
            ts = now()
            conn.execute("INSERT OR IGNORE INTO source_feeds(source_id, from_project_id, from_node_id, note, created_by, created_at, "
                         "updated_at) VALUES (?,?,?,?,?,?,?)", (sid, pid, nid, f.get("note"), "import", ts, ts))
            n += 1
    return n


def process_links(conn):
    """Process-to-process dependencies derived from source_feeds: [{from_process_id, to_process_id, feeds: [...]}], one per pair."""
    pairs = {}
    nodes_of = {}
    for r in conn.execute("SELECT id, source_id, status FROM nodes WHERE type = 'input' AND source_id IS NOT NULL"):
        nodes_of.setdefault(r["source_id"], []).append(r["id"])
    for f in load_feeds(conn):
        k = (f["from_project_id"], f["to_project_id"])
        d = pairs.setdefault(k, {"from_process_id": k[0], "to_process_id": k[1], "feeds": []})
        d["feeds"].append({"source_id": f["source_id"], "source_name": f["source_name"], "input_node_ids": nodes_of.get(f["source_id"], []),
                           "from_node_id": f["node_id"], "from_node_title": f["node_title"], "note": f["note"]})
    return list(pairs.values())


def topo_order(nodes, edges):
    by_id = {n["id"]: n for n in nodes}
    indeg = {n["id"]: 0 for n in nodes}
    succ = {n["id"]: [] for n in nodes}
    for e in edges:
        if e["source_id"] in by_id and e["target_id"] in by_id:
            # people (human validation) don't define process order
            if by_id[e["source_id"]]["type"] in ("validator", "human_validation"):
                continue
            succ[e["source_id"]].append(e["target_id"])
            indeg[e["target_id"]] += 1
    key = lambda nid: (by_id[nid]["x"], by_id[nid]["y"])
    ready = sorted([n for n, d in indeg.items() if d == 0], key=key)
    order = []
    while ready:
        nid = ready.pop(0)
        order.append(nid)
        for t in succ[nid]:
            indeg[t] -= 1
            if indeg[t] == 0:
                ready.append(t)
                ready.sort(key=key)
    rest = sorted([n for n in by_id if n not in order], key=key)
    return [by_id[n] for n in order + rest]


def mm_label(text):
    t = (text or "").strip() or "(untitled)"
    t = t.replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")
    return t.replace("\r", "").replace("\n", "<br/>")


def mm_edge_label(text):
    return mm_label(text).replace("|", "#124;")


MM_GROUPS = [("input", "Inputs & original data sources"), ("process", "Process"), ("check", "Checks (every run)"),
             ("output", "Artifacts / outputs"), ("delivery", "Delivery"),
             ("verification", "Verification (parallel run)"), ("human_validation", "People: human validation & sign-off")]
MM_SHAPES = {"input": '[("%s")]', "process": '["%s"]', "output": '[["%s"]]', "check": '{{"%s"}}',
             "verification": '[/"%s"/]', "human_validation": '(["%s"])', "delivery": '>"%s"]'}
MM_CLASSES = {"input": "fill:#dbeafe,stroke:#2563eb,color:#1e3a8a",
              "process": "fill:#d1fae5,stroke:#059669,color:#064e3b",
              "output": "fill:#fef3c7,stroke:#d97706,color:#78350f",
              "check": "fill:#ede9fe,stroke:#7c3aed,color:#4c1d95",
              "verification": "fill:#f5f3ff,stroke:#7c3aed,stroke-dasharray:5 3,color:#4c1d95",
              "human_validation": "fill:#fae8ff,stroke:#c026d3,color:#701a75",
              "delivery": "fill:#ccfbf1,stroke:#0f766e,color:#134e4a"}


def scope_graph(nodes, edges, parent=None):
    """One drill-down level (schema 8): the children of `parent` (top level when None), plus the nodes outside that level
    that connect straight to them (e.g. a source-system placeholder feeding a sheet), and the edges between those."""
    kids = {n["id"] for n in nodes if (n.get("parent_node_id") or None) == (parent or None) and n["id"] != parent}
    ctx = set()
    if parent:
        for e in edges:
            if e["target_id"] in kids and e["source_id"] not in kids and e["source_id"] != parent:
                ctx.add(e["source_id"])
            if e["source_id"] in kids and e["target_id"] not in kids and e["target_id"] != parent:
                ctx.add(e["target_id"])
    keep = kids | ctx
    return ([n for n in nodes if n["id"] in keep],
            [e for e in edges if e["source_id"] in keep and e["target_id"] in keep
             and not (e["source_id"] in ctx and e["target_id"] in ctx)])


def to_mermaid(nodes, edges, direction="LR", include_retired=False, parent=None, all_levels=False):
    if not all_levels:
        nodes, edges = scope_graph(nodes, edges, parent)
    nodes = [dict(n, type=norm_type(n["type"])) for n in nodes]
    if not include_retired:
        nodes = [n for n in nodes if n.get("status", "active") not in RETIRED_STATUSES]
    nodes = topo_order(nodes, edges)
    rank = {t: i for i, (t, _) in enumerate(MM_GROUPS)}
    ids = {n["id"]: "n%d" % (i + 1) for i, n in enumerate(sorted(nodes, key=lambda n: rank[n["type"]]))}
    types = {n["id"]: n["type"] for n in nodes}
    lines = ["flowchart %s" % direction]
    used = set()
    for t, _title in MM_GROUPS:
        group = [n for n in nodes if n["type"] == t]
        if not group:
            continue
        used.add(t)
        lines.append("    %% " + _title)
        for n in group:
            label = mm_label(n["title"])
            d = n.get("data") or {}
            if t == "input" and d.get("source_system"):
                label += "<br/><small>" + mm_label(d["source_system"]) + "</small>"
            if t == "process" and str(d.get("manual", "")).upper().startswith("Y"):
                label += "<br/><small>manual</small>"
            if t == "human_validation" and d.get("responsibility"):
                label += "<br/><small>" + mm_label(d["responsibility"]) + "</small>"
            if t == "delivery" and (d.get("channel") or d.get("trigger")):
                label += "<br/><small>" + mm_label(" \u00b7 ".join(x for x in (d.get("channel"), d.get("trigger")) if x)) + "</small>"
            if t == "verification":
                label += "<br/><small>" + mm_label(n.get("status") or "active") + "</small>"
            if n.get("status") in RETIRED_STATUSES:
                label += "<br/><small>(%s)</small>" % n["status"]
            lines.append("    %s%s:::%s" % (ids[n["id"]], MM_SHAPES[t] % label, t))
    if edges:
        lines.append("    %% Flows")
    for e in edges:
        s, t = ids.get(e["source_id"]), ids.get(e["target_id"])
        if not s or not t:
            continue
        arrow = "-.->" if "human_validation" in (types.get(e["source_id"]), types.get(e["target_id"])) else "-->"
        lbl = (e.get("label") or "").strip()
        lines.append("    %s %s%s %s" % (s, arrow, ("|%s|" % mm_edge_label(lbl)) if lbl else "", t))
    links = []
    for n in nodes:
        if n["type"] == "verification" and ids.get(n.get("verifies_node_id")):
            links.append("    %s -.->|verifies| %s" % (ids[n["id"]], ids[n["verifies_node_id"]]))
        if n["type"] == "input" and ids.get(n.get("replaces_node_id")):
            links.append("    %s -.->|replaces| %s" % (ids[n["id"]], ids[n["replaces_node_id"]]))
        if n["type"] == "check":
            for c, word in (("compares_node_id", "compares"), ("against_node_id", "against")):
                if ids.get(n.get(c)):
                    links.append("    %s -.->|%s| %s" % (ids[n[c]], word, ids[n["id"]]))
    if links:
        lines.append("    %% Verification, replacement and check links")
        lines += links
    lines += ["    classDef %s %s" % (t, MM_CLASSES[t]) for t, _ in MM_GROUPS if t in used or t in FLOW_TYPES[:3]]
    return "\n".join(lines) + "\n"


def migration_markdown(conn, pid, by_id):
    m = compute_migration(conn, pid)
    S, rows = m["summary"], m["sources"]
    L = ["### 3b. Data-Source Migration Status", ""]
    if not rows:
        return L + ["_No data sources recorded yet._", ""]
    L.append("**%d of %d sources off Excel** (%d replaced by a DB connection, %d eliminated). "
             "Manual hours left: %s per month; saved: %s per month." %
             (S["off_excel"], S["sources"], S["db_connection"], S["eliminated"], _num(S["hours_left"]),
              _num(S["hours_saved"])))
    L.append("")
    L.append(md_table(["Priority", "Source", "Status", "Provided by", "Upstream system", "File / location",
                       "Hours / month", "Downstream (nodes / outputs)", "DB target", "Input verification"],
                      [(r["priority"] if r["priority"] is not None else "", r["name"], SOURCE_KIND_LABELS[r["source_kind"]],
                        r["provided_by"], r["upstream_system"],
                        " / ".join(x for x in (r["file_name"], r["file_location"]) if x),
                        _num(r["manual_hours_month"]), "%d / %d" % (r["downstream_nodes"], r["downstream_outputs"]),
                        r["db_target"], (r["verification"] or {}).get("label", ""))
                       for r in rows]))
    L.append("")
    return L


def _num(v):
    if v is None:
        return ""
    return ("%.1f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def checks_markdown(conn, pid, nodes, edges, by_id):
    title = lambda nid: ((by_id[nid]["title"] or "(untitled)") if nid in by_id else "")
    L = ["", "### 4c. Checks (part of every run)", ""]
    checks = [n for n in nodes if n["type"] == "check"]
    if checks:
        L.append(md_table(["Check", "What is compared", "Compares", "Against", "Tolerance", "Performed by", "Frequency", "Last run"],
                          [(n["title"], (n["data"] or {}).get("description"), title(n.get("compares_node_id")),
                            title(n.get("against_node_id")) or n.get("against_ref"), _num(n.get("tolerance")),
                            (n["data"] or {}).get("performed_by"), (n["data"] or {}).get("frequency"),
                            _progress_label(run_progress(conn, n["id"], n))) for n in checks]))
    else:
        L.append("_No check nodes captured yet._")
    L += ["", "### 4d. Verification (parallel run)", ""]
    vers = [n for n in nodes if n["type"] == "verification"]
    if vers:
        L.append(md_table(["Verification", "Verifies", "Status", "Periods matched", "Signed off by", "Signed off at"],
                          [(n["title"], "%s (%s)" % (title(n.get("verifies_node_id")) or "\u2014", n.get("verifies_target") or "?"),
                            n.get("status"), _progress_label(run_progress(conn, n["id"], n)), n.get("signed_off_by"),
                            (n.get("signed_off_at") or "")[:10]) for n in vers]))
    else:
        L.append("_No verification nodes yet (they are added when an input or output is automated)._")
    L += ["", "### 4e. Delivery", ""]
    dels = [n for n in nodes if n["type"] == "delivery"]
    rec = {}
    for r in conn.execute("SELECT r.* FROM delivery_recipients r JOIN nodes n ON n.id = r.node_id WHERE n.project_id=?", (pid,)):
        rec.setdefault(r["node_id"], []).append(r)
    pred = {}
    for e in edges:
        pred.setdefault(e["target_id"], []).append(e["source_id"])
    if dels:
        L.append(md_table(["Delivery", "Of output", "What is delivered", "Recipients", "Channel", "Trigger"],
                          [(n["title"], ", ".join(title(x) for x in pred.get(n["id"], []) if by_id.get(x, {}).get("type") == "output"),
                            (n["data"] or {}).get("payload"),
                            "; ".join("%s (%s%s)" % (r["recipient"], r["channel"], (", " + r["address"]) if r["address"] else "")
                                      for r in rec.get(n["id"], [])),
                            (n["data"] or {}).get("channel"), (n["data"] or {}).get("trigger")) for n in dels]))
    else:
        L.append("_No delivery nodes captured yet._")
    missing = [n["title"] or "(untitled)" for n in nodes if n["type"] == "output" and n.get("status") == "active"
               and not any(by_id.get(e["target_id"], {}).get("type") == "delivery" for e in edges if e["source_id"] == n["id"])]
    if missing:
        L += ["", "**Outputs with no delivery:** %s." % ", ".join(missing)]
    links = conn.execute("SELECT * FROM node_links WHERE project_id=? ORDER BY node_id, kind, period, id", (pid,)).fetchall()
    L += ["", "### 4f. Links (code and files)", ""]
    if links:
        L.append(md_table(["Node", "Kind", "Label", "Location", "Period"],
                          [(title(lk["node_id"]), LINK_KIND_LABELS.get(lk["kind"], lk["kind"]), lk["label"],
                            link_href(row_dict(lk)) or lk["url"] or "%s %s" % (lk["repo"] or "", lk["repo_path"] or ""),
                            lk["period"]) for lk in links]))
    else:
        L.append("_No links captured yet._")
    return L


def _progress_label(p):
    if not p or not p["runs"]:
        return "no runs yet"
    s = "%d/%d periods" % (p["periods_run"] - len(p["failing_periods"]), p["required_periods"]) \
        if p.get("kind") == "verification" else "%d period(s), %s%% pass, last %s %s" % (
            p["periods_run"], _fmt_num(p["pass_rate"]), p["last_period"], p["last_result"])
    if p["failing_periods"]:
        s += ", failing: " + ", ".join(p["failing_periods"])
    return s


def md_cell(v):
    s = "" if v is None else str(v)
    s = s.strip().replace("|", "\\|").replace("\r", "")
    return s.replace("\n", "<br>") if s else "\u2014"


def md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join(md_cell(c) for c in r) + " |")
    return "\n".join(out)


def to_markdown(conn, pid):
    p = project_dict(get_project_row(conn, pid))
    nodes, edges = load_graph(conn, pid)
    meta = p["meta"]
    order = topo_order(nodes, edges)
    by_id = {n["id"]: n for n in nodes}
    title = lambda nid: (by_id[nid]["title"] or "(untitled)") if nid in by_id else "?"
    succ, pred = {}, {}
    for e in edges:
        succ.setdefault(e["source_id"], []).append(e["target_id"])
        pred.setdefault(e["target_id"], []).append(e["source_id"])
    of = lambda t: [n for n in order if n["type"] == t]
    D = lambda n: n.get("data") or {}

    def reachable_outputs(nid):
        seen, stack, outs = set(), [nid], []
        while stack:
            c = stack.pop()
            for t in succ.get(c, []):
                if t not in seen:
                    seen.add(t)
                    if by_id[t]["type"] == "output":
                        outs.append(by_id[t]["title"] or "(untitled)")
                    stack.append(t)
        return outs

    L = []
    L.append("# %s" % (p["name"] or "Untitled process"))
    L.append("")
    L.append("**Data Strategy Limited \u2014 Data Workflow Consulting Report**  ")
    L.append("Client: **%s**  " % (p["client"] or "\u2014"))
    L.append("Generated: %s from Flow KB (process #%s)" % (now()[:16].replace("T", " "), p["id"]))
    if p.get("description"):
        L += ["", "> " + p["description"].replace("\n", "\n> ")]
    L += ["", "## 0. Process Snapshot", ""]
    rows = ([("Client", p["client"])] if p["client"] else []) + [("Process name", p["name"])]
    for f in PROJECT_META_FIELDS[:5]:
        rows.append((f["label"], meta.get(f["key"])))
    rows.append(("Last updated", p["updated_at"][:10]))
    L.append(md_table(["Field", "Details"], rows))
    L += ["", "**One-line objective:** %s" % (meta.get("objective") or "[not yet captured]"), ""]

    L += ["---", "", "## 1. The Starting Artifact (Automation Target)", ""]
    outs = of("output")
    if not outs:
        L.append("_No output / artifact nodes captured yet._")
    for n in outs:
        d = D(n)
        L += ["### %s" % (n["title"] or "(untitled artifact)"), ""]
        L.append(md_table(["Field", "Details"], [(f["label"], d.get(f["key"])) for f in NODE_TYPES["output"]["fields"]] +
                          [("Fed by", ", ".join(title(x) for x in pred.get(n["id"], []) if by_id[x]["type"] in FLOW_TYPES)),
                           ("Validated / signed off by", ", ".join(title(x) for x in pred.get(n["id"], []) + succ.get(n["id"], []) if by_id[x]["type"] == "human_validation"))]))
        L.append("")

    L += ["---", "", "## 2. People \u2014 Human Validation & Sign-off", ""]
    vals = of("human_validation")
    if vals:
        L.append(md_table(["Name", "Role / team", "Organisation", "Responsibility", "Email", "Phone", "Availability", "Linked to"],
                          [(n["title"], D(n).get("role"), D(n).get("organisation"), D(n).get("responsibility"),
                            D(n).get("email"), D(n).get("phone"), D(n).get("availability"),
                            ", ".join(title(x) for x in succ.get(n["id"], []) + pred.get(n["id"], [])))
                           for n in vals]))
        signoff = [n["title"] for n in vals if D(n).get("responsibility") == "Sign-off owner"]
        L += ["", "**Sign-off owner(s):** %s" % (", ".join(signoff) if signoff else "[not yet identified]")]
    else:
        L.append("_No human validation / people nodes captured yet._")
    L.append("")

    L += ["---", "", "## 3. Inputs & Original Data Sources (Lineage)", ""]
    ins = of("input")
    if ins:
        L.append(md_table(["#", "Input (as used today)", "How it's obtained", "Original source system", "Owner",
                           "Refresh / timing", "Format", "Access granted?", "Status"],
                          [(i + 1, n["title"], D(n).get("how_obtained"), D(n).get("source_system"), D(n).get("owner"),
                            D(n).get("refresh"), D(n).get("format"), D(n).get("access"),
                            "retired" if n.get("status") == "superseded" else "") for i, n in enumerate(ins)]))
        L += ["", "**Lineage notes:**", ""]
        for n in ins:
            nxt = ", ".join(title(x) for x in succ.get(n["id"], [])) or "nothing yet (not connected)"
            reach = ", ".join(sorted(set(reachable_outputs(n["id"])))) or "no output yet"
            L.append("- **%s** \u2192 feeds %s; reaches artifact(s): %s." % (n["title"] or "(untitled)", nxt, reach))
            if D(n).get("notes"):
                L.append("  - Notes: %s" % D(n)["notes"].replace("\n", " "))
        gaps = [n["title"] or "(untitled)" for n in ins if not D(n).get("source_system")]
        if gaps:
            L.append("- Gaps where the original source is unknown: %s." % ", ".join(gaps))
    else:
        L.append("_No input data nodes captured yet._")
    L.append("")
    L += migration_markdown(conn, pid, by_id)

    L += ["---", "", "## 4. The Process & Data Validation Tests", "", "### 4a. Current-State Process (Step by Step)", ""]
    procs = of("process")
    if procs:
        L.append(md_table(["Step", "Name", "Description", "Performed by", "Tool / system", "Time taken", "Manual?", "Risk / pain point"],
                          [(i + 1, n["title"], D(n).get("description"), D(n).get("performed_by"), D(n).get("tool"),
                            D(n).get("time_taken"), D(n).get("manual"), D(n).get("risk")) for i, n in enumerate(procs)]))
        rules = [(i + 1, n) for i, n in enumerate(procs) if D(n).get("business_rules")]
        L += ["", "**Business rules & calculations:**", ""]
        if rules:
            for i, n in rules:
                for line in D(n)["business_rules"].splitlines():
                    if line.strip():
                        L.append("- Step %d (%s): %s" % (i, n["title"] or "untitled", line.strip()))
        else:
            L.append("_None captured yet._")
    else:
        L.append("_No process nodes captured yet._")
    L += ["", "### 4b. Validation Tests on Data Sources & Outputs", ""]
    tests = [n for n in vals if D(n).get("validation_tests") or D(n).get("tolerance")]
    if tests:
        L.append(md_table(["Validator", "Responsibility", "Applies to", "Tests", "Expected result / tolerance"],
                          [(n["title"], D(n).get("responsibility"),
                            ", ".join(title(x) for x in succ.get(n["id"], []) + pred.get(n["id"], [])),
                            D(n).get("validation_tests"), D(n).get("tolerance")) for n in tests]))
    else:
        L.append("_No validation tests captured yet \u2014 add them on human validation nodes._")
    L += checks_markdown(conn, pid, nodes, edges, by_id)
    L += ["", "---", "", "## 5. Data Flow Diagram", "",
          "Current-state flow (generated from the Flow KB canvas). Paste into any Mermaid renderer, e.g. https://mermaid.live.",
          "", "```mermaid", to_mermaid(nodes, edges).rstrip(), "```", ""]

    L += ["---", "", "## 6. Scope, Risks & Next Steps", "",
          "**In scope:** %s  " % (meta.get("in_scope") or "[ ]"),
          "**Out of scope:** %s" % (meta.get("out_of_scope") or "[ ]"), ""]
    risks = [r.strip() for r in (meta.get("risks") or "").splitlines() if r.strip()]
    L.append(md_table(["Risk / assumption / issue", "Impact", "Owner", "Mitigation"], [(r, "", "", "") for r in risks] or [("[ ]", "", "", "")]))
    L.append("")
    steps = [r.strip() for r in (meta.get("next_steps") or "").splitlines() if r.strip()]
    L.append(md_table(["Next step", "Owner", "Due"], [(r, "", "") for r in steps] or [("[ ]", "", "")]))
    L += ["", "---", "", "## Appendix \u2014 Client Quick-Start Checklist", ""]
    chk = [
        ("Section 0 snapshot completed", bool(p["client"] and meta.get("engagement_lead") and meta.get("objective"))),
        ("Starting artifact captured", bool(outs)),
        ("Process walkthrough contact identified", any(D(n).get("responsibility") == "Process walkthrough" for n in vals)),
        ("Sign-off owner confirmed", any(D(n).get("responsibility") == "Sign-off owner" for n in vals)),
        ("All inputs traced to original sources", bool(ins) and all(D(n).get("source_system") for n in ins)),
        ("Business rules documented", any(D(n).get("business_rules") for n in procs)),
        ("Validation tests captured", bool(tests)),
        ("Every output has a delivery", bool(outs) and all(
            any(by_id[x]["type"] == "delivery" for x in succ.get(n["id"], [])) for n in outs if n.get("status") == "active")),
        ("Every node connected in the flow", bool(nodes) and all(n["id"] in succ or n["id"] in pred or n.get("verifies_node_id") for n in nodes)),
    ]
    for label, ok in chk:
        L.append("- [%s] %s" % ("x" if ok else " ", label))
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------
# API handlers
# --------------------------------------------------------------------------
def counts_for(conn):
    res = {}
    for r in conn.execute("SELECT project_id, type, COUNT(*) c FROM nodes GROUP BY project_id, type"):
        res.setdefault(r["project_id"], {})[r["type"]] = r["c"]
    for r in conn.execute("SELECT project_id, COUNT(*) c FROM edges GROUP BY project_id"):
        res.setdefault(r["project_id"], {})["edges"] = r["c"]
    return res


def h_schema(conn, g, q, b):
    return {"app": APP_NAME, "version": APP_VERSION, "schema_version": SCHEMA_VERSION, "node_types": NODE_TYPES,
            "type_aliases": TYPE_ALIASES, "project_meta_fields": PROJECT_META_FIELDS,
            "responsibilities": RESPONSIBILITIES, "known_clients": KNOWN_CLIENTS, "phases": PHASES,
            "site_client": SITE_CLIENT, "terminology": {"project": "process"},
            "script_prefixes": SCRIPT_PREFIXES, "mapping_kinds": MAPPING_KINDS, "mapping_kind_labels": MAPPING_KIND_LABELS,
            "source_kinds": SOURCE_KINDS, "source_kind_labels": SOURCE_KIND_LABELS,
            "maturity_stages": MATURITY_STAGES, "maturity_labels": MATURITY_LABELS, "maturity_short": MATURITY_SHORT, "frequencies": FREQUENCIES,
            "node_statuses": NODE_STATUSES, "delivery_channels": DELIVERY_CHANNELS, "triggers": TRIGGERS,
            "recipient_kinds": RECIPIENT_KINDS, "default_required_periods": DEFAULT_REQUIRED_PERIODS,
            "system_kinds": SYSTEM_KINDS, "system_kind_labels": SYSTEM_KIND_LABELS,
            "extract_methods": EXTRACT_METHODS, "extract_method_labels": EXTRACT_METHOD_LABELS,
            "source_fields": SOURCE_FIELDS, "node_editable_columns": NODE_EDITABLE_COLS,
            "link_kinds": LINK_KINDS, "link_kind_labels": LINK_KIND_LABELS, "row_statuses": ROW_STATUSES,
            "db_platforms": DB_PLATFORMS, "credentials_policy": CREDENTIALS_MSG,
            "max_run_rows": max_run_rows(), "maskable_fields": MASKABLE_FIELDS, "mask_text": MASK_TEXT}   # no server file paths (the database location) here


def h_health(conn, g, q, b):
    return {"ok": True, "app": APP_NAME, "version": APP_VERSION, "schema_version": SCHEMA_VERSION}


def h_list_projects(conn, g, q, b):
    c = counts_for(conn)
    return [project_dict(r, c.get(r["id"], {})) for r in
            conn.execute("SELECT * FROM projects ORDER BY lower(client), lower(name), id")]


def h_clients(conn, g, q, b):
    have = [r[0] for r in conn.execute("SELECT DISTINCT client FROM projects WHERE client <> '' ORDER BY lower(client)")]
    return sorted(set(have + KNOWN_CLIENTS), key=str.lower)


def h_create_project(conn, g, q, b):
    b = b or {}
    name = (b.get("name") or "").strip()
    if not name:
        raise ApiError(400, "Process name is required")
    start = b.get("start_from") or "blank"   # blank | skeleton | project
    src = b.get("source_project_id")
    mode = b.get("copy_mode") or "full"
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
    srow = None
    if b.get("phase") not in (None, "") and b.get("phase") not in PHASES:
        raise ApiError(400, "phase must be one of: " + ", ".join(PHASES))
    if start == "project":
        if not src:
            raise ApiError(400, "source_project_id is required when starting from an existing process")
        srow = get_project_row(conn, int(src))
        if mode == "full":
            meta = dict(loads(srow["meta"], {}), **meta)
        else:
            meta = dict({k: v for k, v in loads(srow["meta"], {}).items() if k in ("in_scope", "out_of_scope")}, **meta)
    pid = insert_project(conn, (b.get("client") or SITE_CLIENT or "").strip(), name, b.get("description") or "", meta,
                         int(src) if start == "project" else None, b.get("phase"),
                         loads(srow["settings"], {}) if start == "project" else None)
    if start == "skeleton":
        copy_graph(conn, STARTER_SKELETON["nodes"], STARTER_SKELETON["edges"], pid)
    elif start == "project":
        nodes, edges = load_graph(conn, int(src))
        sources, recipients, runs, _ev = load_extras(conn, int(src))
        links, run_rows = load_links_and_rows(conn, int(src))
        if mode != "full":   # period-specific files belong to the old engagement; keep code and docs
            links = [lk for lk in links if lk.get("kind") in ("code", "doc")]
        # a full copy keeps verification evidence so signed-off status stays backed by its runs
        idmap = copy_graph(conn, nodes, edges, pid, mode=mode, sources=sources, recipients=recipients,
                           runs=runs if mode == "full" else None, links=links,
                           run_rows=run_rows if mode == "full" else None, settings=loads(srow["settings"], {}))
        # reusable mappings (schema 5) stay attached to the copied nodes: starting from an earlier process IS reuse
        for u in conn.execute("SELECT * FROM mapping_uses WHERE project_id = ?", (int(src),)).fetchall():
            if idmap and u["node_id"] in idmap:
                conn.execute("INSERT OR IGNORE INTO mapping_uses(mapping_id, node_id, project_id, role, note, created_at) "
                             "VALUES (?,?,?,?,?,?)", (u["mapping_id"], idmap[u["node_id"]], pid, u["role"], u["note"], now()))
    log_event(conn, pid, "project_created", actor_of(q, b), detail={"name": name, "start_from": start})
    return 201, h_get_project(conn, (str(pid),), q, None)


def h_get_project(conn, g, q, b):
    pid = int(g[0])
    p = project_dict(get_project_row(conn, pid))
    p["nodes"], p["edges"] = load_graph(conn, pid)
    p["sources"] = [row_dict(r) for r in conn.execute("SELECT * FROM sources WHERE project_id=? ORDER BY id", (pid,))]
    SG = load_system_graph(conn)
    FB = feeds_by_source(conn, pid)
    for r in p["sources"]:
        r["systems"] = [SG["systems"][i]["name"] for i in SG["links"].get(r["id"], [])]
        r["fed_by"] = [_feed_view(f) for f in FB.get(r["id"], [])]     # schema 7: upstream processes
    # schema 7: where this process's outputs go (inputs of other processes fed by it)
    p["feeds_out"] = [{"to_process_id": f["to_project_id"], "to_process_name": conn.execute(
        "SELECT name FROM projects WHERE id = ?", (f["to_project_id"],)).fetchone()["name"], "source_id": f["source_id"],
        "source_name": f["source_name"], "node_id": f["node_id"], "node_title": f["node_title"]}
        for f in load_feeds(conn, "WHERE f.from_project_id = ?", (pid,))]
    p["recipients"] = [row_dict(r) for r in conn.execute(
        "SELECT r.* FROM delivery_recipients r JOIN nodes n ON n.id = r.node_id WHERE n.project_id=? ORDER BY r.id", (pid,))]
    p["run_progress"] = {n["id"]: run_progress(conn, n["id"], n) for n in p["nodes"]
                         if n["type"] in ("check", "verification")}
    ntype = {n["id"]: n["type"] for n in p["nodes"]}
    p["links"] = [dict(link_dict(r), naming_warning=script_naming_warning(row_dict(r), ntype.get(r["node_id"])))
                  for r in conn.execute("SELECT * FROM node_links WHERE project_id=? ORDER BY node_id, kind, id", (pid,))]
    p["review_count"] = conn.execute("SELECT COUNT(*) FROM lifecycle_events WHERE project_id=? AND "
                                     "review_state='proposed'", (pid,)).fetchone()[0]
    p["mapping_uses"] = mapping_uses_for(conn, "u.project_id = ?", (pid,))
    return p


def h_update_project(conn, g, q, b):
    pid = int(g[0])
    row = get_project_row(conn, pid)
    b = b or {}
    client = b.get("client", row["client"])
    name = b.get("name", row["name"])
    if not (name or "").strip():
        raise ApiError(400, "Process name cannot be empty")
    desc = b.get("description", row["description"])
    meta = loads(row["meta"], {})
    if isinstance(b.get("meta"), dict):
        meta.update(clean_data(b["meta"]))
    phase = b.get("phase", row["phase"])
    if phase not in PHASES:
        raise ApiError(400, "phase must be one of: " + ", ".join(PHASES))
    changed_at = now() if phase != row["phase"] else row["phase_changed_at"]
    conn.execute("UPDATE projects SET client=?, name=?, description=?, meta=?, phase=?, phase_changed_at=?, updated_at=? "
                 "WHERE id=?", (client, name, desc, json.dumps(meta), phase, changed_at, now(), pid))
    if phase != row["phase"]:
        log_event(conn, pid, "phase_changed", actor_of(q, b), detail={"from": row["phase"], "to": phase})
    return project_dict(get_project_row(conn, pid))


def _settings_payload(conn, row):
    st = norm_settings(loads(row["settings"], {}))
    cap = max_run_rows()
    return {"project_id": row["id"], "settings": st, "masking_on": masking_on(st), "maskable_fields": MASKABLE_FIELDS,
            "mask_text": MASK_TEXT, "max_run_rows": cap,
            "max_run_rows_source": "env FLOWKB_MAX_RUN_ROWS" if os.getenv("FLOWKB_MAX_RUN_ROWS", "").strip() else "default",
            "runs_with_unmasked_rows": conn.execute(
                "SELECT COUNT(DISTINCT r.id) FROM check_runs r JOIN check_run_rows x ON x.run_id = r.id "
                "WHERE r.project_id=? AND COALESCE(r.masked, '') <> ?", (row["id"], mask_descriptor(st) or "")).fetchone()[0]
            if masking_on(st) else 0}


def h_get_settings(conn, g, q, b):
    return _settings_payload(conn, get_project_row(conn, int(g[0])))


def apply_masking_to_existing(conn, pid, st):
    "Re-mask rows already stored for a process. Idempotent. Returns the number of runs touched."
    desc = mask_descriptor(st)
    n = 0
    for r in conn.execute("SELECT id, masked FROM check_runs WHERE project_id=?", (pid,)).fetchall():
        if not conn.execute("SELECT 1 FROM check_run_rows WHERE run_id=? LIMIT 1", (r["id"],)).fetchone():
            continue
        sets, args = [], []
        if st["mask_keys"]:
            sets.append("row_key = 'row-' || seq")
        if "left" in st["mask_fields"]:
            sets.append("left_value = CASE WHEN left_value IS NULL THEN NULL ELSE ? END")
            args.append(MASK_TEXT)
        if "right" in st["mask_fields"]:
            sets.append("right_value = CASE WHEN right_value IS NULL THEN NULL ELSE ? END")
            args.append(MASK_TEXT)
        if "diff" in st["mask_fields"]:
            sets.append("diff = NULL")
            # automatic reasons quote the difference: drop the number
            sets.append("reason = CASE WHEN reason LIKE 'Difference % exceeds tolerance %' "
                        "THEN 'Difference exceeds tolerance' ELSE reason END")
        if "reason" in st["mask_fields"]:
            sets.append("reason = CASE WHEN reason IS NULL THEN NULL ELSE ? END")
            args.append(MASK_TEXT)
        if sets:
            conn.execute("UPDATE check_run_rows SET %s WHERE run_id=?" % ", ".join(sets), args + [r["id"]])
            existing = set(x for x in (r["masked"] or "").split(",") if x) | set(desc.split(","))
            order = MASKABLE_FIELDS + ["keys"]
            conn.execute("UPDATE check_runs SET masked=? WHERE id=?", (",".join(x for x in order if x in existing), r["id"]))
            n += 1
    return n


def h_update_settings(conn, g, q, b):
    """Per-project row-result privacy. Masking is applied to rows BEFORE they are stored. An agent (any actor other
    than 'user') may only tighten masking; loosening it needs a person in the browser."""
    pid = int(g[0])
    row = get_project_row(conn, pid)
    b = b if isinstance(b, dict) else {}
    cur = norm_settings(loads(row["settings"], {}))
    new = dict(cur)
    if "mask_fields" in b:
        f = b["mask_fields"]
        if isinstance(f, str):
            f = [x.strip() for x in f.split(",") if x.strip()]
        if not isinstance(f, list) or any(x not in MASKABLE_FIELDS for x in f):
            raise ApiError(400, "mask_fields must be a list of: " + ", ".join(MASKABLE_FIELDS))
        new["mask_fields"] = [x for x in MASKABLE_FIELDS if x in f]
    if "mask_keys" in b:
        if not isinstance(b["mask_keys"], bool):
            raise ApiError(400, "mask_keys must be true or false")
        new["mask_keys"] = b["mask_keys"]
    actor = actor_of(q, b)
    loosened = bool(set(cur["mask_fields"]) - set(new["mask_fields"])) or (cur["mask_keys"] and not new["mask_keys"])
    if loosened and actor != "user":
        raise ApiError(403, "Agents can add masking but not remove it. Turn masking off in the process settings panel "
                            "in the browser.")
    conn.execute("UPDATE projects SET settings=?, updated_at=? WHERE id=?", (json.dumps(new), now(), pid))
    touched = 0
    if masking_on(new) and (b.get("apply_to_existing") is True or new != cur and b.get("apply_to_existing") is not False):
        touched = apply_masking_to_existing(conn, pid, new)
    if new != cur:
        log_event(conn, pid, "settings_changed", actor, detail={"from": cur, "to": new, "existing_runs_masked": touched})
    out = _settings_payload(conn, get_project_row(conn, pid))
    out["existing_runs_masked"] = touched
    return out


def prune_canonical(conn):
    "Drop confirmed source groups that no source belongs to any more (after a source or process is deleted)."
    conn.execute("DELETE FROM canonical_sources WHERE id NOT IN (SELECT canonical_id FROM sources WHERE canonical_id IS NOT NULL)")


def h_delete_project(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
    prune_canonical(conn)
    return {"deleted": pid}


def h_duplicate_project(conn, g, q, b):
    pid = int(g[0])
    row = get_project_row(conn, pid)
    b = b or {}
    return h_create_project(conn, (), q, {
        "client": b.get("client", row["client"]),
        "name": b.get("name") or ("Copy of " + row["name"]),
        "description": b.get("description", row["description"]),
        "start_from": "project", "source_project_id": pid, "copy_mode": b.get("copy_mode") or "full",
        "phase": row["phase"], "actor": b.get("actor")})


def node_fields_from_body(conn, pid, ntype, b, nid=None, current=None):
    "Validate the schema-2 node columns present in a create/update body."
    f = {}
    cur = current or {}
    if "status" in b and b["status"] != cur.get("status", "active") and not (current is None and b["status"] == "active"):
        raise ApiError(400, "status changes go through POST /api/nodes/{id}/signoff, /archive and /reopen "
                            "(verification) or the source endpoints (inputs)")
    for c in NODE_EDITABLE_COLS:
        if c not in b:
            continue
        v = b[c]
        if c == "source_id":
            if v in (None, ""):
                v = None
            else:
                if ntype != "input":
                    raise ApiError(400, "Only input nodes have a source_id")
                srow = get_source_row(conn, v)
                if srow["project_id"] != pid:
                    raise ApiError(400, "Source %s is not in process %s" % (v, pid))
                v = srow["id"]
        elif c == "replaces_node_id":
            if v not in (None, "") and ntype != "input":
                raise ApiError(400, "Only input nodes can replace another input")
            v = check_node_ref(conn, pid, v, ("input",), c, not_id=nid)
        elif c == "verifies_node_id":
            if v not in (None, "") and ntype != "verification":
                raise ApiError(400, "Only verification nodes have verifies_node_id")
            v = check_node_ref(conn, pid, v, ("input", "output"), c, not_id=nid)
            if v:
                vt = conn.execute("SELECT type FROM nodes WHERE id=?", (v,)).fetchone()["type"]
                if b.get("verifies_target") not in (None, "", vt):
                    raise ApiError(400, "verifies_target %r does not match the verified node's type %r"
                                   % (b.get("verifies_target"), vt))
                f["verifies_target"] = vt
            else:
                f["verifies_target"] = None
        elif c == "verifies_target":
            if "verifies_node_id" in b:
                continue
            if v not in (None, "", "input", "output"):
                raise ApiError(400, "verifies_target must be input or output")
            v = v or None
        elif c in ("compares_node_id", "against_node_id"):
            v = check_node_ref(conn, pid, v, None, c, not_id=nid)
        elif c == "parent_node_id":
            v = check_node_ref(conn, pid, v, None, c, not_id=nid)
            if v and nid:
                check_no_parent_cycle(conn, nid, v)
        elif c == "tolerance":
            if v in (None, ""):
                v = None
            else:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    raise ApiError(400, "tolerance must be a number")
        elif c == "against_ref":
            v = _opt_str(v)
        elif c == "phase_from":
            if v not in PHASES:
                raise ApiError(400, "phase_from must be one of: " + ", ".join(PHASES))
        elif c == "phase_to":
            if v in (None, ""):
                v = None
            elif v not in PHASES:
                raise ApiError(400, "phase_to must be one of: " + ", ".join(PHASES) + " or null")
        f[c] = v
    return f


def h_create_node(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    b = b or {}
    ntype = norm_type(b.get("type"))
    if ntype not in NODE_TYPES:
        raise ApiError(400, "Unknown node type %r (one of: %s)" % (b.get("type"), ", ".join(NODE_TYPES)))
    fields = node_fields_from_body(conn, pid, ntype, b)
    check_node_data_credentials(clean_data(b.get("data") or {}))
    reject_credentials([b.get("title")], "Title", strict=True)
    nid = insert_node(conn, pid, ntype, b.get("title") or "", b.get("x") or 0, b.get("y") or 0, b.get("data"),
                      fields=fields, auto_source=not fields.get("source_id") and not isinstance(b.get("source"), dict))
    if ntype == "input" and isinstance(b.get("source"), dict) and not fields.get("source_id"):
        sf = dict(source_fields_from_node(b.get("title"), clean_data(b.get("data") or {})), **b["source"])
        sid = insert_source(conn, pid, clean_source(conn, pid, sf))
        conn.execute("UPDATE nodes SET source_id=? WHERE id=?", (sid, nid))
    touch_project(conn, pid)
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, pid, "node_created", actor, node_id=nid, detail={"type": ntype, "title": b.get("title") or ""})
    return 201, node_dict(conn.execute("SELECT * FROM nodes WHERE id=?", (nid,)).fetchone())


def get_node_row(conn, nid):
    row = conn.execute("SELECT * FROM nodes WHERE id = ?", (nid,)).fetchone()
    if not row:
        raise ApiError(404, "Node %s not found" % nid)
    return row


def h_get_node(conn, g, q, b):
    row = get_node_row(conn, g[0])
    d = node_dict(row)
    if row["type"] in ("check", "verification"):
        d["progress"] = run_progress(conn, row["id"], d)
    if row["type"] == "delivery":
        d["recipients"] = [row_dict(r) for r in conn.execute(
            "SELECT * FROM delivery_recipients WHERE node_id=? ORDER BY id", (row["id"],))]
    if row["type"] == "input" and row["source_id"]:
        d["source"] = row_dict(conn.execute("SELECT * FROM sources WHERE id=?", (row["source_id"],)).fetchone())
    d["mappings"] = mapping_uses_for(conn, "u.node_id = ?", (row["id"],))
    return d


def mapping_uses_for(conn, where, args):
    "Reusable mappings attached to nodes (schema 5), newest first: id, mapping_id, node_id, name, kind, labels, note."
    return [{"id": r["id"], "mapping_id": r["mapping_id"], "node_id": r["node_id"], "project_id": r["project_id"],
             "role": r["role"], "name": r["name"], "kind": r["kind"], "labels": loads(r["labels"], []), "note": r["note"]}
            for r in conn.execute("SELECT u.*, m.name, m.kind, m.labels FROM mapping_uses u JOIN mappings m ON m.id = u.mapping_id "
                                  "WHERE %s ORDER BY u.id" % where, args)]


def _drop_orphan_source(conn, sid):
    if not sid:
        return
    s = conn.execute("SELECT source_kind FROM sources WHERE id=?", (sid,)).fetchone()
    if s and s["source_kind"] != "eliminated" and not conn.execute(
            "SELECT 1 FROM nodes WHERE source_id=?", (sid,)).fetchone():
        conn.execute("DELETE FROM sources WHERE id=?", (sid,))
        prune_canonical(conn)


def h_update_node(conn, g, q, b):
    row = get_node_row(conn, g[0])
    b = b or {}
    title = b.get("title", row["title"])
    x = float(b.get("x", row["x"]))
    y = float(b.get("y", row["y"]))
    ntype = norm_type(b.get("type", row["type"]))
    if ntype not in NODE_TYPES:
        raise ApiError(400, "Unknown node type %r" % ntype)
    if ntype != row["type"] and row["status"] != "active":
        raise ApiError(409, "Reopen or reactivate this %s node before changing its type" % row["status"])
    data = loads(row["data"], {})
    before = dict(data)
    if "data" in b:
        if b.get("replace_data"):
            data = clean_data(b["data"])
        else:
            data.update(clean_data(b["data"] or {}))
            data = {k: v for k, v in data.items() if v != ""} if b.get("drop_empty") else data
    check_node_data_credentials(data, before)
    if title != row["title"]:
        reject_credentials([title], "Title", strict=True)
    fields = node_fields_from_body(conn, row["project_id"], ntype, b, nid=row["id"], current=row_dict(row))
    if ntype != "input" and row["type"] == "input":
        fields["source_id"] = None
        fields["replaces_node_id"] = None
    if ntype != "verification" and row["type"] == "verification":
        fields["verifies_node_id"], fields["verifies_target"] = None, None
    sets = ", ".join("%s = ?" % c for c in KEY_COLUMNS + list(fields))
    conn.execute("UPDATE nodes SET type=?, title=?, x=?, y=?, data=?, %s, updated_at=? WHERE id=?" % sets,
                 [ntype, title or "", x, y, json.dumps(data)] + key_values(data) + list(fields.values())
                 + [now(), row["id"]])
    if ntype == "input" and row["type"] != "input" and "source_id" not in fields:
        sid = insert_source(conn, row["project_id"], source_fields_from_node(title, data))
        conn.execute("UPDATE nodes SET source_id=? WHERE id=?", (sid, row["id"]))
    if row["type"] == "input" and ("source_id" in fields and fields["source_id"] != row["source_id"]):
        _drop_orphan_source(conn, row["source_id"])
    # keep the source name in step with the input title when they were the same
    if ntype == "input" and title != row["title"] and row["source_id"]:
        conn.execute("UPDATE sources SET name=?, updated_at=? WHERE id=? AND name=?",
                     (title or "", now(), row["source_id"], row["title"]))
    touch_project(conn, row["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        changed = sorted(k for k in b if k not in ("actor", "replace_data", "drop_empty"))
        log_event(conn, row["project_id"], "node_updated", actor, node_id=row["id"],
                  detail={"title": title, "fields": changed, "type": ntype})
    return node_dict(get_node_row(conn, row["id"]))


def h_delete_node(conn, g, q, b):
    row = get_node_row(conn, g[0])
    removed = [r["id"] for r in conn.execute("SELECT id FROM edges WHERE source_id=? OR target_id=?", (row["id"], row["id"]))]
    conn.execute("DELETE FROM nodes WHERE id = ?", (row["id"],))
    if row["type"] == "input":
        _drop_orphan_source(conn, row["source_id"])
    touch_project(conn, row["project_id"])
    log_event(conn, row["project_id"], "node_deleted", actor_of(q, b),
              detail={"id": row["id"], "type": row["type"], "title": row["title"]})
    return {"deleted": row["id"], "deleted_edges": removed}


def h_layout(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    n = 0
    for pos in (b or {}).get("positions", []):
        cur = conn.execute("UPDATE nodes SET x=?, y=?, updated_at=? WHERE id=? AND project_id=?",
                           (float(pos["x"]), float(pos["y"]), now(), pos["id"], pid))
        n += cur.rowcount
    touch_project(conn, pid)
    return {"updated": n}


def h_create_edge(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    b = b or {}
    eid = insert_edge(conn, pid, b.get("source_id"), b.get("target_id"), b.get("label") or "", data=b.get("data"))
    touch_project(conn, pid)
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, pid, "edge_created", actor, detail={"edge_id": eid, "source_id": b.get("source_id"),
                                                             "target_id": b.get("target_id"), "label": b.get("label") or ""})
    return 201, edge_dict(conn.execute("SELECT * FROM edges WHERE id=?", (eid,)).fetchone())


def get_edge_row(conn, eid):
    row = conn.execute("SELECT * FROM edges WHERE id = ?", (eid,)).fetchone()
    if not row:
        raise ApiError(404, "Edge %s not found" % eid)
    return row


def h_update_edge(conn, g, q, b):
    "Change an edge's label and/or data (data is merged unless replace_data is true; a key set to null is removed)."
    row = get_edge_row(conn, g[0])
    b = b or {}
    data = loads(row["data"], {}) if "data" in row.keys() else {}
    if "data" in b:
        new = b.get("data") or {}
        if isinstance(new, str):
            new = loads(new, None)
        if not isinstance(new, dict):
            raise ApiError(400, "edge data must be a JSON object")
        if b.get("replace_data"):
            data = {}
        for k, v in new.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        data = clean_edge_data(data)
    conn.execute("UPDATE edges SET label=?, data=?, updated_at=? WHERE id=?",
                 (b.get("label", row["label"]) or "", json.dumps(data, ensure_ascii=False), now(), row["id"]))
    touch_project(conn, row["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, row["project_id"], "edge_updated", actor,
                  detail={"edge_id": row["id"], "fields": sorted(k for k in b if k not in ("actor", "replace_data"))})
    return edge_dict(get_edge_row(conn, row["id"]))


def h_delete_edge(conn, g, q, b):
    row = get_edge_row(conn, g[0])
    conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))
    touch_project(conn, row["project_id"])
    actor = actor_of(q, b)
    if actor != "user":
        log_event(conn, row["project_id"], "edge_deleted", actor,
                  detail={"edge_id": row["id"], "source_id": row["source_id"], "target_id": row["target_id"]})
    return {"deleted": row["id"]}


# --------------------------------------------------------------------------
# Workbook map (schema 8): one Excel workbook as a drill-down node
# --------------------------------------------------------------------------
WBMAP_FORMAT = "flowkb-workbook-map"
# Fields people fill in from documentation (placeholders for source systems): a re-run never overwrites them once set.
WBMAP_DOC_FIELDS = ("source_system", "owner", "how_obtained", "refresh", "format", "access", "notes", "description",
                    "performed_by", "time_taken", "manual", "business_rules", "risk", "consumers", "location",
                    "frequency", "effort", "pain_points", "downstream", "platform", "server", "database", "table_name",
                    "sql", "file_path", "sheet")


def _wbmap_nodes(conn, pid, map_id):
    rows = conn.execute("SELECT * FROM nodes WHERE project_id=? AND json_extract(data, '$.map_id') = ?",
                        (pid, map_id)).fetchall()
    return {loads(r["data"], {}).get("map_key"): r for r in rows}


def h_apply_workbook_map(conn, g, q, b):
    """Create or update the drill-down graph of one Excel workbook from tools/map_workbook.py output. Idempotent: nodes
    are matched on data.map_id + data.map_key, edges on their two nodes. A re-run updates what the mapper owns
    (kind, structure facts, parent, edge data) and never overwrites fields a person or the documentation step filled in,
    never moves nodes, never changes a node's type and never deletes: nodes or edges missing from the new map are
    flagged stale. dry_run=true reports the plan and writes nothing."""
    pid = int(g[0])
    get_project_row(conn, pid)
    b = b or {}
    m = b.get("map") if isinstance(b.get("map"), dict) else b
    if isinstance(b.get("map"), str):
        m = loads(b["map"], None)
    if not isinstance(m, dict) or m.get("format") != WBMAP_FORMAT:
        raise ApiError(400, "map must be the JSON object written by tools/map_workbook.py (format %r)" % WBMAP_FORMAT)
    map_id = _opt_str(m.get("map_id"))
    nodes, edges = m.get("nodes") or [], m.get("edges") or []
    if not map_id or not isinstance(nodes, list) or not isinstance(edges, list):
        raise ApiError(400, "map needs map_id, nodes[] and edges[]")
    keys = [str((n or {}).get("key") or "") for n in nodes]
    if "" in keys or len(set(keys)) != len(keys):
        raise ApiError(400, "every map node needs a unique key")
    by_key = {str(n["key"]): n for n in nodes}
    for n in nodes:
        if n.get("parent") not in (None, "") and str(n["parent"]) not in by_key:
            raise ApiError(400, "node %s: parent %s is not in the map" % (n["key"], n["parent"]))
        if norm_type(n.get("type")) not in NODE_TYPES:
            raise ApiError(400, "node %s: unknown type %r" % (n["key"], n.get("type")))
    # parents before children
    order, placed = [], set()

    def place(k, depth=0):
        if k in placed:
            return
        if depth > len(nodes):
            raise ApiError(400, "map parents form a cycle at %s" % k)
        par = by_key[k].get("parent")
        if par:
            place(str(par), depth + 1)
        placed.add(k)
        order.append(k)
    for k in keys:
        place(k)
    dry = bool(b.get("dry_run"))
    actor = actor_of(q, b)
    rep = {"map_id": map_id, "dry_run": dry, "created": [], "updated": [], "unchanged": [], "stale": [],
           "type_conflicts": [], "edges_created": 0, "edges_updated": 0, "edges_unchanged": 0, "edges_stale": 0,
           "nodes": {}}
    adopt = b.get("adopt") or {}
    if not isinstance(adopt, dict):
        raise ApiError(400, "adopt must be an object {map_key: existing node id}")
    rep["adopted"] = []
    conn.execute("SAVEPOINT wbmap")
    try:
        existing = _wbmap_nodes(conn, pid, map_id)
        # Adopt nodes the process already has for these sheets (e.g. inputs from an earlier decomposition) instead of
        # creating duplicates: explicit adopt {map_key: node_id}, or an unmapped input whose data.sheet is that sheet.
        free = [r for r in conn.execute("SELECT * FROM nodes WHERE project_id=? AND (json_extract(data, '$.map_id') IS NULL "
                                        "OR json_extract(data, '$.map_id') = '')", (pid,)).fetchall()]
        by_id = {r["id"]: r for r in free}
        taken = set()
        for k, nid in adopt.items():
            if k not in by_key:
                raise ApiError(400, "adopt: %s is not a key in the map" % k)
            if nid not in by_id:
                raise ApiError(400, "adopt: node %s is not an unmapped node of process %s" % (nid, pid))
            if k in existing:
                raise ApiError(400, "adopt: %s is already mapped to node %s" % (k, existing[k]["id"]))
            if nid in taken:
                raise ApiError(400, "adopt: node %s is given twice" % nid)
            taken.add(nid)
        for k in order:
            if k in existing:
                continue
            row = by_id.get(adopt.get(k))
            if row is None and (by_key[k].get("data") or {}).get("kind") == "sheet":
                sheet = (by_key[k].get("data") or {}).get("sheet")
                cands = [r for r in free if r["id"] not in taken and r["type"] == norm_type(by_key[k]["type"])
                         and sheet and loads(r["data"], {}).get("sheet") == sheet]
                row = cands[0] if len(cands) == 1 else None
            if row is not None:
                taken.add(row["id"])
                existing[k] = row
                rep["adopted"].append({"key": k, "node_id": row["id"], "title": row["title"]})
        ids = {}
        for k in order:
            n = by_key[k]
            ntype = norm_type(n["type"])
            mdata = clean_data(dict(n.get("data") or {}, map_id=map_id, map_key=k))
            check_node_data_credentials(mdata)
            title = str(n.get("title") or k)[:200]
            reject_credentials([title], "Title", strict=True)
            parent = ids.get(str(n["parent"])) if n.get("parent") else None
            row = existing.get(k)
            if row is None:
                nid = insert_node(conn, pid, ntype, title, n.get("x") or 0, n.get("y") or 0,
                                  dict(mdata, map_title=title), fields={"parent_node_id": parent} if parent else None)
                ids[k] = nid
                rep["created"].append(k)
                if actor != "user":
                    log_event(conn, pid, "node_created", actor, node_id=nid,
                              detail={"type": ntype, "title": title, "workbook_map": map_id})
                continue
            ids[k] = row["id"]
            data = loads(row["data"], {})
            before = dict(data)
            for dk, dv in mdata.items():
                if dk in WBMAP_DOC_FIELDS and str(data.get(dk) or "").strip():
                    continue                     # filled in by a person / the documentation step: keep it
                data[dk] = dv
            data.pop("map_stale", None)
            new_title = row["title"]
            if "map_title" in before and row["title"] == before["map_title"] and title != row["title"]:
                new_title = title                # the mapper's own title changed and nobody renamed the node
            data["map_title"] = title if new_title == title else before.get("map_title", title)
            if ntype != row["type"]:
                rep["type_conflicts"].append({"key": k, "node_id": row["id"], "in_flow": row["type"], "in_map": ntype})
            changed = data != before or new_title != row["title"] or (row["parent_node_id"] or None) != parent
            if parent:
                check_no_parent_cycle(conn, row["id"], parent)
            if changed:
                conn.execute("UPDATE nodes SET title=?, data=?, %s, parent_node_id=?, updated_at=? WHERE id=?"
                             % ", ".join("%s = ?" % c for c in KEY_COLUMNS),
                             [new_title, json.dumps(data)] + key_values(data) + [parent, now(), row["id"]])
                rep["updated"].append(k)
                if actor != "user":
                    log_event(conn, pid, "node_updated", actor, node_id=row["id"],
                              detail={"title": new_title, "fields": ["workbook_map"], "type": row["type"]})
            else:
                rep["unchanged"].append(k)
        for k, row in existing.items():
            if k not in by_key:
                data = loads(row["data"], {})
                rep["stale"].append(k)
                if data.get("map_stale") != "yes":
                    data["map_stale"] = "yes"
                    conn.execute("UPDATE nodes SET data=?, updated_at=? WHERE id=?", (json.dumps(data), now(), row["id"]))
        # edges
        want = {}
        for e in edges:
            s, t = ids.get(str(e.get("source") or "")), ids.get(str(e.get("target") or ""))
            if not s or not t:
                raise ApiError(400, "edge %s -> %s: both ends must be map nodes" % (e.get("source"), e.get("target")))
            if s == t:
                continue
            if (s, t) in want:
                raise ApiError(400, "two map edges join %s -> %s: Flow keeps one edge per pair of nodes (put the "
                                    "mechanisms in that edge's data.flows)" % (e.get("source"), e.get("target")))
            want[(s, t)] = e
        mine = set(ids.values()) | {r["id"] for r in existing.values()}
        cur = {(r["source_id"], r["target_id"]): r for r in conn.execute(
            "SELECT * FROM edges WHERE project_id=?", (pid,)).fetchall()}
        for (s, t), e in want.items():
            edata = clean_edge_data(dict(e.get("data") or {}, map_id=map_id))
            label = str(e.get("label") or "")[:200]
            row = cur.get((s, t))
            if row is None:
                insert_edge(conn, pid, s, t, label, data=dict(edata, map_label=label))
                rep["edges_created"] += 1
                continue
            old = loads(row["data"], {})
            keep_label = row["label"] if row["label"] not in ("", old.get("map_label", "")) else label
            edata["map_label"] = label
            if old == edata and keep_label == row["label"]:
                rep["edges_unchanged"] += 1
                continue
            conn.execute("UPDATE edges SET label=?, data=?, updated_at=? WHERE id=?",
                         (keep_label, json.dumps(edata, ensure_ascii=False), now(), row["id"]))
            rep["edges_updated"] += 1
        for (s, t), row in cur.items():
            old = loads(row["data"], {})
            if old.get("map_id") == map_id and (s, t) not in want and s in mine and t in mine:
                rep["edges_stale"] += 1
                if not old.get("stale"):
                    old["stale"] = True
                    conn.execute("UPDATE edges SET data=?, updated_at=? WHERE id=?",
                                 (json.dumps(old, ensure_ascii=False), now(), row["id"]))
        rep["nodes"] = ids
        if dry:
            conn.execute("ROLLBACK TO wbmap")
            rep["nodes"] = {k: v for k, v in ids.items() if k in existing}
        else:
            touch_project(conn, pid)
            if actor != "user":
                log_event(conn, pid, "workbook_mapped", actor, detail={
                    "map_id": map_id, "created": len(rep["created"]), "updated": len(rep["updated"]),
                    "stale": len(rep["stale"]), "edges_created": rep["edges_created"]})
        conn.execute("RELEASE wbmap")
    except Exception:
        conn.execute("ROLLBACK TO wbmap")
        conn.execute("RELEASE wbmap")
        raise
    return rep


def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "process").strip("_")[:60] or "process"


def h_export(conn, g, q, b):
    pid = int(g[0])
    fmt = (q.get("format") or ["json"])[0]
    row = get_project_row(conn, pid)
    base = slug(row["name"])     # the site is single-client, so the client is not part of the file name
    if fmt == "json":
        body = json.dumps(export_project(conn, pid), indent=2, ensure_ascii=False)
        return Raw(body, "application/json; charset=utf-8", base + ".flowkb.json")
    if fmt in ("mermaid", "mmd"):
        nodes, edges = load_graph(conn, pid)
        direction = (q.get("direction") or ["LR"])[0].upper()
        direction = direction if direction in ("LR", "TB", "TD", "RL", "BT") else "LR"
        retired = (q.get("include_retired") or ["0"])[0] in ("1", "true", "yes")
        parent = (q.get("parent") or [""])[0] or None          # schema 8: one drill-down level (default: top level)
        everything = (q.get("levels") or [""])[0] == "all"
        return Raw(to_mermaid(nodes, edges, direction, retired, parent=parent, all_levels=everything),
                   "text/plain; charset=utf-8", base + ".mmd")
    if fmt in ("markdown", "md"):
        return Raw(to_markdown(conn, pid), "text/markdown; charset=utf-8", base + ".md")
    raise ApiError(400, "Unknown export format %r (json | mermaid | markdown)" % fmt)


def h_export_all(conn, g, q, b):
    ids = [r[0] for r in conn.execute("SELECT id FROM projects ORDER BY id")]
    body = {"format": "flowkb-backup", "version": SCHEMA_VERSION, "exported_at": now(),
            "projects": [export_project(conn, i) for i in ids]}
    return Raw(json.dumps(body, indent=2, ensure_ascii=False), "application/json; charset=utf-8",
               "flowkb_backup_%s.json" % datetime.date.today().isoformat())


def import_one(conn, doc, name_override=None, client_override=None, pending_feeds=None):
    if not isinstance(doc, dict) or not isinstance(doc.get("nodes", []), list):
        raise ApiError(400, "Not a Flow KB process export")
    proj = doc.get("project") or {}
    name = name_override or proj.get("name") or "Imported process"
    pid = insert_project(conn, client_override if client_override is not None else proj.get("client", ""),
                         name, proj.get("description", ""), proj.get("meta") if isinstance(proj.get("meta"), dict) else {},
                         phase=proj.get("phase"), settings=proj.get("settings"))
    nodes = [n for n in doc.get("nodes", []) if isinstance(n, dict) and norm_type(n.get("type")) in NODE_TYPES and n.get("id")]
    edges = [e for e in doc.get("edges", []) if isinstance(e, dict)]
    lst = lambda k: [x for x in (doc.get(k) or []) if isinstance(x, dict)]
    if isinstance(doc.get("systems"), dict):
        import_systems(conn, doc["systems"])
    copy_graph(conn, nodes, edges, pid, sources=lst("sources"), recipients=lst("delivery_recipients"),
               runs=lst("check_runs"), links=lst("node_links"), run_rows=lst("check_run_rows"),
               settings=proj.get("settings"), pending_feeds=pending_feeds)
    return pid


def h_import(conn, g, q, b):
    if not isinstance(b, dict):
        raise ApiError(400, "Expected a JSON object")
    if b.get("format") == "flowkb-backup":
        pending, id_map, ids = [], {}, []
        for d in b.get("projects", []):
            ids.append(import_one(conn, d, pending_feeds=pending))
            old = ((d or {}).get("project") or {}).get("id") if isinstance(d, dict) else None
            if old is not None:
                id_map[old] = ids[-1]
        relink_feeds(conn, pending, id_map)     # process-to-process lineage between the restored processes
        return 201, {"imported_project_ids": ids}
    name = (b.get("project") or {}).get("name") or "Imported process"
    existing = conn.execute("SELECT 1 FROM projects WHERE name = ?", (name,)).fetchone()
    pid = import_one(conn, b, (name + " (imported)") if existing else None)
    return 201, {"imported_project_ids": [pid], "project": h_get_project(conn, (str(pid),), q, None)}


def h_search(conn, g, q, b):
    ntype = norm_type((q.get("type") or [""])[0])
    text = (q.get("q") or [""])[0].strip()
    client = (q.get("client") or [""])[0].strip()
    field = (q.get("field") or [""])[0].strip()
    value = (q.get("value") or [""])[0].strip()
    sql = ("SELECT n.*, p.client AS client, p.name AS project_name FROM nodes n "
           "JOIN projects p ON p.id = n.project_id WHERE 1=1")
    args = []
    if ntype:
        if ntype not in NODE_TYPES:
            raise ApiError(400, "Unknown type")
        sql += " AND n.type = ?"
        args.append(ntype)
    if client:
        sql += " AND p.client = ?"
        args.append(client)
    if text:
        sql += " AND (n.title LIKE ? OR n.data LIKE ? OR p.name LIKE ? OR p.client LIKE ?)"
        args += ["%" + text + "%"] * 4
    if field and value:
        if field not in KEY_COLUMNS:
            raise ApiError(400, "field must be one of: " + ", ".join(KEY_COLUMNS))
        sql += " AND n.%s LIKE ?" % field
        args.append("%" + value + "%")
    sql += " ORDER BY lower(p.client), lower(p.name), n.type, lower(n.title) LIMIT 2000"
    out = []
    for r in conn.execute(sql, args):
        d = node_dict(r)
        d["client"] = r["client"]
        d["project_name"] = r["project_name"]
        out.append(d)
    return out


def h_sql(conn, g, q, b):
    sql = ((b or {}).get("sql") or "").strip().rstrip(";").strip()
    if not sql:
        raise ApiError(400, "Enter a SQL query")
    if not re.match(r"(?is)^\s*(select|with|pragma\s+table_info|explain)\b", sql):
        raise ApiError(400, "Only read-only queries (SELECT / WITH) are allowed here")
    uri = pathlib.Path(DB_PATH).resolve().as_uri() + "?mode=ro"
    ro = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        ro.execute("PRAGMA query_only = ON")
        try:
            cur = ro.execute(sql)
        except (sqlite3.Error, sqlite3.Warning) as e:
            raise ApiError(400, "SQL error: %s" % e)
        cols = [c[0] for c in (cur.description or [])]
        rows = cur.fetchmany(5001)
        truncated = len(rows) > 5000
        return {"columns": cols, "rows": [list(r) for r in rows[:5000]], "truncated": truncated}
    finally:
        ro.close()


# --------------------------------------------------------------------------
# Runs (check_runs) and verification progress
# --------------------------------------------------------------------------
_PERIOD = re.compile(r"^(\d{4})(0[1-9]|1[0-2])$")


def required_periods(node):
    data = node.get("data") if isinstance(node, dict) else loads(node["data"], {})
    try:
        n = int(str((data or {}).get("required_periods") or "").strip())
        return n if n >= 1 else DEFAULT_REQUIRED_PERIODS
    except ValueError:
        return DEFAULT_REQUIRED_PERIODS


def run_progress(conn, nid, node=None):
    """Pass-rate summary of a check / verification: current (non-superseded) runs, failing periods, the last
    result, and a trend over the last 6 periods."""
    node = node if node is not None else node_dict(get_node_row(conn, nid))
    rows = conn.execute("SELECT id, period, run_no, matched, superseded, run_at, rows_compared, rows_mismatched, "
                        "missing_left, missing_right FROM check_runs WHERE node_id=? ORDER BY period, run_no",
                        (nid,)).fetchall()
    cur = [r for r in rows if not r["superseded"]]
    periods = sorted({r["period"] for r in cur})
    failing = sorted({r["period"] for r in cur if not r["matched"]})
    matched = sum(r["matched"] for r in cur)
    req = required_periods(node)
    last = cur[-1] if cur else None
    history = [{"period": r["period"], "matched": bool(r["matched"]), "run_id": r["id"], "run_no": r["run_no"]}
               for r in cur[-6:]]
    trend = None
    if len(history) >= 2:
        a, z = history[-2]["matched"], history[-1]["matched"]
        trend = "stable_pass" if a and z else "stable_fail" if not a and not z else "improving" if z else "worsening"
    elif history:
        trend = "pass" if history[-1]["matched"] else "fail"
    return {"kind": node.get("type"), "runs": len(cur), "matched_runs": matched, "periods_run": len(periods),
            "periods": periods, "failing_periods": failing, "required_periods": req,
            "match_rate": round(100.0 * matched / len(cur), 1) if cur else None,
            "pass_rate": round(100.0 * matched / len(cur), 1) if cur else None,
            "ready_for_signoff": bool(periods) and not failing and len(periods) >= req,
            "last_period": periods[-1] if periods else None,
            "last_result": (None if not last else "pass" if last["matched"] else "fail"),
            "last_run_id": last["id"] if last else None,
            "last_failures": (None if not last else (last["rows_mismatched"] or 0) + (last["missing_left"] or 0)
                              + (last["missing_right"] or 0)),
            "history": history, "trend": trend,
            "last_run_at": max(r["run_at"] for r in rows) if rows else None}


def run_dict(row):
    d = row_dict(row)
    d["matched"] = bool(d.get("matched"))
    d["superseded"] = bool(d.get("superseded"))
    d["truncated"] = bool(d.get("rows_dropped"))
    d["keys_hashed"] = bool(d.get("keys_hashed"))
    d["masked_fields"] = [x for x in (d.get("masked") or "").split(",") if x]
    d["failures"] = (d.get("rows_mismatched") or 0) + (d.get("missing_left") or 0) + (d.get("missing_right") or 0)
    return d


def h_list_runs(conn, g, q, b):
    row = get_node_row(conn, g[0])
    runs = [run_dict(r) for r in conn.execute(
        "SELECT * FROM check_runs WHERE node_id=? ORDER BY period, run_no", (row["id"],))]
    return {"node_id": row["id"], "runs": runs, "progress": run_progress(conn, row["id"], node_dict(row))}


def _float_or_none(v, label):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ApiError(400, "%s must be a number" % label)


def _num_or_none(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        t = str(v).strip().replace(",", "")
        return float(t) if t and re.match(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$", t) else None
    except ValueError:
        return None


def _cell(v):
    if v is None:
        return None
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:4000]
    return str(v)[:4000]


def _fmt_num(v):
    return ("%.6f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def compare_rows(raw, tol, hide_numbers=False):
    """Turn [{key, left, right, status?, reason?, diff?}] into stored rows and counts. A missing or null side is
    'missing_left' / 'missing_right'; numbers match within the tolerance; other values must be equal."""
    if not isinstance(raw, list):
        raise ApiError(400, "rows must be a list of {key, left, right} objects")
    if len(raw) > MAX_RUN_ROWS:
        raise ApiError(400, "Too many rows (%d); the limit is %d per run" % (len(raw), MAX_RUN_ROWS))
    out, counts = [], {k: 0 for k in ROW_STATUSES}
    for i, r in enumerate(raw):
        if not isinstance(r, dict):
            raise ApiError(400, "rows[%d] must be an object" % i)
        key = r.get("key", r.get("row_key"))
        if key in (None, ""):
            raise ApiError(400, "rows[%d] needs a key" % i)
        lv = r.get("left", r.get("left_value"))
        rv = r.get("right", r.get("right_value"))
        ln, rn = _num_or_none(lv), _num_or_none(rv)
        diff = _num_or_none(r.get("diff"))
        if diff is None and ln is not None and rn is not None:
            diff = round(ln - rn, 10)
        st = r.get("status")
        if st not in (None, ""):
            st = ROW_STATUS_ALIASES.get(str(st).strip().lower(), str(st).strip().lower())
            if st not in ROW_STATUSES:
                raise ApiError(400, "rows[%d].status must be one of: %s" % (i, ", ".join(ROW_STATUSES)))
        elif lv is None:
            st = "missing_left"
        elif rv is None:
            st = "missing_right"
        elif ln is not None and rn is not None:
            st = "match" if abs(ln - rn) <= tol + 1e-9 else "mismatch"
        else:
            st = "match" if str(lv).strip() == str(rv).strip() else "mismatch"
        reason = r.get("reason")
        reason = str(reason).strip()[:2000] if reason not in (None, "") else None
        if reason is None and st != "match":
            if st == "missing_left":
                reason = "Key not found on the left side"
            elif st == "missing_right":
                reason = "Key not found on the right side"
            elif diff is not None and hide_numbers:
                reason = "Difference exceeds tolerance"      # the difference itself is masked for this project
            elif diff is not None:
                reason = "Difference %s exceeds tolerance %s" % (_fmt_num(diff), _fmt_num(float(tol)))
            else:
                reason = "Values differ"
        counts[st] += 1
        out.append((i + 1, str(key)[:500], _cell(lv), _cell(rv), diff, st, reason))
    return out, counts


def run_side_defaults(conn, row):
    "Default left / right sides of a run: check = compares vs against; verification = new vs old."
    t = row["type"]
    if t == "check":
        return {"left_node_id": row["compares_node_id"], "right_node_id": row["against_node_id"],
                "right_label": None if row["against_node_id"] else row["against_ref"]}
    if t == "verification" and row["verifies_node_id"]:
        tr = conn.execute("SELECT type, replaces_node_id FROM nodes WHERE id=?", (row["verifies_node_id"],)).fetchone()
        if tr and tr["type"] == "input" and tr["replaces_node_id"]:
            return {"left_node_id": row["verifies_node_id"], "right_node_id": tr["replaces_node_id"]}
        return {"left_node_id": row["verifies_node_id"], "right_node_id": None, "right_label": "Old (manual) output"}
    return {}


def h_add_run(conn, g, q, b):
    """Record one run for a period (YYYYMM). A later run of the same period supersedes the earlier one.
    Optional row-level results (`rows`), the two sides compared (node, file/query used, sheet, hash, modified)
    and a message. matched comes from the body, else from totals (old/new) and rows."""
    row = get_node_row(conn, g[0])
    b = b or {}
    if row["type"] not in ("check", "verification"):
        raise ApiError(400, "Runs can only be recorded on check or verification nodes (this is %s)" % row["type"])
    if row["type"] == "verification" and row["status"] != "active":
        raise ApiError(409, "This verification is %s; reopen it to record more runs" % row["status"])
    period = str(b.get("period") or "").strip()
    if not _PERIOD.match(period):
        raise ApiError(400, "period must be YYYYMM, e.g. 202610")
    old, new = _float_or_none(b.get("old_value"), "old_value"), _float_or_none(b.get("new_value"), "new_value")
    tol = _float_or_none(b.get("tolerance"), "tolerance")
    tol = tol if tol is not None else (row["tolerance"] if row["tolerance"] is not None else DEFAULT_TOLERANCE)
    rows, counts = ([], None)
    st = norm_settings(loads(get_project_row(conn, row["project_id"])["settings"], {}))
    if b.get("rows") is not None:
        rows, counts = compare_rows(b.get("rows"), tol, hide_numbers="diff" in st["mask_fields"])
    summary = {}
    if counts is not None:
        summary = {"rows_compared": len(rows), "rows_matched": counts["match"], "rows_mismatched": counts["mismatch"],
                   "missing_left": counts["missing_left"], "missing_right": counts["missing_right"]}
    # Server-side cap: counts above cover EVERY row sent; only the stored detail rows are limited. Failures are
    # kept first (they are what people diagnose), then matches, and the kept rows stay in their original order.
    dropped = 0
    cap = max_run_rows()
    if len(rows) > cap:
        fails_idx = [i for i, r in enumerate(rows) if r[5] != "match"]
        oks_idx = [i for i, r in enumerate(rows) if r[5] == "match"]
        keep = sorted((fails_idx + oks_idx)[:cap])
        dropped = len(rows) - len(keep)
        rows = [rows[i] for i in keep]
    # Masking happens here, before anything is written: unmasked values are never stored for a masked project.
    if rows and masking_on(st):
        rows = [mask_row_tuple(r, st) for r in rows]
    for k in ("rows_compared", "rows_matched", "rows_mismatched", "missing_left", "missing_right"):
        if b.get(k) not in (None, ""):
            try:
                summary[k] = int(b[k])
            except (TypeError, ValueError):
                raise ApiError(400, "%s must be a whole number" % k)
            if summary[k] < 0:
                raise ApiError(400, "%s cannot be negative" % k)
    if b.get("rows_compared") not in (None, "") and b.get("rows_matched") in (None, ""):
        summary["rows_matched"] = max(0, summary["rows_compared"] - sum(summary.get(k, 0) for k in
                                                                        ("rows_mismatched", "missing_left", "missing_right")))
    fails = sum(summary.get(k) or 0 for k in ("rows_mismatched", "missing_left", "missing_right"))
    if b.get("matched") is not None:
        matched = 1 if b.get("matched") in (True, 1, "1", "true", "yes", "Y") else 0
    else:
        parts = []
        if old is not None and new is not None:
            parts.append(abs(old - new) <= tol + 1e-9)
        if summary:
            parts.append(fails == 0)
        if not parts:
            raise ApiError(400, "Give matched (true/false), both old_value and new_value, or row results (rows)")
        matched = 1 if all(parts) else 0
    # the two sides compared
    side = dict(run_side_defaults(conn, row))
    for sd in ("left", "right"):
        obj = b.get(sd) if isinstance(b.get(sd), dict) else {}
        for f in RUN_SIDE_FIELDS:
            k = "%s_%s" % (sd, f)
            v = b.get(k)
            if v in (None, ""):
                v = obj.get(f)
            if f == "ref" and v in (None, ""):
                v = obj.get("url") or obj.get("path") or obj.get("query") or obj.get("file")
            if v not in (None, ""):
                side[k] = str(v).strip()
        nid = side.get("%s_node_id" % sd)
        if nid:
            check_node_ref(conn, row["project_id"], nid, label="%s_node_id" % sd)
    for k in ("left_ref", "right_ref", "left_label", "right_label", "left_sheet", "right_sheet"):
        v = side.get(k)
        if isinstance(v, str) and v:
            is_query = bool(re.match(r"(?is)^\s*(select|with)\b", v))
            reject_credentials([v], "File / query used (%s)" % k, strict=is_query or k.endswith("label"))
    message = _opt_str(b.get("message") or b.get("error"))
    reject_credentials([message, b.get("summary")], "Run message", strict=True)
    actor = actor_of(q, b)
    prev = conn.execute("SELECT MAX(run_no) FROM check_runs WHERE node_id=? AND period=?", (row["id"], period)).fetchone()[0]
    conn.execute("UPDATE check_runs SET superseded=1 WHERE node_id=? AND period=? AND superseded=0", (row["id"], period))
    cols = {"project_id": row["project_id"], "node_id": row["id"], "period": period, "run_no": (prev or 0) + 1,
            "old_value": old, "new_value": new, "matched": matched,
            "summary": _opt_str(b.get("summary") or b.get("note")), "run_at": now(),
            "run_by": _opt_str(b.get("run_by")) or actor, "tolerance_used": tol, "message": message,
            "key_label": _opt_str(b.get("key_label")), "value_label": _opt_str(b.get("value_label"))}
    cols.update(summary)
    cols["rows_dropped"] = dropped or None
    cols["masked"] = mask_descriptor(st) if (rows or dropped) and masking_on(st) else None
    if b.get("keys_hashed") in (True, 1, "1", "true", "yes", "Y"):
        cols["keys_hashed"] = 1
        cols["key_hash_alg"] = (_opt_str(b.get("key_hash_alg")) or "")[:60] or None
    cols.update({k: v for k, v in side.items() if v not in (None, "")})
    cur = conn.execute("INSERT INTO check_runs(%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" for _ in cols)),
                       list(cols.values()))
    rid = cur.lastrowid
    if rows:
        conn.executemany("INSERT INTO check_run_rows(run_id, seq, row_key, left_value, right_value, diff, status, reason) "
                         "VALUES (?,?,?,?,?,?,?,?)", [(rid,) + r for r in rows])
    log_event(conn, row["project_id"], "run_recorded", actor, node_id=row["id"],
              detail={"run_id": rid, "period": period, "run_no": (prev or 0) + 1, "matched": bool(matched),
                      "old_value": old, "new_value": new, "rows": summary or None, "message": message,
                      "rows_stored": len(rows), "rows_dropped": dropped or None, "masked": cols["masked"],
                      "keys_hashed": bool(cols.get("keys_hashed")) or None})
    touch_project(conn, row["project_id"])
    run = run_dict(conn.execute("SELECT * FROM check_runs WHERE id=?", (rid,)).fetchone())
    return 201, {"run": run, "progress": run_progress(conn, row["id"], node_dict(row))}


def get_run_row(conn, rid):
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        raise ApiError(404, "Run %s not found" % rid)
    r = conn.execute("SELECT * FROM check_runs WHERE id=?", (rid,)).fetchone()
    if not r:
        raise ApiError(404, "Run %s not found" % rid)
    return r


SIDE_NODE_KEYS = ("platform", "server", "database", "table_name", "sql", "file_path", "sheet", "source_system", "format")


def _side(conn, run, sd):
    nid = run["%s_node_id" % sd]
    n = conn.execute("SELECT * FROM nodes WHERE id=?", (nid,)).fetchone() if nid else None
    out = {k: run["%s_%s" % (sd, k)] for k in RUN_SIDE_FIELDS}
    out["node_missing"] = bool(nid and not n)
    out["node"], out["links"] = None, []
    ref = out.get("ref") or ""
    out["ref_href"] = ref if _HTTP.match(ref) else None
    out["ref_is_query"] = bool(re.match(r"(?is)^\s*(select|with)\b", ref))
    if n:
        d = loads(n["data"], {})
        out["node"] = {"id": n["id"], "type": n["type"], "title": n["title"], "status": n["status"],
                       "details": {k: d[k] for k in SIDE_NODE_KEYS if d.get(k)}}
        out["label"] = out["label"] or n["title"]
        out["links"] = [link_dict(x) for x in conn.execute(
            "SELECT * FROM node_links WHERE node_id=? AND (period IS NULL OR period=?) ORDER BY kind, id",
            (n["id"], run["period"]))]
    return out


def h_get_run(conn, g, q, b):
    r = get_run_row(conn, g[0])
    d = run_dict(r)
    node = conn.execute("SELECT id, type, title, status FROM nodes WHERE id=?", (r["node_id"],)).fetchone()
    d["node"] = row_dict(node)
    d["left"], d["right"] = _side(conn, r, "left"), _side(conn, r, "right")
    d["row_counts"] = {st: c for st, c in conn.execute(
        "SELECT status, COUNT(*) FROM check_run_rows WHERE run_id=? GROUP BY status", (r["id"],))}
    d["rows_stored"] = sum(d["row_counts"].values())
    return d


def _rows_query(q, rid):
    st = ((q.get("status") or ["all"])[0] or "all").strip().lower()
    st = {"failures": "fail", "failed": "fail", "failing": "fail"}.get(st, ROW_STATUS_ALIASES.get(st, st))
    where, args = ["run_id=?"], [rid]
    if st == "fail":
        where.append("status <> 'match'")
    elif st in ROW_STATUSES:
        where.append("status = ?")
        args.append(st)
    elif st != "all":
        raise ApiError(400, "status must be all, failures, or one of: " + ", ".join(ROW_STATUSES))
    text = ((q.get("q") or [""])[0] or "").strip()
    if text:
        where.append("(row_key LIKE ? OR reason LIKE ?)")
        args += ["%" + text + "%"] * 2
    return " AND ".join(where), args, st


def h_run_rows(conn, g, q, b):
    "Row-level results of a run, filtered (status=all|failures|match|mismatch|missing_left|missing_right, q=key) and paged."
    r = get_run_row(conn, g[0])
    where, args, st = _rows_query(q, r["id"])
    try:
        limit = max(1, min(1000, int((q.get("limit") or ["100"])[0])))
        offset = max(0, int((q.get("offset") or ["0"])[0]))
    except ValueError:
        raise ApiError(400, "limit and offset must be whole numbers")
    total = conn.execute("SELECT COUNT(*) FROM check_run_rows WHERE " + where, args).fetchone()[0]
    rows = [row_dict(x) for x in conn.execute(
        "SELECT seq, row_key, left_value, right_value, diff, status, reason FROM check_run_rows WHERE %s "
        "ORDER BY seq LIMIT ? OFFSET ?" % where, args + [limit, offset])]
    return {"run_id": r["id"], "status": st, "total": total, "offset": offset, "limit": limit, "rows": rows}


def h_run_rows_csv(conn, g, q, b):
    r = get_run_row(conn, g[0])
    where, args, st = _rows_query(q, r["id"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["key", "left_value", "right_value", "difference", "status", "reason"])
    for x in conn.execute("SELECT row_key, left_value, right_value, diff, status, reason FROM check_run_rows WHERE %s "
                          "ORDER BY seq" % where, args):
        w.writerow(list(x))
    node = conn.execute("SELECT title FROM nodes WHERE id=?", (r["node_id"],)).fetchone()
    name = "%s_%s_run%d_%s.csv" % (slug(node["title"] if node else "run") or "run", r["period"], r["run_no"], st)
    return Raw(buf.getvalue(), "text/csv; charset=utf-8", name)


def h_delete_run(conn, g, q, b):
    r = get_run_row(conn, g[0])
    node = get_node_row(conn, r["node_id"])
    if node["type"] == "verification" and node["status"] != "active":
        raise ApiError(409, "This verification is %s; reopen it before deleting runs" % node["status"])
    conn.execute("DELETE FROM check_runs WHERE id=?", (r["id"],))
    if not r["superseded"]:   # bring back the previous run of that period, if any
        prev = conn.execute("SELECT id FROM check_runs WHERE node_id=? AND period=? ORDER BY run_no DESC LIMIT 1",
                            (r["node_id"], r["period"])).fetchone()
        if prev:
            conn.execute("UPDATE check_runs SET superseded=0 WHERE id=?", (prev["id"],))
    log_event(conn, r["project_id"], "run_deleted", actor_of(q, b), node_id=r["node_id"],
              detail={"run_id": r["id"], "period": r["period"], "run_no": r["run_no"]})
    touch_project(conn, r["project_id"])
    return {"deleted": r["id"], "progress": run_progress(conn, node["id"], node_dict(node))}


# --------------------------------------------------------------------------
# Source kind transitions (shared by sign-off, reopen, eliminate and PATCH)
# --------------------------------------------------------------------------
def _source_kind_side_effects(conn, srow, new_kind, actor):
    """Apply what a source_kind change implies for hours and input nodes. Returns ids of nodes changed."""
    old_kind, sid, ts = srow["source_kind"], srow["id"], now()
    changed = []
    if new_kind == old_kind:
        return changed
    manual, base = srow["manual_hours_month"] or 0, srow["baseline_hours_month"]
    if new_kind in ("db_connection", "eliminated"):
        conn.execute("UPDATE sources SET baseline_hours_month=?, manual_hours_month=0, replaced_at=COALESCE(replaced_at, ?) "
                     "WHERE id=?", (base if base is not None else manual, ts if new_kind == "db_connection" else None, sid))
        if new_kind == "db_connection":
            # the Excel input(s) the DB input replaced are retired (hidden in Production)
            targets = [r[0] for r in conn.execute(
                "SELECT e.id FROM nodes d JOIN nodes e ON e.id = d.replaces_node_id WHERE d.source_id=? "
                "AND e.status='active'", (sid,))]
        else:
            targets = [r[0] for r in conn.execute(
                "SELECT id FROM nodes WHERE source_id=? AND type='input' AND status='active'", (sid,))]
        for nid in targets:
            conn.execute("UPDATE nodes SET status='superseded', phase_to=COALESCE(phase_to, 'production'), updated_at=? "
                         "WHERE id=?", (ts, nid))
            changed.append(nid)
    elif old_kind in ("db_connection", "eliminated"):
        # back on Excel: restore the hours and bring the original input(s) back
        conn.execute("UPDATE sources SET manual_hours_month=CASE WHEN manual_hours_month=0 THEN COALESCE(baseline_hours_month, 0) "
                     "ELSE manual_hours_month END, replaced_at=NULL WHERE id=?", (sid,))
        for (nid,) in conn.execute("SELECT id FROM nodes WHERE source_id=? AND type='input' AND status='superseded' "
                                   "AND replaces_node_id IS NULL", (sid,)).fetchall():
            conn.execute("UPDATE nodes SET status='active', phase_to=NULL, updated_at=? WHERE id=?", (ts, nid))
            changed.append(nid)
    conn.execute("UPDATE sources SET source_kind=?, updated_at=? WHERE id=?", (new_kind, ts, sid))
    if new_kind == "db_connection" and srow["maturity"] != "green":      # a verified database feed is the green stage
        set_maturity(conn, get_source_row(conn, sid), {"maturity": "green"}, actor, note="Source is now a DB connection")
    log_event(conn, srow["project_id"], "source_kind_changed", actor, source_id=sid,
              detail={"name": srow["name"], "from": old_kind, "to": new_kind, "nodes_changed": changed})
    return changed


# --------------------------------------------------------------------------
# Verification lifecycle: active -> signed_off -> archived (-> reopen -> active)
# --------------------------------------------------------------------------
def _verification_row(conn, nid, action):
    row = get_node_row(conn, nid)
    if row["type"] != "verification":
        raise ApiError(409, "Only verification nodes can be %s. Checks, human validation and delivery are permanent "
                            "parts of the process (this node is %s)." % (action, row["type"]))
    return row


def _replaced_source_for(conn, vrow):
    "If this verification proves a DB input that replaces an Excel input, return (source row, DB node id)."
    if vrow["verifies_target"] != "input" or not vrow["verifies_node_id"]:
        return None, None
    t = conn.execute("SELECT * FROM nodes WHERE id=?", (vrow["verifies_node_id"],)).fetchone()
    if not t or not t["source_id"]:
        return None, None
    s = conn.execute("SELECT * FROM sources WHERE id=?", (t["source_id"],)).fetchone()
    db_node = t["id"] if t["replaces_node_id"] else (s["replaced_by_node_id"] if s else None)
    return (s, db_node) if s and db_node else (None, None)


def h_signoff(conn, g, q, b):
    row = _verification_row(conn, g[0], "signed off")
    b = b or {}
    if row["status"] != "active":
        raise ApiError(409, "This verification is already %s" % row["status"])
    if not row["verifies_node_id"]:
        raise ApiError(409, "Set verifies_node_id (the input or output this verification proves) before sign-off")
    prog = run_progress(conn, row["id"], node_dict(row))
    if prog["failing_periods"]:
        raise ApiError(409, "Cannot sign off: periods %s do not match. Record a passing rerun first."
                       % ", ".join(prog["failing_periods"]))
    if prog["periods_run"] < prog["required_periods"]:
        raise ApiError(409, "Cannot sign off: %d of %d required periods have run"
                       % (prog["periods_run"], prog["required_periods"]))
    actor = actor_of(q, b)
    who = _opt_str(b.get("signed_off_by")) or (actor if actor != "user" else None)
    if not who:
        raise ApiError(400, "signed_off_by is required")
    by_node = check_node_ref(conn, row["project_id"], b.get("signed_off_by_node_id"), ("human_validation",),
                             "signed_off_by_node_id")
    ts = now()
    conn.execute("UPDATE nodes SET status='signed_off', signed_off_by=?, signed_off_by_node_id=?, signed_off_at=?, "
                 "updated_at=? WHERE id=?", (who, by_node, ts, ts, row["id"]))
    log_event(conn, row["project_id"], "signed_off", actor, node_id=row["id"],
              detail={"title": row["title"], "signed_off_by": who, "periods": prog["periods"],
                      "match_rate": prog["match_rate"], "note": _opt_str(b.get("note"))})
    src, superseded = None, []
    s, db_node = _replaced_source_for(conn, row)
    if s is not None and s["source_kind"] in OPEN_SOURCE_KINDS:
        if s["replaced_by_node_id"] != db_node:
            conn.execute("UPDATE sources SET replaced_by_node_id=? WHERE id=?", (db_node, s["id"]))
        superseded = _source_kind_side_effects(conn, get_source_row(conn, s["id"]), "db_connection", actor)
        src = row_dict(get_source_row(conn, s["id"]))
    touch_project(conn, row["project_id"])
    return {"node": node_dict(get_node_row(conn, row["id"])), "progress": prog, "source": src,
            "superseded_node_ids": superseded}


def h_archive(conn, g, q, b):
    row = _verification_row(conn, g[0], "archived")
    b = b or {}
    if row["status"] != "signed_off":
        raise ApiError(409, "Only a signed-off verification can be archived (this one is %s)" % row["status"])
    ts = now()
    conn.execute("UPDATE nodes SET status='archived', archived_at=?, phase_to=COALESCE(phase_to, 'production'), "
                 "updated_at=? WHERE id=?", (ts, ts, row["id"]))
    log_event(conn, row["project_id"], "archived", actor_of(q, b), node_id=row["id"], detail={"title": row["title"]})
    touch_project(conn, row["project_id"])
    return {"node": node_dict(get_node_row(conn, row["id"]))}


def h_reopen(conn, g, q, b):
    row = _verification_row(conn, g[0], "reopened")
    b = b or {}
    if row["status"] == "active":
        raise ApiError(409, "This verification is already active")
    actor = actor_of(q, b)
    conn.execute("UPDATE nodes SET status='active', signed_off_by=NULL, signed_off_by_node_id=NULL, signed_off_at=NULL, "
                 "archived_at=NULL, phase_to=NULL, updated_at=? WHERE id=?", (now(), row["id"]))
    log_event(conn, row["project_id"], "reopened", actor, node_id=row["id"],
              detail={"title": row["title"], "was": row["status"], "signed_off_by": row["signed_off_by"],
                      "reason": _opt_str(b.get("reason"))})
    restored = []
    s, db_node = _replaced_source_for(conn, row)
    if s is not None and s["source_kind"] == "db_connection" and s["replaced_by_node_id"] == db_node:
        restored = _source_kind_side_effects(conn, s, "pending", actor)
    touch_project(conn, row["project_id"])
    return {"node": node_dict(get_node_row(conn, row["id"])), "restored_node_ids": restored}


# --------------------------------------------------------------------------
# Sources API
# --------------------------------------------------------------------------
def _next_input_position(conn, pid):
    r = conn.execute("SELECT MIN(x), MAX(y) FROM nodes WHERE project_id=? AND type='input'", (pid,)).fetchone()
    return (r[0] if r[0] is not None else 40), ((r[1] + 110) if r[1] is not None else 40)


def h_list_sources(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    return compute_migration(conn, pid)["sources"]


def h_get_source(conn, g, q, b):
    s = get_source_row(conn, g[0])
    for r in compute_migration(conn, s["project_id"])["sources"]:
        if r["id"] == s["id"]:
            return r
    return row_dict(s)


def h_create_source(conn, g, q, b):
    """Create a source. By default an input node is created for it too (create_node=false to skip, or
    node_id to link an existing input node)."""
    pid = int(g[0])
    get_project_row(conn, pid)
    b = b or {}
    f = clean_source(conn, pid, b)
    if not f.get("name"):
        raise ApiError(400, "name is required")
    actor = actor_of(q, b)
    sid = insert_source(conn, pid, f, lenient=False, actor=actor)
    sysnames = b.get("systems") if b.get("systems") not in (None, "") else b.get("system")
    if sysnames not in (None, ""):
        link_source_systems(conn, sid, sysnames if isinstance(sysnames, list) else [sysnames], actor=actor, mode="add")
        log_event(conn, pid, "source_systems_changed", actor, source_id=sid,
                  detail={"name": f["name"], "systems": [r["name"] for r in conn.execute(
                      "SELECT s.name FROM source_origins o JOIN systems s ON s.id=o.system_id WHERE o.source_id=?", (sid,))]})
    feeds = _feeds_arg(b)
    if feeds is not None:          # schema 7: the input is fed by another process
        if set_source_feeds(conn, get_source_row(conn, sid), feeds, actor):
            _feeds_event(conn, get_source_row(conn, sid), actor)
    node_id = None
    if b.get("node_id"):
        node_id = check_node_ref(conn, pid, b["node_id"], ("input",), "node_id")
        old = conn.execute("SELECT source_id FROM nodes WHERE id=?", (node_id,)).fetchone()["source_id"]
        conn.execute("UPDATE nodes SET source_id=?, updated_at=? WHERE id=?", (sid, now(), node_id))
        _drop_orphan_source(conn, old)
    elif b.get("create_node", True):
        x, y = _next_input_position(conn, pid)
        data = {"owner": f.get("provided_by"), "source_system": f.get("upstream_system"),
                "format": "DB connection" if f.get("source_kind") == "db_connection" else "xlsx"}
        data.update(clean_data(b.get("data") or {}))
        node_id = insert_node(conn, pid, "input", f["name"], b.get("x", x), b.get("y", y),
                              {k: v for k, v in data.items() if v}, fields={"source_id": sid}, auto_source=False)
    log_event(conn, pid, "source_created", actor, node_id=node_id, source_id=sid,
              detail={"name": f["name"], "source_kind": f.get("source_kind")})
    touch_project(conn, pid)
    return 201, dict(h_get_source(conn, (str(sid),), q, None), node_id=node_id)


def h_update_source(conn, g, q, b):
    s = get_source_row(conn, g[0])
    b = b or {}
    f = clean_source(conn, s["project_id"], b, partial=True)
    actor = actor_of(q, b)
    new_kind = f.pop("source_kind", s["source_kind"])
    if new_kind == "eliminated" and not (f.get("eliminated_reason") or s["eliminated_reason"]):
        raise ApiError(400, "eliminated_reason is required when a source is eliminated")
    mat = {k: f.pop(k) for k in list(f) if k in MATURITY_COLS}      # stage changes keep a history row
    if mat:
        if "db_target" in f:
            mat["db_target"] = f["db_target"]
        set_maturity(conn, s, mat, actor, note=b.get("maturity_note"))
        s = get_source_row(conn, s["id"])
    changed = {k: v for k, v in f.items() if s[k] != v}
    if changed:
        conn.execute("UPDATE sources SET %s, updated_at=? WHERE id=?" % ", ".join("%s=?" % k for k in changed),
                     list(changed.values()) + [now(), s["id"]])
        if "name" in changed:   # keep input titles in step when they matched the old name
            conn.execute("UPDATE nodes SET title=?, updated_at=? WHERE source_id=? AND title=?",
                         (changed["name"], now(), s["id"], s["name"]))
        log_event(conn, s["project_id"], "source_updated", actor, source_id=s["id"],
                  detail={"name": s["name"], "changed": changed})
    sysnames = b.get("systems") if "systems" in b else (b.get("system") if "system" in b else None)
    if "systems" in b or "system" in b:
        lst = sysnames if isinstance(sysnames, list) else ([] if sysnames in (None, "") else [sysnames])
        before = [r[0] for r in conn.execute("SELECT system_id FROM source_origins WHERE source_id=? ORDER BY system_id", (s["id"],))]
        link_source_systems(conn, s["id"], lst, actor=actor, mode="replace")
        after = [r[0] for r in conn.execute("SELECT system_id FROM source_origins WHERE source_id=? ORDER BY system_id", (s["id"],))]
        if before != after:
            log_event(conn, s["project_id"], "source_systems_changed", actor, source_id=s["id"],
                      detail={"name": s["name"], "systems": [r["name"] for r in conn.execute(
                          "SELECT s.name FROM source_origins o JOIN systems s ON s.id=o.system_id WHERE o.source_id=?", (s["id"],))]})
    feeds = _feeds_arg(b)
    if feeds is not None:          # schema 7: replaces the upstream processes ([] or null clears them)
        if set_source_feeds(conn, s, feeds, actor):
            _feeds_event(conn, s, actor)
    nodes_changed = _source_kind_side_effects(conn, get_source_row(conn, s["id"]), new_kind, actor)
    touch_project(conn, s["project_id"])
    return dict(h_get_source(conn, (str(s["id"]),), q, None), nodes_changed=nodes_changed)


def _feeds_arg(b):
    """The upstream-process part of a create / update source body, or None when it is not mentioned. fed_by: a list (see
    _feed_items); from_process_id / from_node_id: shorthand for one upstream (null / "" for both clears)."""
    if "fed_by" in b:
        return b["fed_by"] or []
    if "from_process_id" in b or "from_node_id" in b:
        if b.get("from_process_id") in (None, "") and b.get("from_node_id") in (None, ""):
            return []
        return [{"process_id": b.get("from_process_id"), "node_id": b.get("from_node_id"), "note": b.get("feed_note")}]
    return None


def h_link_process_feed(conn, g, q, b):
    """Say that an input is fed by another process (schema 7): POST /api/process-feeds or /api/sources/{sid}/fed-by.
    Body: source_id or input_node_id (the downstream input), from_process_id (id or name) and / or from_node_id (an output or step of
    that process), note, mode add (default) | remove | replace. Returns the input's upstream processes and the process links."""
    b = b or {}
    actor = actor_of(q, b)
    sid = g[0] if g else b.get("source_id")
    if sid in (None, "") and b.get("input_node_id") not in (None, ""):
        r = conn.execute("SELECT type, source_id FROM nodes WHERE id = ?", (str(b["input_node_id"]),)).fetchone()
        if not r:
            raise ApiError(404, "Node %s not found" % b["input_node_id"])
        if r["type"] != "input" or not r["source_id"]:
            raise ApiError(400, "input_node_id must be an input node linked to a data source")
        sid = r["source_id"]
    if sid in (None, ""):
        raise ApiError(400, "source_id or input_node_id is required")
    s = get_source_row(conn, sid)
    mode = b.get("mode") or "add"
    if mode not in ("add", "remove", "replace"):
        raise ApiError(400, "mode must be add, remove or replace")
    proc = b.get("from_process_id")
    node = b.get("from_node_id") if b.get("from_node_id") not in (None, "") else b.get("output_node_id")
    before = [(f["process_id"], f["node_id"], f["note"]) for f in load_feeds(conn, "WHERE f.source_id = ?", (s["id"],))]
    fed = link_source_process(conn, s, proc, node, _opt_str(b.get("note")), actor, mode)
    if before != [(f["process_id"], f["node_id"], f["note"]) for f in fed]:
        _feeds_event(conn, s, actor)
        touch_project(conn, s["project_id"])
    return {"source_id": s["id"], "source_name": s["name"], "process_id": s["project_id"], "fed_by": fed,
            "process_links": [l for l in process_links(conn) if s["project_id"] in (l["from_process_id"], l["to_process_id"])]}


def h_delete_source(conn, g, q, b):
    s = get_source_row(conn, g[0])
    linked = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE source_id=?", (s["id"],))]
    conn.execute("DELETE FROM sources WHERE id=?", (s["id"],))
    prune_canonical(conn)
    log_event(conn, s["project_id"], "source_deleted", actor_of(q, b),
              detail={"id": s["id"], "name": s["name"], "unlinked_nodes": linked})
    return {"deleted": s["id"], "unlinked_node_ids": linked}


def free_spot(conn, pid, x, y, dy=140, w=250, h=135, tries=40):
    """First position from (x, y), stepping by dy, that does not overlap an existing node of the project."""
    pts = [(r[0], r[1]) for r in conn.execute("SELECT x, y FROM nodes WHERE project_id=?", (pid,))]
    for _ in range(tries):
        if not any(abs(px - x) < w and abs(py - y) < h for px, py in pts):
            return x, y
        y += dy
    return x, y


def _replace_lineage(conn, s, via, actor):
    """Replacing an Excel input with a feed from a warehouse keeps the lineage back to the original system: each system the
    input came from (SAP) gets a feed into the new system (BigQuery) if it has none yet, and the input is then supplied from the
    new system. No via_system: lineage is left exactly as it was."""
    if via in (None, ""):
        return None
    sysr = conn.execute("SELECT * FROM systems WHERE id = ?", (int(via),)).fetchone() if str(via).isdigit() else \
        conn.execute("SELECT * FROM systems WHERE name = ?", (str(via).strip(),)).fetchone()
    if not sysr:
        raise ApiError(400, "via_system %r is not a known system (see list_systems)" % (via,))
    G = load_system_graph(conn)
    ts, fed = now(), []
    for old in G["links"].get(s["id"], []):
        if old == sysr["id"]:
            continue
        if old in system_ancestors(G, [sysr["id"]]):
            fed.append(old)        # already upstream of the new system
        elif sysr["id"] in system_ancestors(G, [old]):
            continue              # the new system feeds the old one: not a downstream move
        else:
            conn.execute("INSERT OR IGNORE INTO system_edges(from_id, to_id, method, created_by, created_at) VALUES (?,?,?,?,?)",
                         (old, sysr["id"], "Replaced Excel extract", actor, ts))
            fed.append(old)
            G = load_system_graph(conn)
    for old in fed:
        conn.execute("DELETE FROM source_origins WHERE source_id = ? AND system_id = ?", (s["id"], old))
    conn.execute("INSERT OR IGNORE INTO source_origins(source_id, system_id, created_by, created_at) VALUES (?,?,?,?)",
                 (s["id"], sysr["id"], actor, ts))
    return {"via_system": sysr["name"], "now_upstream_of_it": [G["systems"][i]["name"] for i in fed]}


def h_replace_source(conn, g, q, b):
    """Add a DB-connection input that replaces this source's Excel input: copies the Excel input's outgoing
    edges, marks the source 'pending' and (by default) adds a verification node proving new = old."""
    s = get_source_row(conn, g[0])
    b = b or {}
    pid, actor = s["project_id"], actor_of(q, b)
    if s["source_kind"] in ("db_connection", "eliminated"):
        raise ApiError(409, "Source is already %s" % s["source_kind"])
    if s["replaced_by_node_id"]:
        raise ApiError(409, "Source already has a replacement input (%s)" % s["replaced_by_node_id"])
    excel = conn.execute("SELECT * FROM nodes WHERE source_id=? AND type='input' AND status='active' AND "
                         "replaces_node_id IS NULL ORDER BY created_at, rowid LIMIT 1", (s["id"],)).fetchone()
    if not excel:
        raise ApiError(409, "Source has no active input node to replace")
    db_target = _opt_str(b.get("db_target")) or s["db_target"]
    system = _opt_str(b.get("upstream_system")) or s["upstream_system"]
    title = _opt_str(b.get("title")) or ("%s (DB)" % (s["name"] or excel["title"] or "Source"))
    ed = loads(excel["data"], {})
    data = {"source_system": db_target or system, "format": "DB connection", "how_obtained": "Automated database connection",
            "owner": ed.get("owner"), "refresh": ed.get("refresh")}
    data.update(clean_data(b.get("data") or {}))
    dx, dy = free_spot(conn, pid, excel["x"], excel["y"] + 140, 140)
    db_id = insert_node(conn, pid, "input", title, b.get("x", dx), b.get("y", dy),
                        {k: v for k, v in data.items() if v},
                        fields={"source_id": s["id"], "replaces_node_id": excel["id"],
                                "phase_from": b.get("phase_from") if b.get("phase_from") in PHASES else "automation"},
                        auto_source=False)
    copied = []
    for e in conn.execute("SELECT * FROM edges WHERE source_id=?", (excel["id"],)).fetchall():
        try:
            copied.append(insert_edge(conn, pid, db_id, e["target_id"], e["label"]))
        except ApiError:
            pass
    conn.execute("UPDATE sources SET source_kind=CASE WHEN source_kind='manual_excel' THEN 'pending' ELSE source_kind END, "
                 "replaced_by_node_id=?, db_target=?, upstream_system=COALESCE(?, upstream_system), updated_at=? WHERE id=?",
                 (db_id, db_target, system, now(), s["id"]))
    lineage = _replace_lineage(conn, s, b.get("via_system_id") if b.get("via_system_id") not in (None, "") else b.get("via_system"), actor)
    log_event(conn, pid, "source_replacement_added", actor, node_id=db_id, source_id=s["id"],
              detail={"name": s["name"], "excel_node_id": excel["id"], "db_node_id": db_id, "db_target": db_target,
                      "copied_edges": len(copied), "lineage": lineage})
    ver = None
    if b.get("with_verification", True):
        vdata = {"required_periods": str(b.get("required_periods") or DEFAULT_REQUIRED_PERIODS),
                 "method": _opt_str(b.get("method")) or "Compare the DB extract with the old Excel file each period"}
        vid = insert_node(conn, pid, "verification", _opt_str(b.get("verification_title")) or
                          "Verify %s: Excel vs DB" % (s["name"] or excel["title"]),
                          *free_spot(conn, pid, excel["x"], excel["y"] - 160, -140), vdata,
                          fields={"verifies_node_id": db_id, "verifies_target": "input",
                                  "tolerance": _float_or_none(b.get("tolerance"), "tolerance")})
        log_event(conn, pid, "verification_added", actor, node_id=vid, source_id=s["id"],
                  detail={"verifies_node_id": db_id, "verifies_target": "input"})
        ver = node_dict(get_node_row(conn, vid))
    touch_project(conn, pid)
    return 201, {"source": h_get_source(conn, (str(s["id"]),), q, None), "db_node": node_dict(get_node_row(conn, db_id)),
                 "verification": ver, "copied_edge_ids": copied, "lineage": lineage}


def h_eliminate_source(conn, g, q, b):
    s = get_source_row(conn, g[0])
    b = b or {}
    reason = _opt_str(b.get("reason") or b.get("eliminated_reason"))
    if not reason:
        raise ApiError(400, "reason is required (why the source is no longer needed)")
    conn.execute("UPDATE sources SET eliminated_reason=?, updated_at=? WHERE id=?", (reason, now(), s["id"]))
    changed = _source_kind_side_effects(conn, get_source_row(conn, s["id"]), "eliminated", actor_of(q, b))
    touch_project(conn, s["project_id"])
    return dict(h_get_source(conn, (str(s["id"]),), q, None), nodes_changed=changed)


# --------------------------------------------------------------------------
# Data-source migration view (per project, or across all projects)
# --------------------------------------------------------------------------
def priority_score(s, nodes, outs):
    if s["source_kind"] not in OPEN_SOURCE_KINDS:
        return None
    if s["priority_override"] is not None:
        return int(s["priority_override"])
    hrs = s["manual_hours_month"] or 0
    return int(round(100 * (0.4 * min(hrs / 10.0, 1) + 0.3 * min(nodes / 7.0, 1) + 0.2 * min(outs / 2.0, 1)
                            + 0.1 * (1 if s["db_target"] else 0))))


def compute_migration(conn, pid=None):
    SG = load_system_graph(conn)
    FB = feeds_by_source(conn, pid)
    where, args = ("WHERE project_id = ?", (pid,)) if pid is not None else ("", ())
    projects = {r["id"]: r for r in conn.execute(
        "SELECT * FROM projects %s" % ("WHERE id = ?" if pid is not None else ""), args)}
    nodes = {r["id"]: node_dict(r) for r in conn.execute("SELECT * FROM nodes %s" % where, args)}
    succ = {}
    for e in conn.execute("SELECT source_id, target_id FROM edges %s" % where, args):
        succ.setdefault(e["source_id"], []).append(e["target_id"])
    by_source = {}
    for n in nodes.values():
        if n["type"] == "input" and n.get("source_id"):
            by_source.setdefault(n["source_id"], []).append(n)
    verifs = [n for n in nodes.values() if n["type"] == "verification"]
    out_rows = []
    for s in conn.execute("SELECT * FROM sources %s ORDER BY project_id, id" % where, args).fetchall():
        linked = by_source.get(s["id"], [])
        starts = [n["id"] for n in linked if n.get("status") == "active"]
        seen, stack = set(), list(starts)
        while stack:
            c = stack.pop()
            for t in succ.get(c, []):
                if t not in seen:
                    seen.add(t)
                    stack.append(t)
        down_outs = [t for t in seen if nodes.get(t, {}).get("type") == "output"]
        excel = next((n for n in linked if not n.get("replaces_node_id")), None)
        dbn = nodes.get(s["replaced_by_node_id"]) if s["replaced_by_node_id"] else \
            next((n for n in linked if n.get("replaces_node_id")), None)
        linked_ids = {n["id"] for n in linked}
        ver = None
        for v in verifs:
            if v.get("verifies_target") == "input" and v.get("verifies_node_id") in linked_ids:
                p = run_progress(conn, v["id"], v)
                if v["status"] in ("signed_off", "archived"):
                    label = "signed off" if v["status"] == "signed_off" else "signed off, archived"
                elif p["failing_periods"]:
                    label = "%d/%d, failing %s" % (p["periods_run"] - len(p["failing_periods"]), p["required_periods"],
                                                   ", ".join(p["failing_periods"]))
                elif p["ready_for_signoff"]:
                    label = "%d/%d ready to sign off" % (p["periods_run"], p["required_periods"])
                else:
                    label = "%d/%d running" % (p["periods_run"], p["required_periods"])
                ver = {"node_id": v["id"], "title": v["title"], "status": v["status"], "label": label,
                       "signed_off_by": v.get("signed_off_by"), "signed_off_at": v.get("signed_off_at"), "progress": p}
                break
        pr = projects[s["project_id"]]
        d = row_dict(s)
        d["system_chips"] = [{"id": i, "name": SG["systems"][i]["name"], "kind": SG["systems"][i]["kind"],
                              "color": SG["systems"][i]["color"]} for i in SG["links"].get(s["id"], [])]
        d["systems"] = [c["name"] for c in d["system_chips"]]
        d["fed_by"] = [_feed_view(f) for f in FB.get(s["id"], [])]
        d["origin_resolved"] = bool(d["systems"] or d["fed_by"])     # a system or another process says where it comes from
        d["extract_method_label"] = EXTRACT_METHOD_LABELS.get(s["extract_method"]) if s["extract_method"] else None
        d.update(maturity_view(s, SG))
        d.update({"project_name": pr["name"], "client": pr["client"], "kind_label": SOURCE_KIND_LABELS[s["source_kind"]],
                  "still_on_excel": s["source_kind"] in OPEN_SOURCE_KINDS,
                  "node_ids": sorted(linked_ids), "excel_node_id": excel["id"] if excel else None,
                  "db_node_id": dbn["id"] if dbn else None, "downstream_node_ids": sorted(seen),
                  "downstream_nodes": len(seen), "downstream_outputs": len(down_outs),
                  "downstream_output_titles": sorted(nodes[t]["title"] for t in down_outs),
                  "hours_saved_month": max(0.0, (s["baseline_hours_month"] or 0) - (s["manual_hours_month"] or 0))
                  if s["source_kind"] not in OPEN_SOURCE_KINDS else 0.0,
                  "verification": ver})
        d["priority"] = priority_score(s, d["downstream_nodes"], d["downstream_outputs"])
        out_rows.append(d)
    ranked = sorted([r for r in out_rows if r["priority"] is not None], key=lambda r: (-r["priority"], r["name"].lower()))
    for i, r in enumerate(ranked):
        r["rank"] = i + 1
    out_rows.sort(key=lambda r: (r["priority"] is None, -(r["priority"] or 0), r["name"].lower()))
    has_delivery = set()
    for nid, targets in succ.items():
        if any(nodes.get(t, {}).get("type") == "delivery" for t in targets):
            has_delivery.add(nid)
    missing = [{"id": n["id"], "title": n["title"], "project_id": n["project_id"],
                "project_name": projects[n["project_id"]]["name"]}
               for n in nodes.values() if n["type"] == "output" and n.get("status") == "active" and n["id"] not in has_delivery]
    vsum = {"active": 0, "signed_off": 0, "archived": 0}
    for v in verifs:
        vsum[v["status"]] = vsum.get(v["status"], 0) + 1
    count = lambda k: sum(1 for r in out_rows if r["source_kind"] == k)
    summary = {"sources": len(out_rows), "off_excel": count("db_connection") + count("eliminated"),
               "manual_excel": count("manual_excel"), "pending": count("pending"),
               "db_connection": count("db_connection"), "eliminated": count("eliminated"),
               "hours_left": round(sum(r["manual_hours_month"] or 0 for r in out_rows if r["still_on_excel"]), 2),
               "hours_saved": round(sum(r["hours_saved_month"] for r in out_rows), 2),
               "outputs": sum(1 for n in nodes.values() if n["type"] == "output" and n.get("status") == "active"),
               "outputs_missing_delivery": len(missing), "verifications": vsum,
               "review_pending": conn.execute("SELECT COUNT(*) FROM lifecycle_events %s %s review_state='proposed'"
                                              % (where, "AND" if where else "WHERE"), args).fetchone()[0],
               "maturity": dict(maturity_counts(out_rows), by_process=[
                   dict(maturity_counts([r for r in out_rows if r["project_id"] == p["id"]]), process_id=p["id"], process=p["name"])
                   for p in projects.values()])}
    return {"scope": "project" if pid is not None else "all", "project_id": pid,
            "projects": [{"id": p["id"], "name": p["name"], "client": p["client"], "phase": p["phase"]}
                         for p in projects.values()],
            "summary": summary, "sources": out_rows, "outputs_missing_delivery": missing}


def h_migration(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    return compute_migration(conn, pid)


def h_migration_all(conn, g, q, b):
    return compute_migration(conn, None)


# --------------------------------------------------------------------------
# Delivery
# --------------------------------------------------------------------------
def insert_recipient(conn, node_id, r, lenient=False):
    recipient = _opt_str(r.get("recipient"))
    if not recipient:
        raise ApiError(400, "recipient is required")
    kind = r.get("recipient_kind") or "person"
    if kind not in RECIPIENT_KINDS:
        if not lenient:
            raise ApiError(400, "recipient_kind must be one of: " + ", ".join(RECIPIENT_KINDS))
        kind = "person"
    channel = _opt_str(r.get("channel"))
    if not channel:
        nd = conn.execute("SELECT data FROM nodes WHERE id=?", (node_id,)).fetchone()
        channel = (loads(nd["data"], {}) if nd else {}).get("channel") or "email"
    cur = conn.execute("INSERT INTO delivery_recipients(node_id, recipient, recipient_kind, channel, address, created_at) "
                       "VALUES (?,?,?,?,?,?)", (node_id, recipient, kind, channel, _opt_str(r.get("address")), now()))
    return cur.lastrowid


def h_add_delivery(conn, g, q, b):
    "Create a delivery node off an output (edge output -> delivery) with its recipients."
    out = get_node_row(conn, g[0])
    b = b or {}
    if out["type"] != "output":
        raise ApiError(400, "Deliveries hang off an output node (this is %s)" % out["type"])
    for k, opts in (("channel", DELIVERY_CHANNELS), ("trigger", TRIGGERS)):
        if b.get(k) not in (None, "") and b.get(k) not in opts:
            raise ApiError(400, "%s must be one of: %s" % (k, ", ".join(opts)))
    data = {k: b.get(k) for k in ("payload", "channel", "trigger", "schedule", "notes") if b.get(k)}
    data.setdefault("trigger", "on_run")
    pid, actor = out["project_id"], actor_of(q, b)
    spot = free_spot(conn, pid, out["x"] + 290, out["y"], 140)
    nid = insert_node(conn, pid, "delivery", _opt_str(b.get("title")) or ("Deliver " + (out["title"] or "output")),
                      b.get("x", spot[0]), b.get("y", spot[1]), data)
    insert_edge(conn, pid, out["id"], nid, b.get("label") if b.get("label") is not None else "sent to")
    rids = [insert_recipient(conn, nid, r) for r in (b.get("recipients") or []) if isinstance(r, dict)]
    log_event(conn, pid, "delivery_added", actor, node_id=nid,
              detail={"output_id": out["id"], "output": out["title"], "recipients": len(rids)})
    touch_project(conn, pid)
    return 201, dict(node_dict(get_node_row(conn, nid)), recipients=[row_dict(r) for r in conn.execute(
        "SELECT * FROM delivery_recipients WHERE node_id=? ORDER BY id", (nid,))])


def h_list_recipients(conn, g, q, b):
    row = get_node_row(conn, g[0])
    return [row_dict(r) for r in conn.execute("SELECT * FROM delivery_recipients WHERE node_id=? ORDER BY id", (row["id"],))]


def h_add_recipient(conn, g, q, b):
    row = get_node_row(conn, g[0])
    if row["type"] != "delivery":
        raise ApiError(400, "Recipients belong to delivery nodes (this is %s)" % row["type"])
    rid = insert_recipient(conn, row["id"], b or {})
    log_event(conn, row["project_id"], "recipient_added", actor_of(q, b), node_id=row["id"],
              detail={"recipient": (b or {}).get("recipient")})
    touch_project(conn, row["project_id"])
    return 201, row_dict(conn.execute("SELECT * FROM delivery_recipients WHERE id=?", (rid,)).fetchone())


def _recipient_row(conn, rid):
    r = conn.execute("SELECT r.*, n.project_id FROM delivery_recipients r JOIN nodes n ON n.id = r.node_id WHERE r.id=?",
                     (rid,)).fetchone()
    if not r:
        raise ApiError(404, "Recipient %s not found" % rid)
    return r


def h_update_recipient(conn, g, q, b):
    r = _recipient_row(conn, g[0])
    b = b or {}
    vals = {k: r[k] for k in ("recipient", "recipient_kind", "channel", "address")}
    for k in vals:
        if k in b:
            vals[k] = _opt_str(b[k])
    if not vals["recipient"]:
        raise ApiError(400, "recipient cannot be empty")
    if vals["recipient_kind"] not in RECIPIENT_KINDS:
        raise ApiError(400, "recipient_kind must be one of: " + ", ".join(RECIPIENT_KINDS))
    vals["channel"] = vals["channel"] or "email"
    conn.execute("UPDATE delivery_recipients SET recipient=?, recipient_kind=?, channel=?, address=? WHERE id=?",
                 (vals["recipient"], vals["recipient_kind"], vals["channel"], vals["address"], r["id"]))
    touch_project(conn, r["project_id"])
    return row_dict(conn.execute("SELECT * FROM delivery_recipients WHERE id=?", (r["id"],)).fetchone())


def h_delete_recipient(conn, g, q, b):
    r = _recipient_row(conn, g[0])
    conn.execute("DELETE FROM delivery_recipients WHERE id=?", (r["id"],))
    log_event(conn, r["project_id"], "recipient_removed", actor_of(q, b), node_id=r["node_id"],
              detail={"recipient": r["recipient"]})
    touch_project(conn, r["project_id"])
    return {"deleted": r["id"]}


# --------------------------------------------------------------------------
# Lifecycle events / agent changes to review
# --------------------------------------------------------------------------
def _events(conn, pid, q):
    review = (q.get("review") or ["all"])[0]
    try:
        limit = max(1, min(1000, int((q.get("limit") or ["200"])[0])))
    except ValueError:
        limit = 200
    sql, args = ("SELECT ev.*, p.name AS project_name, n.title AS node_title, n.type AS node_type FROM lifecycle_events ev "
                 "JOIN projects p ON p.id = ev.project_id LEFT JOIN nodes n ON n.id = ev.node_id WHERE 1=1"), []
    if pid is not None:
        sql += " AND ev.project_id = ?"
        args.append(pid)
    if review in ("proposed", "approved"):
        sql += " AND ev.review_state = ?"
        args.append(review)
    elif review == "none":
        sql += " AND ev.review_state IS NULL"
    sql += " ORDER BY ev.id DESC LIMIT %d" % limit
    out = []
    for r in conn.execute(sql, args):
        d = row_dict(r)
        d["detail"] = loads(d.get("detail"), d.get("detail"))
        out.append(d)
    return out


def h_project_events(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    return _events(conn, pid, q)


def h_all_events(conn, g, q, b):
    return _events(conn, None, q)


def h_approve_event(conn, g, q, b):
    try:
        eid = int(g[0])
    except ValueError:
        raise ApiError(404, "Event %s not found" % g[0])
    r = conn.execute("SELECT * FROM lifecycle_events WHERE id=?", (eid,)).fetchone()
    if not r:
        raise ApiError(404, "Event %s not found" % eid)
    if r["review_state"] != "proposed":
        raise ApiError(409, "Event %s is not waiting for review" % eid)
    who = _opt_str((b or {}).get("reviewed_by")) or actor_of(q, b)
    conn.execute("UPDATE lifecycle_events SET review_state='approved', reviewed_by=?, reviewed_at=? WHERE id=?",
                 (who, now(), eid))
    return row_dict(conn.execute("SELECT * FROM lifecycle_events WHERE id=?", (eid,)).fetchone())


def h_approve_all(conn, g, q, b):
    pid = int(g[0])
    get_project_row(conn, pid)
    who = _opt_str((b or {}).get("reviewed_by")) or actor_of(q, b)
    cur = conn.execute("UPDATE lifecycle_events SET review_state='approved', reviewed_by=?, reviewed_at=? "
                       "WHERE project_id=? AND review_state='proposed'", (who, now(), pid))
    return {"approved": cur.rowcount}


def call(fn, groups=(), query=None, body=None):
    "Run one handler in its own transaction (shared by the JSON API and the MCP endpoint)."
    with LOCK:
        conn = connect()
        try:
            result = fn(conn, tuple(groups), query or {}, body)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def set_db_path(path):
    global DB_PATH
    DB_PATH = os.path.abspath(path)
