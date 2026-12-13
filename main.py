"""
Flow KB (FastHTML edition), LOCAL-ONLY build - Data Strategy Limited data-workflow knowledge base
(one site per client; a site holds many processes).

    python main.py     ->  http://127.0.0.1:5001

No login, no password, no rate limit, no hosting config. Listens on a loopback address only and refuses any other.
Data is kept in data/flowkb.db next to this file. Never deploy this folder to a server.
The MCP endpoint (/mcp) still needs a bearer token: FLOWKB_MCP_TOKEN, or one generated into data/mcp-token on first run.
"""
import json
import os
import sys
import traceback
from pathlib import Path

from fasthtml.common import *
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse as JSONResp, RedirectResponse, Response
from starlette.routing import Route

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def pick_local_host():
    """This build has no login, so it only ever binds a loopback address."""
    host = os.getenv("FLOWKB_HOST", "").strip() or "127.0.0.1"
    if host not in LOOPBACK_HOSTS:
        sys.exit(
            "\n  This local-only build of Flow KB has no login, so it will not listen on %s.\n"
            "  It only binds 127.0.0.1 (this machine). Unset FLOWKB_HOST, or set it to 127.0.0.1.\n" % host
        )
    return host


HOST = pick_local_host()   # checked before anything else starts

import flowkb_core as core  # noqa: E402
import flowkb_insights as ins  # noqa: E402
import flowkb_systems as sysm  # noqa: E402
import flowkb_maturity as mat  # noqa: E402
import flowkb_chain as chain  # noqa: E402

core.init_db()   # creates data/flowkb.db and seeds the example project on first run

import mcp_server  # noqa: E402

# MCP endpoint (/mcp): always behind a bearer token, even locally, so other programs and web pages on this machine
# cannot drive it. FLOWKB_MCP_TOKEN if set, otherwise a random token kept in data/mcp-token (never printed).
MCP, MCP_STATUS = mcp_server.build(mcp_server.local_token(DATA))
print("Flow KB: " + MCP_STATUS, flush=True)


async def lifespan(app):
    "Runs the MCP SDK's session manager for the life of the app (no-op when MCP is disabled)."
    if MCP is None:
        yield
    else:
        async with MCP.manager.run():
            yield


# --------------------------------------------------------------------------- local guard (no login)
def _host_name(h):
    h = (h or "").strip().lower()
    if h.startswith("["):                      # [::1]:5001
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def local_guard(req, sess):
    # DNS-rebinding guard: a web page on some other domain that re-points its name at 127.0.0.1 would still send its
    # own Host header, so only loopback host names are served.
    if _host_name(req.headers.get("host", "")) not in LOOPBACK_HOSTS:
        return JSONResp({"error": "This local-only build only answers on 127.0.0.1 / localhost"}, status_code=421)
    # No login. State-changing API calls must still be JSON (forces a CORS preflight for cross-site requests).
    if req.url.path.startswith("/api/") and req.method in ("POST", "PATCH", "PUT"):
        if "application/json" not in req.headers.get("content-type", ""):
            return JSONResp({"error": "Content-Type must be application/json"}, status_code=415)


async def bad_json(req, exc):
    # FastHTML parses JSON bodies before handlers run; turn malformed JSON into a clean 400.
    return JSONResp({"error": "Request body is not valid JSON"}, status_code=400)


app, rt = fast_app(
    exception_handlers={json.JSONDecodeError: bad_json},
    before=Beforeware(local_guard, skip=[r"/favicon\.ico", r"/mcp"]),   # /mcp has its own host, origin and bearer checks
    lifespan=lifespan,
    pico=False, surreal=False,
    static_path=str(HERE / "static"),
    secret_key=os.urandom(32).hex(),   # FastHTML requires one internally; random, in memory, never used for login
    title="Flow KB · Data Strategy Limited",
)

class NoStaleAssets:
    """Browsers may keep an old app.js / style.css for days when a response has no Cache-Control (a phone once
    ran the first release's script against a current server). The page now links /app.js?v=<version>, and these
    headers make the browser re-check the page and the static files on every load (a cheap 304 when unchanged)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or path.startswith(("/api/", "/mcp")):
            return await self.app(scope, receive, send)

        async def send2(msg):
            if msg["type"] == "http.response.start" and msg.get("status") in (200, 304):
                headers = [(k, v) for k, v in msg.get("headers", []) if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"no-cache"))
                msg = {**msg, "headers": headers}
            await send(msg)
        await self.app(scope, receive, send2)


app.add_middleware(NoStaleAssets)

FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' "
           "height='16' rx='3' fill='%230f172a'/%3E%3Cpath d='M3 4h4v3H3zM9 9h4v3H9z' fill='%2360a5fa'/%3E%3C/svg%3E")

# --------------------------------------------------------------------------- main page
EDGE_SVG = NotStr("""<svg id="edges" xmlns="http://www.w3.org/2000/svg"><defs>
<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#64748b"/></marker>
<marker id="arrowV" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#7c3aed"/></marker>
<marker id="arrowSys" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#94a3b8"/></marker>
<marker id="arrowProc" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#7c3aed"/></marker>
<marker id="arrowSel" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#0ea5e9"/></marker>
</defs><g id="edgeLayer" transform="translate(10000,10000)"></g><path id="tempEdge" d="" transform="translate(10000,10000)"/></svg>""")


def toolbar():
    add = lambda t, label, tip: Button(label, cls=f"add-node t-{t}", data_type=t, title=tip)
    return Header(
        Div(Span("◆", cls="logo"), " Flow KB ", Small(core.SITE_CLIENT or "Data Strategy Limited", id="siteName", title="Data Strategy Limited · Flow KB"), cls="brand"),
        Div(Select(id="projectSelect", title="Switch process"),
            Button("＋ New process", id="btnNew", cls="primary",
                   title="Start a new process (blank, starter skeleton, or seeded from an earlier process)"),
            Div(Button("Process ▾", id="btnProjectMenu", title="Rename, duplicate or delete this process"),
                Div(Button("Rename process…", id="btnRename"),
                    Button("Duplicate process…", id="btnDuplicate"),
                    Button("Start new process from this one…", id="btnSeedFrom"),
                    Hr(), Button("Delete process…", id="btnDeleteProject", cls="danger-ghost"),
                    cls="menu-items", id="projectMenu"), cls="menu"),
            cls="group"),
        Div(add("input", "Input", "Add an input data node (a data source)"), add("process", "Step", "Add a process step node (one step inside this process)"),
            add("output", "Output", "Add an output / artifact node"),
            add("check", "Check", "Add a check: a reconciliation that is part of every run"),
            add("verification", "Verify", "Add a verification: proves the automation matches the old Excel (parallel run)"),
            add("human_validation", "Human", "Add a human validation step (a person or team who reviews the output)"),
            add("delivery", "Delivery", "Add a delivery: who receives the outputs when they run"),
            cls="group add"),
        Div(Button("Chain", id="btnChain", title="Process chain: collapse every process into one node to see which process feeds which; click a process to expand it"),
            Button("Overview", id="btnOverview", title="Every process as one node, with the data inputs that feed it"),
            Button("Inputs", id="btnInputs", title="Which data inputs feed which processes: the most useful data sources"),
            Button("Systems", id="btnSystems", title="Upstream systems (SAP, TM1, Cognos, a data warehouse): what feeds what, and how many sheets come from each"),
            Button("Mappings", id="btnMappings", title="Reusable, labelled mappings shared between processes"),
            Button("Sources", id="btnSources", title="Data-source migration view: what is still on Excel and what to move next"),
            Button("Review", Span("", id="reviewBadge", cls="badge", hidden=True), id="btnReview",
                   title="Agent changes to review"), cls="group"),
        Div(Button("Tidy", id="btnTidy", title="Auto-arrange nodes left to right"),
            Button("Fit", id="btnFit", title="Zoom to fit"),
            Button("−", id="btnZoomOut", title="Zoom out"), Button("＋", id="btnZoomIn", title="Zoom in"), cls="group"),
        Div(Div(Button("Export ▾", id="btnExport"),
                Div(Button("Markdown report (template sections)", data_export="markdown"),
                    Button("Mermaid flowchart", data_export="mermaid"),
                    Button("Process JSON", data_export="json"), Hr(),
                    Button("Backup of all processes (JSON)", data_export="all"),
                    cls="menu-items", id="exportMenu"), cls="menu"),
            Button("Import", id="btnImport", title="Import a Flow KB JSON export or backup"),
            Input(type="file", id="importFile", accept=".json,application/json", hidden=True),
            Button("Search KB", id="btnSearch", title="Search across all processes"),
            Button("SQL", id="btnSql", title="Run read-only SQL queries against the knowledge base"), cls="group"),
        Div(Div("✓ Saved", id="saveStatus", cls="status ok", title="Every change is saved automatically"),
            cls="tb-right"),
        id="toolbar")


@rt("/")
def get():
    return (Title("Flow KB · Data Strategy Limited"), Link(rel="icon", href=FAVICON),
            Link(rel="stylesheet", href=f"/style.css?v={core.APP_VERSION}"),
            toolbar(),
            Main(Div(Div(Div(EDGE_SVG, Div(id="nodeLayer"), id="world"),
                     Div(H2("Start mapping the workflow"),
                         P("Add an ", B("Output"), " for the month-end artifact, then work backwards: the ", B("Step"),
                           " steps, the ", B("Input data"), " they use, the ", B("Checks"), " and ", B("Human validation"),
                           " steps, and a ", B("Delivery"), " for who receives it."),
                         P("Type directly on a node to name it, drag the ", B("●"),
                           " handle onto another node to connect them, and use the panel on the right for details."),
                         id="emptyHint", hidden=True),
                     Div(Span("Input", cls="lg t-input"), Span("Step", cls="lg t-process"),
                         Span("Output", cls="lg t-output"), Span("Check", cls="lg t-check"),
                         Span("Verification", cls="lg t-verification"), Span("Human validation", cls="lg t-human_validation"),
                         Span("Delivery", cls="lg t-delivery"), Span("Excel left", cls="lg excel-left"),
                         Span("Red: ref. Excel", cls="lg rag-red", title="Input is a sheet inside the reference Excel workbook"),
                         Span("Amber: SharePoint", cls="lg rag-amber", title="Input is a standalone file on SharePoint"),
                         Span("Green: database", cls="lg rag-green", title="Input is read straight from a database table"),
                         Span("100%", cls="zoom", id="zoomLabel"), id="legend"),
                     Div(id="phaseStrip"), Div(id="retiredCard", hidden=True), Div(id="drillBar", hidden=True),
                     id="canvas", tabindex="0"),
                 Div(id="sourcesPane", hidden=True), Div(id="overview", hidden=True), Div(id="chain", hidden=True), id="centre"),
                 Aside(id="panel")),
            Div(Div(id="modal", role="dialog", aria_modal="true"), id="modalBackdrop", hidden=True),
            Div(id="toast", hidden=True),
            Script(src=f"/layout.js?v={core.APP_VERSION}"),
            Script(src=f"/app.js?v={core.APP_VERSION}"))


# --------------------------------------------------------------------------- JSON API
def _dispatch(fn, groups, query, body):
    return core.call(fn, groups, query, body)   # same code path as the MCP tools


def api(path, method, fn, alias=""):
    "Register core handler `fn` as a FastHTML route; path params are passed through as strings."
    async def handler(req: Request):
        try:
            body = None
            if method in ("post", "patch", "put"):
                raw = await req.body()
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        return JSONResp({"error": "Request body is not valid JSON"}, status_code=400)
            groups = tuple(str(v) for v in req.path_params.values())
            query = {k: req.query_params.getlist(k) for k in req.query_params.keys()}
            # Agents identify themselves with an X-FlowKB-Actor header; their changes go to the review queue.
            query["_actor"] = [req.headers.get("x-flowkb-actor", "")]
            result = await run_in_threadpool(_dispatch, fn, groups, query, body)
        except core.ApiError as e:
            return JSONResp({"error": e.message}, status_code=e.status)
        except (ValueError, TypeError, KeyError) as e:
            return JSONResp({"error": "Bad request: %s" % e}, status_code=400)
        except core.sqlite3.IntegrityError as e:
            return JSONResp({"error": "Constraint failed: %s" % e}, status_code=400)
        except Exception as e:  # pragma: no cover
            traceback.print_exc()
            return JSONResp({"error": "Server error: %s" % e}, status_code=500)
        status = 200
        if isinstance(result, tuple):
            status, result = result
        if isinstance(result, core.Raw):
            headers = {"Cache-Control": "no-store"}
            if req.query_params.get("download") == "1" and result.filename:
                from urllib.parse import quote
                headers["Content-Disposition"] = "attachment; filename*=UTF-8''%s" % quote(result.filename)
            return Response(result.body, status_code=status, media_type=result.content_type, headers=headers)
        return JSONResp(result, status_code=status, headers={"Cache-Control": "no-store"})
    handler.__name__ = "api_%s_%s%s" % (method, fn.__name__, alias)
    app.route(path, methods=[method])(handler)


for _path, _method, _fn in [
    ("/api/health", "get", core.h_health),
    ("/api/schema", "get", core.h_schema),
    ("/api/clients", "get", core.h_clients),
    ("/api/projects", "get", core.h_list_projects),
    ("/api/projects", "post", core.h_create_project),
    ("/api/projects/{pid:int}", "get", core.h_get_project),
    ("/api/projects/{pid:int}", "patch", core.h_update_project),
    ("/api/projects/{pid:int}", "delete", core.h_delete_project),
    ("/api/projects/{pid:int}/duplicate", "post", core.h_duplicate_project),
    ("/api/projects/{pid:int}/nodes", "post", core.h_create_node),
    ("/api/projects/{pid:int}/edges", "post", core.h_create_edge),
    ("/api/projects/{pid:int}/layout", "put", core.h_layout),
    ("/api/projects/{pid:int}/workbook-map", "post", core.h_apply_workbook_map),   # schema 8: workbook drill-down
    ("/api/projects/{pid:int}/export", "get", core.h_export),
    ("/api/export-all", "get", core.h_export_all),
    ("/api/import", "post", core.h_import),
    ("/api/nodes/{nid}", "get", core.h_get_node),
    ("/api/nodes/{nid}", "patch", core.h_update_node),
    ("/api/nodes/{nid}", "delete", core.h_delete_node),
    ("/api/edges/{eid}", "patch", core.h_update_edge),
    ("/api/edges/{eid}", "delete", core.h_delete_edge),
    ("/api/search", "get", core.h_search),
    # data sources and the migration view
    ("/api/projects/{pid:int}/sources", "get", core.h_list_sources),
    ("/api/projects/{pid:int}/sources", "post", core.h_create_source),
    ("/api/sources/{sid:int}", "get", core.h_get_source),
    ("/api/sources/{sid:int}", "patch", core.h_update_source),
    ("/api/sources/{sid:int}", "delete", core.h_delete_source),
    ("/api/sources/{sid:int}/replace", "post", core.h_replace_source),
    ("/api/sources/{sid:int}/eliminate", "post", core.h_eliminate_source),
    ("/api/sources/{sid:int}/fed-by", "post", core.h_link_process_feed),       # schema 7: fed by another process
    ("/api/sources/{sid:int}/maturity", "get", mat.h_get_maturity),
    ("/api/sources/{sid:int}/maturity", "patch", mat.h_set_maturity),
    ("/api/sources/{sid:int}/maturity", "put", mat.h_set_maturity),
    ("/api/maturity", "get", mat.h_list_maturity),
    ("/api/maturity/summary", "get", mat.h_maturity_summary),
    ("/api/projects/{pid:int}/settings", "get", core.h_get_settings),
    ("/api/projects/{pid:int}/settings", "patch", core.h_update_settings),
    ("/api/projects/{pid:int}/migration", "get", core.h_migration),
    ("/api/migration", "get", core.h_migration_all),
    # check / verification runs and the verification lifecycle
    ("/api/nodes/{nid}/runs", "get", core.h_list_runs),
    ("/api/nodes/{nid}/runs", "post", core.h_add_run),
    ("/api/nodes/{nid}/signoff", "post", core.h_signoff),
    ("/api/nodes/{nid}/archive", "post", core.h_archive),
    ("/api/nodes/{nid}/reopen", "post", core.h_reopen),
    # delivery
    # links on nodes
    ("/api/nodes/{nid}/links", "get", core.h_list_links),
    ("/api/nodes/{nid}/links", "post", core.h_add_link),
    ("/api/links/{lid:int}", "patch", core.h_update_link),
    ("/api/links/{lid:int}", "delete", core.h_delete_link),
    # one run: sides, summary, row-level results (paged, filtered, CSV)
    ("/api/runs/{rid:int}", "get", core.h_get_run),
    ("/api/runs/{rid:int}", "delete", core.h_delete_run),
    ("/api/runs/{rid:int}/rows", "get", core.h_run_rows),
    ("/api/runs/{rid:int}/rows/csv", "get", core.h_run_rows_csv),   # not *.csv: FastHTML serves static files by extension
    ("/api/nodes/{nid}/delivery", "post", core.h_add_delivery),
    ("/api/nodes/{nid}/recipients", "get", core.h_list_recipients),
    ("/api/nodes/{nid}/recipients", "post", core.h_add_recipient),
    ("/api/recipients/{rid:int}", "patch", core.h_update_recipient),
    ("/api/recipients/{rid:int}", "delete", core.h_delete_recipient),
    # lifecycle events / agent changes to review
    ("/api/projects/{pid:int}/events", "get", core.h_project_events),
    ("/api/projects/{pid:int}/events/approve-all", "post", core.h_approve_all),
    ("/api/events", "get", core.h_all_events),
    ("/api/events/{eid:int}/approve", "post", core.h_approve_event),
    ("/api/sql", "post", core.h_sql),
    # cross-process views (schema 5): data sources, process overview, reusable mappings
    ("/api/source-usage", "get", ins.h_source_usage),
    ("/api/source-usage/confirm", "post", ins.h_confirm_source_match),
    ("/api/source-usage/unlink", "post", ins.h_unlink_source_match),
    ("/api/source-groups/{cid:int}", "patch", ins.h_update_source_group),
    ("/api/overview", "get", ins.h_overview),
    # cross-process lineage (schema 7): inputs fed by another process, and the process chain derived from them
    ("/api/process-chain", "get", chain.h_process_chain),
    ("/api/process-feeds", "post", core.h_link_process_feed),
    # upstream systems (schema 5): shared nodes the inputs come from, feeds between them, bulk link, rollup by system
    ("/api/systems", "get", sysm.h_list_systems),
    ("/api/systems", "post", sysm.h_create_system),
    ("/api/systems/rollup", "get", sysm.h_system_rollup),
    ("/api/systems/feeds", "post", sysm.h_connect_systems),
    ("/api/systems/feeds/delete", "post", sysm.h_disconnect_systems),
    ("/api/systems/link-sources", "post", sysm.h_link_sources),
    ("/api/systems/{sid}", "get", sysm.h_get_system),
    ("/api/systems/{sid}", "patch", sysm.h_update_system),
    ("/api/systems/{sid}", "delete", sysm.h_delete_system),
    ("/api/mappings", "get", ins.h_list_mappings),
    ("/api/mappings", "post", ins.h_create_mapping),
    ("/api/mappings/candidates", "get", ins.h_mapping_candidates),
    ("/api/mappings/candidates/dismiss", "post", ins.h_dismiss_candidate),
    ("/api/mappings/{mid:int}", "get", ins.h_get_mapping),
    ("/api/mappings/{mid:int}", "patch", ins.h_update_mapping),
    ("/api/mappings/{mid:int}", "delete", ins.h_delete_mapping),
    ("/api/mappings/{mid:int}/uses", "post", ins.h_attach_mapping),
    ("/api/mappings/{mid:int}/detach", "post", ins.h_detach_mapping_from_node),
    ("/api/mapping-uses/{uid:int}", "delete", ins.h_detach_mapping),
    ("/api/nodes/{nid}/mapping-suggestions", "get", ins.h_node_mapping_suggestions),
]:
    api(_path, _method, _fn)
    # "process" is the user-facing word for what the database and older clients call a project: both URLs work
    if _path.startswith("/api/projects"):
        api(_path.replace("/api/projects", "/api/processes", 1), _method, _fn, alias="_p")


if MCP is not None:
    app.routes.insert(0, Route("/mcp", endpoint=MCP, methods=["GET", "POST", "DELETE"]))
else:
    @app.route("/mcp", methods=["GET", "POST", "DELETE"])
    def mcp_disabled(req: Request):
        return JSONResp({"error": MCP_STATUS}, status_code=404)


# Local only: bind a loopback address (checked at the top of this file). Override the port with FLOWKB_PORT.
PORT = int(os.getenv("FLOWKB_PORT", "5001"))
print("Flow KB: listening on %s:%d (local only)" % (HOST, PORT), flush=True)
serve(host=HOST, port=PORT, reload=False)
