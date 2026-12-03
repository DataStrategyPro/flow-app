"""
Synthetic process used to check the graph layout: a long input column, a chain of steps, a wide fan of checks, and a few
human-validation nodes. Generic names only (no client data). build(post) creates it through the HTTP API:

    post(path, body) -> parsed JSON response
"""

SYSTEMS = ["SAP", "TM1", "Cognos", "Oracle EBS"]       # seeded in every database


def build(post, name="Capital adequacy (layout fixture)"):
    pid = post("/api/projects", {"name": name, "client": "Layout fixture"})["id"]
    node = lambda t, title, **kw: post("/api/projects/%d/nodes" % pid, dict(type=t, title=title, **kw))["id"]
    edge = lambda a, b, label="": post("/api/projects/%d/edges" % pid, {"source_id": a, "target_id": b, "label": label})
    inputs = []
    for i in range(9):
        sysname = SYSTEMS[i % len(SYSTEMS)] if i < 7 else None      # two inputs with no recorded system
        nid = node("input", "Input %d" % (i + 1), **({"phase_to": "automation"} if i >= 7 else {}))   # two inputs only exist in Discovery
        if sysname:
            sid = post("/api/projects/%d/sources" % pid, {"name": "Source %d" % (i + 1), "node_id": nid, "create_node": False, "systems": [sysname]})["id"]
        inputs.append(nid)
    steps = [node("process", "Step %d" % (i + 1), data={"tool": "Excel", "manual": "Y" if i % 2 == 0 else "N"},
                  **({"phase_from": "automation"} if i >= 4 else {})) for i in range(7)]
    for i, inp in enumerate(inputs):
        edge(inp, steps[min(i // 2, 3)], "extract" if i % 3 == 0 else "")
    for a, b in zip(steps, steps[1:6]):
        edge(a, b, "carry forward")
    checks = [node("check", "Check %d" % (i + 1), phase_from="automation") for i in range(11)]
    for i, c in enumerate(checks):
        edge(steps[5], c, "ties to source %d" % (i + 1))
        edge(c, steps[6], "result %d" % (i + 1))
    out = node("output", "Quarterly pack")
    dlv = node("delivery", "Board pack")
    edge(steps[6], out, "final numbers"); edge(out, dlv, "")
    for k, s in enumerate((steps[1], steps[3], steps[6])):
        v = node("human_validation", "Review %d" % (k + 1), data={"responsibility": "Finance lead"})
        edge(v, s, "validates")        # live data draws these from the validation node to what it validates
    edge(node("human_validation", "Review of input", data={"responsibility": "Data owner"}), inputs[0], "validates")
    return pid
