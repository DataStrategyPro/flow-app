"""
Flow KB process chain (schema 7): every process collapsed into one node, with arrows for process-to-process dependencies.

An input (data source) can say it is fed by another process, by one of that process's outputs (or steps) or by the process in
general (core.source_feeds). The chain is derived from those links: process A -> process B when an input of B is fed by A.
Upstream of the processes it can also show the source systems their inputs come from and the inputs shared by several
processes. Cycles (A feeds B feeds A) and processes with no links (orphans) are reported so the screen can show them.

Read-only; the screen lays it out with static/layout.js (FlowLayout.chain) and expands a process inline from /api/projects/{id}.
"""
import flowkb_core as core
import flowkb_insights as ins


def _sccs(ids, succ):
    "Strongly connected components (Tarjan, iterative). Returns a list of lists."
    index, low, on, stack, out, counter = {}, {}, set(), [], [], [0]
    for root in ids:
        if root in index:
            continue
        work = [(root, iter(succ.get(root, ())))]
        index[root] = low[root] = counter[0]; counter[0] += 1
        stack.append(root); on.add(root)
        while work:
            v, it = work[-1]
            nxt = next(it, None)
            if nxt is not None:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter[0]; counter[0] += 1
                    stack.append(nxt); on.add(nxt)
                    work.append((nxt, iter(succ.get(nxt, ()))))
                elif nxt in on:
                    low[v] = min(low[v], index[nxt])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop(); on.discard(w); comp.append(w)
                    if w == v:
                        break
                out.append(comp)
    return out


def compute_chain(conn, include_eliminated=False):
    L = ins._load_all(conn)
    counts = core.counts_for(conn)
    SG = core.load_system_graph(conn)
    links = core.process_links(conn)
    FB = core.feeds_by_source(conn)
    nodes = L["nodes"]
    src_rows = {r["id"]: r for r in conn.execute("SELECT * FROM sources")}
    by_proc_inputs = {}
    for n in nodes.values():
        if n["type"] == "input" and n.get("status") == "active" and n.get("source_id") in src_rows:
            by_proc_inputs.setdefault(n["project_id"], []).append(n)
    procs = []
    for pid, p in sorted(L["projects"].items(), key=lambda kv: (kv[1]["name"].lower(), kv[0])):
        c = counts.get(pid, {})
        ins_ = by_proc_inputs.get(pid, [])
        sids = {n["source_id"] for n in ins_ if include_eliminated or src_rows[n["source_id"]]["source_kind"] != "eliminated"}
        with_sys = {s for s in sids if SG["links"].get(s)}
        with_proc = {s for s in sids if FB.get(s)}
        outs = [{"id": n["id"], "title": n["title"], "type": n["type"]} for n in sorted(
            (n for n in nodes.values() if n["project_id"] == pid and n["type"] in core.FEED_NODE_TYPES and n.get("status") == "active"),
            key=lambda n: (0 if n["type"] == "output" else 1, (n["title"] or "").lower()))]
        procs.append({"id": pid, "name": p["name"], "phase": p["phase"], "updated_at": p["updated_at"],
                      "counts": {"inputs": c.get("input", 0), "steps": c.get("process", 0), "outputs": c.get("output", 0),
                                 "checks": c.get("check", 0), "validators": c.get("human_validation", 0),
                                 "nodes": sum(v for k, v in c.items() if k != "edges")},
                      "inputs": {"total": len(sids), "from_process": len(with_proc), "with_system": len(with_sys),
                                 "unresolved": len(sids - with_sys - with_proc)},
                      "outputs": outs})
    ids = [p["id"] for p in procs]
    succ = {}
    for l in links:
        succ.setdefault(l["from_process_id"], []).append(l["to_process_id"])
    comps = [c for c in _sccs(ids, succ) if len(c) > 1]
    comp_of = {pid: i for i, c in enumerate(comps) for pid in c}
    for l in links:
        a, b = l["from_process_id"], l["to_process_id"]
        l["id"] = "pl-%d-%d" % (a, b)
        l["cycle"] = a in comp_of and comp_of.get(a) == comp_of.get(b)
        l["inputs"] = len(l["feeds"])
    linked = {l["from_process_id"] for l in links} | {l["to_process_id"] for l in links}
    names = {p["id"]: p["name"] for p in procs}
    # upstream of the processes: source systems their inputs come from (directly), and inputs shared by several processes
    sysfeeds = {}
    for pid, lst in by_proc_inputs.items():
        for n in lst:
            s = src_rows[n["source_id"]]
            if not include_eliminated and s["source_kind"] == "eliminated":
                continue
            for i in SG["links"].get(s["id"], []):
                d = sysfeeds.setdefault(i, {}).setdefault(pid, {"process_id": pid, "source_ids": [], "input_node_ids": []})
                if s["id"] not in d["source_ids"]:
                    d["source_ids"].append(s["id"])
                d["input_node_ids"].append(n["id"])
    want = core.system_ancestors(SG, set(sysfeeds))
    depth = core.system_depths(SG)
    systems = [{"id": i, "name": SG["systems"][i]["name"], "kind": SG["systems"][i]["kind"],
                "kind_label": core.SYSTEM_KIND_LABELS.get(SG["systems"][i]["kind"], SG["systems"][i]["kind"]),
                "color": SG["systems"][i]["color"], "depth": depth.get(i, 0),
                "feeds": sorted(sysfeeds.get(i, {}).values(), key=lambda d: d["process_id"])}
               for i in sorted(want, key=lambda i: SG["systems"][i]["name"].lower())]
    sedges = [{"from_id": e["from_id"], "to_id": e["to_id"], "method": e["method"]} for e in SG["edges"]
              if e["from_id"] in want and e["to_id"] in want]
    usage = ins.compute_source_usage(conn, L)
    shared = []
    for x in usage["groups"]:
        if not x["shared"] or (x["form_code"] == "eliminated" and not include_eliminated):
            continue
        shared.append({"id": x["id"], "name": x["name"], "form_code": x["form_code"], "form": x["form"],
                       "system_ids": [t["id"] for t in x["systems"]], "fed_by": x.get("fed_by") or [],
                       "processes": [{"process_id": p["id"], "source_ids": p["source_ids"], "input_node_ids": p["node_ids"]}
                                     for p in x["processes"]]})
    return {"processes": procs, "links": links, "systems": systems, "system_edges": sedges, "shared_inputs": shared,
            "cycles": [sorted(c, key=lambda i: names[i].lower()) for c in comps],
            "orphans": [pid for pid in ids if pid not in linked],
            "summary": {"processes": len(procs), "links": len(links), "inputs_fed_by_process": sum(l["inputs"] for l in links),
                        "cycles": len(comps), "orphans": len([pid for pid in ids if pid not in linked]),
                        "unresolved_inputs": sum(p["inputs"]["unresolved"] for p in procs)}}


def h_process_chain(conn, g, q, b):
    """GET /api/process-chain: every process as one node, process -> process links derived from inputs fed by another process,
    the source systems and shared inputs upstream of them, cycles and orphans. ?include_eliminated=1 counts eliminated inputs."""
    return compute_chain(conn, ins._flag(q, "include_eliminated"))
