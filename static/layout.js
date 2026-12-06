/* Flow KB - automatic graph layout (Tidy). Pure functions, no DOM: loaded before app.js in the browser, and by node in tests.
 *
 * Left to right: source systems | inputs | steps ... | outputs | deliveries.
 *  - A rank (column) with more than a few nodes wraps into 2 or more sub-columns, so the graph gets close to the screen's shape.
 *    The number of rows per sub-column is chosen by trying a few and keeping the one whose width:height is nearest the target.
 *  - Human validations sit in a band above the graph, each over the node it validates; verifications in a band above those.
 *  - Source systems (virtual nodes, one per system, shared by all its inputs) sit in columns left of the inputs, each level with the
 *    average height of the nodes it feeds.
 */
(function (root) {
  'use strict';
  const FLOW_TYPES_OUT = { human_validation: 1, verification: 1, system: 1 };
  const isFlow = t => !FLOW_TYPES_OUT[t];

  /* Source-system columns. systems: [{id, w, h, inputs: [node ids], feeds: [system ids this one feeds]}]; boxOf(id) -> {x, y, w, h};
     leftX: x of the leftmost input. Returns {id: {x, y}}. A system that feeds another system sits one column further left. */
  function placeSystems(systems, boxOf, leftX, opts) {
    const o = Object.assign({ sysGap: 64, gapY: 18 }, opts || {});
    const byId = new Map(systems.map(s => [s.id, s]));
    const depth = new Map(systems.map(s => [s.id, 0]));
    for (let i = 0; i < systems.length + 1; i++) {      // longest chain to an input (bounded for cycles)
      let changed = false;
      for (const s of systems) for (const t of s.feeds || []) if (byId.has(t) && depth.get(s.id) <= depth.get(t) && depth.get(t) + 1 < systems.length + 1) { depth.set(s.id, depth.get(t) + 1); changed = true; }
      if (!changed) break;
    }
    const W = Math.max(0, ...systems.map(s => s.w));
    const cols = new Map();
    for (const s of systems) { const d = depth.get(s.id); if (!cols.has(d)) cols.set(d, []); cols.get(d).push(s); }
    const out = {}, centre = {};
    for (const d of Array.from(cols.keys()).sort((a, b) => a - b)) {
      const list = cols.get(d), x = leftX - (d + 1) * (W + o.sysGap);
      for (const s of list) {
        const ys = [];
        for (const id of s.inputs || []) { const b = boxOf(id); if (b) ys.push(b.y + b.h / 2); }
        for (const t of s.feeds || []) if (centre[t] != null) ys.push(centre[t]);
        s._y = ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : 0;
      }
      list.sort((a, b) => a._y - b._y || String(a.id).localeCompare(String(b.id)));
      let prev = -Infinity;
      for (const s of list) { let top = s._y - s.h / 2; if (top < prev + o.gapY) top = prev + o.gapY; out[s.id] = { x, y: top }; centre[s.id] = top + s.h / 2; prev = top + s.h; }
      // the pushes only ever move boxes down: shift the whole column back up by half the average push
      let drift = 0; for (const s of list) drift += out[s.id].y - (s._y - s.h / 2);
      drift /= list.length; for (const s of list) { out[s.id].y -= drift / 2; centre[s.id] -= drift / 2; }
    }
    return out;
  }

  /* inp: { nodes: [{id, type, x, y, w, h, partner}], edges: [{s, t}], systems: [...as placeSystems], aspect, opts }
     partner: the node a verification verifies (a human validation's partner comes from its edges).
     Returns { pos: {id: {x, y}}, width, height, rows } with the top-left at (40, 40). */
  function compute(inp) {
    const o = Object.assign({ gapY: 22, gapX: 60, subGap: 22, minRows: 4, maxRows: 10, bandGap: 46, aspect: 1.7 }, inp.opts || {});
    if (inp.aspect) o.aspect = inp.aspect;
    const nodes = inp.nodes, byId = new Map(nodes.map(n => [n.id, n]));
    const flow = nodes.filter(n => isFlow(n.type));
    const edges = (inp.edges || []).filter(e => byId.has(e.s) && byId.has(e.t));
    const fEdges = edges.filter(e => isFlow(byId.get(e.s).type) && isFlow(byId.get(e.t).type));

    // ranks: longest path from the inputs, inputs pulled up to the step they feed, unfinished outputs to the far right
    const depth = new Map(flow.map(n => [n.id, n.type === 'input' ? 0 : 1]));
    for (let i = 0; i < flow.length + 1; i++) {
      let changed = false;
      for (const e of fEdges) { const d = depth.get(e.s) + 1; if (d > depth.get(e.t) && d < flow.length + 2) { depth.set(e.t, d); changed = true; } }
      if (!changed) break;
    }
    for (const n of flow) if (n.type === 'input') { const ts = fEdges.filter(e => e.s === n.id).map(e => depth.get(e.t)); if (ts.length) depth.set(n.id, Math.max(0, Math.min(...ts) - 1)); }
    const maxD = Math.max(0, ...depth.values());
    for (const n of flow) if (n.type === 'output' && !fEdges.some(e => e.s === n.id)) depth.set(n.id, Math.max(depth.get(n.id), maxD));
    const rankKeys = Array.from(new Set(depth.values())).sort((a, b) => a - b);
    const ranks = rankKeys.map(k => flow.filter(n => depth.get(n.id) === k).sort((a, b) => a.y - b.y || a.x - b.x || String(a.id).localeCompare(String(b.id))));

    // order inside each rank: sweep by the average position of the neighbours, so linked nodes sit level and edges cross less.
    // Source systems take part as pseudo-neighbours of their inputs, which keeps the inputs of one system together.
    const nbrs = new Map(flow.map(n => [n.id, { up: [], down: [] }]));
    for (const e of fEdges) { nbrs.get(e.s).down.push(e.t); nbrs.get(e.t).up.push(e.s); }
    const sysOf = new Map();                               // input id -> system ids (ordered by the sweep below)
    const sysList = (inp.systems || []).slice();
    for (const s of sysList) for (const id of s.inputs || []) if (byId.has(id)) { if (!sysOf.has(id)) sysOf.set(id, []); sysOf.get(id).push(s.id); }
    const frac = new Map();
    const refrac = () => { for (const r of ranks) r.forEach((n, i) => frac.set(n.id, (i + 0.5) / r.length)); };
    const sysFrac = new Map(sysList.map((s, i) => [s.id, (i + 0.5) / sysList.length]));
    const sweep = (list, pick) => {
      const key = new Map();
      list.forEach((n, i) => { const v = pick(n).map(id => frac.get(id)).filter(x => x != null); key.set(n.id, v.length ? v.reduce((a, b) => a + b, 0) / v.length : frac.get(n.id)); });
      const idx = new Map(list.map((n, i) => [n.id, i]));
      list.sort((a, b) => key.get(a.id) - key.get(b.id) || idx.get(a.id) - idx.get(b.id));
    };
    refrac();
    for (let pass = 0; pass < 4; pass++) {
      if (pass % 2 === 0) for (const r of ranks) { sweep(r, n => nbrs.get(n.id).up); refrac(); }
      else for (let i = ranks.length - 1; i >= 0; i--) { sweep(ranks[i], n => nbrs.get(n.id).down); refrac(); }
      // inputs: group by system, systems ordered by their inputs
      if (sysList.length) {
        for (const s of sysList) { const v = (s.inputs || []).map(id => frac.get(id)).filter(x => x != null); if (v.length) sysFrac.set(s.id, v.reduce((a, b) => a + b, 0) / v.length); }
        const r0 = ranks.find(r => r.some(n => n.type === 'input'));
        if (r0 && pass >= 2) {
          const key = n => { const ss = sysOf.get(n.id); return ss && ss.length ? Math.min(...ss.map(id => sysFrac.get(id))) : null; };
          const withSys = r0.filter(n => key(n) != null), without = r0.filter(n => key(n) == null && n.type === 'input');
          if (withSys.length) {      // inputs of the same system next to each other (stable inside a system), then inputs with none
            const idx = new Map(r0.map((n, i) => [n.id, i]));
            withSys.sort((a, b) => key(a) - key(b) || idx.get(a.id) - idx.get(b.id));
            const others = r0.filter(n => n.type !== 'input');
            r0.splice(0, r0.length, ...withSys, ...without, ...others); refrac();
          }
        }
      }
    }

    // partner of each validation / verification
    const partnerOf = n => {
      if (n.partner && byId.has(n.partner)) return n.partner;
      for (const e of edges) { const other = e.s === n.id ? e.t : e.t === n.id ? e.s : null; if (other && byId.has(other) && isFlow(byId.get(other).type)) return other; }
      return null;
    };

    const layoutFor = R => {
      const pos = {};
      // rank blocks, wrapped into sub-columns (column by column), each block centred on the tallest one
      const blocks = ranks.map(r => {
        const nc = Math.max(1, Math.ceil(r.length / R)), rows = Math.ceil(r.length / nc), cols = [];
        for (let i = 0; i < r.length; i += rows) cols.push(r.slice(i, i + rows));
        const hs = cols.map(c => c.reduce((a, n) => a + n.h, 0) + o.gapY * (c.length - 1));
        return { cols, hs, H: Math.max(...hs), ws: cols.map(c => Math.max(...c.map(n => n.w))) };
      });
      const H = Math.max(0, ...blocks.map(b => b.H));
      let x = 0;
      blocks.forEach(b => {
        const top = (H - b.H) / 2;
        b.cols.forEach((c, ci) => { let y = top; for (const n of c) { pos[n.id] = { x, y }; y += n.h + o.gapY; } x += b.ws[ci] + (ci < b.cols.length - 1 ? o.subGap : 0); });
        x += o.gapX;
      });
      const box = id => { const n = byId.get(id); return pos[id] ? { x: pos[id].x, y: pos[id].y, w: n.w, h: n.h } : null; };
      // bands above the flow
      const band = (list, startTop) => {
        const items = list.map(n => { const p = partnerOf(n); return { n, x: p && pos[p] ? pos[p].x : null }; });
        items.sort((a, b) => (a.x == null ? Infinity : a.x) - (b.x == null ? Infinity : b.x) || String(a.n.id).localeCompare(String(b.n.id)));
        const rowsR = [];                                  // closest row to the graph first; right = right edge of its last item
        for (const it of items) {
          let r = it.x == null ? 0 : rowsR.findIndex(q => q.right + 18 <= it.x);
          if (r < 0 && rowsR.length < 3) r = rowsR.length;
          if (r < 0) { r = 0; rowsR.forEach((q, i) => { if (q.right < rowsR[r].right) r = i; }); }
          if (!rowsR[r]) rowsR[r] = { right: -Infinity, items: [] };
          const row = rowsR[r], px = Math.max(it.x == null ? -Infinity : it.x, row.right + 18, 0);
          row.items.push({ n: it.n, x: px }); row.right = px + it.n.w;
        }
        let top = startTop;
        for (const row of rowsR) {
          const rh = Math.max(...row.items.map(i => i.n.h)); top -= rh;
          for (const i of row.items) pos[i.n.id] = { x: i.x, y: top };
          top -= o.gapY;
        }
        return top + o.gapY;
      };
      let above = -o.bandGap;
      const vals = nodes.filter(n => n.type === 'human_validation');
      if (vals.length) above = band(vals, above) - o.bandGap * 0.6;
      const vers = nodes.filter(n => n.type === 'verification');
      if (vers.length) above = band(vers, above);
      // source systems
      const sys = sysList.filter(s => (s.inputs || []).some(id => pos[id]) || (s.feeds || []).length);
      const inputXs = flow.filter(n => n.type === 'input').map(n => pos[n.id].x);
      if (sys.length) {
        const leftX = inputXs.length ? Math.min(...inputXs) : 0;
        const sp = placeSystems(sys.map(s => Object.assign({}, s, { inputs: (s.inputs || []).filter(id => pos[id]) })), box, leftX, o);
        Object.assign(pos, sp);
      }
      // bounds, then shift to (40, 40)
      const sizeOf = id => byId.has(id) ? byId.get(id) : sysList.find(s => s.id === id);
      let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
      for (const id of Object.keys(pos)) { const s = sizeOf(id); if (!s) continue; x1 = Math.min(x1, pos[id].x); y1 = Math.min(y1, pos[id].y); x2 = Math.max(x2, pos[id].x + s.w); y2 = Math.max(y2, pos[id].y + s.h); }
      if (!isFinite(x1)) return { pos, width: 0, height: 0, rows: R };
      for (const id of Object.keys(pos)) { pos[id] = { x: Math.round(pos[id].x - x1 + 40), y: Math.round(pos[id].y - y1 + 40) }; }
      return { pos, width: Math.round(x2 - x1), height: Math.round(y2 - y1), rows: R };
    };

    // try several row counts; keep the one that fits the screen best (largest zoom to see everything), preferring fewer rows on a near tie
    let best = null;
    const longest = Math.max(1, ...ranks.map(r => r.length)), VH = 700, VW = VH * o.aspect;
    for (let R = o.minRows; R <= Math.max(o.minRows, o.maxRows); R++) {
      const lay = layoutFor(R);
      lay.fit = lay.height ? Math.min(VW / lay.width, VH / lay.height) : 1;
      if (!best || lay.fit > best.fit * 1.03) best = lay;
      if (R >= longest) break;                       // no rank wraps any more: larger values give the same layout
    }
    return best || { pos: {}, width: 0, height: 0, rows: o.minRows };
  }

  /* Process chain (3.5.0). inp: { procs: [{id, w, h}], links: [{s, t}], upstream: [{id, w, h, col, targets: [proc ids]}], opts }
     A process is one box (collapsed, or the frame of its expanded graph). Left to right by rank: a process sits one column right of
     the furthest process feeding it. Links that close a loop (A feeds B feeds A) are found by a depth-first search and left out of
     the ranking (reported in `back`, so they can be drawn as loop-backs). Processes with no links at all (orphans) sit in rows below
     the chain. Upstream nodes (source systems, shared inputs) sit in columns left of the first rank (col -1 is next to it, -2 further
     left), each level with the processes it feeds. Returns { pos: {id: {x, y}}, rank: {id: r}, back: [link index], orphans: [ids],
     orphanTop, width, height } with the top-left at (pad, pad). */
  function chain(inp) {
    const o = Object.assign({ gapX: 90, gapY: 34, upGap: 56, orphanGap: 70, pad: 40, wrapW: 1400 }, inp.opts || {});
    const procs = inp.procs || [], links = inp.links || [], ups = inp.upstream || [];
    const byId = new Map(procs.map(p => [p.id, p]));
    const succ = new Map(procs.map(p => [p.id, []])), deg = new Map(procs.map(p => [p.id, 0]));
    links.forEach((l, i) => { if (byId.has(l.s) && byId.has(l.t) && l.s !== l.t) { succ.get(l.s).push([l.t, i]); deg.set(l.s, deg.get(l.s) + 1); deg.set(l.t, deg.get(l.t) + 1); } });
    // depth-first search from the processes nobody feeds (then any left): an edge into the current path closes a loop
    const back = new Set(), state = new Map();
    const indeg = new Map(procs.map(p => [p.id, 0]));
    links.forEach(l => { if (byId.has(l.s) && byId.has(l.t) && l.s !== l.t) indeg.set(l.t, indeg.get(l.t) + 1); });
    const roots = procs.filter(p => indeg.get(p.id) === 0).map(p => p.id).concat(procs.map(p => p.id));
    for (const r of roots) {
      if (state.has(r)) continue;
      const st = [[r, 0]]; state.set(r, 1);
      while (st.length) {
        const top = st[st.length - 1], [v, k] = top, out = succ.get(v);
        if (k < out.length) {
          top[1]++;
          const [w, i] = out[k];
          if (state.get(w) === 1) back.add(i);
          else if (!state.has(w)) { state.set(w, 1); st.push([w, 0]); }
        } else { state.set(v, 2); st.pop(); }
      }
    }
    links.forEach((l, i) => { if (l.s === l.t) back.add(i); });
    // longest path rank over the forward links
    const rank = new Map(procs.map(p => [p.id, 0]));
    const fwd = links.map((l, i) => [l, i]).filter(([l, i]) => !back.has(i) && byId.has(l.s) && byId.has(l.t));
    for (let it = 0; it < procs.length + 1; it++) {
      let changed = false;
      for (const [l] of fwd) if (rank.get(l.t) < rank.get(l.s) + 1) { rank.set(l.t, rank.get(l.s) + 1); changed = true; }
      if (!changed) break;
    }
    const orphans = procs.filter(p => deg.get(p.id) === 0).map(p => p.id);
    const isOrphan = new Set(orphans);
    const main = procs.filter(p => !isOrphan.has(p.id));
    const cols = new Map();
    for (const p of main) { const r = rank.get(p.id); if (!cols.has(r)) cols.set(r, []); cols.get(r).push(p); }
    const order = Array.from(cols.keys()).sort((a, b) => a - b);
    const preds = new Map(procs.map(p => [p.id, []]));
    for (const [l] of fwd) preds.get(l.t).push(l.s);
    const pos = {}, centre = {};
    let x = o.pad, idx = new Map();
    for (const r of order) {
      const list = cols.get(r);
      // keep the input order in the first column; later columns follow the processes that feed them
      list.forEach((p, i) => { const ps = preds.get(p.id).filter(q => centre[q] != null); p._y = ps.length ? ps.reduce((a, q) => a + centre[q], 0) / ps.length : (idx.size ? 1e9 + i : i); });
      list.sort((a, b) => a._y - b._y || String(a.id).localeCompare(String(b.id)));
      const W = Math.max(...list.map(p => p.w));
      let prev = -Infinity;
      for (const p of list) {
        let top = p._y >= 1e8 || r === order[0] ? prev + o.gapY : p._y - p.h / 2;
        if (!isFinite(top)) top = o.pad;
        if (top < prev + o.gapY) top = prev + o.gapY;
        pos[p.id] = { x, y: top }; centre[p.id] = top + p.h / 2; prev = top + p.h; idx.set(p.id, 1);
      }
      if (r !== order[0]) {        // pushes only move boxes down: shift the column back up by half the average push
        let drift = 0, n = 0; for (const p of list) if (p._y < 1e8) { drift += pos[p.id].y - (p._y - p.h / 2); n++; }
        if (n) { drift /= n; for (const p of list) { pos[p.id].y -= drift / 2; centre[p.id] -= drift / 2; } }
      }
      x += W + o.gapX;
    }
    // orphans in rows below the chain, starting at the first process column
    const sizeOf = id => byId.get(id) || ups.find(u => u.id === id);
    let my2 = -Infinity, mx2 = o.pad;
    for (const id of Object.keys(pos)) { const s = sizeOf(id); my2 = Math.max(my2, pos[id].y + s.h); mx2 = Math.max(mx2, pos[id].x + s.w); }
    let orphanTop = null;
    if (orphans.length) {
      orphanTop = isFinite(my2) ? my2 + o.orphanGap : o.pad;
      const maxW = Math.max(o.wrapW, mx2 - o.pad);
      let ox = o.pad, oy = orphanTop, rowH = 0;
      for (const id of orphans) {
        const p = byId.get(id);
        if (ox > o.pad && ox + p.w > o.pad + maxW) { ox = o.pad; oy += rowH + o.gapY; rowH = 0; }
        pos[id] = { x: ox, y: oy }; centre[id] = oy + p.h / 2; ox += p.w + o.gapY; rowH = Math.max(rowH, p.h);
      }
    }
    // upstream columns, left of the first process column, each level with the processes it feeds
    const ucols = new Map();
    for (const u of ups) { const c = u.col || -1; if (!ucols.has(c)) ucols.set(c, []); ucols.get(c).push(u); }
    const ckeys = Array.from(ucols.keys()).sort((a, b) => b - a);       // -1, -2, ...
    let ux = o.pad;
    for (const c of ckeys) {
      const list = ucols.get(c), W = Math.max(...list.map(u => u.w));
      ux -= W + o.upGap;
      for (const u of list) {
        const ys = (u.targets || []).map(t => centre[t]).filter(v => v != null);
        u._y = ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : 0;
      }
      list.sort((a, b) => a._y - b._y || String(a.id).localeCompare(String(b.id)));
      let prev = -Infinity;
      for (const u of list) { let top = u._y - u.h / 2; if (top < prev + 14) top = prev + 14; pos[u.id] = { x: ux, y: top }; centre[u.id] = top + u.h / 2; prev = top + u.h; }
      let drift = 0; for (const u of list) drift += pos[u.id].y - (u._y - u.h / 2);
      drift /= list.length; for (const u of list) { pos[u.id].y -= drift / 2; centre[u.id] -= drift / 2; }
    }
    let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
    for (const id of Object.keys(pos)) { const s = sizeOf(id); x1 = Math.min(x1, pos[id].x); y1 = Math.min(y1, pos[id].y); x2 = Math.max(x2, pos[id].x + s.w); y2 = Math.max(y2, pos[id].y + s.h); }
    if (!isFinite(x1)) { x1 = y1 = x2 = y2 = o.pad; }
    const dx = o.pad - x1, dy = o.pad - y1;
    for (const id of Object.keys(pos)) pos[id] = { x: Math.round(pos[id].x + dx), y: Math.round(pos[id].y + dy) };
    const rk = {}; for (const p of procs) rk[p.id] = isOrphan.has(p.id) ? null : rank.get(p.id);
    return { pos, rank: rk, back: Array.from(back).sort((a, b) => a - b), orphans, orphanTop: orphanTop == null ? null : Math.round(orphanTop + dy),
             width: Math.round(x2 - x1), height: Math.round(y2 - y1) };
  }

  const api = { compute, placeSystems, chain };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.FlowLayout = api;
})(typeof window !== 'undefined' ? window : globalThis);
