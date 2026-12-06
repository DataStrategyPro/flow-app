"""
Flow KB upstream systems (schema 5).

A *system* is somewhere data really comes from: SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, a data warehouse such as
Google BigQuery. Systems are shared by every process (one SAP per site) and can feed each other (SAP -> BigQuery), so the
lineage is a small graph of any depth:

    system(s)  ->  the input (an Excel extract, or a warehouse table)  ->  the process

An input is *supplied from* one or more systems (source_origins). The input itself says how it arrives: an Excel sheet is
manual; a database input is automated. The supplying team and the extract method are properties of the input. Because the
links hang off the input record, replacing an Excel extract with a warehouse feed keeps the lineage back to the original system.

This module: system CRUD and feeds, bulk link, and the by-system rollup ("SAP feeds 6 manual sheets across 4 processes;
2 already go via Google BigQuery").
"""
import json
from collections import deque

import flowkb_core as core
import flowkb_insights as ins
from flowkb_core import ApiError, now, row_dict

ROUTES = {"excel": "manual", "mixed": "manual", "moving": "moving", "db": "automated", "eliminated": "eliminated"}


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _procs(n):
    return "1 process" if n == 1 else "%d processes" % n


def _opt(v):
    v = None if v is None else str(v).strip()
    return v or None


def _system_row(conn, ref):
    "A systems row from an id or a name; ApiError when it does not exist."
    if ref in (None, ""):
        raise ApiError(400, "A system id or name is required")
    r = conn.execute("SELECT * FROM systems WHERE id = ?", (int(ref),)).fetchone() if str(ref).strip().isdigit() else \
        conn.execute("SELECT * FROM systems WHERE name = ?", (str(ref).strip(),)).fetchone()
    if not r:
        raise ApiError(404, "System %r not found (list_systems shows the names)" % (ref,))
    return r


def _proc_context(conn, b):
    "Optional process the change was made while looking at (so an agent's proposal appears in that process's review queue)."
    pid = (b or {}).get("process_id", (b or {}).get("project_id"))
    if pid in (None, ""):
        return None
    r = conn.execute("SELECT id FROM projects WHERE id = ?", (int(pid),)).fetchone()
    return r["id"] if r else None


def _event(conn, b, actor, event, detail):
    pid = _proc_context(conn, b)
    if pid and actor != "user":
        core.log_event(conn, pid, event, actor, detail=detail)


def _feeds(G, i):
    nm = lambda ids: sorted((G["systems"][x]["name"] for x in ids), key=str.lower)
    return nm(G["up"][i]), nm(G["down"][i])


def _approved_system_names(conn):
    "Names of systems whose 'system_added' proposal a person has approved in the review queue."
    out = set()
    for e in conn.execute("SELECT detail FROM lifecycle_events WHERE event = 'system_added' AND review_state = 'approved'"):
        try:
            out.add(str((json.loads(e["detail"]) or {}).get("system", "")).lower())
        except (TypeError, ValueError, AttributeError):
            pass
    out.discard("")
    return out


def _present(conn, G, r, counts=None, approved=None):
    d = row_dict(r)
    d["kind_label"] = core.SYSTEM_KIND_LABELS.get(d["kind"], d["kind"])
    d["feeds_from"], d["feeds_to"] = _feeds(G, r["id"])
    d["feeds_from_ids"], d["feeds_to_ids"] = sorted(G["up"][r["id"]]), sorted(G["down"][r["id"]])
    # "added by agent: check it is right" stays until a person approves the agent's 'system_added' proposal in the review queue
    by_agent = d["created_by"] not in ("user", "system", "import")
    d["agent_added"] = by_agent and d["name"].lower() not in (_approved_system_names(conn) if approved is None else approved)
    direct = sum(1 for s, ids in G["links"].items() if r["id"] in ids)
    d["inputs_direct"] = direct
    d.update({"sheets": 0, "manual": 0, "moving": 0, "automated": 0, "eliminated": 0, "via_warehouse": 0, "processes_count": 0})
    if counts:
        d.update(counts.get(r["id"], {}))
    return d


def h_list_systems(conn, g, q, b):
    G = core.load_system_graph(conn)
    roll = _rollup(conn, G, all_systems=True)
    counts = {x["id"]: {k: x[k] for k in ("sheets", "manual", "moving", "automated", "eliminated", "via_warehouse", "processes_count")}
              for x in roll["systems"]}
    approved = _approved_system_names(conn)
    systems = [_present(conn, G, r, counts, approved) for r in conn.execute("SELECT * FROM systems ORDER BY name COLLATE NOCASE")]
    return {"systems": systems, "feeds": [{"id": e["id"], "from_id": e["from_id"], "to_id": e["to_id"],
                                           "from": G["systems"][e["from_id"]]["name"], "to": G["systems"][e["to_id"]]["name"],
                                           "method": e["method"], "note": e["note"]} for e in G["edges"]],
            "kinds": [{"id": k, "label": core.SYSTEM_KIND_LABELS[k]} for k in core.SYSTEM_KINDS]}


def h_get_system(conn, g, q, b):
    r = _system_row(conn, g[0])
    G = core.load_system_graph(conn)
    roll = _rollup(conn, G, only=r["id"])
    return {"system": _present(conn, G, r), "rollup": roll["systems"][0] if roll["systems"] else None}


def _fields(b, r=None):
    out = {}
    for k in ("name", "kind", "aliases", "owning_team", "contact", "description", "color", "notes"):
        if k in b:
            out[k] = b[k]
    if "name" in out:
        out["name"] = _opt(out["name"])
        if not out["name"]:
            raise ApiError(400, "name is required")
        if len(out["name"]) > 80:
            raise ApiError(400, "name is too long (80 characters)")
    if "kind" in out:
        k = str(out["kind"] or "other").strip().lower().replace(" ", "_").replace("/", "_")
        k = {"warehouse": "data_warehouse", "dwh": "data_warehouse", "bi": "reporting", "erp": "erp"}.get(k, k)
        if k not in core.SYSTEM_KINDS:
            raise ApiError(400, "kind must be one of: " + ", ".join(core.SYSTEM_KINDS))
        out["kind"] = k
    if "aliases" in out:
        al = out["aliases"]
        out["aliases"] = ", ".join(str(x).strip() for x in al if str(x).strip()) if isinstance(al, list) else str(al or "").strip()
    for k in ("owning_team", "contact", "description", "color", "notes"):
        if k in out:
            out[k] = _opt(out[k])
    if out.get("color") and not (len(out["color"]) in (4, 7) and out["color"].startswith("#")):
        raise ApiError(400, "color must look like #2563eb")
    return out


def h_create_system(conn, g, q, b):
    b = b or {}
    f = _fields(b)
    if not f.get("name"):
        raise ApiError(400, "name is required")
    if conn.execute("SELECT 1 FROM systems WHERE name = ?", (f["name"],)).fetchone():
        raise ApiError(409, "A system called %r already exists. Use update_system, or link to it." % f["name"])
    actor, ts = core.actor_of(q, b), now()
    n = conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0]
    cur = conn.execute("INSERT INTO systems(name, kind, aliases, owning_team, contact, description, color, notes, created_by, "
                       "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (f["name"], f.get("kind", "other"), f.get("aliases", ""), f.get("owning_team"), f.get("contact"),
                        f.get("description"), f.get("color") or core.SYSTEM_COLORS[n % len(core.SYSTEM_COLORS)], f.get("notes"),
                        actor, ts, ts))
    sid = cur.lastrowid
    for ref in b.get("feeds_from") or []:
        _add_feed(conn, _system_row(conn, ref)["id"], sid, None, None, actor)
    for ref in b.get("feeds_to") or []:
        _add_feed(conn, sid, _system_row(conn, ref)["id"], None, None, actor)
    _event(conn, b, actor, "system_added", {"system": f["name"], "kind": f.get("kind", "other")})
    return 201, h_get_system(conn, (str(sid),), q, None)


def h_update_system(conn, g, q, b):
    r = _system_row(conn, g[0])
    b = b or {}
    f = _fields(b)
    if "name" in f and f["name"].lower() != r["name"].lower() and \
            conn.execute("SELECT 1 FROM systems WHERE name = ? AND id <> ?", (f["name"], r["id"])).fetchone():
        raise ApiError(409, "A system called %r already exists" % f["name"])
    if f:
        sets = ", ".join("%s = ?" % k for k in f)
        conn.execute("UPDATE systems SET %s, updated_at = ? WHERE id = ?" % sets, list(f.values()) + [now(), r["id"]])
    actor = core.actor_of(q, b)
    if f:
        _event(conn, b, actor, "system_updated", {"system": f.get("name", r["name"]), "fields": sorted(f)})
    return h_get_system(conn, (str(r["id"]),), q, None)


def h_delete_system(conn, g, q, b):
    r = _system_row(conn, g[0])
    linked = conn.execute("SELECT COUNT(*) FROM source_origins WHERE system_id = ?", (r["id"],)).fetchone()[0]
    force = (q.get("force") or [""])[0] in ("1", "true", "yes") or bool((b or {}).get("force"))
    if linked and not force:
        raise ApiError(409, "%s is the origin of %d input%s. Pass force=true to remove the system and unlink them (their inputs stay)."
                       % (r["name"], linked, "" if linked == 1 else "s"))
    conn.execute("DELETE FROM systems WHERE id = ?", (r["id"],))
    return {"deleted": r["name"], "unlinked_inputs": linked}


def _add_feed(conn, a, bid, method, note, actor):
    if a == bid:
        raise ApiError(400, "A system cannot feed itself")
    G = core.load_system_graph(conn)
    if a in G["down"].get(bid, ()) or a in core.system_descendants(G, [bid]):
        raise ApiError(409, "%s already (indirectly) gets data from %s, so this feed would make a loop"
                       % (G["systems"][a]["name"], G["systems"][bid]["name"]))
    cur = conn.execute("INSERT OR IGNORE INTO system_edges(from_id, to_id, method, note, created_by, created_at) VALUES (?,?,?,?,?,?)",
                       (a, bid, method, note, actor, now()))
    if not cur.rowcount and (method or note):
        conn.execute("UPDATE system_edges SET method = COALESCE(?, method), note = COALESCE(?, note) WHERE from_id = ? AND to_id = ?",
                     (method, note, a, bid))
    return cur.rowcount


def h_connect_systems(conn, g, q, b):
    b = b or {}
    a = _system_row(conn, b.get("from", b.get("from_id")))
    t = _system_row(conn, b.get("to", b.get("to_id")))
    actor = core.actor_of(q, b)
    created = _add_feed(conn, a["id"], t["id"], _opt(b.get("method")), _opt(b.get("note")), actor)
    if created:
        _event(conn, b, actor, "system_feed_added", {"from": a["name"], "to": t["name"], "method": _opt(b.get("method"))})
    G = core.load_system_graph(conn)
    return (201 if created else 200), {"from": a["name"], "to": t["name"], "created": bool(created),
                                       "feeds_from": _feeds(G, t["id"])[0], "feeds_to": _feeds(G, a["id"])[1]}


def h_disconnect_systems(conn, g, q, b):
    b = b or {}
    a = _system_row(conn, b.get("from", b.get("from_id")))
    t = _system_row(conn, b.get("to", b.get("to_id")))
    n = conn.execute("DELETE FROM system_edges WHERE from_id = ? AND to_id = ?", (a["id"], t["id"])).rowcount
    return {"from": a["name"], "to": t["name"], "removed": bool(n)}


# --------------------------------------------------------------------------
# Linking inputs to systems (one or many)
# --------------------------------------------------------------------------
def _source_ids_from(conn, b, groups_res=None):
    ids = []
    for s in b.get("source_ids") or []:
        ids.append(int(s))
    for nid in b.get("node_ids") or []:
        r = conn.execute("SELECT source_id FROM nodes WHERE id = ?", (str(nid),)).fetchone()
        if not r:
            raise ApiError(404, "Node %s not found" % nid)
        if r["source_id"]:
            ids.append(r["source_id"])
    gids = b.get("group_ids") or b.get("groups") or []
    if gids:
        res = groups_res or ins.compute_source_usage(conn)
        by = {x["id"]: x for x in res["groups"]}
        for gid in gids:
            x = by.get(str(gid))
            if not x:
                raise ApiError(404, "Source group %s not found" % gid)
            ids += [m["source_id"] for m in x["members"]]
    seen, out = set(), []
    for i in ids:
        if i not in seen and conn.execute("SELECT 1 FROM sources WHERE id = ?", (i,)).fetchone():
            seen.add(i)
            out.append(i)
    if not out:
        raise ApiError(400, "Give source_ids, node_ids or group_ids of the inputs to change")
    return out


def h_link_sources(conn, g, q, b):
    """Bulk: link / unlink / replace the system(s) several inputs are supplied from, and optionally set their supplying team
    and extract method at the same time (the team and method belong to the extract, the system to its origin)."""
    b = b or {}
    mode = b.get("mode") or "add"
    if mode not in ("add", "replace", "remove"):
        raise ApiError(400, "mode must be add, replace or remove")
    names = b.get("systems") if b.get("systems") is not None else ([b["system"]] if b.get("system") not in (None, "") else None)
    if names is None:
        names = []
    if not isinstance(names, list):
        names = [names]
    extra = {k: b[k] for k in ("provided_by", "provider_contact", "extract_method") if k in b}
    if not names and not extra and mode != "replace":
        raise ApiError(400, "Give systems (names or ids) and/or provided_by / provider_contact / extract_method")
    actor = core.actor_of(q, b)
    sids = _source_ids_from(conn, b)
    changed = []
    for sid in sids:
        s = core.get_source_row(conn, sid)
        if names or mode == "replace":
            core.link_source_systems(conn, sid, names, actor=actor, mode=mode)
        if extra:
            cleaned = core.clean_source(conn, s["project_id"], dict(extra), partial=True)
            sets = ", ".join("%s = ?" % k for k in cleaned)
            if sets:
                conn.execute("UPDATE sources SET %s, updated_at = ? WHERE id = ?" % sets, list(cleaned.values()) + [now(), sid])
        now_sys = [r["name"] for r in conn.execute("SELECT y.name FROM source_origins o JOIN systems y ON y.id=o.system_id "
                                                   "WHERE o.source_id = ? ORDER BY y.name", (sid,))]
        core.log_event(conn, s["project_id"], "source_systems_changed", actor, source_id=sid,
                       detail={"name": s["name"], "systems": now_sys, "mode": mode, **extra})
        core.touch_project(conn, s["project_id"])
        changed.append({"source_id": sid, "name": s["name"], "process_id": s["project_id"], "systems": now_sys})
    return {"updated": len(changed), "mode": mode, "inputs": changed}


# --------------------------------------------------------------------------
# By-system rollup
# --------------------------------------------------------------------------
def _path(G, start, targets):
    "Shortest feed chain (names) from system `start` down to any of `targets`."
    prev, dq = {start: None}, deque([start])
    while dq:
        i = dq.popleft()
        if i in targets:
            chain = []
            while i is not None:
                chain.append(G["systems"][i]["name"])
                i = prev[i]
            return chain[::-1]
        for j in sorted(G["down"][i]):
            if j not in prev:
                prev[j] = i
                dq.append(j)
    return [G["systems"][start]["name"]]


def _blank():
    return {"sheets": 0, "inputs": 0, "manual": 0, "moving": 0, "automated": 0, "eliminated": 0, "via_warehouse": 0,
            "manual_hours": 0.0, "score_total": 0, "score_open": 0, "red": 0, "amber": 0, "green": 0}


def _bump(t, x, route, via):
    t["sheets"] += 1
    t["inputs"] += len(x["members"])
    for m in x["members"]:        # maturity is per input; eliminated inputs have no stage
        if m.get("maturity_active", True):
            t[m["maturity"]] += 1
    t[route] += 1
    if via and route == "automated":
        t["via_warehouse"] += 1
    if route in ("manual", "moving"):
        t["manual_hours"] = round(t["manual_hours"] + (x.get("manual_hours_month") or 0), 1)
        t["score_open"] += x["score"]
    t["score_total"] += x["score"]


def _headline(name, t, procs, wh_names):
    "e.g. 'SAP feeds 6 manual sheets across 4 processes; 2 already go via Google BigQuery.'"
    if not t["sheets"]:
        return "%s: no inputs are linked yet." % name
    txt = "%s feeds %s%s across %s" % (name, _plural(t["manual"], "manual sheet"),
                                       "" if not t["moving"] else " (+%d moving to a database)" % t["moving"], _procs(procs))
    bits = []
    if t["automated"]:
        one = t["automated"] == 1
        bits.append("%d already %s" % (t["automated"], (("goes" if one else "go") + " via " + " / ".join(wh_names))
                                       if t["via_warehouse"] and wh_names else ("comes" if one else "come") + " through a database connection"))
    if t["eliminated"]:
        bits.append("%d eliminated" % t["eliminated"])
    return txt + ("; " + "; ".join(bits) if bits else "") + "."


def _rollup(conn, G=None, only=None, include_eliminated=True, all_systems=False):
    G = G or core.load_system_graph(conn)
    res = ins.compute_source_usage(conn)
    groups = [x for x in res["groups"] if include_eliminated or x["form_code"] != "eliminated"]
    ups = {}
    for x in groups:
        for m in x["members"]:
            r = conn.execute("SELECT upstream_system FROM sources WHERE id = ?", (m["source_id"],)).fetchone()
            if r and (r["upstream_system"] or "").strip():
                ups.setdefault(x["id"], set()).add(r["upstream_system"].strip())
    anc_cache = {}

    def anc(i):
        if i not in anc_cache:
            anc_cache[i] = core.system_ancestors(G, [i])
        return anc_cache[i]

    wh = {i for i, r in G["systems"].items() if r["kind"] == "data_warehouse"}

    def sheet_view(x, S, direct_in_S):
        route = ROUTES[x["form_code"]]
        dsys = [t["id"] for t in x["systems"] if S in anc(t["id"])]
        if S is None:
            dsys = []
        # via a warehouse: a warehouse system lies on the chain from S to the direct system (S itself counts)
        via = []
        for d in dsys:
            for i in core.system_descendants(G, [S]) & anc(d):
                if i in wh and i not in via:
                    via.append(i)
        chain = _path(G, S, set(dsys)) if dsys else []
        return {"id": x["id"], "name": x["name"], "form": x["form"], "form_code": x["form_code"], "route": route,
                "processes": [{"id": p["id"], "name": p["name"]} for p in x["processes"]],
                "process_count": x["process_count"], "inputs": len(x["members"]), "score": x["score"],
                "team": x["team"], "contact": x["contact"], "extract_methods": x["extract_methods"],
                "maturity": x["maturity"], "maturity_counts": x["maturity_counts"],
                "systems": x["systems"], "chain": chain, "direct": bool(chain) and len(chain) == 1,
                "via_warehouse": [G["systems"][i]["name"] for i in via], "via_warehouse_bool": bool(via),
                "node_ids": [n for p in x["processes"] for n in p["node_ids"]], "source_ids": [m["source_id"] for m in x["members"]],
                "upstream_text": sorted(ups.get(x["id"], [])), "manual_hours_month": x.get("manual_hours_month") or 0,
                "fed_by": x.get("fed_by") or [],
                "rank": x["rank"]}

    def team_key(x):
        return x["team"] or "(team not recorded)"

    def build(S, members):
        t = _blank()
        teams, procs, whn = {}, {}, set()
        sheets = []
        for x in members:
            v = sheet_view(x, S, True) if S is not None else sheet_view(x, None, False)
            sheets.append(v)
            _bump(t, {"members": x["members"], "score": x["score"], "manual_hours_month": x.get("manual_hours_month")}, v["route"],
                  v["via_warehouse_bool"])
            whn |= set(v["via_warehouse"]) if v["route"] == "automated" else set()
            for p in x["processes"]:
                procs[p["id"]] = p["name"]
            tk = team_key(x)
            tm = teams.setdefault(tk, {"team": tk, "contact": None, "extract_methods": set(), **_blank(), "sheet_list": []})
            _bump(tm, {"members": x["members"], "score": x["score"], "manual_hours_month": x.get("manual_hours_month")}, v["route"],
                  v["via_warehouse_bool"])
            tm["contact"] = tm["contact"] or x["contact"]
            tm["extract_methods"] |= set(x["extract_methods"])
            tm["sheet_list"].append(v)
        order = {"manual": 0, "moving": 1, "automated": 2, "eliminated": 3}
        for tm in teams.values():
            tm["extract_methods"] = sorted(tm["extract_methods"])
            tm["sheet_list"].sort(key=lambda v: (order[v["route"]], -v["score"], v["name"].lower()))
        tl = sorted(teams.values(), key=lambda tm: (-(tm["manual"] + tm["moving"]), -tm["sheets"], tm["team"].lower()))
        sheets.sort(key=lambda v: (order[v["route"]], -v["score"], v["name"].lower()))
        return t, tl, sorted(({"id": i, "name": n} for i, n in procs.items()), key=lambda p: p["name"].lower()), sorted(whn), sheets

    out = []
    for i, r in G["systems"].items():
        if only is not None and i != only:
            continue
        mem = [x for x in groups if any(i in anc(t["id"]) for t in x["systems"])]
        t, teams, procs, whn, sheets = build(i, mem)
        feeds_from, feeds_to = _feeds(G, i)
        d = {"id": i, "name": r["name"], "kind": r["kind"], "kind_label": core.SYSTEM_KIND_LABELS[r["kind"]], "color": r["color"],
             "owning_team": r["owning_team"], "contact": r["contact"], "feeds_from": feeds_from, "feeds_to": feeds_to,
             "is_source_system": not G["up"][i], **t, "processes": procs, "processes_count": len(procs), "teams": teams,
             "headline": _headline(r["name"], t, len(procs), whn), "via_warehouse_names": whn,
             "left_to_migrate": t["manual"] + t["moving"]}
        d["opportunity"] = ("Replace the manual extracts from %s with one database connection and retire up to %s feeding %s."
                            % (r["name"], _plural(t["manual"] + t["moving"], "sheet"), _procs(len(procs)))
                            if t["manual"] + t["moving"] > 0 and r["kind"] != "data_warehouse" else None)
        out.append(d)
    out.sort(key=lambda d: (-d["left_to_migrate"], -d["sheets"], -d["score_open"], d["name"].lower()))
    if only is not None:
        return {"systems": out}
    linked = [x for x in groups if x["systems"]]
    # schema 7: an input fed by another process has a known origin (that process), so it is not "no system recorded"
    from_proc = [x for x in groups if not x["systems"] and x.get("fed_by")]
    unassigned = [x for x in groups if not x["systems"] and not x.get("fed_by")]
    ut, uteams, uprocs, _w, usheets = build(None, unassigned)
    ft, _fteams, fprocs, _fw, fsheets = build(None, from_proc)
    upstream = sorted({f["process_name"] for x in from_proc for f in x["fed_by"]}, key=str.lower)
    return {"systems": out if all_systems else [d for d in out if d["sheets"]],
            "unassigned": {"name": "No system recorded", **ut, "processes": uprocs, "processes_count": len(uprocs), "teams": uteams,
                           "left_to_migrate": ut["manual"] + ut["moving"],
                           "headline": ("%s have no upstream system recorded yet." % _plural(ut["sheets"], "input sheet")) if ut["sheets"]
                           else "Every input sheet has a system recorded."},
            "from_processes": {"name": "Fed by another process", **ft, "processes": fprocs, "processes_count": len(fprocs),
                               "upstream_processes": upstream, "sheet_list": fsheets,
                               "headline": ("%s come from another process (%s)." % (_plural(ft["sheets"], "input sheet"), ", ".join(upstream)))
                               if ft["sheets"] else "No input is recorded as coming from another process."},
            "summary": {"sheets": len(groups), "with_system": len(linked), "without_system": len(unassigned),
                        "from_process": len(from_proc),
                        "systems_total": len(G["systems"]), "systems_used": len([d for d in out if d["sheets"]]),
                        "manual_with_system": sum(1 for x in linked if x["form_code"] in ("excel", "mixed")),
                        "manual_without_system": sum(1 for x in unassigned if x["form_code"] in ("excel", "mixed"))}}


def h_system_rollup(conn, g, q, b):
    """Rollup by upstream system: for each system the input sheets that come from it (directly or through a chain), split into
    manual / moving / automated / eliminated, how many already go via a data warehouse, the processes they feed, and the same
    broken down by supplying team. ?roots_only=1 hides the downstream systems (warehouses); ?all=1 also lists systems with no inputs."""
    inc = ins._flag(q, "include_eliminated", True)
    res = _rollup(conn, None, None, inc, ins._flag(q, "all", False))
    if ins._flag(q, "roots_only", False):
        res["systems"] = [d for d in res["systems"] if d["is_source_system"]]
    return res
