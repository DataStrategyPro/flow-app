"""
Headless render check: starts the app on 127.0.0.1 against a COPY of a database, opens every process in a real
browser at a desktop and a phone size, and fails on any on-screen error toast, script error, or node count mismatch.
Also checks that the page links a versioned app.js and that static files are sent with Cache-Control: no-cache,
and that an unknown node type draws as a grey box instead of stopping the screen.
3.5.0: also checks the process chain (toolbar Chain): every process drawn once collapsed with one arrow per process link, expanding
one process draws its own graph inline (and the arrows reach its fed inputs), Expand all / Collapse all, and in the editor the
upstream-process nodes (one per process feeding an input, hidden by "Upstream processes", double-click opens that process).

    python tests/render_check.py [--db path/to/flowkb.db] [--shots DIR] [--synthetic] [--metrics]

--synthetic adds a generic layout-fixture process (long input column, chain of steps, a fan of checks, human validations)
to the COPY of the database. --metrics also presses Tidy on every process and prints the graph's width and height before
(as stored) and after, and checks the layout rules (see check_layout below).

Needs `pip install playwright` and a Chrome / Chromium (set CHROME=/path if not /usr/bin/google-chrome).
Without --db it uses a fresh database (the bundled example process). Throwaway secrets, nothing leaves 127.0.0.1.
"""
import argparse, os, re, shutil, signal, socket, sqlite3, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PASSWORD = "render-check-throwaway-pw"
MCP = "render-check-throwaway-mcp-token-0123456789"


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


MEASURE_JS = """() => { const out = []; for (const [id, el] of S.els) { if (el.hidden) continue;
  const n = S.nodes.get(id) || (window.S && S.sysNodes && S.sysNodes.get(id)) || (S.procNodes && S.procNodes.get(id)) || {}; out.push({ id, type: n.type || 'system', x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight }); } return out; }"""


def measure(page):
    r = page.evaluate(MEASURE_JS)
    if not r: return {"w": 0, "h": 0, "rects": []}
    x1 = min(q["x"] for q in r); y1 = min(q["y"] for q in r)
    x2 = max(q["x"] + q["w"] for q in r); y2 = max(q["y"] + q["h"] for q in r)
    return {"w": x2 - x1, "h": y2 - y1, "rects": r}


def check_layout(m):
    """Rules Tidy must meet: no node overlaps another, human validations sit above the flow (not below it), source-system nodes sit
    left of the inputs, and the graph is not taller than it is wide by more than 1.3x."""
    out, r = [], m["rects"]
    for i, a in enumerate(r):
        for b in r[i + 1:]:
            if a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]:
                out.append("nodes %s and %s overlap" % (a["id"], b["id"]))
    flow = [q for q in r if q["type"] in ("input", "process", "output", "check", "delivery")]
    if flow:
        top = min(q["y"] for q in flow); bottom = max(q["y"] + q["h"] for q in flow)
        for q in r:
            if q["type"] == "human_validation" and q["y"] + q["h"] > top: out.append("validation node %s is not above the flow" % q["id"])
        inputs = [q for q in r if q["type"] == "input"]
        for q in r:
            if q["type"] in ("system", "upproc") and inputs and q["x"] + q["w"] > min(i["x"] for i in inputs) + 1: out.append("%s node %s is not left of the inputs" % (q["type"], q["id"]))
    if m["h"] > m["w"] * 1.3 and len(r) > 12: out.append("graph is %d x %d: taller than wide" % (m["w"], m["h"]))
    return out[:6]


def check_filters(page):
    """Phase chips (Discovery / Automation / Production / All phases), Show retired and Source systems: the nodes on screen must be
    exactly the ones the filters allow, a source-system node shows only while an input it feeds does, and none of them throws."""
    bad = []
    js = """() => { const vis = Array.from(S.nodes.values()).filter(isVisible).map(n => n.id).sort();
      const drawn = Array.from(S.els).filter(([id, el]) => S.nodes.has(id) && !el.hidden).map(([id]) => id).sort();
      const sysVis = Array.from(S.sysNodes.values()).filter(s => !S.els.get(s.id).hidden).map(s => s.id).sort();
      const sysWant = Array.from(S.sysNodes.values()).filter(s => S.showSys && (s.inputs.some(id => isVisible(S.nodes.get(id))) || Array.from(S.sysNodes.values()).some(o => o.feeds.includes(s.id) && o.inputs.some(id => isVisible(S.nodes.get(id)))))).map(s => s.id).sort();
      return { same: JSON.stringify(vis) === JSON.stringify(drawn), n: vis.length, sysOk: JSON.stringify(sysVis) === JSON.stringify(sysWant), sys: sysVis.length, edges: document.querySelectorAll('#edgeLayer .edge').length } }"""
    seen = {}
    for chip in ("Discovery", "Automation", "Production", "All phases"):
        page.locator("#phaseStrip .ph", has_text=chip).first.click(); page.wait_for_timeout(150)
        r = page.evaluate(js); seen[chip] = r
        if not r["same"]: bad.append("%s: nodes on screen differ from what the phase filter allows" % chip)
        if not r["sysOk"]: bad.append("%s: source-system nodes do not match the visible inputs" % chip)
        page.click("#btnTidy"); page.wait_for_timeout(250)
        ov = [m for m in check_layout(measure(page)) if "overlap" in m or "above the flow" in m]
        if ov: bad.append("%s after Tidy: %s" % (chip, ov[0]))
    page.locator("#phaseStrip label", has_text="Show retired").locator("input").click(); page.wait_for_timeout(150)
    r = page.evaluate(js)
    if not r["same"] or not r["sysOk"]: bad.append("Show retired: nodes on screen differ from the filter")
    page.locator("#phaseStrip label", has_text="Show retired").locator("input").click()
    page.locator("#phaseStrip label", has_text="Source systems").locator("input").click(); page.wait_for_timeout(150)
    r = page.evaluate(js)
    if r["sys"] != 0 and seen["All phases"]["sys"] != 0: bad.append("Source systems off: system nodes still shown")
    page.locator("#phaseStrip label", has_text="Source systems").locator("input").click(); page.wait_for_timeout(150)
    page.locator("#phaseStrip .ph", has_text="All phases").first.click()
    if os.environ.get("DEBUG_LAYOUT"): print("    phases:", {k: (v["n"], v["sys"]) for k, v in seen.items()})
    return bad


def check_manual(page):
    """A node dragged by hand stays where it was dropped after a reload (positions are saved), and a source-system node follows the
    inputs it feeds."""
    bad = []
    page.evaluate("fitView()"); page.wait_for_timeout(200)
    pick = page.evaluate("""() => { const n = Array.from(S.nodes.values()).filter(isVisible).find(n => n.type === 'process'); if (!n) return null; const b = S.els.get(n.id).getBoundingClientRect(); return { id: n.id, x: b.x, y: b.y, w: b.width, k: S.view.k } }""")
    if not pick: return bad
    page.mouse.move(pick["x"] + 8, pick["y"] + 5); page.mouse.down(); page.mouse.move(pick["x"] + 48, pick["y"] + 45, steps=5); page.mouse.up()
    page.wait_for_timeout(1200)
    moved = page.evaluate("id => { const n = S.nodes.get(id); return [n.x, n.y] }", pick["id"])
    page.reload(); page.wait_for_selector("#nodeLayer .node", state="attached"); page.wait_for_timeout(900)
    after = page.evaluate("id => { const n = S.nodes.get(id); return n ? [n.x, n.y] : null }", pick["id"])
    if after != moved: bad.append("a node moved by hand did not keep its position after reload: %s -> %s" % (moved, after))
    # the system node of an input moves with it
    r = page.evaluate("""() => { const sn = Array.from(S.sysNodes.values()).find(s => s.visible && s.inputs.length === 1); if (!sn) return null;
      const n = S.nodes.get(sn.inputs[0]); const before = sn.y; n.y += 500; refreshNode(n.id); renderEdges(); const after = sn.y; n.y -= 500; refreshNode(n.id); renderEdges(); return [before, after] }""")
    if os.environ.get("DEBUG_LAYOUT"): print("    manual drag kept: %s; system node y before/after moving its input: %s" % (after == moved, r))
    if r and not (r[1] > r[0] + 200): bad.append("a source-system node did not follow its input (y %s -> %s)" % tuple(r))
    return bad


def check_chain(page, base, shots, db):
    """The process chain: collapsed, one expanded, all expanded, collapsed again; plus upstream-process nodes in the editor.
    Expected numbers come straight from the (copied) database."""
    import json as _j
    bad = []
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    procs = [r[0] for r in c.execute("select id from projects order by id")]
    live = {pid: c.execute("select count(*) from nodes where project_id=? and status not in ('archived','superseded')", (pid,)).fetchone()[0] for pid in procs}
    has_feeds = c.execute("select name from sqlite_master where name='source_feeds'").fetchone() is not None
    links = c.execute("select distinct f.from_project_id, s.project_id from source_feeds f join sources s on s.id=f.source_id").fetchall() if has_feeds else []
    ups = {}
    if has_feeds:
        for pid, frm in c.execute("select distinct n.project_id, f.from_project_id from source_feeds f join nodes n on n.source_id=f.source_id "
                                  "where n.type='input' and n.status not in ('archived','superseded')"):
            ups.setdefault(pid, set()).add(frm)
    c.close()
    page.evaluate("localStorage.removeItem('flowkb.chain.expanded')")
    page.goto(base + "/"); page.wait_for_selector("#nodeLayer", state="attached"); page.wait_for_timeout(900)
    page.click("#btnChain"); page.wait_for_selector("#chain .cx-stage", timeout=10000); page.wait_for_timeout(500)
    st = lambda: page.evaluate("""() => ({ cards: document.querySelectorAll('#chain .cx-proc').length, frames: document.querySelectorAll('#chain .cx-frame').length,
        nodes: document.querySelectorAll('#chain .cx-node').length, plinks: document.querySelectorAll('#chain .cx-e.proc').length,
        fed: document.querySelectorAll('#chain .cx-node.fed').length, canvas: getComputedStyle(document.querySelector('#canvas')).display })""")
    r = st()
    print("chain collapsed: %d process cards (db %d), %d process links (db %d)" % (r["cards"], len(procs), r["plinks"], len(links)))
    if r["cards"] != len(procs): bad.append("chain: %d process cards, database has %d processes" % (r["cards"], len(procs)))
    if r["plinks"] != len(links): bad.append("chain: %d process-to-process arrows, database has %d links" % (r["plinks"], len(links)))
    if r["canvas"] != "none": bad.append("chain: the editor canvas is still showing under the chain view")
    if shots: page.screenshot(path=os.path.join(shots, "chain-1-collapsed.png"))
    # expand one: the downstream end of the first link (it has an input fed by another process), else the first process
    target = links[0][1] if links else (procs[0] if procs else None)
    if target is not None:
        page.click("#chain .cx-proc[data-pid='%d']" % target); page.wait_for_selector("#chain .cx-frame", timeout=10000); page.wait_for_timeout(400)
        r = st()
        print("chain one expanded (process %d): frames %d, inner nodes %d (db %d), fed inputs %d, process arrows %d" % (target, r["frames"], r["nodes"], live[target], r["fed"], r["plinks"]))
        if r["frames"] != 1 or r["cards"] != len(procs) - 1: bad.append("chain: expanding one process gave %d frames and %d cards" % (r["frames"], r["cards"]))
        if r["nodes"] != live[target]: bad.append("chain: expanded process %d draws %d nodes, database has %d" % (target, r["nodes"], live[target]))
        if links and not r["fed"]: bad.append("chain: the expanded process shows no input fed by another process")
        if links and r["plinks"] < 1: bad.append("chain: no arrow into the expanded process")
        if shots: page.screenshot(path=os.path.join(shots, "chain-2-one-expanded.png"))
    page.locator("#chain .ov-head button", has_text="Expand all").click(); page.wait_for_timeout(1200)
    r = st()
    total = sum(live.values())
    print("chain all expanded: frames %d, inner nodes %d (db %d), process arrows %d" % (r["frames"], r["nodes"], total, r["plinks"]))
    if r["frames"] != len(procs) or r["cards"] != 0: bad.append("chain: Expand all gave %d frames and %d cards" % (r["frames"], r["cards"]))
    if r["nodes"] != total: bad.append("chain: Expand all draws %d nodes, database has %d" % (r["nodes"], total))
    if shots:
        page.screenshot(path=os.path.join(shots, "chain-3-all-expanded.png"))
        page.locator("#chain .cx-zoom button", has_text="＋").click(); page.wait_for_timeout(100)
        page.screenshot(path=os.path.join(shots, "chain-3b-all-expanded-zoomed.png"))
    # expanded state survives a reload of the view
    page.click("#btnChain"); page.wait_for_timeout(200); page.click("#btnChain"); page.wait_for_selector("#chain .cx-stage"); page.wait_for_timeout(1000)
    if st()["frames"] != len(procs): bad.append("chain: expanded processes were not remembered")
    page.locator("#chain .ov-head button", has_text="Collapse all").click(); page.wait_for_timeout(400)
    r = st()
    if r["frames"] != 0 or r["cards"] != len(procs): bad.append("chain: Collapse all left %d frames" % r["frames"])
    page.locator("#chain .ov-head button.primary").click(); page.wait_for_timeout(300)
    if page.evaluate("getComputedStyle(document.querySelector('#canvas')).display") == "none": bad.append("chain: Back did not return to the editor")
    # editor: upstream-process nodes
    for pid, frm in sorted(ups.items()):
        page.evaluate("id => localStorage.setItem('flowkb.lastProject', String(id))", pid)
        page.goto(base + "/"); page.wait_for_selector("#nodeLayer .node", timeout=10000); page.wait_for_timeout(900)
        n = page.locator("#nodeLayer .node.t-upproc:not([hidden])").count()
        print("editor process %d: %d upstream-process nodes (db %d)" % (pid, n, len(frm)))
        if n != len(frm): bad.append("editor process %d: %d upstream-process nodes, database says %d" % (pid, n, len(frm)))
        page.click("#btnTidy"); page.wait_for_timeout(900)
        lay = [m for m in check_layout(measure(page)) if "overlap" in m or "left of" in m]
        if lay: bad.append("editor process %d after Tidy: %s" % (pid, lay[0]))
        if shots: page.evaluate("fitView()"); page.wait_for_timeout(200); page.screenshot(path=os.path.join(shots, "editor-process-%d-upstream-nodes.png" % pid))
        lab = page.locator("#phaseStrip label", has_text="Upstream processes")
        if not lab.count(): bad.append("editor process %d: no Upstream processes checkbox" % pid); continue
        lab.locator("input").click(); page.wait_for_timeout(150)
        if page.locator("#nodeLayer .node.t-upproc:not([hidden])").count(): bad.append("editor process %d: Upstream processes off still shows them" % pid)
        lab.locator("input").click(); page.wait_for_timeout(150)
        up = sorted(frm)[0]
        page.locator("#nodeLayer .node.t-upproc[data-id='proc:%d']" % up).dispatch_event("dblclick"); page.wait_for_timeout(1200)
        now_pid = page.evaluate("S.project && S.project.id")
        if now_pid != up: bad.append("editor process %d: double-clicking the upstream node opened %s, not %d" % (pid, now_pid, up))
        # the input panel lists the upstream process
        page.evaluate("id => localStorage.setItem('flowkb.lastProject', String(id))", pid)
        page.goto(base + "/"); page.wait_for_selector("#nodeLayer .node", timeout=10000); page.wait_for_timeout(700)
        nid = page.evaluate("() => { const n = Array.from(S.nodes.values()).find(n => n.type === 'input' && n.source_id && (S.sources.get(n.source_id).fed_by || []).length); return n && n.id }")
        if nid:
            page.evaluate("id => select({kind:'node', id})", nid); page.wait_for_timeout(200)
            if not page.locator("#panel .proc-chip").count(): bad.append("editor process %d: input panel does not list the upstream process" % pid)
            if shots: page.screenshot(path=os.path.join(shots, "editor-process-%d-input-panel.png" % pid))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db"); ap.add_argument("--shots"); ap.add_argument("--synthetic", action="store_true"); ap.add_argument("--metrics", action="store_true")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    tmp = tempfile.mkdtemp(prefix="flowkb-render-")
    db = os.path.join(tmp, "flowkb.db")
    if a.db:
        shutil.copy(a.db, db)
    port = free_port()
    env = dict(os.environ, FLOWKB_DB=db, FLOWKB_PASSWORD=PASSWORD, FLOWKB_MCP_TOKEN=MCP, FLOWKB_PORT=str(port),
               FLOWKB_HOST="127.0.0.1", PLASH_PRODUCTION="", FLOWKB_SESSION_SECRET="render-check-session-secret-xyz")
    log = open(os.path.join(tmp, "server.log"), "w")
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "main.py")], cwd=tmp, env=env, stdout=log, stderr=subprocess.STDOUT,
                           start_new_session=True)
    base = "http://127.0.0.1:%d" % port
    problems = []
    metrics = []
    try:
        for _ in range(120):
            try: urllib.request.urlopen(base + "/login", timeout=1); break
            except Exception as e:
                if getattr(e, "code", None): break
                time.sleep(0.5)
        else:
            sys.exit("server did not start; see " + log.name)
        if a.synthetic:
            import http.cookiejar, json
            sys.path.insert(0, HERE)
            import layout_fixture
            jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            try: opener.open(base + "/login", ("password=" + PASSWORD).encode())
            except urllib.error.HTTPError: pass            # a no-login build has no /login
            def post(path, body):
                rq = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
                return json.loads(opener.open(rq).read().decode())
            layout_fixture.build(post)
        # which processes exist (read straight from the copy; read-only)
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        procs = [(r[0], r[1]) for r in c.execute("select id, name from projects order by id")]
        counts = {}
        has_parent = any(r[1] == "parent_node_id" for r in c.execute("pragma table_info(nodes)"))      # schema 8 drill-down
        for pid, _n in procs:
            counts[pid] = c.execute("select count(*) from nodes where project_id=? and status not in ('archived','superseded')"
                                    + (" and parent_node_id is null" if has_parent else ""), (pid,)).fetchone()[0]   # top level only
        sysexp = {}
        for pid, _n in procs:
            direct = {r[0] for r in c.execute("select distinct o.system_id from nodes n join source_origins o on o.source_id = n.source_id "
                                              "where n.project_id=? and n.type='input' and n.status not in ('archived','superseded')", (pid,))}
            feeds = c.execute("select from_id, to_id from system_edges").fetchall()
            want, todo = set(direct), list(direct)
            while todo:
                t = todo.pop()
                for f, to in feeds:
                    if to == t and f not in want: want.add(f); todo.append(f)
            sysexp[pid] = len(want)
        c.close()
        if a.shots: os.makedirs(a.shots, exist_ok=True)
        with sync_playwright() as pw:
            b = pw.chromium.launch(executable_path=os.environ.get("CHROME", "/usr/bin/google-chrome"), args=["--no-sandbox"])
            for label, kw in (("desktop", {"viewport": {"width": 1400, "height": 900}}), ("mobile", pw.devices["Pixel 7"])):
                ctx = b.new_context(**kw)
                page = ctx.new_page()
                errs = []
                page.on("pageerror", lambda e, errs=errs: errs.append("pageerror: %s" % e))
                page.on("console", lambda m, errs=errs: errs.append("console: " + m.text) if m.type == "error" else None)
                page.goto(base + "/login")
                if page.locator("#password").count():
                    page.fill("#password", PASSWORD); page.click("button[type=submit]")
                    page.wait_for_url(base + "/")
                for pid, name in procs:
                    errs.clear()
                    page.evaluate("id => localStorage.setItem('flowkb.lastProject', String(id))", pid)
                    page.goto(base + "/"); page.wait_for_selector("#nodeLayer", state="attached"); page.wait_for_timeout(1200)
                    toast = page.evaluate("(() => { const t = document.querySelector('#toast'); return t && !t.hidden && t.className === 'err' ? t.textContent : '' })()")
                    drawn = page.locator("#nodeLayer .node:not(.t-system):not(.t-upproc):not([hidden])").count()   # sub-nodes stay hidden until opened
                    panel = page.evaluate("document.querySelector('#panel').children.length")
                    tag = "%s / process %d" % (label, pid)
                    if toast: problems.append("%s: error toast: %s" % (tag, toast))
                    if errs: problems.append("%s: %s" % (tag, "; ".join(errs[:3])))
                    sysdrawn = page.locator("#nodeLayer .node.t-system:not([hidden])").count()
                    if sysdrawn != sysexp[pid]: problems.append("%s: %d source-system nodes drawn, the inputs' systems give %d" % (tag, sysdrawn, sysexp[pid]))
                    if drawn != counts[pid]: problems.append("%s: %d nodes drawn, database has %d" % (tag, drawn, counts[pid]))
                    if panel < 3: problems.append("%s: side panel only has %d element(s)" % (tag, panel))
                    print("%-22s nodes %d/%d  system nodes %d/%d  panel items %d  %s" % (tag, drawn, counts[pid], sysdrawn, sysexp[pid], panel, "OK" if not (toast or errs) else "PROBLEM"))
                    if a.shots: page.screenshot(path=os.path.join(a.shots, "process-%d-%s.png" % (pid, label)))
                    if a.metrics and label == "desktop":
                        before = measure(page)
                        page.click("#btnTidy"); page.wait_for_timeout(1500)
                        after = measure(page)
                        print("  layout %-40s as stored %5d x %-5d  after Tidy %5d x %-5d  (aspect %.2f)" % (
                            name[:40], before["w"], before["h"], after["w"], after["h"], after["w"] / max(1, after["h"])))
                        metrics.append((pid, name, before, after))
                        if os.environ.get("DEBUG_LAYOUT"):
                            rr = after["rects"]; fl = [q for q in rr if q["type"] in ("input", "process", "output", "check", "delivery")]
                            print("    flow %d..%d  all %d..%d  tallest node %d  ranks(x)=%s" % (min(q["y"] for q in fl), max(q["y"] + q["h"] for q in fl), min(q["y"] for q in rr), max(q["y"] + q["h"] for q in rr), max(q["h"] for q in rr), len({q["x"] for q in fl})))
                        problems += ["%s after Tidy: %s" % (tag, m) for m in check_layout(after)]
                        if page.evaluate("typeof FlowLayout") != "undefined":      # (skipped when run against an older release for a before / after comparison)
                            problems += ["%s: %s" % (tag, m) for m in check_filters(page)]
                            problems += ["%s: %s" % (tag, m) for m in check_manual(page)]
                        if a.shots: page.screenshot(path=os.path.join(a.shots, "process-%d-%s-after-tidy.png" % (pid, label)))
                        if a.shots:     # the whole graph at readable size: a window as big as the graph, then back
                            page.set_viewport_size({"width": min(6000, after["w"] + 520), "height": min(3200, after["h"] + 260)})
                            page.evaluate("fitView()"); page.wait_for_timeout(300)
                            page.screenshot(path=os.path.join(a.shots, "process-%d-%s-after-tidy-full.png" % (pid, label)))
                            page.set_viewport_size({"width": 1400, "height": 900})
                # 3.5.0: the process chain, expand / collapse, upstream-process nodes (skipped against an older release)
                if label == "desktop" and page.evaluate("typeof FlowLayout !== 'undefined' && typeof FlowLayout.chain === 'function'"):
                    errs.clear()
                    problems += ["%s: %s" % (label, m) for m in check_chain(page, base, a.shots, db)]
                    if errs: problems.append("%s / chain: %s" % (label, "; ".join(errs[:3])))
                # an unknown node type must not stop the screen
                if procs:
                    page.evaluate("id => localStorage.setItem('flowkb.lastProject', String(id))", procs[0][0])
                    page.goto(base + "/"); page.wait_for_selector("#nodeLayer .node", timeout=10000)
                    r = page.evaluate("""() => { try { const n = S.nodes.values().next().value; n.type = 'mystery_type'; renderAll(); renderPanel(); select({kind:'node', id:n.id}); return 'ok:' + document.querySelectorAll('#nodeLayer .node').length } catch (e) { return 'ERR ' + e.message } }""")
                    print("%-22s unknown node type -> %s" % (label, r))
                    if not r.startswith("ok:"): problems.append("%s: unknown node type breaks the screen: %s" % (label, r))
                    if a.shots and label == "desktop": page.screenshot(path=os.path.join(a.shots, "unknown-node-type-desktop.png"))
                ctx.close()
            b.close()
        # asset checks
        import http.cookiejar
        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        try: op.open(base + "/login", ("password=" + PASSWORD).encode())
        except Exception: pass
        page_html = op.open(base + "/").read().decode()
        ver = re.search(r'APP_VERSION = "([^"]+)"', open(os.path.join(ROOT, "flowkb_core.py")).read()).group(1)
        for want in ("/app.js?v=" + ver, "/style.css?v=" + ver, "/layout.js?v=" + ver):
            if want not in page_html: problems.append("page does not link " + want)
        jsver = re.search(r"APP_JS_VERSION = '([^']+)'", open(os.path.join(ROOT, "static", "app.js")).read()).group(1)
        if jsver != ver: problems.append("static/app.js APP_JS_VERSION %s != APP_VERSION %s" % (jsver, ver))
        for path in ("/", "/app.js?v=" + ver, "/style.css?v=" + ver, "/layout.js?v=" + ver):
            cc = op.open(base + path).headers.get("Cache-Control")
            print("Cache-Control %-22s %s" % (path, cc))
            if cc != "no-cache": problems.append("%s sent with Cache-Control %r" % (path, cc))
    finally:
        try: os.killpg(srv.pid, signal.SIGTERM)
        except Exception: pass
        shutil.rmtree(tmp, ignore_errors=True)
    if problems:
        print("\nFAILED:"); [print(" -", p) for p in problems]; sys.exit(1)
    print("\nAll render checks passed.")


if __name__ == "__main__":
    main()
