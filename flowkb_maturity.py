"""
Flow KB input maturity (schema 6).

Every data input goes through three stages, shown as red / amber / green:

    red    a sheet inside the reference Excel workbook the client provided (the process is first built straight off it)
    amber  a standalone file saved to SharePoint, where the automations pick it up
    green  a table read straight from a database or warehouse (schema.table, optionally linked to a system such as BigQuery)

The stage lives on the input's data source (the `sources` row), so every input node that points at it shows the same colour.
Moving an input between stages is recorded in `source_maturity_history` (who, when, why) so progress is visible, and it is
logged as an event: a change made through MCP shows up in the review queue as proposed, like every other agent write.

This module: get / set one input's stage, list inputs by stage, and the by-process / by-system / by-team summary.
"""
import json

import flowkb_core as core
import flowkb_insights as ins
from flowkb_core import ApiError

_MISSING = object()
NEXT_STEP = {"red": "Save the sheet as its own file on SharePoint (amber), then point the automation at that file.",
             "amber": "Read the table straight from the database (green): record the connection and schema.table.",
             "green": None}


def _opt(v):
    v = None if v is None else str(v).strip()
    return v or None


def _resolve_source(conn, g, q, b):
    "The sources row a request is about: path id, or source_id / node_id (an input node) in the body or query string."
    b = b or {}
    qv = lambda k: ((q or {}).get(k) or [None])[0]
    sid = (g[0] if g else None) or b.get("source_id") or qv("source_id")
    if sid in (None, ""):
        nid = b.get("node_id") or qv("node_id")
        if nid in (None, ""):
            raise ApiError(400, "source_id or node_id (an input node) is required")
        n = core.get_node_row(conn, nid)
        if n["type"] != "input" or not n["source_id"]:
            raise ApiError(400, "Node %s is not an input with a data source" % nid)
        sid = n["source_id"]
    return core.get_source_row(conn, sid)


def _history(conn, sid):
    return [{"id": h["id"], "from": h["from_stage"], "to": h["to_stage"], "note": h["note"], "by": h["changed_by"],
             "at": h["changed_at"], "location": core.loads(h["location"], None),
             "kind": "added" if h["from_stage"] is None else ("moved" if h["from_stage"] != h["to_stage"] else "updated"),
             "direction": None if h["from_stage"] in (None, h["to_stage"]) else (
                 "forward" if core.MATURITY_RANK[h["to_stage"]] > core.MATURITY_RANK[h["from_stage"]] else "back")}
            for h in conn.execute("SELECT * FROM source_maturity_history WHERE source_id = ? ORDER BY id DESC", (sid,))]


def _present(conn, s):
    SG = core.load_system_graph(conn)
    v = core.maturity_view(s, SG)
    nodes = [dict(r) for r in conn.execute("SELECT id, title, status FROM nodes WHERE source_id = ? AND type = 'input' "
                                           "ORDER BY created_at, rowid", (s["id"],))]
    v.update({"source_id": s["id"], "name": s["name"], "process_id": s["project_id"], "project_id": s["project_id"],
              "source_kind": s["source_kind"], "node_ids": [n["id"] for n in nodes],
              "workbook": s["maturity_workbook"], "sheet": s["maturity_sheet"], "url": s["maturity_url"],
              "connection": s["maturity_connection"], "system_id": s["maturity_system_id"], "table": s["db_target"],
              "next_step": NEXT_STEP[v["maturity"]] if v["maturity_active"] else None})
    return v


def h_get_maturity(conn, g, q, b):
    s = _resolve_source(conn, g, q, b)
    v = _present(conn, s)
    v["process"] = conn.execute("SELECT name FROM projects WHERE id = ?", (s["project_id"],)).fetchone()["name"]
    v["history"] = _history(conn, s["id"])
    return v


def h_set_maturity(conn, g, q, b):
    """Set an input's stage and / or its location. Stage: red | amber | green. Location depends on the stage: workbook + sheet (red),
    url (amber), table (schema.table) + connection + system (green). Anything omitted is left as it was. note explains the move."""
    b = b or {}
    s = _resolve_source(conn, g, q, b)
    actor = core.actor_of(q, b)
    pick = lambda *ks: next((b[k] for k in ks if k in b), _MISSING)
    raw = {}
    for col, keys in (("maturity", ("stage", "maturity")), ("maturity_workbook", ("workbook", "maturity_workbook")),
                      ("maturity_sheet", ("sheet", "maturity_sheet")), ("maturity_url", ("url", "sharepoint_url", "maturity_url")),
                      ("maturity_connection", ("connection", "maturity_connection")),
                      ("maturity_system_id", ("system", "system_id", "maturity_system_id")), ("db_target", ("table", "db_target"))):
        v = pick(*keys)
        if v is not _MISSING:
            raw[col] = v
    if "maturity" in raw and raw["maturity"] in (None, ""):
        raise ApiError(400, "stage must be one of: " + ", ".join(core.MATURITY_STAGES))
    f = core.clean_source(conn, s["project_id"], raw, partial=True)
    if "maturity" in raw and "maturity" not in f:
        raise ApiError(400, "stage must be one of: " + ", ".join(core.MATURITY_STAGES))
    for k in ("maturity_url",):
        if f.get(k) and len(f[k]) > 2000:
            raise ApiError(400, "url is too long")
    res = core.set_maturity(conn, s, f, actor, note=b.get("note"))
    s = core.get_source_row(conn, s["id"])
    out = _present(conn, s)
    out["result"] = "unchanged" if res is None else ("moved" if res["from"] != res["to"] else "updated")
    out["from"] = res["from"] if res else None
    warn = []
    if out["maturity_incomplete"]:
        warn.append({"amber": "No SharePoint path or URL recorded for this file yet (set url).",
                     "green": "No schema.table recorded for this input yet (set table)."}[out["maturity"]])
    out["warnings"] = warn
    out["history"] = _history(conn, s["id"])[:5]
    core.touch_project(conn, s["project_id"])
    return out


def _rows(conn, pid=None):
    m = core.compute_migration(conn, pid)
    return m["sources"], m["projects"]


def _compact(r):
    return {"source_id": r["id"], "name": r["name"], "process_id": r["project_id"], "process": r["project_name"],
            "stage": r["maturity"], "label": r["maturity_short"], "location": r["maturity_location"],
            "incomplete": r["maturity_incomplete"], "systems": r["systems"], "team": r["provided_by"],
            "source_kind": r["source_kind"], "node_ids": r["node_ids"], "downstream_outputs": r["downstream_outputs"],
            "changed_at": r["maturity_changed_at"], "changed_by": r["maturity_changed_by"],
            "next_step": NEXT_STEP[r["maturity"]] if r["maturity_active"] else None}


def _group(rows, keyfn, label):
    out = {}
    for r in rows:
        for k in keyfn(r) or ["(not recorded)"]:
            out.setdefault(k, []).append(r)
    res = []
    for k, rs in out.items():
        res.append(dict(core.maturity_counts(rs), **{label: k}))
    res.sort(key=lambda d: (-(d["red"] + d["amber"]), d[label].lower()))
    return res


def summarise(conn, pid=None):
    rows, projects = _rows(conn, pid)
    live = [r for r in rows if r["maturity_active"]]
    return {"overall": core.maturity_counts(rows),
            "by_process": [dict(core.maturity_counts([r for r in rows if r["project_id"] == p["id"]]), process_id=p["id"],
                                process=p["name"]) for p in projects],
            "by_system": _group(live, lambda r: r["systems"], "system"),
            "by_team": _group(live, lambda r: [r["provided_by"]] if r["provided_by"] else None, "team"),
            "stages": [{"stage": k, "label": core.MATURITY_LABELS[k], "short": core.MATURITY_SHORT[k]}
                       for k in core.MATURITY_STAGES]}, rows


def h_maturity_summary(conn, g, q, b):
    "Counts of red / amber / green inputs overall, per process, per upstream system and per supplying team."
    pid = (q.get("process_id") or q.get("project_id") or [None])[0]
    res, _ = summarise(conn, int(pid) if pid not in (None, "") else None)
    return res


def h_list_maturity(conn, g, q, b):
    """Inputs with their stage and location, filtered by process / stage / system / team, plus the summary."""
    qv = lambda k: ((q or {}).get(k) or [None])[0]
    pid = qv("process_id") or qv("project_id")
    summary, rows = summarise(conn, int(pid) if pid not in (None, "") else None)
    stage = qv("stage")
    if stage not in (None, ""):
        st = core.norm_maturity(stage)
        if not st:
            raise ApiError(400, "stage must be one of: " + ", ".join(core.MATURITY_STAGES))
        rows = [r for r in rows if r["maturity"] == st]
    if not ins._flag(q or {}, "include_eliminated"):
        rows = [r for r in rows if r["maturity_active"]]
    if ins._flag(q or {}, "incomplete"):
        rows = [r for r in rows if r["maturity_incomplete"]]
    sysq = (qv("system") or "").strip().lower()
    if sysq:
        rows = [r for r in rows if any(x.lower() == sysq for x in r["systems"])]
    t = (qv("q") or "").strip().lower()
    if t:
        rows = [r for r in rows if t in " ".join([r["name"], r["project_name"], r["maturity_location"] or ""]).lower()]
    rows.sort(key=lambda r: (core.MATURITY_RANK[r["maturity"]], -(r["downstream_outputs"] or 0), r["name"].lower()))
    return {"summary": summary["overall"], "by_process": summary["by_process"], "inputs": [_compact(r) for r in rows],
            "legend": summary["stages"]}
