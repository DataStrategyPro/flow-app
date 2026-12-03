"""
Headless render check: starts the app on 127.0.0.1 against a COPY of a database, opens every process in a real
browser at a desktop and a phone size, and fails on any on-screen error toast, script error, or node count mismatch.
Also checks that the page links a versioned app.js and that static files are sent with Cache-Control: no-cache,
and that an unknown node type draws as a grey box instead of stopping the screen.

    python tests/render_check.py [--db path/to/flowkb.db] [--shots DIR]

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db"); ap.add_argument("--shots")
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
    try:
        for _ in range(120):
            try: urllib.request.urlopen(base + "/login", timeout=1); break
            except Exception as e:
                if getattr(e, "code", None): break
                time.sleep(0.5)
        else:
            sys.exit("server did not start; see " + log.name)
        # which processes exist (read straight from the copy; read-only)
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        procs = [(r[0], r[1]) for r in c.execute("select id, name from projects order by id")]
        counts = {}
        for pid, _n in procs:
            counts[pid] = c.execute("select count(*) from nodes where project_id=? and status not in ('archived','superseded')", (pid,)).fetchone()[0]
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
                    drawn = page.locator("#nodeLayer .node").count()
                    panel = page.evaluate("document.querySelector('#panel').children.length")
                    tag = "%s / process %d" % (label, pid)
                    if toast: problems.append("%s: error toast: %s" % (tag, toast))
                    if errs: problems.append("%s: %s" % (tag, "; ".join(errs[:3])))
                    if drawn != counts[pid]: problems.append("%s: %d nodes drawn, database has %d" % (tag, drawn, counts[pid]))
                    if panel < 3: problems.append("%s: side panel only has %d element(s)" % (tag, panel))
                    print("%-22s nodes %d/%d  panel items %d  %s" % (tag, drawn, counts[pid], panel, "OK" if not (toast or errs) else "PROBLEM"))
                    if a.shots: page.screenshot(path=os.path.join(a.shots, "process-%d-%s.png" % (pid, label)))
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
        for want in ("/app.js?v=" + ver, "/style.css?v=" + ver):
            if want not in page_html: problems.append("page does not link " + want)
        jsver = re.search(r"APP_JS_VERSION = '([^']+)'", open(os.path.join(ROOT, "static", "app.js")).read()).group(1)
        if jsver != ver: problems.append("static/app.js APP_JS_VERSION %s != APP_VERSION %s" % (jsver, ver))
        for path in ("/", "/app.js?v=" + ver, "/style.css?v=" + ver):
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
