"""
Flow KB insights (schema 5): cross-process views built on top of flowkb_core.

  * Data sources across processes: which inputs feed which processes, ranked by how useful they are, with a
    suggested-then-confirmed match between the sources of different processes (canonical source groups).
  * Process overview: every process as one collapsed node, the shared inputs that feed it as connected nodes.
  * Reusable mappings: labelled code lookups / field mappings / join rules attached to nodes in many processes,
    candidate detection across processes, and the latest stale-mapping (coverage) check result per mapping.

Everything here is read-mostly, additive and goes through the same core.call transaction as the rest of the API.
"""
import hashlib
import json
import re

import flowkb_core as core
from flowkb_core import ApiError, loads, now, row_dict

SCRIPT_PREFIXES, ALL_PREFIXES, script_naming_warning = core.SCRIPT_PREFIXES, core.ALL_PREFIXES, core.script_naming_warning


# --------------------------------------------------------------------------
# Normalisation used for matching
# --------------------------------------------------------------------------
_EXT = re.compile(r"\.(xlsx|xlsm|xlsb|xls|csv|tsv|txt|parquet|json|xml|sql|py|pdf)$", re.I)
_PERIOD = re.compile(r"(?<![0-9])(?:(?:19|20)\d{2}(?:0[1-9]|1[0-2])?|\d{6})(?![0-9])")
_STOP_NAME = {"excel", "xlsx", "xls", "csv", "file", "extract", "data", "input", "report", "monthly", "weekly", "daily",
              "the", "a", "an", "of", "and", "db", "database", "table", "view", "export", "dump"}
_STOP_TEXT = {"the", "a", "an", "of", "and", "or", "to", "in", "on", "for", "from", "with", "by", "is", "are", "be", "as",
              "at", "this", "that", "it", "into", "then", "each", "all", "per", "step", "run", "data", "using", "use"}


def _ident(v):
    return re.sub(r"[\s\"'`\[\]]+", "", str(v or "")).lower()


def norm_file(v):
    base = re.split(r"[\\/]", str(v or "").strip().rstrip("/\\"))[-1]
    base = _PERIOD.sub(" ", _EXT.sub("", base.lower()))
    return re.sub(r"[^a-z0-9]+", " ", base).strip()


def norm_name(v):
    t = _PERIOD.sub(" ", _EXT.sub("", str(v or "").lower()))
    toks = [w for w in re.sub(r"[^a-z0-9]+", " ", t).split() if w]
    keep = [w for w in toks if w not in _STOP_NAME]
    return " ".join(keep or toks)


def display_name(names, preferred=()):
    "Name for a group of similar sources: a database source's name if there is one, else the shortest, once period numbers (202610) are dropped."
    if preferred:
        names = list(preferred)
    cleaned = []
    for n in names:
        c = re.sub(r"\s+", " ", _PERIOD.sub(" ", str(n or ""))).strip(" _-.")
        c = re.sub(r"\s+\.(\w+)$", r".\1", c)
        if c:
            cleaned.append(c)
    return sorted(cleaned or list(names), key=lambda x: (len(x), x))[0] if (cleaned or names) else "(unnamed)"


def stem(w):
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokens(text, stop=_STOP_TEXT):
    return {stem(w) for w in re.findall(r"[a-z][a-z0-9]{1,}", str(text or "").lower()) if w not in stop and len(w) > 2}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def _short(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]


# --------------------------------------------------------------------------
# Loading everything once (the data set is small: tens of processes, hundreds of nodes)
# --------------------------------------------------------------------------
def _load_all(conn):
    L = {"projects": {r["id"]: r for r in conn.execute("SELECT * FROM projects")},
         "nodes": {r["id"]: core.node_dict(r) for r in conn.execute("SELECT * FROM nodes")},
         "succ": {}, "pred": {}, "links": {}}
    for e in conn.execute("SELECT source_id, target_id FROM edges"):
        L["succ"].setdefault(e["source_id"], []).append(e["target_id"])
        L["pred"].setdefault(e["target_id"], []).append(e["source_id"])
    for r in conn.execute("SELECT node_id, kind, label, url, repo, repo_path FROM node_links ORDER BY id"):
        L["links"].setdefault(r["node_id"], []).append(row_dict(r))
    return L


def _reach(start, succ):
    seen, stack = set(), list(start)
    while stack:
        c = stack.pop()
        for t in succ.get(c, []):
            if t not in seen:
                seen.add(t)
                stack.append(t)
    return seen


# --------------------------------------------------------------------------
# Data sources across processes
# --------------------------------------------------------------------------
TIERS = ("connection", "file", "name")        # strongest first
TIER_LABEL = {"connection": "same database table", "file": "same file name", "name": "similar name",
              "confirmed": "confirmed by a person"}
TIER_CONF = {"connection": "high", "file": "medium", "name": "low", "confirmed": "confirmed"}


def source_keys(s, linked, links_by_node):
    """Match keys of one source, strongest first: {tier: key}. Server is deliberately not part of the connection
    key (the dataset.table is what identifies the data); a person can say 'not the same' when it is."""
    keys = {}
    dbn = sorted(linked, key=lambda n: 0 if n.get("replaces_node_id") else 1)
    for n in dbn:
        d = n.get("data") or {}
        t = _ident(d.get("table_name"))
        if t:
            db = _ident(d.get("database"))
            keys["connection"] = "db:" + ((db + ".") if db else "") + t
            break
    if "connection" not in keys and (s["db_target"] or "").strip():
        parts = [p for p in _ident(s["db_target"]).split(".") if p]
        if parts:
            keys["connection"] = "db:" + ".".join(parts[-2:])
    files = []
    for n in linked:
        d = n.get("data") or {}
        if d.get("file_path"):
            files.append(d["file_path"])
        for lk in links_by_node.get(n["id"], []):
            if lk["kind"] in ("input_file", "reference_file"):
                files.append(lk.get("url") or lk.get("repo_path") or "")
    if s["file_name"]:
        files.append(s["file_name"])
    for f in files:
        k = norm_file(f)
        if k:
            keys["file"] = "file:" + k
            break
    nm = norm_name(s["name"] or (linked[0]["title"] if linked else ""))
    if nm:
        keys["name"] = "name:" + nm
    return keys


def _form(kinds):
    live = [k for k in kinds if k != "eliminated"]
    if not live:
        return "eliminated", "Eliminated"
    if all(k == "db_connection" for k in live):
        return "db", "Database"
    if all(k == "manual_excel" for k in live):
        return "excel", "Excel / manual"
    if all(k in ("pending", "db_connection") for k in live):
        return "moving", "Moving to DB"
    return "mixed", "Mixed (Excel and DB)"


def usefulness_score(procs, outs, checks):
    return int(round(50 * min(procs, 5) / 5.0 + 30 * min(outs, 10) / 10.0 + 20 * min(checks, 5) / 5.0))


def compute_source_usage(conn, L=None):
    L = L or _load_all(conn)
    nodes, succ = L["nodes"], L["succ"]
    canon = {r["id"]: r for r in conn.execute("SELECT * FROM canonical_sources")}
    by_source = {}
    for n in nodes.values():
        if n["type"] == "input" and n.get("source_id"):
            by_source.setdefault(n["source_id"], []).append(n)
    checks = [n for n in nodes.values() if n["type"] == "check" and n.get("status") == "active"]
    verifs = [n for n in nodes.values() if n["type"] == "verification"]
    recs = []
    for s in conn.execute("SELECT * FROM sources ORDER BY project_id, id").fetchall():
        linked = by_source.get(s["id"], [])
        starts = [n["id"] for n in linked if n.get("status") == "active"]
        seen = _reach(starts, succ)
        live = [nodes[i] for i in seen if i in nodes and nodes[i].get("status", "active") == "active"]
        outs = {n["id"] for n in live if n["type"] == "output"}
        reach_ids = seen | {n["id"] for n in linked}
        chk = {n["id"] for n in live if n["type"] == "check"}
        chk |= {c["id"] for c in checks if c.get("compares_node_id") in reach_ids or c.get("against_node_id") in reach_ids}
        linked_ids = {n["id"] for n in linked}
        nver = sum(1 for v in verifs if v.get("verifies_node_id") in linked_ids)
        recs.append({"s": s, "linked": linked, "down": seen, "outs": outs, "checks": chk, "verifs": nver,
                     "keys": source_keys(s, linked, L["links"])})
    # a confirmed group also recognises later sources that carry the same keys
    keymap = {}
    for r in recs:
        if r["s"]["canonical_id"] in canon:
            for t, k in r["keys"].items():
                keymap.setdefault((t, k), r["s"]["canonical_id"])
    groups = {}
    for r in recs:
        s = r["s"]
        r["joined"] = False
        if s["canonical_id"] in canon:
            gid, basis = "c%d" % s["canonical_id"], "confirmed"
        elif s["match_separate"]:
            gid, basis = "s%d" % s["id"], "single"
        else:
            hit = next(((t, r["keys"][t]) for t in TIERS if t in r["keys"] and (t, r["keys"][t]) in keymap), None)
            if hit:
                gid, basis, r["joined"] = "c%d" % keymap[hit], hit[0], True
            else:
                best = next(((t, r["keys"][t]) for t in TIERS if t in r["keys"]), None)
                gid, basis = ("a" + _short("%s|%s" % best), best[0]) if best else ("s%d" % s["id"], "single")
        r["basis"] = basis
        groups.setdefault(gid, []).append(r)
    out = []
    SG = core.load_system_graph(conn)
    FB = core.feeds_by_source(conn)
    for gid, members in groups.items():
        cid = int(gid[1:]) if gid.startswith("c") else None
        procs, outs, chks, down, kinds = {}, set(), set(), set(), []
        hours = saved = 0.0
        platforms, targets, names = [], [], []
        for r in members:
            s = r["s"]
            pr = L["projects"][s["project_id"]]
            p = procs.setdefault(s["project_id"], {"id": pr["id"], "name": pr["name"], "source_ids": [], "node_ids": []})
            p["source_ids"].append(s["id"])
            p["node_ids"] += [n["id"] for n in r["linked"] if n.get("status") == "active"] or [n["id"] for n in r["linked"]]
            outs |= r["outs"]; chks |= r["checks"]; down |= r["down"]
            kinds.append(s["source_kind"])
            if s["source_kind"] in core.OPEN_SOURCE_KINDS:
                hours += s["manual_hours_month"] or 0
            elif s["source_kind"] != "eliminated":
                saved += max(0.0, (s["baseline_hours_month"] or 0) - (s["manual_hours_month"] or 0))
            for n in r["linked"]:
                pf = (n.get("data") or {}).get("platform")
                if pf and pf not in platforms and pf != "Excel / file":
                    platforms.append(pf)
            if s["db_target"] and s["db_target"] not in targets:
                targets.append(s["db_target"])
            if s["name"] and s["name"] not in names:
                names.append(s["name"])
        form_code, form = _form(kinds)
        basis = "confirmed" if cid and canon.get(cid) and not all(r["joined"] for r in members) else None
        if basis is None:
            tiers = [r["basis"] for r in members if r["basis"] in TIERS]
            basis = "confirmed" if cid else (tiers[0] if tiers else "single")
        multi = len(members) > 1
        d = {"id": gid, "canonical_id": cid,
             "name": (canon[cid]["name"] if cid and canon.get(cid) and canon[cid]["name"] else (display_name(names, [r["s"]["name"] for r in members if r["s"]["source_kind"] == "db_connection" and r["s"]["name"]]) if len(members) > 1 else (names[0] if names else "(unnamed)"))),
             "aliases": [n for n in names], "confirmed": bool(cid) and any(not r["joined"] for r in members),
             "match_basis": basis if multi or cid else "single",
             "match_label": TIER_LABEL.get(basis, "single source") if multi or cid else "single source",
             "confidence": TIER_CONF.get(basis) if multi or cid else None,
             "needs_confirmation": multi and (not cid or any(r["joined"] for r in members)),
             "members": [{"source_id": r["s"]["id"], "project_id": r["s"]["project_id"],
                          "process_name": L["projects"][r["s"]["project_id"]]["name"], "name": r["s"]["name"],
                          "source_kind": r["s"]["source_kind"], "kind_label": core.SOURCE_KIND_LABELS[r["s"]["source_kind"]],
                          "node_ids": [n["id"] for n in r["linked"]], "key_basis": next((t for t in TIERS if t in r["keys"]), None),
                          "auto_joined": r["joined"], "file_name": r["s"]["file_name"], "db_target": r["s"]["db_target"],
                          "provided_by": r["s"]["provided_by"], "provider_contact": r["s"]["provider_contact"],
                          "extract_method": r["s"]["extract_method"], "system_ids": SG["links"].get(r["s"]["id"], []),
                          "maturity": r["s"]["maturity"], "maturity_active": r["s"]["source_kind"] != "eliminated",
                          "maturity_location": core.maturity_view(r["s"], SG)["maturity_location"]}
                         for r in members],
             "processes": sorted(procs.values(), key=lambda p: p["name"].lower()), "process_count": len(procs),
             "downstream_nodes": len(down), "downstream_outputs": len(outs), "downstream_checks": len(chks),
             "verifications": sum(r["verifs"] for r in members),
             "form": form, "form_code": form_code, "kinds": sorted(set(kinds)), "platforms": platforms, "db_targets": targets,
             "manual_hours_month": round(hours, 2), "hours_saved_month": round(saved, 2), "shared": len(procs) > 1}
        d["score"] = usefulness_score(d["process_count"], d["downstream_outputs"], d["downstream_checks"])
        # maturity: a shared input is only as mature as its least mature copy; eliminated inputs have no stage
        live = [r["s"] for r in members if r["s"]["source_kind"] != "eliminated"]
        d["maturity"] = core.lowest_stage([x["maturity"] for x in live]) if live else None
        d["maturity_counts"] = core.maturity_counts([{"maturity": x["maturity"], "source_kind": x["source_kind"]} for x in live])
        d["maturity_label"] = core.MATURITY_SHORT.get(d["maturity"]) if d["maturity"] else None
        direct = []
        for r in members:
            for i in SG["links"].get(r["s"]["id"], []):
                if i not in direct:
                    direct.append(i)
        d["systems"] = [{"id": i, "name": SG["systems"][i]["name"], "kind": SG["systems"][i]["kind"],
                         "color": SG["systems"][i]["color"]} for i in direct]
        d["lineage_ids"] = sorted(core.system_ancestors(SG, direct))
        fed, seenp = [], set()          # schema 7: upstream processes of any copy of this input
        for r in members:
            for f in FB.get(r["s"]["id"], []):
                if (f["process_id"], f["node_id"]) not in seenp:
                    seenp.add((f["process_id"], f["node_id"]))
                    fed.append(core._feed_view(f))
        d["fed_by"] = fed
        d["origin_resolved"] = bool(direct or fed)
        teams = {}
        pool = [r for r in members if r["s"]["source_kind"] in core.OPEN_SOURCE_KINDS] or members   # who supplies the sheet, not the DB view
        for r in pool:
            t = (r["s"]["provided_by"] or "").strip()
            if t:
                teams[t] = teams.get(t, 0) + 1
        d["team"] = max(teams.items(), key=lambda kv: (kv[1], kv[0].lower()))[0] if teams else None
        d["contact"] = next(((r["s"]["provider_contact"] or "").strip() for r in pool if (r["s"]["provider_contact"] or "").strip()), None)
        d["extract_methods"] = sorted({r["s"]["extract_method"] for r in pool if r["s"]["extract_method"]})
        out.append(d)
    out.sort(key=lambda g: (-g["score"], -g["process_count"], -g["downstream_outputs"], g["name"].lower()))
    for i, g in enumerate(out):
        g["rank"] = i + 1
    return {"groups": out, "projects": L["projects"]}


def _flag(q, name, default=False):
    v = (q.get(name) or [None])[0]
    if v is None or v == "":
        return default
    return str(v).lower() in ("1", "true", "yes", "y")


def h_source_usage(conn, g, q, b):
    """Data sources ranked by usefulness: processes fed, downstream outputs and checks, form and migration status."""
    res = compute_source_usage(conn)
    groups = res["groups"]
    if not _flag(q, "include_eliminated"):
        groups = [x for x in groups if x["form_code"] != "eliminated"]
    if _flag(q, "shared_only"):
        groups = [x for x in groups if x["shared"]]
    mp = (q.get("min_processes") or [None])[0]
    if mp not in (None, ""):
        groups = [x for x in groups if x["process_count"] >= int(mp)]
    pid = (q.get("process_id") or q.get("project_id") or [None])[0]
    if pid not in (None, ""):
        groups = [x for x in groups if any(p["id"] == int(pid) for p in x["processes"])]
    t = ((q.get("q") or [""])[0] or "").strip().lower()
    if t:
        groups = [x for x in groups if t in " ".join([x["name"]] + x["aliases"] + [p["name"] for p in x["processes"]]).lower()]
    allg = res["groups"]
    summary = {"sources": sum(len(x["members"]) for x in allg), "groups": len(allg),
               "shared_groups": sum(1 for x in allg if x["shared"]),
               "needs_confirmation": sum(1 for x in allg if x["needs_confirmation"]),
               "processes": len(res["projects"]),
               "single_process": sum(1 for x in allg if not x["shared"]),
               "maturity": {k: sum(1 for x in allg if x["maturity"] == k) for k in core.MATURITY_STAGES}}
    return {"summary": summary, "groups": groups,
            "scoring": "score = 50 x min(processes fed, 5)/5 + 30 x min(downstream outputs, 10)/10 + 20 x min(downstream checks, 5)/5"}


def _find_group(res, gid):
    return next((x for x in res["groups"] if x["id"] == gid), None)


def _source_ids_from(conn, b):
    ids = []
    for v in (b.get("source_ids") or []):
        try:
            ids.append(int(v))
        except (TypeError, ValueError):
            raise ApiError(400, "source_ids must be integers")
    if b.get("group_ids"):
        res = compute_source_usage(conn)
        for gid in b["group_ids"]:
            gr = _find_group(res, str(gid))
            if not gr:
                raise ApiError(404, "Source group %s not found" % gid)
            ids += [m["source_id"] for m in gr["members"]]
    ids = sorted(set(ids))
    for i in ids:
        if not conn.execute("SELECT 1 FROM sources WHERE id = ?", (i,)).fetchone():
            raise ApiError(404, "Source %s not found" % i)
    return ids


def h_confirm_source_match(conn, g, q, b):
    """Confirm (or merge) sources as one data source across processes. Pass source_ids and / or group_ids.
    Merging groups that already have a confirmed id moves them all into one."""
    b = b or {}
    ids = _source_ids_from(conn, b)
    if not ids:
        raise ApiError(400, "source_ids or group_ids is required")
    ts, actor = now(), core.actor_of(q, b)
    cid = b.get("canonical_id")
    if cid not in (None, ""):
        cid = int(cid)
        if not conn.execute("SELECT 1 FROM canonical_sources WHERE id = ?", (cid,)).fetchone():
            raise ApiError(404, "Source group %s not found" % cid)
    else:
        marks = ",".join("?" for _ in ids)
        old = [r[0] for r in conn.execute("SELECT DISTINCT canonical_id FROM sources WHERE id IN (%s) AND canonical_id IS NOT NULL ORDER BY canonical_id" % marks, ids)]
        cid = old[0] if old else None
    name = core._opt_str(b.get("name"))
    if cid is None:
        first = conn.execute("SELECT name FROM sources WHERE id = ?", (ids[0],)).fetchone()
        cid = conn.execute("INSERT INTO canonical_sources(name, notes, created_at, updated_at) VALUES (?,?,?,?)",
                           (name or (first["name"] if first else "") or "Data source", core._opt_str(b.get("notes")), ts, ts)).lastrowid
    elif name:
        conn.execute("UPDATE canonical_sources SET name = ?, updated_at = ? WHERE id = ?", (name, ts, cid))
    # everything already in the groups being merged follows
    marks = ",".join("?" for _ in ids)
    merged = [r[0] for r in conn.execute("SELECT DISTINCT canonical_id FROM sources WHERE id IN (%s) AND canonical_id IS NOT NULL" % marks, ids)]
    for m in merged:
        if m != cid:
            conn.execute("UPDATE sources SET canonical_id = ? WHERE canonical_id = ?", (cid, m))
    conn.execute("UPDATE sources SET canonical_id = ?, match_separate = 0, updated_at = ? WHERE id IN (%s)" % marks, [cid, ts] + ids)
    core.prune_canonical(conn)
    for r in conn.execute("SELECT DISTINCT project_id FROM sources WHERE canonical_id = ?", (cid,)).fetchall():
        core.log_event(conn, r["project_id"], "source_match_confirmed", actor,
                       detail={"canonical_id": cid, "source_ids": ids})
    res = compute_source_usage(conn)
    return 201, {"group": _find_group(res, "c%d" % cid)}


def h_unlink_source_match(conn, g, q, b):
    """Take a source out of its confirmed group. separate=true (default) also says it is NOT the same as the others
    the app would auto-match it with; separate=false returns it to automatic matching."""
    b = b or {}
    sid = b.get("source_id")
    if sid in (None, ""):
        raise ApiError(400, "source_id is required")
    s = core.get_source_row(conn, sid)
    separate = 0 if b.get("separate") is False else 1
    conn.execute("UPDATE sources SET canonical_id = NULL, match_separate = ?, updated_at = ? WHERE id = ?", (separate, now(), s["id"]))
    core.prune_canonical(conn)
    core.log_event(conn, s["project_id"], "source_match_unlinked", core.actor_of(q, b), source_id=s["id"],
                   detail={"separate": bool(separate), "name": s["name"]})
    return {"source_id": s["id"], "separate": bool(separate)}


def h_update_source_group(conn, g, q, b):
    cid = int(g[0])
    r = conn.execute("SELECT * FROM canonical_sources WHERE id = ?", (cid,)).fetchone()
    if not r:
        raise ApiError(404, "Source group %s not found" % cid)
    b = b or {}
    name = b.get("name", r["name"])
    if not (name or "").strip():
        raise ApiError(400, "name cannot be empty")
    conn.execute("UPDATE canonical_sources SET name = ?, notes = ?, updated_at = ? WHERE id = ?",
                 (name.strip(), b.get("notes", r["notes"]), now(), cid))
    return {"group": _find_group(compute_source_usage(conn), "c%d" % cid)}


# --------------------------------------------------------------------------
# Process overview: every process collapsed into one node, inputs as connected nodes
# --------------------------------------------------------------------------
def h_overview(conn, g, q, b):
    L = _load_all(conn)
    res = compute_source_usage(conn, L)
    inc = _flag(q, "include_eliminated")
    counts = core.counts_for(conn)
    groups = [x for x in res["groups"] if inc or x["form_code"] != "eliminated"]
    procs = []
    for pid, p in sorted(L["projects"].items(), key=lambda kv: (kv[1]["name"].lower(), kv[0])):
        c = counts.get(pid, {})
        fed = [x for x in groups if any(pp["id"] == pid for pp in x["processes"])]
        procs.append({"id": pid, "name": p["name"], "phase": p["phase"], "updated_at": p["updated_at"],
                      "counts": {"inputs": c.get("input", 0), "steps": c.get("process", 0), "outputs": c.get("output", 0),
                                 "checks": c.get("check", 0), "verifications": c.get("verification", 0),
                                 "validators": c.get("human_validation", 0), "deliveries": c.get("delivery", 0),
                                 "nodes": sum(v for k, v in c.items() if k != "edges")},
                      "maturity": core.maturity_counts([{"maturity": m["maturity"], "maturity_active": m["maturity_active"]}
                                                        for x in fed for m in x["members"] if m["project_id"] == pid]),
                      "sources_fed": len(fed), "sources_shared": sum(1 for x in fed if x["shared"]),
                      "sources_on_excel": sum(1 for x in fed if x["form_code"] in ("excel", "mixed", "moving")),
                      "input_group_ids": [x["id"] for x in fed]})
    links = []
    for x in groups:
        for p in x["processes"]:
            links.append({"group_id": x["id"], "process_id": p["id"], "source_ids": p["source_ids"], "node_ids": p["node_ids"]})
    srcs = [{k: x[k] for k in ("id", "canonical_id", "name", "aliases", "form", "form_code", "kinds", "process_count", "shared",
                               "confirmed", "needs_confirmation", "match_label", "confidence", "downstream_outputs",
                               "downstream_checks", "score", "rank", "platforms", "systems", "team", "extract_methods", "maturity",
                               "maturity_label", "maturity_counts")}
             for x in groups]
    SG = core.load_system_graph(conn)
    depth = core.system_depths(SG)
    used = set()
    for x in groups:
        used |= set(x["lineage_ids"])
    systems = [{"id": i, "name": r["name"], "kind": r["kind"], "color": r["color"], "owning_team": r["owning_team"],
                "depth": depth[i], "sources": sum(1 for x in groups if i in x["lineage_ids"])}
               for i, r in SG["systems"].items() if i in used]
    sedges = [{"from_id": e["from_id"], "to_id": e["to_id"], "method": e["method"]} for e in SG["edges"]
              if e["from_id"] in used and e["to_id"] in used]
    for x in srcs:
        x["system_ids"] = [t["id"] for t in x["systems"]]
    return {"processes": procs, "sources": srcs, "links": links, "systems": systems, "system_edges": sedges,
            "process_links": [{"from_process_id": l["from_process_id"], "to_process_id": l["to_process_id"], "inputs": len(l["feeds"])}
                              for l in core.process_links(conn)],
            "summary": {"processes": len(procs), "sources": len(srcs), "shared_sources": sum(1 for x in srcs if x["shared"]),
                        "maturity": core.maturity_counts([{"maturity": m["maturity"], "maturity_active": m["maturity_active"]}
                                                          for x in groups for m in x["members"]]),
                        "systems": len(systems), "site_client": core.SITE_CLIENT}}


# --------------------------------------------------------------------------
# Reusable mappings
# --------------------------------------------------------------------------
def clean_labels(v):
    if v is None or v == "":
        return []
    if isinstance(v, str):
        v = re.split(r"[,;\n]", v)
    if not isinstance(v, (list, tuple)):
        raise ApiError(400, "labels must be a list of strings or a comma-separated string")
    out = []
    for x in v:
        t = re.sub(r"\s+", " ", str(x or "").strip().lstrip("#").strip().lower())[:40]
        if t and t not in out:
            out.append(t)
    return out[:20]


def get_mapping_row(conn, mid):
    try:
        mid = int(mid)
    except (TypeError, ValueError):
        raise ApiError(404, "Mapping %s not found" % mid)
    r = conn.execute("SELECT * FROM mappings WHERE id = ?", (mid,)).fetchone()
    if not r:
        raise ApiError(404, "Mapping %s not found" % mid)
    return r


def _coverage(conn, L, use_rows):
    """Latest stale-mapping (coverage check) result for a mapping, from the check nodes attached with role
    coverage_check: status ok / stale / no_runs / no_check, the pass rate and the last run's summary."""
    cks = []
    runs = matched = 0
    status, last_key, last = "no_check", "", None
    for u in use_rows:
        if u["role"] != "coverage_check":
            continue
        n = L["nodes"].get(u["node_id"])
        if not n:
            continue
        pr = core.run_progress(conn, n["id"], n)
        lr = conn.execute("SELECT id, period, matched, summary, rows_mismatched, missing_left, missing_right FROM check_runs "
                          "WHERE node_id = ? AND superseded = 0 ORDER BY period DESC, run_no DESC LIMIT 1", (n["id"],)).fetchone()
        cks.append({"node_id": n["id"], "project_id": n["project_id"], "process_name": L["projects"][n["project_id"]]["name"],
                    "title": n["title"], "last_period": pr["last_period"], "last_result": pr["last_result"],
                    "pass_rate": pr["pass_rate"], "periods_run": pr["periods_run"], "failing_periods": pr["failing_periods"],
                    "last_run_id": pr["last_run_id"], "last_summary": lr["summary"] if lr else None,
                    "unmapped": ((lr["missing_right"] or 0) + (lr["rows_mismatched"] or 0)) if lr else None,
                    "unused_entries": (lr["missing_left"] or 0) if lr else None})
        runs += pr["runs"]; matched += pr["matched_runs"]
        if lr and (lr["period"] > last_key):
            last_key, last = lr["period"], lr
    if cks:
        if not runs:
            status = "no_runs"
        else:
            status = "stale" if any(c["last_result"] == "fail" for c in cks) else "ok"
    return {"status": status, "checks": cks, "pass_rate": round(100.0 * matched / runs, 1) if runs else None, "runs": runs,
            "last_period": last_key or None, "last_summary": last["summary"] if last else None}


def mapping_dict(conn, row, L=None, uses=None):
    L = L or _load_all(conn)
    uses = uses if uses is not None else conn.execute("SELECT * FROM mapping_uses WHERE mapping_id = ? ORDER BY id", (row["id"],)).fetchall()
    ul, procs = [], {}
    for u in uses:
        n = L["nodes"].get(u["node_id"])
        if not n:
            continue
        pr = L["projects"][n["project_id"]]
        item = {"id": u["id"], "node_id": n["id"], "node_title": n["title"], "node_type": n["type"], "project_id": n["project_id"],
                "process_name": pr["name"], "role": u["role"], "note": u["note"]}
        ul.append(item)
        if u["role"] == "use":
            procs.setdefault(n["project_id"], {"id": n["project_id"], "name": pr["name"], "node_ids": []})["node_ids"].append(n["id"])
    d = {"id": row["id"], "name": row["name"], "kind": row["kind"], "kind_label": core.MAPPING_KIND_LABELS.get(row["kind"], row["kind"]),
         "description": row["description"], "definition": row["definition"], "reference": row["reference"],
         "labels": loads(row["labels"], []), "created_by": row["created_by"], "created_at": row["created_at"],
         "updated_at": row["updated_at"], "uses": ul, "use_count": sum(1 for x in ul if x["role"] == "use"),
         "processes": sorted(procs.values(), key=lambda p: p["name"].lower()), "process_count": len(procs),
         "coverage": _coverage(conn, L, uses)}
    d["reusable"] = d["process_count"] > 1
    return d


def _mapping_text_fields(b, current=None):
    cur = current or {}
    out = {}
    for k in ("description", "definition", "reference"):
        if k in b:
            out[k] = core._opt_str(b.get(k))
        elif current is not None:
            out[k] = cur[k]
        else:
            out[k] = None
    core.reject_credentials([out["reference"]], "Mapping reference")
    core.reject_credentials([out["description"], out["definition"]], "Mapping", strict=True)
    return out


def _attach(conn, mid, node_id, role="use", note=None, actor="user"):
    n = conn.execute("SELECT id, project_id, type, title FROM nodes WHERE id = ?", (str(node_id),)).fetchone()
    if not n:
        raise ApiError(404, "Node %s not found" % node_id)
    role = role or "use"
    if role not in ("use", "coverage_check"):
        raise ApiError(400, "role must be use or coverage_check")
    if role == "coverage_check" and n["type"] != "check":
        raise ApiError(400, "role coverage_check needs a check node (got %s)" % n["type"])
    old = conn.execute("SELECT id FROM mapping_uses WHERE mapping_id = ? AND node_id = ?", (mid, n["id"])).fetchone()
    if old:
        conn.execute("UPDATE mapping_uses SET role = ?, note = COALESCE(?, note) WHERE id = ?", (role, core._opt_str(note), old["id"]))
        return old["id"], n
    uid = conn.execute("INSERT INTO mapping_uses(mapping_id, node_id, project_id, role, note, created_at) VALUES (?,?,?,?,?,?)",
                       (mid, n["id"], n["project_id"], role, core._opt_str(note), now())).lastrowid
    m = conn.execute("SELECT name FROM mappings WHERE id = ?", (mid,)).fetchone()
    core.log_event(conn, n["project_id"], "mapping_attached", actor, node_id=n["id"],
                   detail={"mapping_id": mid, "name": m["name"], "role": role, "title": n["title"]})
    core.touch_project(conn, n["project_id"])
    return uid, n


def h_create_mapping(conn, g, q, b):
    b = b or {}
    name = (b.get("name") or "").strip()
    if not name:
        raise ApiError(400, "Mapping name is required")
    kind = b.get("kind") or "other"
    if kind not in core.MAPPING_KINDS:
        raise ApiError(400, "kind must be one of: " + ", ".join(core.MAPPING_KINDS))
    f = _mapping_text_fields(b)
    actor, ts = core.actor_of(q, b), now()
    mid = conn.execute("INSERT INTO mappings(name, kind, description, definition, reference, labels, created_by, created_at, updated_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", (name, kind, f["description"], f["definition"], f["reference"],
                                                      json.dumps(clean_labels(b.get("labels"))), actor, ts, ts)).lastrowid
    for nid in b.get("node_ids") or []:
        _attach(conn, mid, nid, "use", None, actor)
    for nid in b.get("coverage_check_node_ids") or []:
        _attach(conn, mid, nid, "coverage_check", None, actor)
    return 201, mapping_dict(conn, get_mapping_row(conn, mid))


def h_update_mapping(conn, g, q, b):
    r = get_mapping_row(conn, g[0])
    b = b or {}
    name = (b.get("name", r["name"]) or "").strip()
    if not name:
        raise ApiError(400, "Mapping name cannot be empty")
    kind = b.get("kind", r["kind"])
    if kind not in core.MAPPING_KINDS:
        raise ApiError(400, "kind must be one of: " + ", ".join(core.MAPPING_KINDS))
    f = _mapping_text_fields(b, r)
    labels = loads(r["labels"], [])
    if "labels" in b:
        labels = clean_labels(b["labels"])
    if b.get("add_labels"):
        labels = clean_labels(labels + clean_labels(b["add_labels"]))
    if b.get("remove_labels"):
        drop = set(clean_labels(b["remove_labels"]))
        labels = [x for x in labels if x not in drop]
    conn.execute("UPDATE mappings SET name=?, kind=?, description=?, definition=?, reference=?, labels=?, updated_at=? WHERE id=?",
                 (name, kind, f["description"], f["definition"], f["reference"], json.dumps(labels), now(), r["id"]))
    return mapping_dict(conn, get_mapping_row(conn, r["id"]))


def h_delete_mapping(conn, g, q, b):
    r = get_mapping_row(conn, g[0])
    conn.execute("DELETE FROM mappings WHERE id = ?", (r["id"],))
    return {"deleted": r["id"]}


def h_get_mapping(conn, g, q, b):
    return mapping_dict(conn, get_mapping_row(conn, g[0]))


def h_attach_mapping(conn, g, q, b):
    r = get_mapping_row(conn, g[0])
    b = b or {}
    ids = b.get("node_ids") or ([b["node_id"]] if b.get("node_id") else [])
    if not ids:
        raise ApiError(400, "node_id (or node_ids) is required")
    actor = core.actor_of(q, b)
    for nid in ids:
        _attach(conn, r["id"], nid, b.get("role") or "use", b.get("note"), actor)
    return 201, mapping_dict(conn, get_mapping_row(conn, r["id"]))


def h_detach_mapping(conn, g, q, b):
    u = conn.execute("SELECT u.*, n.title FROM mapping_uses u JOIN nodes n ON n.id = u.node_id WHERE u.id = ?", (int(g[0]),)).fetchone()
    if not u:
        raise ApiError(404, "Mapping use %s not found" % g[0])
    conn.execute("DELETE FROM mapping_uses WHERE id = ?", (u["id"],))
    m = conn.execute("SELECT name FROM mappings WHERE id = ?", (u["mapping_id"],)).fetchone()
    core.log_event(conn, u["project_id"], "mapping_detached", core.actor_of(q, b), node_id=u["node_id"],
                   detail={"mapping_id": u["mapping_id"], "name": m["name"] if m else None, "title": u["title"]})
    return {"deleted": u["id"], "mapping_id": u["mapping_id"]}


def h_detach_mapping_from_node(conn, g, q, b):
    "DELETE-by-pair for agents: detach_mapping(mapping_id, node_id)."
    b = b or {}
    u = conn.execute("SELECT id FROM mapping_uses WHERE mapping_id = ? AND node_id = ?", (int(g[0]), str(b.get("node_id") or ""))).fetchone()
    if not u:
        raise ApiError(404, "That mapping is not attached to that node")
    return h_detach_mapping(conn, (str(u["id"]),), q, b)


def h_list_mappings(conn, g, q, b):
    """Mapping library: search text (name, description, rule, labels, kind, where used), label, kind, status."""
    L = _load_all(conn)
    uses = {}
    for u in conn.execute("SELECT * FROM mapping_uses ORDER BY id"):
        uses.setdefault(u["mapping_id"], []).append(u)
    items = [mapping_dict(conn, r, L, uses.get(r["id"], [])) for r in conn.execute("SELECT * FROM mappings ORDER BY lower(name), id")]
    labels = {}
    for m in items:
        for x in m["labels"]:
            labels[x] = labels.get(x, 0) + 1
    label = clean_labels((q.get("label") or [""])[0])
    kind = (q.get("kind") or [""])[0]
    status = (q.get("status") or [""])[0]
    text = ((q.get("q") or [""])[0] or "").strip().lower()
    out = []
    for m in items:
        if label and not set(label) <= set(m["labels"]):
            continue
        if kind and m["kind"] != kind:
            continue
        if status and m["coverage"]["status"] != status:
            continue
        if _flag(q, "reusable") and not m["reusable"]:
            continue
        hay = " ".join([m["name"], m["description"] or "", m["definition"] or "", m["reference"] or "", m["kind_label"], m["kind"]]
                       + m["labels"] + [u["node_title"] + " " + u["process_name"] for u in m["uses"]]).lower()
        if text and not all(w in hay for w in text.split()):
            continue
        out.append(m)
    lim = (q.get("limit") or [None])[0]
    if lim not in (None, ""):
        out = out[:max(1, int(lim))]
    return {"mappings": out, "labels": [{"label": k, "count": v} for k, v in sorted(labels.items(), key=lambda kv: (-kv[1], kv[0]))],
            "kinds": core.MAPPING_KIND_LABELS,
            "summary": {"total": len(items), "reusable": sum(1 for m in items if m["reusable"]),
                        "stale": sum(1 for m in items if m["coverage"]["status"] == "stale"),
                        "without_check": sum(1 for m in items if m["coverage"]["status"] == "no_check")}}


# ---- candidate detection -------------------------------------------------------------
MAPPING_WORDS = re.compile(r"\b(mapping|mappings|map|maps|lookup|lookups|look-up|cross-?walk|classif\w*|translate|translation|"
                           r"chart of accounts|coa)\b", re.I)
CAND_TYPES = ("process",)


def _sql_norm(sql):
    t = re.sub(r"--[^\n]*|/\*.*?\*/", " ", str(sql or ""), flags=re.S).lower()
    t = re.sub(r"'[^']*'|\b\d+(\.\d+)?\b|@\w+|:\w+", "?", t)
    return re.sub(r"\s+", " ", t).strip()


def _sql_tables(sql):
    return {_ident(m) for m in re.findall(r"\b(?:from|join)\s+([\w.\[\]\"`]+)", str(sql or ""), re.I)}


def _node_features(n, L, node_groups):
    d = n.get("data") or {}
    title = n["title"] or ""
    text = " ".join(str(d.get(k) or "") for k in ("description", "business_rules", "notes", "tool", "table_name", "sheet", "source_system"))
    f = {"id": n["id"], "pid": n["project_id"], "type": n["type"], "title": title, "ttok": tokens(title), "xtok": tokens(text),
         "code": set(), "sqlh": None, "tables": set(), "groups": node_groups.get(n["id"], set()),
         "mapword": bool(MAPPING_WORDS.search(title) or MAPPING_WORDS.search(d.get("business_rules") or "")
                         or MAPPING_WORDS.search(d.get("description") or ""))}
    for lk in L["links"].get(n["id"], []):
        if lk["kind"] == "code":
            key = _ident((lk.get("repo") or "")) + "|" + _ident(lk.get("repo_path") or lk.get("url") or "")
            if key.strip("|"):
                f["code"].add(key)
    sql = d.get("sql")
    if sql:
        f["sqlh"] = _short(_sql_norm(sql))
        f["tables"] = _sql_tables(sql)
    return f


def _upstream_groups(L, usage):
    "node id -> set of source-group ids of the input nodes wired directly into it."
    src_group = {}
    for gr in usage["groups"]:
        for m in gr["members"]:
            for nid in m["node_ids"]:
                src_group[nid] = gr["id"]
    out = {}
    for nid, n in L["nodes"].items():
        if n["type"] not in CAND_TYPES:
            continue
        if n["type"] == "input":
            out[nid] = {src_group[nid]} if nid in src_group else set()
            continue
        # direct inputs only: everything upstream would make every late step look alike
        out[nid] = {src_group[c] for c in L["pred"].get(nid, []) if c in src_group}
    return out


def pair_similarity(a, b):
    "(score 0..1, reasons) for two node feature sets from different processes."
    reasons = []
    if a["code"] & b["code"]:
        reasons.append("both link the same code (%s)" % sorted(a["code"] & b["code"])[0].split("|")[-1])
        return 1.0, reasons
    if a["sqlh"] and a["sqlh"] == b["sqlh"]:
        reasons.append("same SQL (ignoring literals)")
        return 0.95, reasons
    jt, jx, ju = jaccard(a["ttok"], b["ttok"]), jaccard(a["xtok"], b["xtok"]), jaccard(a["groups"], b["groups"])
    jq = jaccard(a["tables"], b["tables"])
    score = 0.4 * jt + 0.3 * jx + 0.3 * ju
    if jt == 1.0 and a["ttok"]:
        score = max(score, 0.7)
        reasons.append("same step name")
    elif jt >= 0.5:
        reasons.append("similar names (%d%% shared words)" % round(100 * jt))
    if jq >= 0.5:
        score = max(score, 0.6 + 0.3 * jq)
        reasons.append("query the same tables (%s)" % ", ".join(sorted(a["tables"] & b["tables"])[:3]))
    if jx >= 0.25:
        reasons.append("similar descriptions / rules (%d%% shared terms)" % round(100 * jx))
    if ju > 0:
        reasons.append("fed by the same data source%s" % ("s" if len(a["groups"] & b["groups"]) > 1 else ""))
    if a["mapword"] and b["mapword"]:
        score += 0.1
        reasons.append("both look like a mapping / lookup")
    return min(score, 1.0), reasons


def _dismissed(conn):
    return {r[0] for r in conn.execute("SELECT node_id FROM mapping_dismissed")}


def _features_all(conn, L):
    usage = compute_source_usage(conn, L)
    ng = _upstream_groups(L, usage)
    feats = {nid: _node_features(n, L, ng) for nid, n in L["nodes"].items()
             if n["type"] in CAND_TYPES and n.get("status", "active") == "active"
             and n["type"] == "process"}
    return feats


def _index(feats):
    inv = {}
    for nid, f in feats.items():
        keys = ["t:" + t for t in f["ttok"]] + ["c:" + c for c in f["code"]] + ["g:" + g for g in f["groups"]] \
            + (["s:" + f["sqlh"]] if f["sqlh"] else []) + ["q:" + t for t in f["tables"]]
        for k in keys:
            inv.setdefault(k, []).append(nid)
    return inv


def h_mapping_candidates(conn, g, q, b):
    """Groups of similar steps / mapping inputs in DIFFERENT processes that could share one reusable mapping."""
    min_score = float((q.get("min_score") or ["0.4"])[0])
    limit = int((q.get("limit") or ["50"])[0])
    L = _load_all(conn)
    feats = _features_all(conn, L)
    skip = _dismissed(conn)
    attached = {}
    for u in conn.execute("SELECT * FROM mapping_uses WHERE role = 'use'"):
        attached.setdefault(u["node_id"], set()).add(u["mapping_id"])
    parent = {nid: nid for nid in feats if nid not in skip}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    edges = {}
    inv = _index({k: v for k, v in feats.items() if k in parent})
    for ids in inv.values():
        if len(ids) < 2 or len(ids) > 60:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, c = ids[i], ids[j]
                key = (a, c) if a < c else (c, a)
                if key in edges or feats[a]["pid"] == feats[c]["pid"]:
                    continue
                sc, rs = pair_similarity(feats[a], feats[c])
                edges[key] = (sc, rs)
                if sc >= min_score:
                    parent[find(a)] = find(c)
    clusters = {}
    for nid in parent:
        clusters.setdefault(find(nid), []).append(nid)
    out = []
    for members in clusters.values():
        if len({feats[m]["pid"] for m in members}) < 2:
            continue
        pairs = [(k, v) for k, v in edges.items() if k[0] in members and k[1] in members and v[0] >= min_score]
        if not pairs:
            continue
        have = {}
        for m in members:
            for mid in attached.get(m, ()):
                have[mid] = have.get(mid, 0) + 1
        free = [m for m in members if m not in attached]
        existing = max(have, key=lambda k: have[k]) if have else None
        if existing is None and len(free) < 2:
            continue
        if existing is not None and not free:
            continue
        reasons = []
        for _, (sc, rs) in sorted(pairs, key=lambda kv: -kv[1][0]):
            for r in rs:
                if r not in reasons:
                    reasons.append(r)
        score = round(sum(v[0] for _, v in pairs) / len(pairs), 2)
        shown = free if existing is not None else members
        first = sorted((feats[m] for m in shown), key=lambda f: (-len(f["title"]), f["title"]))[0]
        kind = "lookup" if any(MAPPING_WORDS.search(feats[m]["title"]) and re.search(r"look|map|categor|code|classif|cross", feats[m]["title"], re.I)
                               for m in shown) else ("join_rule" if any(re.search(r"\bjoin|match\b", feats[m]["title"], re.I) for m in shown)
                                                      else "other")
        out.append({"id": _short("|".join(sorted(members))), "score": score, "reasons": reasons[:6],
                    "suggested_name": re.sub(r"\s+", " ", first["title"]).strip()[:80] or "Mapping", "suggested_kind": kind,
                    "suggested_labels": sorted({t for m in shown for t in feats[m]["ttok"]} & set.intersection(*[feats[m]["ttok"] for m in shown]))[:4]
                    if shown else [],
                    "existing_mapping_id": existing,
                    "existing_mapping_name": (conn.execute("SELECT name FROM mappings WHERE id = ?", (existing,)).fetchone() or [None])[0] if existing else None,
                    "process_count": len({feats[m]["pid"] for m in members}),
                    "nodes": [{"node_id": m, "project_id": feats[m]["pid"], "process_name": L["projects"][feats[m]["pid"]]["name"],
                               "title": feats[m]["title"], "type": feats[m]["type"], "attached": m in attached} for m in
                              sorted(members, key=lambda m: (L["projects"][feats[m]["pid"]]["name"].lower(), feats[m]["title"]))]})
    out.sort(key=lambda c: (-c["score"], -c["process_count"], c["suggested_name"].lower()))
    return {"candidates": out[:limit], "total": len(out), "min_score": min_score,
            "how": "Steps in different processes are compared on linked code, SQL, names, descriptions and "
                   "the data sources that feed them. Suggestions only: nothing is attached until you create or attach a mapping."}


def h_dismiss_candidate(conn, g, q, b):
    ids = (b or {}).get("node_ids") or []
    n = 0
    for nid in ids:
        if conn.execute("SELECT 1 FROM nodes WHERE id = ?", (str(nid),)).fetchone():
            conn.execute("INSERT OR IGNORE INTO mapping_dismissed(node_id, created_at) VALUES (?,?)", (str(nid), now()))
            n += 1
    return {"dismissed": n}


def h_node_mapping_suggestions(conn, g, q, b):
    """For one node: existing mappings that look like it, and similar nodes in other processes (with their mappings)."""
    nid = str(g[0])
    node = core.get_node_row(conn, nid)
    L = _load_all(conn)
    usage = compute_source_usage(conn, L)
    ng = _upstream_groups(L, usage)
    n = L["nodes"][nid]
    me = _node_features(n, L, ng)
    feats = _features_all(conn, L)
    att = {}
    for u in conn.execute("SELECT * FROM mapping_uses WHERE role = 'use'"):
        att.setdefault(u["node_id"], []).append(u["mapping_id"])
    mine = set(att.get(nid, []))
    sim = []
    for oid, f in feats.items():
        if oid == nid or f["pid"] == me["pid"]:
            continue
        sc, rs = pair_similarity(me, f)
        if sc >= 0.4:
            sim.append((sc, rs, oid))
    sim.sort(key=lambda t: -t[0])
    mappings = {}
    for sc, rs, oid in sim:
        for mid in att.get(oid, []):
            if mid not in mine:
                cur = mappings.setdefault(mid, {"score": 0, "reasons": []})
                if sc > cur["score"]:
                    cur.update(score=sc, reasons=rs)
    # also by the mapping's own name / labels / rule text
    own = me["ttok"] | me["xtok"]
    for m in conn.execute("SELECT * FROM mappings").fetchall():
        if m["id"] in mine:
            continue
        mt = tokens(" ".join([m["name"], m["description"] or "", m["definition"] or ""] + loads(m["labels"], [])))
        jm = jaccard(me["ttok"], tokens(m["name"] + " " + " ".join(loads(m["labels"], []))))
        sc = max(0.8 * jm, 0.5 * jaccard(own, mt))
        if sc >= 0.3:
            cur = mappings.setdefault(m["id"], {"score": 0, "reasons": []})
            if sc > cur["score"]:
                cur.update(score=round(sc, 2), reasons=["name / labels match the mapping"])
    ms = []
    for mid, v in sorted(mappings.items(), key=lambda kv: -kv[1]["score"])[:5]:
        r = conn.execute("SELECT * FROM mappings WHERE id = ?", (mid,)).fetchone()
        if r:
            ms.append({"mapping_id": mid, "name": r["name"], "kind": r["kind"], "labels": loads(r["labels"], []),
                       "score": round(v["score"], 2), "reasons": v["reasons"]})
    return {"node_id": nid, "mappings": ms,
            "similar_nodes": [{"node_id": oid, "title": L["nodes"][oid]["title"], "project_id": L["nodes"][oid]["project_id"],
                               "process_name": L["projects"][L["nodes"][oid]["project_id"]]["name"], "score": round(sc, 2),
                               "reasons": rs, "mapping_ids": att.get(oid, [])} for sc, rs, oid in sim[:6]],
            "node_type": node["type"]}
