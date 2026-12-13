"""
Flow KB MCP server: every Flow KB read and action as MCP tools, served over Streamable HTTP at /mcp.

Built on the official `mcp` Python SDK (low-level Server + StreamableHTTPSessionManager, stateless, JSON
responses) and mounted in the same FastHTML app as the web UI. Every tool calls the same core handler as the JSON
API (flowkb_core.h_*), so the API and MCP share one code path, validation and audit trail.

Auth (local-only build): a bearer token (constant-time compare) is always required, even though the web UI has no
login, so other programs and web pages on this machine cannot drive the tools. The token is FLOWKB_MCP_TOKEN if set,
otherwise a random one generated into data/mcp-token on first run (see local_token). Requests whose Host header is not
a loopback name are refused (DNS-rebinding guard). If the SDK is not installed MCP is disabled and /mcp answers 404.
Changes made through MCP are logged in the review queue as 'proposed' (actor = X-FlowKB-Actor header, the tool's
`actor` argument, or "mcp-agent") until approved in the app or with the approve_event / approve_all_events tools.
"""
import hmac
import json
import os
import secrets

import anyio

import flowkb_core as core
import flowkb_insights as ins
import flowkb_systems as sysm
import flowkb_maturity as mat
import flowkb_chain as chain

try:  # the app still runs without the SDK; MCP is then disabled
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    SDK_ERROR = None
except Exception as _e:  # pragma: no cover
    types = Server = StreamableHTTPSessionManager = None
    SDK_ERROR = "%s: %s" % (type(_e).__name__, _e)

MIN_TOKEN_LEN = 24
DEFAULT_ACTOR = "mcp-agent"

# ----------------------------------------------------------------------------------------------- schema helpers
def S(desc, enum=None):
    d = {"type": "string", "description": desc}
    if enum:
        d["enum"] = list(enum)
    return d


def I(desc):
    return {"type": "integer", "description": desc}


def N(desc):
    return {"type": "number", "description": desc}


def B(desc):
    return {"type": "boolean", "description": desc}


def O(desc, props=None):
    d = {"type": "object", "description": desc}
    if props:
        d["properties"] = props
    return d


def A(desc, items=None):
    return {"type": "array", "description": desc, "items": items or {}}


ACTOR = S("Optional name of the agent making the change (shown in the review queue). Defaults to the "
          "X-FlowKB-Actor header or 'mcp-agent'.")
PID, NID = I("Process id (the argument is called project_id for backward compatibility; process_id is accepted too)"), S("Node id")
PERIOD = S("Period as YYYYMM, e.g. 202610")
NODE_COLS = {
    "source_id": I("input: the data source row this input belongs to"),
    "replaces_node_id": S("input: the input this one replaces (e.g. a DB input replacing an Excel input)"),
    "verifies_node_id": S("verification: the input or output being verified"),
    "verifies_target": S("verification: what it verifies", ["input", "output"]),
    "compares_node_id": S("check: left side node"), "against_node_id": S("check: right side node"),
    "against_ref": S("check: right side outside the flow, e.g. 'GL trial balance in SAP'"),
    "tolerance": N("check / verification: absolute tolerance"),
    "phase_from": S("phase the node appears in", core.PHASES), "phase_to": S("phase the node retires in", core.PHASES),
    "parent_node_id": S("Schema 8 drill-down: the node this one sits inside (e.g. a sheet inside its Excel workbook node). "
                        "Top-level nodes have none; '' or null lifts the node to the top level"),
}
NODE_TYPES_ENUM = list(core.NODE_TYPES)
LINK_PROPS = {
    "kind": S("Link kind", core.LINK_KINDS), "label": S("Short label"),
    "url": S("Web URL or a portable file path, e.g. <data_root>/<process>/<YYYYMM>/input/file.xlsx (never a local absolute path)"),
    "repo": S("code: GitHub repo as owner/name or URL"), "repo_path": S("code: path inside the repo"),
    "commit_sha": S("code: commit"), "period": PERIOD, "notes": S("Notes"), "actor": ACTOR,
}
SIDE = O("One side of a comparison", {
    "node_id": S("Node this side comes from (e.g. the GCP input, an Excel input or a reference output)"),
    "label": S("Label"), "ref": S("Exact file path / URL or SQL query used for this run"),
    "sheet": S("Sheet / range (files)"), "hash": S("File hash, e.g. sha256:..."), "modified": S("File modified time")})
SOURCE_PROPS = {
    "name": S("Source name"), "process_name": S("Process"), "source_kind": S("Kind", core.SOURCE_KINDS),
    "provided_by": S("Provided by"), "provider_contact": S("Contact"), "upstream_system": S("Upstream system"),
    "file_name": S("File name"), "file_location": S("File location"), "frequency": S("Frequency", core.FREQUENCIES),
    "manual_hours_month": N("Manual hours per month"), "db_target": S("Target DB table / view"),
    "priority_override": I("Priority override 0-100"), "notes": S("Notes"), "actor": ACTOR,
    "fed_by": A("Schema 7: other process(es) this input is fed by, e.g. [{'process_id': 5, 'node_id': '<output node id>'}] "
                "(node_id optional: an output or step of that process). On update this replaces the current list; [] clears it. "
                "link_input_to_process adds or removes one.", {"type": "object", "properties": {
                    "process_id": {"type": ["integer", "string"], "description": "Upstream process id (or exact name)"},
                    "node_id": {"type": "string", "description": "Output (or step) node of that process"},
                    "note": {"type": "string", "description": "How it arrives, e.g. 'values pasted from Results'"}}}),
    "from_process_id": S("Schema 7 shorthand for one upstream process (id or exact name); null clears"),
    "from_node_id": S("Schema 7 shorthand: the output (or step) node of that process"),
    "systems": A("Upstream system(s) this input is supplied from, by name (list_systems), e.g. ['SAP']. On update this "
                 "replaces the current list. Use create_system first for a new one.", {"type": "string"}),
    "extract_method": S("How the extract is produced", core.EXTRACT_METHODS),
    "maturity": S("Maturity stage: red = sheet in the reference Excel workbook (the default), amber = standalone file on "
                  "SharePoint, green = database table. set_input_maturity is the better tool for moving it.", core.MATURITY_STAGES),
    "maturity_workbook": S("red: reference workbook file name"), "maturity_sheet": S("red: sheet in that workbook"),
    "maturity_url": S("amber: SharePoint path or URL"), "maturity_connection": S("green: connection / database / dataset"),
    "maturity_system_id": S("green: system the table lives in (name or id)"), "maturity_note": S("Why the stage changed"),
}
RECIPIENT_PROPS = {"recipient": S("Person, team or list"), "recipient_kind": S("Kind", core.RECIPIENT_KINDS),
                   "channel": S("Channel", core.DELIVERY_CHANNELS), "address": S("Email / folder / channel"),
                   "actor": ACTOR}


def T(name, fn, desc, props=None, required=(), path=(), query=(), body=True, read=False, destructive=False, title=None):
    return {"name": name, "fn": fn, "description": desc, "props": props or {}, "required": list(required),
            "path": list(path), "query": list(query), "body": body, "read": read, "destructive": destructive,
            "title": title}


TOOLS = [
    T("get_schema", core.h_schema, "Node types and their fields, link kinds, row statuses, phases, source kinds and other "
      "allowed values. Call this first.", read=True),
    T("health", core.h_health, "App version and schema version.", read=True),
    T("list_projects", core.h_list_projects, "List all processes with node counts.", read=True),
    T("get_project", core.h_get_project, "Full process: nodes, edges, sources, links, delivery recipients and check / "
      "verification run progress (pass rate, last result, trend).", {"project_id": PID}, ["project_id"],
      path=["project_id"], read=True),
    T("create_project", core.h_create_project, "Create a process, blank, from the starter skeleton, or from an earlier "
      "project.", {"client": S("Client (generic name)"), "name": S("Project name"), "description": S("Description"),
                   "start_from": S("Start from", ["blank", "skeleton", "project"]),
                   "source_project_id": I("Project to copy when start_from=project"),
                   "copy_mode": S("Copy everything or structure only", ["full", "structure"]),
                   "phase": S("Phase", core.PHASES), "actor": ACTOR}, ["name"]),
    T("update_project", core.h_update_project, "Update a process's client, name, description, meta fields or phase.",
      {"project_id": PID, "client": S("Client"), "name": S("Name"), "description": S("Description"),
       "meta": O("Snapshot fields (see get_schema project_meta_fields)"), "phase": S("Phase", core.PHASES),
       "actor": ACTOR}, ["project_id"], path=["project_id"]),
    T("delete_project", core.h_delete_project, "Delete a process and everything in it.", {"project_id": PID,
      "actor": ACTOR}, ["project_id"], path=["project_id"], destructive=True),
    T("duplicate_project", core.h_duplicate_project, "Copy a process.", {"project_id": PID, "name": S("New name"),
      "client": S("Client"), "copy_mode": S("Mode", ["full", "structure"]), "actor": ACTOR}, ["project_id"],
      path=["project_id"]),
    T("get_project_settings", core.h_get_settings, "Row-result privacy for a process: which value fields are masked "
      "before storage (left, right, diff, reason), whether row keys are masked, and the server's max stored rows "
      "per run (FLOWKB_MAX_RUN_ROWS). Read this before sending row-level results.", {"project_id": PID},
      ["project_id"], path=["project_id"], read=True),
    T("update_project_settings", core.h_update_settings, "Change a process's row-result masking. Agents may only ADD "
      "masking (more fields, or mask_keys on); removing it is refused (403) and must be done by a person in the "
      "browser. Masking is applied to rows before they are stored; apply_to_existing also re-masks stored rows.",
      {"project_id": PID, "mask_fields": A("Value fields to mask", S("Field", core.MASKABLE_FIELDS)),
       "mask_keys": B("Replace row keys with row-<n>"), "apply_to_existing": B("Also mask rows already stored"),
       "actor": ACTOR}, ["project_id"], path=["project_id"]),
    T("create_node", core.h_create_node, "Add a node. Fields go in `data` (see get_schema). Input nodes for databases "
      "carry platform, server, database, table_name and sql; Excel inputs carry file_path and sheet. Never send "
      "credentials: they are rejected.", dict({"project_id": PID, "type": S("Node type", NODE_TYPES_ENUM),
                                               "title": S("Title"), "x": N("x"), "y": N("y"),
                                               "data": O("Field values"), "actor": ACTOR}, **NODE_COLS),
      ["project_id", "type"], path=["project_id"]),
    T("get_node", core.h_get_node, "Read one node.", {"node_id": NID}, ["node_id"], path=["node_id"], read=True),
    T("update_node", core.h_update_node, "Change a node. `data` is merged unless replace_data is true. Status changes "
      "go through signoff / archive / reopen.", dict({"node_id": NID, "title": S("Title"), "x": N("x"), "y": N("y"),
                                                       "type": S("Type", NODE_TYPES_ENUM), "data": O("Field values"),
                                                       "replace_data": B("Replace data instead of merging"),
                                                       "actor": ACTOR}, **NODE_COLS), ["node_id"], path=["node_id"]),
    T("delete_node", core.h_delete_node, "Delete a node (its edges, links and runs go with it).",
      {"node_id": NID, "actor": ACTOR}, ["node_id"], path=["node_id"], destructive=True),
    T("create_edge", core.h_create_edge, "Connect two nodes. Optional `data` (schema 8) holds structure facts about the "
      "flow, e.g. {'mechanism': 'VLOOKUP', 'formula_count': 120, 'keys': [...], 'returned_columns': [...]}; never figures.",
      {"project_id": PID, "source_id": S("From node"), "target_id": S("To node"), "label": S("Label"),
       "data": O("Structure facts about the flow (JSON object)"), "actor": ACTOR},
      ["project_id", "source_id", "target_id"], path=["project_id"]),
    T("update_edge", core.h_update_edge, "Change an edge's label and/or data (data is merged unless replace_data is "
      "true; a key set to null is removed).", {"edge_id": S("Edge id"), "label": S("Label"),
                                                "data": O("Structure facts about the flow (JSON object)"),
                                                "replace_data": B("Replace data instead of merging"),
                                                "actor": ACTOR}, ["edge_id"], path=["edge_id"]),
    T("apply_workbook_map", core.h_apply_workbook_map, "Schema 8: create or update the drill-down graph of one Excel "
      "workbook from the JSON that tools/map_workbook.py writes (workbook_map.json): one workbook node at the top level "
      "with placeholder nodes for the external sources feeding it, and inside it one sub-node per sheet, VBA module "
      "and Power Query, joined by edges that carry the mechanism (VLOOKUP, SUMIFS, pivot, Power Query merge, VBA "
      "read/write) and the lookup / criteria keys. Idempotent: re-running updates the same nodes (matched on map_id + "
      "map_key), never overwrites fields filled in from documentation, never moves or deletes nodes (missing ones are "
      "flagged map_stale). Use dry_run first to see the plan.",
      {"project_id": PID, "map": O("The whole workbook_map.json object (format 'flowkb-workbook-map')"),
       "dry_run": B("Report what would change and write nothing"),
       "adopt": O("Existing nodes to reuse instead of creating new ones, {map_key: node_id}, e.g. {'sheet:Calc': '<id of "
                  "the Calc step from an earlier decomposition>'}. Unmapped input nodes whose data.sheet is that sheet "
                  "are adopted automatically. dry_run lists what was adopted."), "actor": ACTOR},
      ["project_id", "map"], path=["project_id"]),
    T("delete_edge", core.h_delete_edge, "Remove an edge.", {"edge_id": S("Edge id"), "actor": ACTOR}, ["edge_id"],
      path=["edge_id"], destructive=True),
    T("list_links", core.h_list_links, "Links on a node (code, input / reference / validation / output files, docs).",
      {"node_id": NID}, ["node_id"], path=["node_id"], read=True),
    T("add_link", core.h_add_link, "Add a typed link to a node.", dict({"node_id": NID}, **LINK_PROPS),
      ["node_id"], path=["node_id"]),
    T("update_link", core.h_update_link, "Change a link.", dict({"link_id": I("Link id")}, **LINK_PROPS), ["link_id"],
      path=["link_id"]),
    T("delete_link", core.h_delete_link, "Remove a link.", {"link_id": I("Link id"), "actor": ACTOR}, ["link_id"],
      path=["link_id"], destructive=True),
    T("list_sources", core.h_list_sources, "Data sources of a process with reach, priority and verification.",
      {"project_id": PID}, ["project_id"], path=["project_id"], read=True),
    T("get_source", core.h_get_source, "Read one data source.", {"source_id": I("Source id")}, ["source_id"],
      path=["source_id"], read=True),
    T("create_source", core.h_create_source, "Add a data source (and its input node unless create_node is false).",
      dict({"project_id": PID, "create_node": B("Also create the input node (default true)")}, **SOURCE_PROPS),
      ["project_id", "name"], path=["project_id"]),
    T("update_source", core.h_update_source, "Change a data source.", dict({"source_id": I("Source id")},
                                                                            **SOURCE_PROPS), ["source_id"],
      path=["source_id"]),
    T("delete_source", core.h_delete_source, "Delete a data source.", {"source_id": I("Source id"), "actor": ACTOR},
      ["source_id"], path=["source_id"], destructive=True),
    T("replace_source", core.h_replace_source, "Replace an Excel source with a DB connection: adds the DB input "
      "(copying its connections) and, by default, a verification comparing old and new per period.",
      {"source_id": I("Source id"), "db_target": S("Target table / view"), "title": S("Title of the DB input"),
       "data": O("Fields for the DB input, e.g. platform, server, database, table_name, sql"),
       "via_system": S("System the new database input is fed from, e.g. 'Google BigQuery'. The input's current systems (SAP) "
                       "are then recorded as feeding it, so the lineage back to SAP is kept."),
       "with_verification": B("Add a verification (default true)"), "required_periods": I("Periods to match"),
       "tolerance": N("Tolerance"), "actor": ACTOR}, ["source_id"], path=["source_id"]),
    T("eliminate_source", core.h_eliminate_source, "Mark a source as no longer needed.", {"source_id": I("Source id"),
      "reason": S("Why"), "actor": ACTOR}, ["source_id"], path=["source_id"]),
    T("get_input_maturity", mat.h_get_maturity, "Maturity of one data input: red = a sheet inside the reference Excel workbook, "
      "amber = a standalone file on SharePoint, green = a database table. Returns the stage, where it lives (workbook and "
      "sheet / SharePoint url / schema.table and system), the next step and the stage history. Pass source_id or the input node_id.",
      {"source_id": I("Source id"), "node_id": S("Or the input node id")}, query=["source_id", "node_id"], body=False, read=True),
    T("set_input_maturity", mat.h_set_maturity, "Set an input's maturity stage and where it lives (a change is logged as proposed "
      "until a person approves it, and kept in the stage history). Red: the sheet is inside the reference Excel workbook "
      "(workbook, sheet). Amber: it has been saved as its own file on SharePoint (url). Green: it is read straight from a "
      "database (table as schema.table, connection, and system = an existing system such as Google BigQuery). A new "
      "reference-workbook sheet is red. Only move an input forward when it really has moved, and say why in note. Pass "
      "source_id or the input node_id; omitted fields are left unchanged.",
      {"source_id": I("Source id"), "node_id": S("Or the input node id"), "stage": S("red, amber or green", core.MATURITY_STAGES),
       "workbook": S("red: the reference workbook file name"), "sheet": S("red: the sheet (tab) in that workbook"),
       "url": S("amber: SharePoint path or URL of the standalone file"),
       "table": S("green: schema.table (or dataset.table) the input is read from"),
       "connection": S("green: connection, database or dataset name (no credentials)"),
       "system": S("green: name or id of the system the table lives in (list_systems), e.g. Google BigQuery"),
       "note": S("Why it moved / what changed"), "actor": ACTOR}),
    T("list_input_maturity", mat.h_list_maturity, "Inputs with their red / amber / green stage and location, plus the counts "
      "overall and per process. Filter by process, stage, system, or only the ones with a missing location.",
      {"process_id": I("Only this process"), "stage": S("Only this stage", core.MATURITY_STAGES),
       "system": S("Only inputs supplied from this system"), "incomplete": B("Only amber / green inputs with no url / table recorded"),
       "include_eliminated": B("Include eliminated inputs"), "q": S("Text in the input, process or location")},
      query=["process_id", "stage", "system", "incomplete", "include_eliminated", "q"], body=False, read=True),
    T("maturity_summary", mat.h_maturity_summary, "How far the inputs have progressed from red (reference Excel sheet) through "
      "amber (SharePoint file) to green (database table): counts and a progress percentage overall, per process, per upstream "
      "system and per supplying team.", {"process_id": I("Only this process")}, query=["process_id"], body=False, read=True),
    T("migration_status", None, "Data-source migration view: summary, ranked sources still on Excel, outputs without "
      "delivery. One process, or all processes when project_id is omitted.", {"project_id": PID}, read=True),
    T("list_runs", core.h_list_runs, "Runs of a check or verification with summaries and the pass-rate progress.",
      {"node_id": NID}, ["node_id"], path=["node_id"], read=True),
    T("record_run", core.h_add_run, "Record a check / verification run for a period. Send row-level results in `rows` "
      "([{key, left, right, status?, reason?}]); rows missing a side become missing_left / missing_right, numbers "
      "match within the tolerance. Describe both sides (node, exact file path / URL or SQL, sheet, hash, modified). "
      "A later run of the same period supersedes the earlier one. The server stores at most FLOWKB_MAX_RUN_ROWS rows "
      "per run (failures first; counts still cover every row sent and the run is flagged truncated) and masks the "
      "project's masked fields before storing. If you hashed the keys locally, send keys_hashed=true.",
      {"node_id": NID, "period": PERIOD, "rows": A("Row results", O("Row", {
          "key": S("Row key"), "left": {"description": "Left value"}, "right": {"description": "Right value"},
          "status": S("Override the computed status", core.ROW_STATUSES), "reason": S("Why it failed")})),
       "old_value": N("Total, right / old side"), "new_value": N("Total, left / new side"),
       "matched": B("Override the overall result"), "tolerance": N("Tolerance for this run"),
       "left": SIDE, "right": SIDE, "key_label": S("What the key is, e.g. Claim ID"),
       "value_label": S("What the values are, e.g. Paid amount"), "rows_compared": I("Rows compared, if only failures "
                                                                                     "are sent"),
       "keys_hashed": B("The row keys were hashed locally before sending"),
       "key_hash_alg": S("How, e.g. hmac-sha256/12"),
       "message": S("Error / message for this run"), "summary": S("Short summary"), "run_by": S("Who / what ran it"),
       "actor": ACTOR}, ["node_id", "period"], path=["node_id"]),
    T("get_run", core.h_get_run, "One run: result, summary counts (compared, matched, mismatched, missing left / "
      "right, tolerance), message, and both sides with their node, connection details, exact file / query and links.",
      {"run_id": I("Run id")}, ["run_id"], path=["run_id"], read=True),
    T("get_run_rows", core.h_run_rows, "Row-level results of a run, filtered and paged.",
      {"run_id": I("Run id"), "status": S("Filter", ["all", "failures"] + core.ROW_STATUSES),
       "q": S("Key or reason contains"), "offset": I("Offset"), "limit": I("Page size, max 1000")}, ["run_id"],
      path=["run_id"], query=["status", "q", "offset", "limit"], read=True),
    T("delete_run", core.h_delete_run, "Delete a run (the previous run of that period becomes current again).",
      {"run_id": I("Run id"), "actor": ACTOR}, ["run_id"], path=["run_id"], destructive=True),
    T("signoff_verification", core.h_signoff, "Sign off a verification (needs the required matching periods and no "
      "failing period). Only verification nodes can be signed off.", {"node_id": NID,
                                                                      "signed_off_by": S("Who signs off"),
                                                                      "signed_off_by_node_id": S("Human validation node"),
                                                                      "note": S("Note"), "actor": ACTOR},
      ["node_id", "signed_off_by"], path=["node_id"]),
    T("archive_verification", core.h_archive, "Archive a signed-off verification (hidden from the graph, results kept).",
      {"node_id": NID, "actor": ACTOR}, ["node_id"], path=["node_id"]),
    T("reopen_verification", core.h_reopen, "Reopen a signed-off or archived verification.", {"node_id": NID,
      "reason": S("Why"), "actor": ACTOR}, ["node_id"], path=["node_id"]),
    T("add_delivery", core.h_add_delivery, "Add a delivery to an output node, with recipients.",
      {"node_id": S("Output node id"), "title": S("Title"), "payload": S("What is delivered"),
       "channel": S("Channel", core.DELIVERY_CHANNELS), "trigger": S("Trigger", core.TRIGGERS),
       "schedule": S("Schedule"), "recipients": A("Recipients", O("Recipient", RECIPIENT_PROPS)), "actor": ACTOR},
      ["node_id"], path=["node_id"]),
    T("list_recipients", core.h_list_recipients, "Recipients of a delivery node.", {"node_id": NID}, ["node_id"],
      path=["node_id"], read=True),
    T("add_recipient", core.h_add_recipient, "Add a recipient to a delivery node.", dict({"node_id": NID},
                                                                                         **RECIPIENT_PROPS),
      ["node_id", "recipient"], path=["node_id"]),
    T("update_recipient", core.h_update_recipient, "Change a recipient.", dict({"recipient_id": I("Recipient id")},
                                                                                **RECIPIENT_PROPS), ["recipient_id"],
      path=["recipient_id"]),
    T("delete_recipient", core.h_delete_recipient, "Remove a recipient.", {"recipient_id": I("Recipient id"),
      "actor": ACTOR}, ["recipient_id"], path=["recipient_id"], destructive=True),
    T("list_events", None, "Review log: lifecycle events of one process or all processes. review=proposed lists agent "
      "changes waiting for approval.", {"project_id": PID, "review": S("Filter", ["all", "proposed", "approved"]),
                                        "limit": I("Max events")}, read=True),
    T("approve_event", core.h_approve_event, "Approve one proposed change.", {"event_id": I("Event id"),
      "reviewed_by": S("Reviewer"), "actor": ACTOR}, ["event_id"], path=["event_id"]),
    T("approve_all_events", core.h_approve_all, "Approve every proposed change in a process.", {"project_id": PID,
      "reviewed_by": S("Reviewer"), "actor": ACTOR}, ["project_id"], path=["project_id"]),
    T("export_project", core.h_export, "Export a process as JSON, Mermaid or the Markdown report.",
      {"project_id": PID, "format": S("Format", ["json", "mermaid", "markdown"])}, ["project_id"],
      path=["project_id"], query=["format"], read=True),
    T("export_all", core.h_export_all, "Backup of every process (JSON).", read=True),
    T("import_project", None, "Import a process JSON export or a backup (always creates new processes).",
      {"document": O("The export / backup JSON object"), "actor": ACTOR}, ["document"]),
    T("search", core.h_search, "Search nodes across processes.", {"type": S("Node type", NODE_TYPES_ENUM),
      "q": S("Text"), "client": S("Client"), "field": S("Field key"), "value": S("Field value")},
      query=["type", "q", "client", "field", "value"], read=True),
    T("sql_query", core.h_sql, "Read-only SQL (SELECT / WITH) against the knowledge base, e.g. views v_sources, "
      "v_run_failures, v_node_links, v_check_runs.", {"sql": S("One SELECT / WITH statement")}, ["sql"], read=True),
    # ---- cross-process views (schema 5): data sources and reusable mappings --------------------------------------
    T("list_source_usage", ins.h_source_usage, "Data inputs ranked by how useful they are: how many processes each feeds, "
      "downstream outputs and checks, current form (Excel / database / moving) and migration status. Sources of different "
      "processes are matched automatically (same database table, same file name, or similar name) unless a person has "
      "confirmed or separated them; each group says how it was matched and whether it needs confirming.",
      {"include_eliminated": B("Include eliminated sources"), "shared_only": B("Only inputs that feed more than one process"),
       "min_processes": I("Only inputs feeding at least this many processes"), "process_id": I("Only inputs feeding this process"),
       "q": S("Text in the source or process name")},
      query=["include_eliminated", "shared_only", "min_processes", "process_id", "q"], body=False, read=True),
    T("confirm_source_match", ins.h_confirm_source_match, "Confirm that sources in different processes are the same data "
      "source (merging their groups). Pass source_ids and / or group_ids from list_source_usage; optionally name the "
      "group. Confirmed groups also absorb later sources that carry the same table or file.",
      {"source_ids": A("Source ids to treat as one data source", {"type": "integer"}),
       "group_ids": A("Group ids from list_source_usage to merge", {"type": "string"}), "name": S("Name for the group"),
       "canonical_id": I("Add to this existing confirmed group"), "notes": S("Notes"), "actor": ACTOR}),
    T("unlink_source_match", ins.h_unlink_source_match, "Say a source is NOT the same as the group it was matched with "
      "(separate=true, default), or return it to automatic matching (separate=false).",
      {"source_id": I("Source id"), "separate": B("true: keep it apart; false: back to automatic matching"), "actor": ACTOR},
      ["source_id"]),
    T("update_source_group", ins.h_update_source_group, "Rename a confirmed data-source group or change its notes.",
      {"group_id": I("Confirmed group id (canonical_id from list_source_usage)"), "name": S("Name"), "notes": S("Notes"),
       "actor": ACTOR}, ["group_id"], path=["group_id"]),
    T("get_process_chain", chain.h_process_chain, "Process chain (schema 7): every process collapsed to one node with arrows "
      "for process -> process dependencies (an input of B is fed by an output of A), the outputs each process offers, inputs per "
      "process split into fed by a process / from a system / unresolved, the source systems and shared inputs upstream, and any "
      "cycles or unlinked (orphan) processes.", {"include_eliminated": B("Count eliminated inputs")},
      query=["include_eliminated"], body=False, read=True),
    T("link_input_to_process", core.h_link_process_feed, "Schema 7: record that an input of one process comes from another "
      "process: from one of its outputs (from_node_id; a step is allowed too) or from the process in general. Name the input by "
      "source_id or input_node_id. mode add (default; again for the same upstream process updates its node / note), remove, or "
      "replace (makes it the only upstream). An input fed by a process counts as having a known origin. A process cannot feed "
      "its own inputs (use an edge).",
      {"source_id": I("Data source id of the downstream input"), "input_node_id": S("Or the downstream input node id"),
       "from_process_id": S("Upstream process id (or exact name)"), "from_node_id": S("Output (or step) node of the upstream process"),
       "note": S("How it arrives, e.g. 'values pasted', 'external-link formula'"),
       "mode": S("add | remove | replace", ["add", "remove", "replace"]), "actor": ACTOR}),
    T("get_process_overview", ins.h_overview, "Every process as one collapsed node with the data inputs that feed it "
      "(shared inputs appear once, linked to each process they feed), plus counts per process.",
      {"include_eliminated": B("Include eliminated sources")}, query=["include_eliminated"], body=False, read=True),
    # ---- upstream systems: shared nodes the inputs come from (SAP, TM1, Cognos, a warehouse...) ------------------
    T("list_systems", sysm.h_list_systems, "Upstream systems (SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, Google BigQuery ...): "
      "kind, owning team, contact, what feeds them, what they feed, and how many input sheets (manual / automated) come "
      "from each. Call before create_system to reuse an existing one.", read=True, body=False),
    T("get_system", sysm.h_get_system, "One system with its by-team breakdown of the input sheets that come from it "
      "(directly or through a chain such as SAP -> BigQuery).", {"system_id": S("System id or name")}, ["system_id"],
      path=["system_id"], read=True),
    T("create_system", sysm.h_create_system, "Add an upstream system. Systems are shared by every process: check "
      "list_systems first. Optionally say which systems feed it (feeds_from) or it feeds (feeds_to). Agent-created systems "
      "are flagged 'added by agent' for review.",
      {"name": S("Name, e.g. 'SAP'"), "kind": S("Kind", core.SYSTEM_KINDS), "aliases": S("Other names, comma-separated"),
       "owning_team": S("Team that owns / administers the system"), "contact": S("Contact"), "description": S("What it holds"),
       "feeds_from": A("Systems that feed this one (names)", {"type": "string"}),
       "feeds_to": A("Systems this one feeds (names)", {"type": "string"}),
       "process_id": I("Process you are working on (puts the proposal in its review queue)"), "actor": ACTOR}, ["name"]),
    T("update_system", sysm.h_update_system, "Change a system's name, kind, owner, contact or aliases.",
      {"system_id": S("System id or name"), "name": S("Name"), "kind": S("Kind", core.SYSTEM_KINDS),
       "aliases": S("Other names, comma-separated"), "owning_team": S("Owning team"), "contact": S("Contact"),
       "description": S("Description"), "notes": S("Notes"), "process_id": I("Process (review queue context)"),
       "actor": ACTOR}, ["system_id"], path=["system_id"]),
    T("delete_system", sysm.h_delete_system, "Delete a system. Refuses while inputs are linked unless force=true (the inputs stay).",
      {"system_id": S("System id or name"), "force": B("Unlink inputs and delete"), "actor": ACTOR}, ["system_id"],
      path=["system_id"], destructive=True),
    T("connect_systems", sysm.h_connect_systems, "Record that one system feeds another (SAP feeds Google BigQuery). Chains of "
      "any depth are fine; loops are refused. An input supplied from BigQuery is then also, by lineage, from SAP.",
      {"from": S("Feeding system (name or id)"), "to": S("Fed system (name or id)"), "method": S("How, e.g. 'nightly extract'"),
       "note": S("Note"), "process_id": I("Process (review queue context)"), "actor": ACTOR}, ["from", "to"]),
    T("disconnect_systems", sysm.h_disconnect_systems, "Remove a feed between two systems.",
      {"from": S("Feeding system"), "to": S("Fed system"), "actor": ACTOR}, ["from", "to"], destructive=True),
    T("link_sources_to_systems", sysm.h_link_sources, "Bulk: say which system(s) several inputs come from, and optionally "
      "their supplying team and extract method in the same call. Pass source_ids, node_ids (input nodes) and / or group_ids "
      "(list_source_usage). mode add (default), replace or remove.",
      {"systems": A("System names or ids", {"type": "string"}), "source_ids": A("Source ids", {"type": "integer"}),
       "node_ids": A("Input node ids", {"type": "string"}), "group_ids": A("Group ids from list_source_usage", {"type": "string"}),
       "mode": S("add | replace | remove", ["add", "replace", "remove"]), "provided_by": S("Supplying team or person"),
       "provider_contact": S("Contact"), "extract_method": S("How the extract is produced", core.EXTRACT_METHODS),
       "actor": ACTOR}),
    T("system_rollup", sysm.h_system_rollup, "Rollup by upstream system: for each system the number of input sheets that come "
      "from it (directly or via a chain), how many are manual Excel, moving, automated or eliminated, how many already go via "
      "a data warehouse, which processes they feed, and the breakdown by supplying team and extract method. "
      "Includes inputs with no system recorded yet. Use it to say e.g. 'SAP feeds 6 manual sheets across 4 processes; 2 "
      "already go via BigQuery'.",
      {"roots_only": B("Only source systems, not warehouses"), "include_eliminated": B("Include eliminated inputs (default true)"),
       "all": B("Also list systems with no inputs")}, query=["roots_only", "include_eliminated", "all"], body=False, read=True),
    T("list_mappings", ins.h_list_mappings, "Library of reusable mappings (code / category lookups, field mappings, join "
      "rules). Each shows its labels, where it is used (processes and nodes) and its latest stale-mapping check result and "
      "pass rate. Search before building a new lookup: reuse one that exists.",
      {"q": S("Words in the name, description, rule, labels or where used"), "label": S("Label (tag) filter"),
       "kind": S("Kind", core.MAPPING_KINDS), "status": S("Stale-mapping check status", ["ok", "stale", "no_runs", "no_check"]),
       "reusable": B("Only mappings used in more than one process"), "limit": I("Max results")},
      query=["q", "label", "kind", "status", "reusable", "limit"], body=False, read=True),
    T("get_mapping", ins.h_get_mapping, "One reusable mapping with its uses and stale-mapping check status.",
      {"mapping_id": I("Mapping id")}, ["mapping_id"], path=["mapping_id"], read=True),
    T("create_mapping", ins.h_create_mapping, "Create a labelled reusable mapping and optionally attach it to nodes "
      "(any process) and to the check node that tests it for stale / unmapped keys. Labels are lower-case tags.",
      {"name": S("Name, e.g. 'Product code to category'"), "kind": S("Kind", core.MAPPING_KINDS), "description": S("What it maps"),
       "definition": S("The rule or the shape of the lookup (no credentials)"),
       "reference": S("Where it lives: table, file path or repo path"), "labels": A("Labels (tags)", {"type": "string"}),
       "node_ids": A("Nodes that use this mapping", {"type": "string"}),
       "coverage_check_node_ids": A("Check nodes that test it for stale or unmapped keys", {"type": "string"}), "actor": ACTOR},
      ["name"]),
    T("update_mapping", ins.h_update_mapping, "Change a mapping: name, kind, text, labels (replace) or add_labels / remove_labels.",
      {"mapping_id": I("Mapping id"), "name": S("Name"), "kind": S("Kind", core.MAPPING_KINDS), "description": S("Description"),
       "definition": S("Rule"), "reference": S("Where it lives"), "labels": A("Replace all labels", {"type": "string"}),
       "add_labels": A("Labels to add", {"type": "string"}), "remove_labels": A("Labels to remove", {"type": "string"}),
       "actor": ACTOR}, ["mapping_id"], path=["mapping_id"]),
    T("delete_mapping", ins.h_delete_mapping, "Delete a mapping from the library (its attachments go with it).",
      {"mapping_id": I("Mapping id"), "actor": ACTOR}, ["mapping_id"], path=["mapping_id"], destructive=True),
    T("attach_mapping", ins.h_attach_mapping, "Attach an existing mapping to a node (reuse). role=use for the step that applies "
      "it; role=coverage_check for the check node that tests it for stale / unmapped keys.",
      {"mapping_id": I("Mapping id"), "node_id": S("Node id"), "node_ids": A("Several node ids", {"type": "string"}),
       "role": S("use or coverage_check", ["use", "coverage_check"]), "note": S("Note"), "actor": ACTOR},
      ["mapping_id"], path=["mapping_id"]),
    T("detach_mapping", ins.h_detach_mapping_from_node, "Remove a mapping from a node.",
      {"mapping_id": I("Mapping id"), "node_id": S("Node id"), "actor": ACTOR}, ["mapping_id", "node_id"],
      path=["mapping_id"], destructive=True),
    T("find_mapping_candidates", None, "Find reusable-mapping candidates. With node_id: existing mappings and similar nodes in "
      "OTHER processes for that node. Without: groups of similar steps across processes that could share one mapping "
      "(compared on linked code, SQL, names, descriptions and shared data sources).",
      {"node_id": S("A node to find mappings for (optional)"), "min_score": N("Minimum similarity 0-1 (default 0.4)"),
       "limit": I("Max candidates")}, read=True),
]

# Process-named aliases of the project tools (the old names keep working; process_id replaces project_id)
_ALIAS = {"list_projects": "list_processes", "get_project": "get_process", "create_project": "create_process",
          "update_project": "update_process", "delete_project": "delete_process", "duplicate_project": "duplicate_process",
          "get_project_settings": "get_process_settings", "update_project_settings": "update_process_settings"}


def _alias(t, new_name):
    props = {("process_id" if k == "project_id" else k): (dict(v, description="Process id") if k == "project_id" else v)
             for k, v in t["props"].items() if k != "client"}
    if "source_project_id" in props:       # create_process: copy from an earlier process
        props["source_process_id"] = props.pop("source_project_id")
        props["source_process_id"] = dict(props["source_process_id"], description="Process to copy when start_from=process")
        props["start_from"] = dict(props["start_from"], enum=["blank", "skeleton", "process"])
    for k, v in props.items():
        if isinstance(v, dict) and isinstance(v.get("description"), str):
            props[k] = dict(v, description=v["description"].replace("Project", "Process").replace("project", "process"))
    a = dict(t, name=new_name, props=props, alias_of=t["name"],
             description=t["description"] + " (Older name: %s.)" % t["name"])
    a["required"] = ["process_id" if r == "project_id" else r for r in t["required"]]
    return a


TOOLS += [_alias(t, _ALIAS[t["name"]]) for t in list(TOOLS) if t["name"] in _ALIAS]
TOOL_MAP = {t["name"]: t for t in TOOLS}


def tool_defs():
    out = []
    for t in TOOLS:
        schema = {"type": "object", "properties": t["props"], "additionalProperties": t["name"] in (
            "create_node", "update_node", "create_project", "update_project", "create_process", "update_process",
            "create_source", "update_source")}
        if t["required"]:
            schema["required"] = t["required"]
        out.append({"name": t["name"], "description": t["description"], "inputSchema": schema,
                    "annotations": {"readOnlyHint": t["read"], "destructiveHint": t["destructive"],
                                    "idempotentHint": t["read"], "openWorldHint": False}})
    return out


def _qs(v):
    return [json.dumps(v) if isinstance(v, (dict, list)) else str(v)]


def _mirror_process_ids(v):
    "Process-named tools also return process_id beside project_id (same value), so agents never see 'project' wording they must translate."
    if isinstance(v, dict):
        out = {k: _mirror_process_ids(x) for k, x in v.items()}
        if "project_id" in out and "process_id" not in out:
            out["process_id"] = out["project_id"]
        if {"id", "name", "phase", "settings"} <= set(out):     # a process row: id is the process id; the hidden client column is not shown
            out.setdefault("process_id", out["id"])
            out.pop("client", None)
        return out
    if isinstance(v, list):
        return [_mirror_process_ids(x) for x in v]
    return v


def run_tool(name, args, actor):
    "Synchronous: map a tool call to a core handler call (same code path as the JSON API)."
    res = _run_tool(name, args, actor)
    t = TOOL_MAP.get(name) or {}
    if t.get("alias_of"):
        if isinstance(res, tuple):
            return (res[0], _mirror_process_ids(res[1])) + tuple(res[2:])
        if not isinstance(res, core.Raw):
            return _mirror_process_ids(res)
    return res


def _run_tool(name, args, actor):
    t = TOOL_MAP.get(name)
    if not t:
        raise core.ApiError(404, "Unknown tool %r" % name)
    args = dict(args or {})
    if not t.get("alias_of") and "project_id" in t["props"] and args.get("project_id") in (None, "") and args.get("process_id") not in (None, ""):
        args["project_id"] = args.pop("process_id")    # an agent that says "process" gets what it means on every tool
    if t.get("alias_of"):                      # process-named alias: process_id is the same thing as project_id
        if args.get("process_id") not in (None, ""):
            args["project_id"] = args.pop("process_id")
        args.pop("client", None)
        if args.get("source_process_id") not in (None, ""):
            args["source_project_id"] = args.pop("source_process_id")
        if args.get("start_from") == "process":
            args["start_from"] = "project"
        t = dict(TOOL_MAP[t["alias_of"]])
    for r in t["required"]:
        if args.get(r) in (None, ""):
            raise core.ApiError(400, "%s is required" % r)
    actor = str(args.get("actor") or actor or DEFAULT_ACTOR)[:80]
    query = {"_actor": [actor]}
    if name == "migration_status":
        return core.call(core.h_migration, (str(args["project_id"]),), query) if args.get("project_id") not in (None, "") \
            else core.call(core.h_migration_all, (), query)
    if name == "list_events":
        for k in ("review", "limit"):
            if args.get(k) not in (None, ""):
                query[k] = _qs(args[k])
        return core.call(core.h_project_events, (str(args["project_id"]),), query) \
            if args.get("project_id") not in (None, "") else core.call(core.h_all_events, (), query)
    if name == "find_mapping_candidates":
        if args.get("node_id") not in (None, ""):
            return core.call(ins.h_node_mapping_suggestions, (str(args["node_id"]),), query)
        for k in ("min_score", "limit"):
            if args.get(k) not in (None, ""):
                query[k] = _qs(args[k])
        return core.call(ins.h_mapping_candidates, (), query)
    if name == "import_project":
        doc = args.get("document")
        if isinstance(doc, str):
            doc = json.loads(doc)
        return core.call(core.h_import, (), query, doc)
    groups = tuple(str(args.pop(p)) for p in t["path"])
    for k in t["query"]:
        if args.get(k) not in (None, ""):
            query[k] = _qs(args.pop(k))
    body = None
    if t["body"]:
        body = {k: v for k, v in args.items() if v is not None}
        body["actor"] = actor
    return core.call(t["fn"], groups, query, body)


def result_text(res):
    if isinstance(res, tuple):
        res = res[1]
    if isinstance(res, core.Raw):
        return res.body if isinstance(res.body, str) else res.body.decode("utf-8", "replace")
    return json.dumps(res, ensure_ascii=False, default=str)


INSTRUCTIONS = (
    "Flow KB is a knowledge base of data workflows for one client site. The unit of work is a PROCESS (older tools and "
    "clients call it a project; list_processes / list_projects and process_id / project_id are the same thing). A process "
    "holds a flowchart of nodes (input, process step, output, check, verification, human_validation, delivery) joined by "
    "edges. Inputs have data sources (Excel / manual, moving to DB, DB connection, eliminated). Checks are permanent "
    "reconciliations; verifications prove an automated replacement matches the old Excel process over several periods, "
    "then are signed off and archived. Runs store a pass / fail per period, both sides compared (node, exact file or SQL) "
    "and row-level results. Nodes carry typed links (code, input / reference / validation / output files, docs). "
    "Across processes: list_source_usage ranks the data inputs by the processes, outputs and checks they feed, "
    "get_process_overview shows each process collapsed to one node with its inputs, get_process_chain shows which process feeds "
    "which (record it with link_input_to_process, or fed_by on create_source / update_source, when an input is an output of "
    "another process), system_rollup counts the input sheets per "
    "upstream system (SAP, TM1, Cognos, a warehouse; manual vs automated), and list_mappings / "
    "find_mapping_candidates / create_mapping / attach_mapping manage reusable labelled mappings (search the library "
    "before building a new lookup; attach the stale-mapping check node as role coverage_check). "
    "Upstream systems are shared nodes (list_systems / create_system / connect_systems): an input sheet (Excel, manual) or a "
    "warehouse table is supplied from one or more systems (create_source / update_source systems=[...], or "
    "link_sources_to_systems), the supplying team is provided_by and the extract_method says how it arrives. When an Excel "
    "input is replaced by a warehouse feed, pass via_system to replace_source so the lineage back to SAP is kept. "
    "Every input also has a maturity stage: red = a sheet in the reference Excel workbook, amber = a standalone file on SharePoint, "
    "green = a database table (get_input_maturity / set_input_maturity / list_input_maturity / maturity_summary); new inputs "
    "from the reference workbook are red, and only move one forward once it really has. "
    "Reference workbooks are for assessment and validation only: an automated process never reads one at run time (there is no "
    "reference once it is automated), so a red input must first come from an input file or a database; from a reference only "
    "mappings (into the process's Excel config) and transformation rules (into code) are taken, never figures. "
    "Drill-down (schema 8): a node can sit inside another (parent_node_id). An Excel workbook is mapped as ONE node at the "
    "top level, fed by placeholder input nodes for the source systems behind it; inside it each sheet, VBA module and "
    "Power Query is a sub-node, and edges between them carry data (mechanism such as VLOOKUP / SUMIFS / pivot / "
    "Power Query merge / VBA, lookup and criteria keys, returned or aggregated columns). apply_workbook_map writes that "
    "graph from tools/map_workbook.py output; fill the placeholders from documentation with update_node. "
    "Script names follow process_ / check_ / report_ / verify_ and are recorded as code links on the matching node. "
    "Start with get_schema and list_processes. Your changes are logged as 'proposed' in the review queue until a person "
    "approves them. When documenting ownership, owners, approvers, contacts or validators, record staff and role-holder "
    "names and work email addresses in the existing owner, contact, email, recipient or address fields, or in notes if "
    "those fields are absent. Do not store home addresses, personal phone numbers, government or employee IDs, health or "
    "salary data. Never send credentials.")


# ----------------------------------------------------------------------------------------------- ASGI wiring
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}
TOKEN_FILE = "mcp-token"


def local_token(data_dir):
    """The MCP token for this local install: FLOWKB_MCP_TOKEN if set, otherwise data/mcp-token, created on first run
    with a random value (owner-only permissions). The value is never printed; read it from the file."""
    env = os.getenv("FLOWKB_MCP_TOKEN", "").strip()
    if env:
        return env
    path = os.path.join(str(data_dir), TOKEN_FILE)
    try:
        tok = open(path, encoding="utf-8").read().strip()
        if len(tok) >= MIN_TOKEN_LEN:
            return tok
    except FileNotFoundError:
        pass
    tok = secrets.token_urlsafe(48)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    print("Flow KB: generated an MCP token in %s (export FLOWKB_MCP_TOKEN from that file for agents)" % path, flush=True)
    return tok


def _host_name(h):
    h = (h or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class McpEndpoint(object):
    """ASGI app for /mcp: bearer-token check, optional Origin allow-list, then the SDK's session manager."""

    def __init__(self, token):
        self.token = token
        self.allowed_origins = {o.strip().rstrip("/") for o in os.getenv("FLOWKB_MCP_ALLOWED_ORIGINS", "").split(",")
                                if o.strip()}
        self.server = Server("flow-kb", version=core.APP_VERSION, title="Flow KB",
                             instructions=INSTRUCTIONS, on_list_tools=self._list_tools, on_call_tool=self._call_tool)
        self.manager = StreamableHTTPSessionManager(app=self.server, stateless=True, json_response=True)
        self._defs = None

    async def _list_tools(self, ctx, params):
        if self._defs is None:
            self._defs = [types.Tool(name=d["name"], description=d["description"], inputSchema=d["inputSchema"],
                                     annotations=types.ToolAnnotations(**d["annotations"])) for d in tool_defs()]
        return types.ListToolsResult(tools=self._defs)

    async def _call_tool(self, ctx, params):
        actor = None
        try:
            actor = ctx.request.headers.get("x-flowkb-actor") if ctx.request is not None else None
        except Exception:
            actor = None
        try:
            res = await anyio.to_thread.run_sync(run_tool, params.name, params.arguments or {}, actor)
            return types.CallToolResult(content=[types.TextContent(type="text", text=result_text(res))], isError=False)
        except core.ApiError as e:
            msg = "Error %d: %s" % (e.status, e.message)
        except (ValueError, TypeError, KeyError) as e:
            msg = "Bad request: %s" % e
        except core.sqlite3.IntegrityError as e:
            msg = "Constraint failed: %s" % e
        return types.CallToolResult(content=[types.TextContent(type="text", text=msg)], isError=True)

    async def _reply(self, send, status, obj, extra=()):
        body = json.dumps(obj).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
                    + list(extra)})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if scope.get("method") == "GET":   # no server-initiated SSE stream: stateless, JSON responses only
            return await self._reply(send, 405, {"error": "Use POST (Streamable HTTP, JSON responses)"},
                                     [(b"allow", b"POST, DELETE")])
        if _host_name(headers.get("host", "")) not in LOOPBACK_NAMES:
            return await self._reply(send, 421, {"error": "This local-only build only answers on 127.0.0.1 / localhost"})
        origin = headers.get("origin")
        if origin and origin.rstrip("/") not in self.allowed_origins:
            return await self._reply(send, 403, {"error": "Origin not allowed"})
        auth = headers.get("authorization", "")
        presented = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not hmac.compare_digest(presented.encode("utf-8"), self.token.encode("utf-8")):
            return await self._reply(send, 401, {"error": "Missing or invalid bearer token"},
                                     [(b"www-authenticate", b'Bearer realm="flow-kb"')])
        await self.manager.handle_request(scope, receive, send)


def build(token=None):
    """Return (endpoint, status message). endpoint is None when MCP is disabled."""
    token = token if token is not None else os.getenv("FLOWKB_MCP_TOKEN", "")
    if not token:
        return None, "MCP disabled (FLOWKB_MCP_TOKEN is not set)"
    core.refuse_placeholder_secret("FLOWKB_MCP_TOKEN", token)
    if SDK_ERROR:
        return None, "MCP disabled: the mcp package is not available (%s)" % SDK_ERROR
    if len(token) < MIN_TOKEN_LEN:
        return None, "MCP disabled: FLOWKB_MCP_TOKEN must be at least %d characters" % MIN_TOKEN_LEN
    return McpEndpoint(token), "MCP enabled at /mcp (%d tools)" % len(TOOLS)
