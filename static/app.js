/* Flow KB - vanilla JS canvas (no dependencies), served by the FastHTML app in main.py. Data Strategy Limited. */
'use strict';

const S = {
  schema: null, projects: [], project: null, mapUses: new Map(), overview: { open: false, shared: false, elim: false, data: null, sys: true, colour: false },
  systems: [], feeds: [],
  nodes: new Map(), edges: new Map(), els: new Map(),
  sel: null,                 // {kind:'node'|'edge', id}
  view: { x: 60, y: 40, k: 1 },
  expanded: new Set(),
  timers: new Map(),         // node id -> debounce timer
  inflight: 0, failed: false,
  sources: new Map(),        // source id -> source row (input nodes point at it with source_id)
  recipients: new Map(),     // delivery node id -> [recipient rows]
  progress: {},              // check / verification node id -> run progress
  links: new Map(),          // node id -> [links] (code, input / reference / validation / output files, docs)
  runSel: {},                // check / verification node id -> selected run id in the side panel
  phaseView: 'all', showRetired: false,
  sysNodes: new Map(),       // 'sys:<id>' -> source-system node drawn left of the inputs it feeds (derived from inputs' systems; not stored)
  showSys: localStorage.getItem('flowkb.showSystems') !== '0', allLabels: localStorage.getItem('flowkb.allLabels') === '1',
  procNodes: new Map(),      // 'proc:<id>' -> upstream-process node left of the inputs another process feeds (derived from inputs' fed_by; not stored)
  showProcs: localStorage.getItem('flowkb.showUpstreamProcesses') !== '0',
  chain: { open: false, data: null, graphs: new Map(), expanded: new Set(JSON.parse(localStorage.getItem('flowkb.chain.expanded') || '[]')),
           sys: localStorage.getItem('flowkb.chain.sys') !== '0', shared: localStorage.getItem('flowkb.chain.shared') !== '0', k: null },
  hl: null,                  // Set of node ids highlighted from the sources view
  drill: null,               // schema 8: id of the node whose sub-nodes are on screen (null = top level of the process)
  drillCtx: new Set(),       // nodes outside the open level that connect straight into it (shown faded, e.g. source placeholders)
  pane: { open: false, scope: 'project', sort: 'priority', dir: -1, filter: 'all', stage: 'all', q: '', data: null, sel: null },
};
const PH = { discovery: 0, automation: 1, production: 2 };
const PH_LABEL = { discovery: 'Discovery', automation: 'Automation', production: 'Production', all: 'All phases' };
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
const canvas = $('#canvas'), world = $('#world'), nodeLayer = $('#nodeLayer'), edgeLayer = $('#edgeLayer'), tempEdge = $('#tempEdge');
const SVGNS = 'http://www.w3.org/2000/svg';

function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k === 'html') e.innerHTML = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'value') e.value = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
function svg(tag, attrs) { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v); return e; }
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
/* Node-type lookup that never returns undefined: an unknown or retired type (old data, a newer server, a stale cached script) draws as a plain grey box instead of stopping the whole screen. */
const TYPE_ALIAS = { validator: 'human_validation' };
const T = t => {
  const nt = (S.schema && S.schema.node_types) || {};
  const k = nt[t] ? t : (TYPE_ALIAS[t] && nt[TYPE_ALIAS[t]] ? TYPE_ALIAS[t] : null);
  if (k) return nt[k];
  const name = String(t == null ? 'unknown' : t).replace(/_/g, ' ');
  return { label: name, short: name, color: '#6b7280', fields: [], summary: [], shape: 'box', help: '', title_label: 'Title', title_placeholder: 'Title', unknown: true };
};
const APP_JS_VERSION = '3.6.0';   // must equal APP_VERSION in flowkb_core.py (tests/test_graph_layout.py checks)

/* ---------------- API & save status ---------------- */
function setStatus() {
  const el = $('#saveStatus');
  const pending = S.inflight + S.timers.size;
  if (S.failed) { el.className = 'status error'; el.textContent = 'Save failed – check server'; }
  else if (pending) { el.className = 'status saving'; el.textContent = 'Saving…'; }
  else { el.className = 'status ok'; el.textContent = '✓ Saved'; }
}
async function api(method, url, body, opts) {
  S.inflight++; setStatus();
  try {
    const r = await fetch(url, Object.assign({
      method, headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }, opts || {}));
    const ct = r.headers.get('content-type') || '';
    const data = ct.includes('json') ? await r.json() : await r.text();
    if (!r.ok) { const err = new Error((data && data.error) || r.statusText); err.status = r.status; throw err; }
    S.failed = false;
    return data;
  } catch (e) {
    if (!e.status) S.failed = true;
    throw e;
  } finally { S.inflight--; setStatus(); }
}
function toast(msg, isErr) {
  const t = $('#toast'); t.textContent = msg; t.className = isErr ? 'err' : ''; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => { t.hidden = true; }, isErr ? 5000 : 2200);
}
const fail = e => toast(e.message || String(e), true);

function scheduleNodeSave(id, delay) {
  clearTimeout(S.timers.get(id));
  S.timers.set(id, setTimeout(() => flushNode(id), delay == null ? 450 : delay));
  setStatus();
}
async function flushNode(id, keepalive) {
  clearTimeout(S.timers.get(id)); S.timers.delete(id);
  const n = S.nodes.get(id); if (!n) { setStatus(); return; }
  const body = { title: n.title, x: n.x, y: n.y, data: n.data, replace_data: true };
  for (const f of T(n.type).fields) if (f.col) body[f.key] = n[f.key] === '' || n[f.key] === undefined ? null : n[f.key];
  try {
    const r = await api('PATCH', '/api/nodes/' + id, body, keepalive ? { keepalive: true } : undefined);
    if (r && S.nodes.has(id)) { for (const k of ['verifies_target', 'source_id', 'status']) n[k] = r[k]; }
  } catch (e) { fail(e); }
}
function flushAll(keepalive) { for (const id of Array.from(S.timers.keys())) flushNode(id, keepalive); }
window.addEventListener('beforeunload', () => flushAll(true));
window.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flushAll(true); });

/* ---------------- Projects ---------------- */
async function refreshSystems() {
  try { const r = await api('GET', '/api/systems'); S.systems = r.systems; S.feeds = r.feeds; if (S.project) { buildSysNodes(); renderEdges(); } } catch (e) { fail(e); }
}
const sysByName = n => S.systems.find(x => x.name.toLowerCase() === String(n).toLowerCase());
function sysChip(x, extra) {
  const o = typeof x === 'string' ? (sysByName(x) || { name: x, color: '#6b7280' }) : x;
  return h('span', Object.assign({ class: 'sys-chip', title: (o.kind_label || o.kind || '') + (o.owning_team ? ' · ' + o.owning_team : '') }, extra || {}), h('i', { style: 'background:' + (o.color || '#6b7280') }), o.name);
}
async function loadProjects() {
  S.projects = await api('GET', '/api/projects');
  const sel = $('#projectSelect'); sel.innerHTML = '';
  for (const p of S.projects.slice().sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()))) sel.append(h('option', { value: p.id, text: p.name }));
  if (S.project) sel.value = S.project.id;
}
async function openProject(id, focusNodeId) {
  flushAll();
  const p = await api('GET', '/api/projects/' + id);
  S.project = p; S.nodes.clear(); S.edges.clear(); S.sel = null; S.hl = null;
  p.nodes.forEach(n => S.nodes.set(n.id, n)); p.edges.forEach(e => S.edges.set(e.id, e));
  S.drill = null; if (focusNodeId && S.nodes.has(focusNodeId)) S.drill = S.nodes.get(focusNodeId).parent_node_id || null;
  computeScope();
  setExtras(p); hideOverview(true);
  S.phaseView = localStorage.getItem('flowkb.phase.' + id) || 'all';
  delete p.nodes; delete p.edges; delete p.sources; delete p.recipients; delete p.run_progress; delete p.links; delete p.mapping_uses;
  setReviewBadge(p.review_count || 0);
  localStorage.setItem('flowkb.lastProject', id);
  $('#projectSelect').value = id;
  document.title = p.name + ' · Flow KB';
  renderAll();
  const v = JSON.parse(localStorage.getItem('flowkb.view.' + id) || 'null');
  if (v && !focusNodeId) { S.view = v; applyView(); } else fitView();
  if (focusNodeId && S.nodes.has(focusNodeId)) { select({ kind: 'node', id: focusNodeId }); centerOn(focusNodeId); }
  else renderPanel();
  if (S.pane.open) loadPane();
}
function projectLabel(p) { return p.name; }

/* ---------------- Canvas view ---------------- */
function applyView() {
  world.style.transform = `translate(${S.view.x}px,${S.view.y}px) scale(${S.view.k})`;
  $('#zoomLabel').textContent = Math.round(S.view.k * 100) + '%';
  if (S.project) { clearTimeout(applyView._t); applyView._t = setTimeout(() => localStorage.setItem('flowkb.view.' + S.project.id, JSON.stringify(S.view)), 300); }
}
function toWorld(cx, cy) { const r = canvas.getBoundingClientRect(); return { x: (cx - r.left - S.view.x) / S.view.k, y: (cy - r.top - S.view.y) / S.view.k }; }
function zoomAt(factor, cx, cy) {
  const r = canvas.getBoundingClientRect();
  if (cx == null) { cx = r.left + r.width / 2; cy = r.top + r.height / 2; }
  const k = Math.min(2.5, Math.max(0.2, S.view.k * factor)); const w = toWorld(cx, cy);
  S.view.k = k; S.view.x = cx - r.left - w.x * k; S.view.y = cy - r.top - w.y * k; applyView();
}
function bounds() {
  let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
  placeSysNodes();
  const add = id => { const b = box(id); x1 = Math.min(x1, b.x); y1 = Math.min(y1, b.y); x2 = Math.max(x2, b.x + b.w); y2 = Math.max(y2, b.y + b.h); };
  for (const n of S.nodes.values()) if (isVisible(n)) add(n.id);
  for (const sn of S.sysNodes.values()) if (sn.visible) add(sn.id);
  for (const pn of S.procNodes.values()) if (pn.visible) add(pn.id);
  return isFinite(x1) ? { x1, y1, x2, y2 } : null;
}
function fitView() {
  const b = bounds(), r = canvas.getBoundingClientRect();
  if (!b) { S.view = { x: 60, y: 40, k: 1 }; applyView(); return; }
  const pad = 60, k = Math.min(1.2, Math.max(0.25, Math.min((r.width - pad * 2) / (b.x2 - b.x1), (r.height - pad * 2) / (b.y2 - b.y1))));
  S.view = { k, x: (r.width - (b.x2 - b.x1) * k) / 2 - b.x1 * k, y: (r.height - (b.y2 - b.y1) * k) / 2 - b.y1 * k };
  applyView();
}
function centerOn(id) {
  const b = box(id), r = canvas.getBoundingClientRect();
  S.view.x = r.width / 2 - (b.x + b.w / 2) * S.view.k; S.view.y = r.height / 2 - (b.y + b.h / 2) * S.view.k; applyView();
}

/* ---------------- Node rendering ---------------- */
function summaryText(n) {
  const t = T(n.type), d = n.data || {};
  const parts = [];
  if (n.type === 'verification') {
    const tg = S.nodes.get(n.verifies_node_id);
    parts.push(tg ? 'verifies ' + n.verifies_target + ': ' + esc(tg.title || '(untitled)') : '<span class="warn">set what it verifies</span>');
  }
  if (n.type === 'check') {
    const a = S.nodes.get(n.compares_node_id), b = S.nodes.get(n.against_node_id);
    if (a || b || n.against_ref) parts.push(esc((a ? a.title : '?') + ' vs ' + (b ? b.title : (n.against_ref || '?'))));
  }
  if (n.type === 'delivery') {
    const rs = S.recipients.get(n.id) || [];
    if (rs.length) parts.push(esc('to ' + rs.map(r => r.recipient).join(', ')));
  }
  if (n.type === 'input' && n.source_id && S.sources.get(n.source_id)) {
    const src = S.sources.get(n.source_id);
    if (src.systems && src.systems.length) parts.push(esc('◂ ' + src.systems.join(', ')));
    if (src.provided_by) parts.push(esc('from ' + src.provided_by));
    if (src.manual_hours_month) parts.push(esc(src.manual_hours_month + ' h/mo'));
  }
  for (const k of t.summary) {
    let v = d[k]; if (!v) continue;
    if (k === 'manual') v = /^y/i.test(v) ? 'Manual' : (/^p/i.test(v) ? 'Partly manual' : 'Automated');
    parts.push(esc(v));
  }
  return parts.join(' · ');
}
function fieldInput(n, f, compact) {
  const d = n.data || {}, raw = f.col ? n[f.key] : d[f.key], val = raw == null ? '' : String(raw);
  let inp;
  if (f.kind === 'textarea') inp = h('textarea', { rows: compact ? 2 : 3, placeholder: f.placeholder || '' });
  else if (f.kind === 'code') inp = h('textarea', { class: 'code', rows: compact ? 3 : 7, spellcheck: 'false', placeholder: f.placeholder || '' });
  else if (f.kind === 'select') { inp = h('select'); for (const o of f.options) inp.append(h('option', { value: o, text: o || '—' })); }
  else if (f.kind === 'node') {
    inp = h('select'); inp.append(h('option', { value: '', text: '— none —' }));
    for (const o of S.nodes.values()) if (o.id !== n.id && (!f.node_types || f.node_types.includes(o.type))) inp.append(h('option', { value: o.id, text: T(o.type).short + ': ' + (o.title || '(untitled)') }));
  }
  else if (f.kind === 'number') inp = h('input', { type: 'number', step: 'any', placeholder: f.placeholder || '' });
  else inp = h('input', { type: f.kind === 'email' ? 'email' : f.kind === 'tel' ? 'tel' : f.kind === 'date' ? 'date' : 'text', placeholder: f.placeholder || '' });
  if (f.kind === 'select' && val && !f.options.includes(val)) inp.append(h('option', { value: val, text: val }));
  inp.value = val;
  inp.dataset.key = f.key;
  if (f.kind !== 'node') inp.addEventListener('input', () => setNodeField(n.id, f.key, inp.value, inp, f.col));
  if (f.kind === 'select' || f.kind === 'node') inp.addEventListener('change', () => setNodeField(n.id, f.key, inp.value, inp, f.col));
  return inp;
}
function buildNode(n) {
  const t = T(n.type);
  const el = h('div', { class: `node t-${n.type}`, 'data-id': n.id });
  const exp = h('button', { class: 'expand', title: 'Show / hide fields on the node' });
  const drill = h('button', { class: 'drill', title: 'Open: show the sub-nodes inside (double-click the node does the same)' });
  drill.addEventListener('click', e => { e.stopPropagation(); openLevel(n.id); });
  drill.addEventListener('pointerdown', e => e.stopPropagation());
  const head = h('div', { class: 'head' }, h('span', { text: t.short || t.label }), h('span', { class: 'tag' }), h('span', { class: 'rag' }), h('span', { class: 'lk', title: 'Links (code, files, docs)' }), h('span', { class: 'mp', title: 'Reusable mappings attached to this node' }), drill, exp);
  const title = h('div', { class: 'title', contenteditable: 'true', spellcheck: 'false', 'data-placeholder': t.title_placeholder });
  title.textContent = n.title || '';
  title.addEventListener('input', () => {
    const node = S.nodes.get(n.id); node.title = title.textContent.replace(/\n/g, ' ');
    const pt = $('#panel [data-key="__title"]'); if (pt && document.activeElement !== pt) pt.value = node.title;
    scheduleNodeSave(n.id); requestEdges();
  });
  title.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); title.blur(); } if (e.key === 'Escape') title.blur(); });
  title.addEventListener('paste', e => { e.preventDefault(); const txt = (e.clipboardData || window.clipboardData).getData('text').replace(/\s+/g, ' '); document.execCommand('insertText', false, txt); });
  title.addEventListener('focus', () => select({ kind: 'node', id: n.id }, true));
  exp.addEventListener('click', e => { e.stopPropagation(); if (S.expanded.has(n.id)) S.expanded.delete(n.id); else S.expanded.add(n.id); refreshNode(n.id, true); });
  const handle = h('div', { class: 'handle', title: 'Drag to another node to connect' });
  el.append(head, title, h('div', { class: 'summary' }), h('div', { class: 'trend' }), h('div', { class: 'fields' }), handle);
  el.style.left = n.x + 'px'; el.style.top = n.y + 'px';
  el.addEventListener('pointerdown', onNodePointerDown);
  handle.addEventListener('pointerdown', onHandlePointerDown);
  el.addEventListener('dblclick', e => {
    if (!(e.target === el || e.target.classList.contains('summary') || e.target.closest('.head'))) return;
    if (kidsOf(n.id).length) { e.stopPropagation(); openLevel(n.id); return; }       // a node with sub-nodes opens
    title.focus(); placeCaretEnd(title);
  });
  S.els.set(n.id, el);
  nodeLayer.append(el);
  refreshNode(n.id, true);
  return el;
}
function placeCaretEnd(el) { const r = document.createRange(); r.selectNodeContents(el); r.collapse(false); const s = getSelection(); s.removeAllRanges(); s.addRange(r); }
function refreshNode(id, rebuildFields) {
  const n = S.nodes.get(id), el = S.els.get(id); if (!n || !el) return;
  const t = T(n.type), d = n.data || {};
  el.style.left = n.x + 'px'; el.style.top = n.y + 'px';
  const title = $('.title', el); if (document.activeElement !== title && title.textContent !== (n.title || '')) title.textContent = n.title || '';
  const tag = $('.tag', el);
  let tagText = '', tagCls = '';
  if (n.type === 'process' && /^y/i.test(d.manual || '')) tagText = 'manual';
  if (n.type === 'human_validation' && d.responsibility) tagText = d.responsibility;
  const src = n.type === 'input' && n.source_id ? S.sources.get(n.source_id) : null;
  if (src && n.replaces_node_id) { tagText = src.source_kind === 'pending' ? 'DB · verifying' : 'DB'; tagCls = 'k-db_connection'; }
  else if (src) { tagText = { manual_excel: 'Excel', pending: 'moving to DB', db_connection: 'DB', eliminated: 'eliminated' }[src.source_kind] || ''; tagCls = 'k-' + src.source_kind; }
  if (n.type === 'verification') { const p = S.progress[n.id]; tagText = n.status === 'active' ? (p && p.runs ? (p.failing_periods.length ? '✗ ' + p.failing_periods.join(', ') : (p.periods_run - p.failing_periods.length) + '/' + p.required_periods + (p.ready_for_signoff ? ' ready' : '')) : 'no runs') : n.status.replace('_', ' '); tagCls = 's-' + n.status + (p && p.failing_periods && p.failing_periods.length ? ' s-fail' : ''); }
  if (n.type === 'check') { const p = S.progress[n.id]; if (p && p.runs) { tagText = `${fmtPct(p.pass_rate)} · ${p.last_result === 'pass' ? '✓' : '✗'} ${p.last_period}`; tagCls = p.last_result === 'pass' ? 's-ok' : 's-fail'; } }
  const noDelivery = n.type === 'output' && n.status === 'active' && !Array.from(S.edges.values()).some(e => e.source_id === n.id && S.nodes.has(e.target_id) && S.nodes.get(e.target_id).type === 'delivery');
  if (noDelivery) { tagText = 'no delivery'; tagCls = 's-fail'; }
  tag.textContent = tagText; tag.className = 'tag ' + tagCls; tag.style.display = tagText ? '' : 'none';
  const ragEl = $('.rag', el), ms = src && src.maturity_active !== false ? src.maturity : null;
  ragEl.className = 'rag' + (ms ? ' rag-' + ms : ''); ragEl.textContent = ms ? '● ' + ragWord(ms) : ''; ragEl.title = ms ? matLabel(ms) + (src.maturity_location ? ': ' + src.maturity_location : '') : ''; ragEl.style.display = ms ? '' : 'none';
  for (const k of MAT_STAGES) el.classList.toggle('mat-' + k, ms === k);
  const nl = (S.links.get(n.id) || []).length, lk = $('.lk', el); lk.textContent = nl ? '🔗' + nl : ''; lk.style.display = nl ? '' : 'none';
  const nm = (S.mapUses.get(n.id) || []), mp = $('.mp', el); mp.textContent = nm.length ? '🏷' + nm.length : ''; mp.style.display = nm.length ? '' : 'none'; mp.title = nm.length ? 'Mappings: ' + nm.map(u => u.name).join(', ') : '';
  renderTrend($('.trend', el), S.progress[n.id], n.type);
  el.classList.toggle('excel-left', !!(src && (src.source_kind === 'manual_excel' || src.source_kind === 'pending') && n.status === 'active' && !n.replaces_node_id));
  el.classList.toggle('db-input', !!(n.type === 'input' && (n.replaces_node_id || (src && src.source_kind === 'db_connection'))));
  el.classList.toggle('retired', n.status === 'archived' || n.status === 'superseded');
  el.classList.toggle('no-delivery', noDelivery);
  el.classList.toggle('hl', !!(S.hl && S.hl.has(id)));
  el.hidden = !isVisible(n);
  const nk = kidsOf(id).length, db = $('.drill', el);
  db.textContent = nk ? '⤵ ' + nk : ''; db.style.display = nk ? '' : 'none';
  el.classList.toggle('has-kids', nk > 0);
  el.classList.toggle('ctx', S.drillCtx.has(id));
  el.classList.toggle('stale', (n.data || {}).map_stale === 'yes');
  const expanded = S.expanded.has(id);
  el.classList.toggle('expanded', expanded);
  $('.expand', el).textContent = expanded ? '▾' : '▸';
  const sumEl = $('.summary', el); sumEl.innerHTML = expanded ? '' : summaryText(n); sumEl.title = expanded ? '' : sumEl.textContent;
  const fbox = $('.fields', el);
  if (rebuildFields) {
    fbox.innerHTML = '';
    if (expanded) for (const f of t.fields) fbox.append(h('div', {}, h('label', { text: f.label }), fieldInput(n, f, true)));
  } else if (expanded) {
    for (const inp of $$('[data-key]', fbox)) if (document.activeElement !== inp) inp.value = d[inp.dataset.key] || '';
  }
  el.classList.toggle('selected', !!(S.sel && S.sel.kind === 'node' && S.sel.id === id));
}
function setNodeField(id, key, value, sourceEl, isCol) {
  const n = S.nodes.get(id); if (!n) return;
  n.data = n.data || {};
  if (isCol) n[key] = value === '' ? null : value;
  else if (value === '' || value == null) delete n.data[key]; else n.data[key] = value;
  refreshNode(id);
  // sync the side panel if the edit came from the node itself
  if (S.sel && S.sel.kind === 'node' && S.sel.id === id) {
    const p = $(`#panel [data-key="${key}"]`); if (p && p !== sourceEl && document.activeElement !== p) p.value = value;
  }
  scheduleNodeSave(id); requestEdges();
}
function renderAll() {
  renderDrillBar();
  nodeLayer.innerHTML = ''; S.els.clear();
  for (const n of S.nodes.values()) buildNode(n);
  buildSysNodes(); buildProcNodes();
  renderPhaseStrip(); renderRetiredCard();
  renderEdges(); updateEmpty();
}
function updateEmpty() { $('#emptyHint').hidden = S.nodes.size > 0; }

/* ---------------- Edges ---------------- */
function box(id) { const n = S.nodes.get(id) || S.sysNodes.get(id) || S.procNodes.get(id), el = S.els.get(id); return { x: n.x, y: n.y, w: el ? el.offsetWidth : 220, h: el ? el.offsetHeight : 72 }; }
function anchor(b, side) {
  return side === 'r' ? [b.x + b.w, b.y + b.h / 2] : side === 'l' ? [b.x, b.y + b.h / 2] : side === 't' ? [b.x + b.w / 2, b.y] : [b.x + b.w / 2, b.y + b.h];
}
function geometry(a, b) {
  const ac = [a.x + a.w / 2, a.y + a.h / 2], bc = [b.x + b.w / 2, b.y + b.h / 2];
  const dx = bc[0] - ac[0], dy = bc[1] - ac[1];
  let s1, s2;
  const hgap = dx >= 0 ? b.x - (a.x + a.w) : a.x - (b.x + b.w);
  if (hgap > 30 || Math.abs(dx) > Math.abs(dy) * 1.2) { s1 = dx >= 0 ? 'r' : 'l'; s2 = dx >= 0 ? 'l' : 'r'; }
  else { s1 = dy >= 0 ? 'b' : 't'; s2 = dy >= 0 ? 't' : 'b'; }
  const p1 = anchor(a, s1), p2 = anchor(b, s2);
  const dist = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]), off = Math.max(30, Math.min(160, dist / 2));
  const dir = { r: [1, 0], l: [-1, 0], t: [0, -1], b: [0, 1] };
  const c1 = [p1[0] + dir[s1][0] * off, p1[1] + dir[s1][1] * off], c2 = [p2[0] + dir[s2][0] * off, p2[1] + dir[s2][1] * off];
  const mid = [(p1[0] + 3 * c1[0] + 3 * c2[0] + p2[0]) / 8, (p1[1] + 3 * c1[1] + 3 * c2[1] + p2[1]) / 8];
  return { d: `M${p1[0]},${p1[1]} C${c1[0]},${c1[1]} ${c2[0]},${c2[1]} ${p2[0]},${p2[1]}`, mid, vertical: s1 === 't' || s1 === 'b' };
}
let edgeRaf = 0;
function requestEdges() { if (!edgeRaf) edgeRaf = requestAnimationFrame(() => { edgeRaf = 0; renderEdges(); }); }
const LABEL_MAX = 22;
function renderEdges() {
  edgeLayer.innerHTML = '';
  placeSysNodes();
  canvas.classList.toggle('all-labels', S.allLabels);
  // an edge in a bundle (its source or target has other edges too) shows its label on hover only; one-to-one edges always show it
  const outDeg = new Map(), inDeg = new Map();
  for (const e of S.edges.values()) {
    if (!S.nodes.has(e.source_id) || !S.nodes.has(e.target_id) || !isVisible(S.nodes.get(e.source_id)) || !isVisible(S.nodes.get(e.target_id))) continue;
    outDeg.set(e.source_id, (outDeg.get(e.source_id) || 0) + 1); inDeg.set(e.target_id, (inDeg.get(e.target_id) || 0) + 1);
  }
  // source systems -> the inputs they supply (and system -> system feeds), drawn first so they sit under everything
  for (const sn of S.sysNodes.values()) {
    if (!sn.visible) continue;
    const draw = (to, cls) => { const g = geometry(box(sn.id), box(to)), grp = svg('g', { class: 'sysfeed ' + cls }); grp.append(svg('path', { class: 'line', d: g.d, 'marker-end': 'url(#arrowSys)' })); edgeLayer.append(grp); };
    const to = new Set(); for (const id of sn.inputs) { const a = levelAnchor(id); if (a && !to.has(a)) { to.add(a); draw(a, a === id ? '' : 'lifted'); } }
    for (const t of sn.feeds) { const tn = S.sysNodes.get(t); if (tn && tn.visible) draw(t, 'chain'); }
  }
  // upstream processes -> the inputs they feed (labelled with the output they come from)
  for (const pn of S.procNodes.values()) {
    if (!pn.visible) continue;
    for (const f of pn.feeds) {
      const n = S.nodes.get(f.input); if (!n || !isVisible(n)) continue;
      const g = geometry(box(pn.id), box(f.input)), grp = svg('g', { class: 'procfeed' });
      grp.append(svg('path', { class: 'line', d: g.d, 'marker-end': 'url(#arrowProc)' }));
      if (f.title) { const t = svg('title', {}); t.textContent = 'From output: ' + f.title; grp.append(t); }  // the upstream node already names the output
      edgeLayer.append(grp);
    }
  }
  for (const e of S.edges.values()) {
    if (!S.nodes.has(e.source_id) || !S.nodes.has(e.target_id)) continue;
    const sn = S.nodes.get(e.source_id), tn = S.nodes.get(e.target_id);
    if (!isVisible(sn) || !isVisible(tn)) continue;
    const g = geometry(box(e.source_id), box(e.target_id));
    const isV = sn.type === 'human_validation' || tn.type === 'human_validation';
    const isD = tn.type === 'delivery';
    const selected = S.sel && S.sel.kind === 'edge' && S.sel.id === e.id;
    const lit = S.hl && S.hl.has(e.target_id) && S.hl.has(e.source_id);
    // quiet = label shows on hover only: the edge is in a bundle, or the label is wider than the gap it sits in
    const bx = box(e.source_id), by = box(e.target_id), hgap = by.x >= bx.x ? by.x - (bx.x + bx.w) : bx.x - (by.x + by.w);
    const vertical = geometry(bx, by).vertical, est = Math.min(e.label ? e.label.length : 0, LABEL_MAX) * 6.4 + 10;
    const quiet = (outDeg.get(e.source_id) || 0) > 1 || (inDeg.get(e.target_id) || 0) > 1 || (!vertical && est > hgap);
    const grp = svg('g', { class: 'edge' + (isV ? ' validator' : '') + (isD ? ' delivery' : '') + (lit ? ' hl' : '') + (selected ? ' selected' : '') + (quiet ? ' quiet' : ''), 'data-id': e.id });
    grp.append(svg('path', { class: 'line', d: g.d, 'marker-end': `url(#${selected || lit ? 'arrowSel' : isV ? 'arrowV' : 'arrow'})` }));
    const hit = svg('path', { class: 'hit', d: g.d }); grp.append(hit);
    if (e.label) {
      const t = svg('text', { x: g.mid[0], y: g.mid[1] + 4, 'text-anchor': 'middle' });
      t.textContent = e.label.length > LABEL_MAX ? e.label.slice(0, LABEL_MAX - 1) + '…' : e.label;
      if (e.label.length > LABEL_MAX) t.append(svg('title', {})), t.lastChild.textContent = e.label;
      grp.append(t);
    }
    grp.addEventListener('pointerdown', ev => { ev.stopPropagation(); select({ kind: 'edge', id: e.id }); });
    grp.addEventListener('dblclick', ev => { ev.stopPropagation(); editEdgeLabel(e.id); });
    edgeLayer.append(grp);
  }
  // lifted edges: an edge into a node's hidden sub-nodes is drawn (dashed) to the node that contains them at this level,
  // so a check or delivery wired to a sheet still shows against the workbook at the top level
  const drawn = new Set();
  for (const e of S.edges.values()) { if (isVisible(S.nodes.get(e.source_id)) && isVisible(S.nodes.get(e.target_id))) drawn.add(e.source_id + '>' + e.target_id); }
  const lifted = new Map();
  for (const e of S.edges.values()) {
    const sn = S.nodes.get(e.source_id), tn = S.nodes.get(e.target_id);
    if (!sn || !tn || (isVisible(sn) && isVisible(tn)) || (isRetired(sn) && !S.showRetired) || (isRetired(tn) && !S.showRetired)) continue;
    const a = levelAnchor(e.source_id), b = levelAnchor(e.target_id);
    if (!a || !b || a === b || drawn.has(a + '>' + b)) continue;
    const k = a + '>' + b; if (!lifted.has(k)) lifted.set(k, { a, b, n: 0, inner: isVisible(sn) ? e.target_id : e.source_id }); lifted.get(k).n++;
  }
  for (const l of lifted.values()) {
    const g = geometry(box(l.a), box(l.b)), grp = svg('g', { class: 'edge lifted quiet' });
    grp.append(svg('path', { class: 'line', d: g.d, 'marker-end': 'url(#arrow)' }));
    grp.append(svg('path', { class: 'hit', d: g.d }));
    const t = svg('title', {}); t.textContent = l.n + ' connection' + (l.n > 1 ? 's' : '') + ' to nodes inside — click to open'; grp.append(t);
    grp.addEventListener('pointerdown', ev => { ev.stopPropagation(); revealNode(l.inner); });
    edgeLayer.append(grp);
  }
  // virtual links (not edges): verification -> what it verifies, DB input -> Excel input it replaces, check sides
  const link = (a, b, label, cls) => {
    let na = S.nodes.get(a), nb = S.nodes.get(b); if (!na || !nb) return;
    if (!isVisible(na) || !isVisible(nb)) { a = levelAnchor(a); b = levelAnchor(b); na = S.nodes.get(a); nb = S.nodes.get(b); cls += ' lifted'; }
    if (!na || !nb || a === b || !isVisible(na) || !isVisible(nb)) return;
    const g = geometry(box(a), box(b)), grp = svg('g', { class: 'vlink ' + cls });
    grp.append(svg('path', { class: 'line', d: g.d }));
    const t = svg('text', { x: g.mid[0], y: g.mid[1] + 4, 'text-anchor': 'middle' }); t.textContent = label; grp.append(t);
    edgeLayer.append(grp);
  };
  for (const n of S.nodes.values()) {
    if (n.type === 'verification' && n.verifies_node_id) link(n.id, n.verifies_node_id, 'verifies', 'verifies');
    if (n.type === 'input' && n.replaces_node_id) link(n.id, n.replaces_node_id, 'replaces', 'replaces');
    if (n.type === 'check') { if (n.compares_node_id) link(n.compares_node_id, n.id, 'compares', 'compares'); if (n.against_node_id) link(n.against_node_id, n.id, 'against', 'compares'); }
  }
}
/* ---------------- Source-system nodes ---------------- */
/* One node per upstream system (SAP, TM1, ...) shared by every input supplied from it. They are derived from the inputs' recorded
   systems (Upstream systems section of an input, or the Systems screen), never stored: inputs with no system get no node. */
function buildSysNodes() {
  for (const sn of S.sysNodes.values()) { const el = S.els.get(sn.id); if (el) el.remove(); S.els.delete(sn.id); }
  S.sysNodes.clear();
  const direct = new Map();                                      // system id -> input node ids
  for (const n of S.nodes.values()) {
    if (n.type !== 'input' || !n.source_id) continue;
    const src = S.sources.get(n.source_id); if (!src) continue;
    for (const nm of src.systems || []) { const sy = sysByName(nm); if (!sy) continue; if (!direct.has(sy.id)) direct.set(sy.id, []); direct.get(sy.id).push(n.id); }
  }
  const want = new Set(direct.keys());                           // plus the systems that feed them (SAP -> BigQuery -> input)
  const walk = id => { const sy = S.systems.find(x => x.id === id); for (const f of (sy && sy.feeds_from_ids) || []) if (!want.has(f)) { want.add(f); walk(f); } };
  for (const id of Array.from(want)) walk(id);
  for (const id of want) {
    const sy = S.systems.find(x => x.id === id); if (!sy) continue;
    const sn = { id: 'sys:' + id, type: 'system', sysId: id, name: sy.name, color: sy.color || '#6b7280', kind: sy.kind_label || sy.kind || '', inputs: direct.get(id) || [], feeds: (sy.feeds_to_ids || []).map(t => 'sys:' + t), x: 0, y: 0, visible: false };
    S.sysNodes.set(sn.id, sn);
    const el = h('div', { class: 'node t-system', 'data-id': sn.id, style: '--sysc:' + sn.color, title: sy.name + (sy.owning_team ? ' · ' + sy.owning_team : '') + '. Double-click to edit the system.' },
      h('div', { class: 'head' }, h('span', { text: 'Source system' }), h('span', { class: 'sk', text: sn.kind })), h('div', { class: 'title', text: sy.name }), h('div', { class: 'summary' }));
    el.addEventListener('pointerdown', onNodePointerDown);
    el.addEventListener('dblclick', async () => { await systemEditDialog(sy); await refreshSystems(); });
    S.els.set(sn.id, el); nodeLayer.append(el);
  }
  refreshSysNodes();
}
function refreshSysNodes() {
  refreshProcNodes();
  // a system shows while any input it supplies (directly, or through a system it feeds) is visible and "Source systems" is on
  const live = new Set();
  const mark = sn => { if (live.has(sn.id)) return; live.add(sn.id); for (const o of S.sysNodes.values()) if (o.feeds.includes(sn.id)) mark(o); };
  for (const sn of S.sysNodes.values()) sn.count = sn.inputs.filter(id => levelAnchor(id)).length;   // inputs inside a closed node count (drawn to it)
  if (S.showSys) for (const sn of S.sysNodes.values()) if (sn.count) mark(sn);
  for (const sn of S.sysNodes.values()) {
    sn.visible = live.has(sn.id);
    const el = S.els.get(sn.id); if (!el) continue;
    el.hidden = !sn.visible;
    const sm = $('.summary', el); const t = sn.count ? (sn.count + (sn.count === 1 ? ' input' : ' inputs')) : 'feeds other systems'; if (sm.textContent !== t) sm.textContent = t;
  }
}
function placeSysNodes() {
  // source systems and upstream processes share the columns left of the inputs (placed together so they never overlap)
  const vis = Array.from(S.sysNodes.values()).filter(sn => sn.visible).concat(Array.from(S.procNodes.values()).filter(pn => pn.visible)); if (!vis.length) return;
  const ins = Array.from(S.nodes.values()).filter(n => n.type === 'input' && isVisible(n));
  const leftX = ins.length ? Math.min(...ins.map(n => n.x)) : 40;
  const specs = vis.map(sn => { const el = S.els.get(sn.id); return { id: sn.id, w: el.offsetWidth || 170, h: el.offsetHeight || 46, inputs: Array.from(new Set(sn.inputs.map(levelAnchor).filter(Boolean))), feeds: (sn.type === 'system' ? sn.feeds : []).filter(t => S.sysNodes.get(t) && S.sysNodes.get(t).visible) }; });
  const pos = FlowLayout.placeSystems(specs, id => { const n = S.nodes.get(id), el = S.els.get(id); return n && el ? { x: n.x, y: n.y, w: el.offsetWidth, h: el.offsetHeight } : null; }, leftX);
  for (const sn of vis) { const p = pos[sn.id]; if (!p) continue; sn.x = Math.round(p.x); sn.y = Math.round(p.y); const el = S.els.get(sn.id); el.style.left = sn.x + 'px'; el.style.top = sn.y + 'px'; }
}

async function editEdgeLabel(id) {
  const e = S.edges.get(id); if (!e) return;
  const v = await formModal('Edge label', [{ key: 'label', label: 'Label (optional, e.g. "lookup", "validates", "variance")', value: e.label }], 'Save');
  if (v) setEdgeLabel(id, v.label);
}
async function setEdgeLabel(id, label) {
  const e = S.edges.get(id); if (!e) return;
  e.label = label; renderEdges();
  try { await api('PATCH', '/api/edges/' + id, { label }); } catch (er) { fail(er); }
}
async function createEdge(source_id, target_id) {
  if (source_id === target_id) return;
  for (const e of S.edges.values()) if (e.source_id === source_id && e.target_id === target_id) { toast('Already connected'); return; }
  try {
    const e = await api('POST', `/api/projects/${S.project.id}/edges`, { source_id, target_id, label: '' });
    S.edges.set(e.id, e); renderEdges(); select({ kind: 'edge', id: e.id }); afterChange();
  } catch (er) { fail(er); }
}
async function deleteEdge(id) {
  S.edges.delete(id); if (S.sel && S.sel.id === id) S.sel = null; renderEdges(); renderPanel(); afterChange();
  try { await api('DELETE', '/api/edges/' + id); } catch (er) { fail(er); }
}

/* ---------------- Node CRUD ---------------- */
async function addNode(type, at) {
  if (!S.project) return;
  const r = canvas.getBoundingClientRect();
  let p = at || toWorld(r.left + r.width / 2 - 110 * S.view.k, r.top + r.height / 2 - 40 * S.view.k);
  // avoid stacking exactly on top of an existing node
  for (let i = 0; i < 20; i++) { let clash = false; for (const n of S.nodes.values()) if (Math.abs(n.x - p.x) < 30 && Math.abs(n.y - p.y) < 30) clash = true; if (!clash) break; p = { x: p.x + 36, y: p.y + 36 }; }
  try {
    const body = { type, title: '', x: Math.round(p.x), y: Math.round(p.y), data: {} };
    if (S.phaseView !== 'all' && PH[S.phaseView] > 0) body.phase_from = S.phaseView;   // stay visible in the phase being viewed
    if (S.drill) body.parent_node_id = S.drill;                                           // added inside the open node
    const n = await api('POST', `/api/projects/${S.project.id}/nodes`, body);
    if (n.source_id) { const src = await api('GET', '/api/sources/' + n.source_id); S.sources.set(src.id, src); }
    S.nodes.set(n.id, n); buildNode(n); updateEmpty(); afterChange();
    select({ kind: 'node', id: n.id });
    const t = $('.title', S.els.get(n.id)); t.focus();
  } catch (e) { fail(e); }
}
async function deleteNode(id) {
  const n = S.nodes.get(id); if (!n) return;
  clearTimeout(S.timers.get(id)); S.timers.delete(id);
  S.nodes.delete(id); const el = S.els.get(id); if (el) el.remove(); S.els.delete(id);
  for (const e of Array.from(S.edges.values())) if (e.source_id === id || e.target_id === id) S.edges.delete(e.id);
  S.sel = null; renderEdges(); renderPanel(); updateEmpty();
  const nk = kidsOf(id).length;
  try { await api('DELETE', '/api/nodes/' + id); toast('Deleted ' + (n.title || T(n.type).label) + (nk ? ` (its ${nk} sub-node${nk === 1 ? '' : 's'} moved up a level)` : '')); await reloadProject(); renderDrillBar(); } catch (e) { fail(e); }
}
async function duplicateNode(id) {
  const n = S.nodes.get(id); if (!n) return;
  try {
    const body = { type: n.type, title: n.title ? n.title + ' (copy)' : '', x: n.x + 40, y: n.y + 40, data: n.data, phase_from: n.phase_from, parent_node_id: n.parent_node_id || null };
    for (const f of T(n.type).fields) if (f.col && n[f.key] != null) body[f.key] = n[f.key];
    const c = await api('POST', `/api/projects/${S.project.id}/nodes`, body);
    if (c.source_id) { const src = await api('GET', '/api/sources/' + c.source_id); S.sources.set(src.id, src); }
    S.nodes.set(c.id, c); buildNode(c); select({ kind: 'node', id: c.id }); afterChange();
  } catch (e) { fail(e); }
}

/* ---------------- Selection & panel ---------------- */
function select(sel, keepFocus) {
  const prev = S.sel; S.sel = sel;
  if (prev && prev.kind === 'node') refreshNodeSel(prev.id);
  if (sel && sel.kind === 'node') refreshNodeSel(sel.id);
  if ((prev && prev.kind === 'edge') || (sel && sel.kind === 'edge')) renderEdges();
  if (!prev || !sel || prev.kind !== sel.kind || prev.id !== sel.id) renderPanel();
}
function refreshNodeSel(id) { const el = S.els.get(id); if (el) el.classList.toggle('selected', !!(S.sel && S.sel.kind === 'node' && S.sel.id === id)); }

function panelField(label, inp) { return h('div', { class: 'field' }, h('label', { text: label }), inp); }
function renderPanel() {
  const P = $('#panel'); P.innerHTML = '';
  if (!S.project) { P.append(h('p', { class: 'muted', text: 'No process selected. Use “＋ New process” to start one.' })); return; }
  const selNode = S.sel && S.sel.kind === 'node' ? S.nodes.get(S.sel.id) : null;
  P.classList.toggle('wide', !!(selNode && (selNode.type === 'check' || selNode.type === 'verification')));
  if (selNode) return renderNodePanel(P, selNode);
  if (S.sel && S.sel.kind === 'edge' && S.edges.has(S.sel.id)) return renderEdgePanel(P, S.edges.get(S.sel.id));
  renderProjectPanel(P);
}
function renderNodePanel(P, n) {
  const t = T(n.type);
  P.append(h('span', { class: 'typebar', text: t.label, style: `background:${t.color}` }));
  const ti = h('input', { type: 'text', placeholder: t.title_placeholder, 'data-key': '__title' }); ti.value = n.title || '';
  ti.addEventListener('input', () => { n.title = ti.value; const el = S.els.get(n.id); $('.title', el).textContent = n.title; scheduleNodeSave(n.id); requestEdges(); });
  P.append(panelField(t.title_label, ti));
  if (n.status && n.status !== 'active') P.append(h('div', { class: 'status-line s-' + n.status, text: statusText(n) }));
  if (t.help) P.append(h('div', { class: 'hint', text: t.help }));
  for (const f of t.fields) {
    if (f.section) { P.append(h('div', { class: 'section-title', text: f.section })); if (f.section_help) P.append(h('div', { class: 'hint warn-hint', text: f.section_help })); }
    P.append(panelField(f.label, fieldInput(n, f, false)));
    if (f.kind === 'code' && (n.data || {})[f.key]) P.append(h('pre', { class: 'code', text: n.data[f.key] }));
  }
  renderDrillSection(P, n);
  if (n.type === 'input') renderSourceSection(P, n);
  if (n.type === 'verification' || n.type === 'check') renderRunsSection(P, n);
  if (n.type === 'output') renderOutputDeliverySection(P, n);
  if (n.type === 'output' || n.type === 'process') renderFeedsOutSection(P, n);
  if (n.type === 'delivery') renderRecipientsSection(P, n);
  if (['process', 'check', 'input', 'output'].includes(n.type)) renderMappingsSection(P, n);
  renderLinksSection(P, n);
  // connections
  const ins = [], outs = [];
  for (const e of S.edges.values()) { if (e.target_id === n.id) ins.push(e); if (e.source_id === n.id) outs.push(e); }
  const list = (arr, other) => {
    const ul = h('ul', { class: 'conn-list' });
    if (!arr.length) ul.append(h('li', { class: 'muted', text: 'None – drag the ● handle to connect' }));
    for (const e of arr) {
      const o = S.nodes.get(e[other]); if (!o) continue;
      ul.append(h('li', {}, h('span', { class: `pill t-${o.type}`, text: T(o.type).label }),
        h('a', { text: o.title || '(untitled)', onclick: () => { revealNode(o.id); select({ kind: 'node', id: o.id }); centerOn(o.id); } }),
        e.label ? h('span', { class: 'muted', text: '“' + e.label + '”' }) : null,
        h('button', { class: 'x', title: 'Remove connection', text: '✕', onclick: () => deleteEdge(e.id) })));
    }
    return ul;
  };
  P.append(h('div', { class: 'section-title', text: 'Comes from' }), list(ins, 'source_id'));
  P.append(h('div', { class: 'section-title', text: 'Goes to' }), list(outs, 'target_id'));
  P.append(h('div', { class: 'row' },
    h('button', { text: 'Duplicate node', onclick: () => duplicateNode(n.id) }),
    h('button', { class: 'danger', text: 'Delete node', onclick: () => deleteNode(n.id) })));
  P.append(h('div', { class: 'hint', html: 'Saved automatically. Tip: type directly on the node, or click <b>▸</b> on the node to edit fields in place. <kbd>Del</kbd> deletes the selected item, <kbd>Esc</kbd> deselects.' }));
}
const MAP_HIDE = new Set(['map_id', 'map_key', 'map_title', 'map_label']);
function factValue(v) {
  if (v && typeof v === 'string' && /^[\[{]/.test(v)) { try { v = JSON.parse(v); } catch (e) { /* plain text */ } }
  if (Array.isArray(v)) return v.map(x => typeof x === 'object' && x ? Object.entries(x).map(([k, y]) => `${k}: ${Array.isArray(y) ? y.join(', ') : y}`).join(' · ') : String(x)).join('\n');
  if (v && typeof v === 'object') return Object.entries(v).map(([k, y]) => `${k}: ${typeof y === 'object' ? JSON.stringify(y) : y}`).join('\n');
  return String(v);
}
function factsTable(obj, skip) {
  const tb = h('table', { class: 'facts' });
  for (const [k, v] of Object.entries(obj || {})) {
    if (MAP_HIDE.has(k) || (skip && skip.has(k)) || v === '' || v == null) continue;
    tb.append(h('tr', {}, h('th', { text: k.replace(/_/g, ' ') }), h('td', {}, h('pre', { text: factValue(v) }))));
  }
  return tb.children.length ? tb : null;
}
function renderDrillSection(P, n) {
  const kids = kidsOf(n.id), par = n.parent_node_id && S.nodes.get(n.parent_node_id);
  if (par) P.append(h('div', { class: 'hint' }, 'Inside ', h('a', { text: par.title || T(par.type).label, onclick: () => { openLevel(par.parent_node_id || null); select({ kind: 'node', id: par.id }); } }), '.'));
  if (kids.length) P.append(h('div', { class: 'row' }, h('button', { class: 'primary', text: `Open ▸ (${kids.length} sub-node${kids.length === 1 ? '' : 's'})`, onclick: () => openLevel(n.id) })));
  const d = n.data || {};
  if (!d.map_id) return;
  if (d.map_stale === 'yes') P.append(h('div', { class: 'hint warn-hint', text: 'Not found in the latest workbook map: check whether it was removed or renamed.' }));
  const fieldKeys = new Set(T(n.type).fields.map(f => f.key));
  const tb = factsTable(d, fieldKeys);
  if (tb) { P.append(h('div', { class: 'section-title', text: 'Workbook map (structure only)' })); P.append(tb); }
}
function renderEdgePanel(P, e) {
  const s = S.nodes.get(e.source_id), t = S.nodes.get(e.target_id);
  P.append(h('h3', { text: 'Connection' }));
  P.append(h('div', { class: 'sub' }, (s && s.title) || '(untitled)', '  →  ', (t && t.title) || '(untitled)'));
  const d = e.data || {};
  if (d.stale) P.append(h('div', { class: 'hint warn-hint', text: 'Not found in the latest workbook map.' }));
  const flows = Array.isArray(d.flows) ? d.flows : null;
  const facts = factsTable(d, new Set(['stale', 'flows']));
  if (facts || flows) P.append(h('div', { class: 'section-title', text: 'Data flow' }));
  if (facts) P.append(facts);
  for (const f of flows || []) {                       // one block per mechanism between these two nodes (VLOOKUP, SUMIFS, pivot...)
    P.append(h('div', { class: 'flow-head', text: f.mechanism + (f.formula_count ? ` · ${f.formula_count} formula${f.formula_count === 1 ? '' : 's'}` : '') }));
    const t = factsTable(f, new Set(['mechanism', 'formula_count'])); if (t) P.append(t);
  }
  const li = h('input', { type: 'text', placeholder: 'e.g. lookup, GL balances, validates, signs off' }); li.value = e.label || '';
  let timer; li.addEventListener('input', () => { e.label = li.value; renderEdges(); clearTimeout(timer); timer = setTimeout(() => setEdgeLabel(e.id, li.value), 400); });
  P.append(panelField('Label (optional)', li));
  P.append(h('div', { class: 'row' },
    h('button', { text: 'Select source', onclick: () => select({ kind: 'node', id: e.source_id }) }),
    h('button', { text: 'Select target', onclick: () => select({ kind: 'node', id: e.target_id }) }),
    h('button', { class: 'danger', text: 'Delete connection', onclick: () => deleteEdge(e.id) })));
  setTimeout(() => li.focus(), 0);
}
function renderProjectPanel(P) {
  const p = S.project;
  P.append(h('h3', { text: p.name }), h('div', { class: 'sub', text: 'Process #' + p.id + ' · updated ' + (p.updated_at || '').slice(0, 16).replace('T', ' ') }));
  const counts = {}; for (const k of Object.keys(S.schema.node_types)) counts[k] = 0;
  for (const n of S.nodes.values()) if (n.status !== 'archived' && n.status !== 'superseded') counts[n.type] = (counts[n.type] || 0) + 1;
  P.append(h('div', { class: 'stats' }, ...Object.keys(counts).map(k => h('div', { class: 'stat t-' + k }, h('b', { text: counts[k] }), T(k).short))));
  renderProjectMigration(P, p);
  renderProjectPrivacy(P, p);
  P.append(h('div', { class: 'hint', html: '<b>How to use:</b> add nodes from the toolbar, type on them, drag the <b>●</b> handle onto another node to connect. Click a node or line to edit its details here. Pan by dragging the background, zoom with the mouse wheel. Everything autosaves.' }));
  P.append(h('div', { class: 'section-title', text: 'Process snapshot' }));
  let timer; const pending = {};
  const save = () => { if (!timer) { S.inflight++; setStatus(); } clearTimeout(timer); timer = setTimeout(async () => { timer = null; S.inflight--; const body = Object.assign({}, pending); for (const k in pending) delete pending[k]; try { const r = await api('PATCH', '/api/projects/' + p.id, body); Object.assign(S.project, r); if (body.name !== undefined) loadProjects(); } catch (e) { fail(e); } }, 500); };
  const top = (key, label, ph) => { const i = h('input', { type: 'text', placeholder: ph || '' }); i.value = p[key] || ''; i.addEventListener('input', () => { if (key === 'name' && !i.value.trim()) return; p[key] = i.value; pending[key] = i.value; save(); }); return panelField(label, i); };
  P.append(top('name', 'Process name', 'e.g. Month-End Claims Reconciliation'));
  const di = h('textarea', { placeholder: 'Short description' }); di.value = p.description || ''; di.addEventListener('input', () => { p.description = di.value; pending.description = di.value; save(); });
  P.append(panelField('Description', di));
  for (const f of S.schema.project_meta_fields) {
    const inp = f.kind === 'textarea' ? h('textarea', { placeholder: f.placeholder || '' }) : h('input', { type: f.kind === 'date' ? 'date' : 'text', placeholder: f.placeholder || '' });
    inp.value = (p.meta || {})[f.key] || '';
    inp.addEventListener('input', () => { p.meta = p.meta || {}; p.meta[f.key] = inp.value; pending.meta = Object.assign(pending.meta || {}, { [f.key]: inp.value }); save(); });
    P.append(panelField(f.label, inp));
  }
  P.append(h('div', { class: 'row' }, h('button', { class: 'primary', text: 'Start new process from this one…', onclick: () => newProjectDialog(p.id) })));
}

/* ---------------- Pointer interactions ---------------- */
let drag = null;
function isEditable(t) { return t.closest('input,textarea,select,button,[contenteditable="true"]'); }
function onNodePointerDown(e) {
  if (e.button !== 0) return;
  const el = e.currentTarget, id = el.dataset.id;
  if (!S.nodes.has(id)) return;   // a source-system node is placed from its inputs: not selectable or draggable
  if (e.target.classList.contains('handle')) return;
  if (isEditable(e.target)) { if (!(S.sel && S.sel.id === id)) select({ kind: 'node', id }, true); return; }
  e.preventDefault(); e.stopPropagation();
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  select({ kind: 'node', id });
  const n = S.nodes.get(id), w = toWorld(e.clientX, e.clientY);
  drag = { kind: 'node', id, dx: w.x - n.x, dy: w.y - n.y, moved: false };
  canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
}
function onHandlePointerDown(e) {
  if (e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  const id = e.currentTarget.parentElement.dataset.id;
  drag = { kind: 'connect', id };
  canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
}
canvas.addEventListener('pointerdown', e => {
  if (e.button !== 0 && e.button !== 1) return;
  if (e.target.closest('.node:not(.t-system):not(.t-upproc)') || e.target.closest('#legend') || e.target.closest('#phaseStrip') || e.target.closest('#retiredCard') || e.target.closest('#drillBar')) return;
  if (document.activeElement && document.activeElement !== canvas && document.activeElement.blur) document.activeElement.blur();
  if (S.sel) select(null);
  drag = { kind: 'pan', sx: e.clientX, sy: e.clientY, vx: S.view.x, vy: S.view.y };
  canvas.classList.add('panning'); canvas.focus({ preventScroll: true });
  canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
});
canvas.addEventListener('pointermove', e => {
  if (!drag) return;
  if (drag.kind === 'pan') { S.view.x = drag.vx + e.clientX - drag.sx; S.view.y = drag.vy + e.clientY - drag.sy; applyView(); }
  else if (drag.kind === 'node') {
    const n = S.nodes.get(drag.id), w = toWorld(e.clientX, e.clientY);
    n.x = Math.round(w.x - drag.dx); n.y = Math.round(w.y - drag.dy); drag.moved = true;
    const el = S.els.get(drag.id); el.style.left = n.x + 'px'; el.style.top = n.y + 'px'; requestEdges();
  } else if (drag.kind === 'connect') {
    const b = box(drag.id), p1 = anchor(b, 'r'), w = toWorld(e.clientX, e.clientY);
    tempEdge.setAttribute('d', `M${p1[0]},${p1[1]} C${p1[0] + 60},${p1[1]} ${w.x - 60},${w.y} ${w.x},${w.y}`);
    $$('.node.connect-target').forEach(x => x.classList.remove('connect-target'));
    const over = document.elementFromPoint(e.clientX, e.clientY); const tn = over && over.closest('.node');
    if (tn && tn.dataset.id !== drag.id) tn.classList.add('connect-target');
  }
});
function endDrag(e) {
  if (!drag) return;
  const d = drag; drag = null; canvas.classList.remove('panning');
  if (d.kind === 'node' && d.moved) scheduleNodeSave(d.id, 50);
  if (d.kind === 'connect') {
    tempEdge.setAttribute('d', ''); $$('.node.connect-target').forEach(x => x.classList.remove('connect-target'));
    const over = e && document.elementFromPoint(e.clientX, e.clientY); const tn = over && over.closest('.node');
    if (tn && tn.dataset.id !== d.id) createEdge(d.id, tn.dataset.id);
  }
}
canvas.addEventListener('pointerup', endDrag);
canvas.addEventListener('pointercancel', () => endDrag(null));
canvas.addEventListener('wheel', e => {
  e.preventDefault();
  if (e.ctrlKey || e.metaKey || Math.abs(e.deltaY) >= Math.abs(e.deltaX)) zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX, e.clientY);
  else { S.view.x -= e.deltaX; applyView(); }
}, { passive: false });
canvas.addEventListener('dblclick', e => {
  if (e.target.closest('.node') || e.target.closest('.edge') || e.target.closest('#phaseStrip') || e.target.closest('#retiredCard') || e.target.closest('#drillBar')) return;
  const w = toWorld(e.clientX, e.clientY);
  quickAddMenu(e.clientX, e.clientY, { x: Math.round(w.x - 110), y: Math.round(w.y - 30) });
});
function quickAddMenu(cx, cy, at) {
  const m = h('div', { class: 'menu-items open', style: `left:${cx}px;top:${cy}px` });
  for (const t of Object.keys(S.schema.node_types)) m.append(h('button', { text: '＋ ' + T(t).label, onclick: () => { m.remove(); addNode(t, at); } }));
  document.body.append(m);
  setTimeout(() => document.addEventListener('pointerdown', function off(ev) { if (!m.contains(ev.target)) { m.remove(); document.removeEventListener('pointerdown', off); } }), 0);
}
document.addEventListener('keydown', e => {
  if (!$('#modalBackdrop').hidden) { if (e.key === 'Escape') closeModal(null); return; }
  if (isEditable(e.target)) return;
  if ((e.key === 'Delete' || e.key === 'Backspace') && S.sel) {
    e.preventDefault();
    if (S.sel.kind === 'node') deleteNode(S.sel.id); else deleteEdge(S.sel.id);
  } else if (e.key === 'Escape') { if (!S.sel && !S.hl && S.drill) { openLevel((S.nodes.get(S.drill) || {}).parent_node_id || null); return; } if (S.hl) { S.pane.sel = null; setHighlight(null); if (S.pane.open) renderPane(); } select(null); }
  else if (e.key === 'Enter' && S.sel && S.sel.kind === 'node') { e.preventDefault(); const t = $('.title', S.els.get(S.sel.id)); t.focus(); placeCaretEnd(t); }
});

/* ---------------- Tidy layout ---------------- */
async function tidy() {
  const nodes = Array.from(S.nodes.values()).filter(inScope); if (!nodes.length) return;   // only the level on screen
  // size of every node, including ones hidden by the phase filter, so the layout is the same whichever phase is on screen
  const size = id => { const el = S.els.get(id), was = el.hidden; if (was) el.hidden = false; const r = { w: el.offsetWidth || 220, h: el.offsetHeight || 72 }; if (was) el.hidden = true; return r; };
  const r = canvas.getBoundingClientRect();
  const sysAll = (S.showSys ? Array.from(S.sysNodes.values()) : []).concat(S.showProcs ? Array.from(S.procNodes.values()).map(pn => ({ id: pn.id, inputs: pn.inputs, feeds: [] })) : []);
  const lay = FlowLayout.compute({
    nodes: nodes.map(n => Object.assign({ id: n.id, type: n.type, x: n.x, y: n.y, partner: n.type === 'verification' ? scopeAnchor(n.verifies_node_id) : null }, size(n.id))),
    edges: liftedPairs(),            // edges to sub-nodes count as edges to the node containing them, so the level still lays out as a flow
    systems: sysAll.map(sn => Object.assign({ id: sn.id, inputs: Array.from(new Set((sn.inputs || []).map(scopeAnchor).filter(Boolean))), feeds: sn.feeds }, size(sn.id))),
    aspect: Math.min(2.2, Math.max(1.3, r.width / Math.max(300, r.height))),
  });
  for (const n of nodes) { const p = lay.pos[n.id]; if (p) { n.x = p.x; n.y = p.y; } }
  for (const n of nodes) refreshNode(n.id);
  refreshSysNodes(); renderEdges(); fitView();
  try { await api('PUT', `/api/projects/${S.project.id}/layout`, { positions: nodes.map(n => ({ id: n.id, x: n.x, y: n.y })) }); } catch (e) { fail(e); }
}

/* ---------------- Modals ---------------- */
let modalResolve = null;
function openModal(title, body, buttons, wide) {
  const m = $('#modal'); m.innerHTML = ''; m.className = wide ? 'wide' : '';
  m.append(h('div', { class: 'm-head' }, title, h('button', { class: 'close', text: '✕', onclick: () => closeModal(null) })));
  m.append(h('div', { class: 'm-body' }, body));
  if (buttons && buttons.length) m.append(h('div', { class: 'm-foot' }, buttons));
  $('#modalBackdrop').hidden = false;
  return new Promise(res => { modalResolve = res; });
}
function closeModal(v) { $('#modalBackdrop').hidden = true; $('#modal').innerHTML = ''; const r = modalResolve; modalResolve = null; if (r) r(v); }
$('#modalBackdrop').addEventListener('pointerdown', e => { if (e.target.id === 'modalBackdrop') closeModal(null); });
function formModal(title, fields, okText) {
  const form = h('form', { onsubmit: ev => { ev.preventDefault(); ok(); } });
  const inputs = {};
  for (const f of fields) {
    let inp;
    if (f.type === 'select') { inp = h('select'); for (const o of f.options) inp.append(o.group ? (() => { const g = h('optgroup', { label: o.group }); o.options.forEach(x => g.append(h('option', { value: x.value, text: x.label }))); return g; })() : h('option', { value: o.value, text: o.label })); }
    else if (f.type === 'radio') { inp = h('div', { class: 'radio-row' }); f.options.forEach((o, i) => inp.append(h('label', {}, h('input', { type: 'radio', name: f.key, value: o.value, checked: (f.value ? f.value === o.value : i === 0) }), o.label))); }
    else if (f.type === 'textarea') inp = h('textarea', { placeholder: f.placeholder || '' });
    else inp = h('input', { type: 'text', placeholder: f.placeholder || '', list: f.list || null });
    if (f.value != null && f.type !== 'radio') inp.value = f.value;
    inputs[f.key] = inp;
    const wrap = panelField(f.label, inp); if (f.id) wrap.id = f.id; form.append(wrap);
  }
  form.append(h('button', { type: 'submit', hidden: true }));
  const values = () => { const v = {}; for (const f of fields) v[f.key] = f.type === 'radio' ? ((form.querySelector(`input[name="${f.key}"]:checked`) || {}).value) : inputs[f.key].value; return v; };
  const ok = () => closeModal(values());
  const p = openModal(title, form, [h('button', { text: 'Cancel', onclick: () => closeModal(null) }), h('button', { class: 'primary', text: okText || 'OK', onclick: ok })]);
  formModal.onRender && formModal.onRender(form, inputs);
  setTimeout(() => { const first = form.querySelector('input,textarea,select'); if (first) first.focus(); }, 0);
  return p;
}

/* ---------------- Project dialogs ---------------- */
async function newProjectDialog(preselectId) {
  const opts = [{ value: 'blank', label: 'Blank canvas' }, { value: 'skeleton', label: 'DSL starter skeleton (inputs → process → output, walkthrough & sign-off people)' }];
  if (S.projects.length) opts.push({ group: 'Start from an existing process (reuse its steps, mappings and checks)', options: S.projects.map(p => ({ value: 'project:' + p.id, label: p.name })) });
  formModal.onRender = (form, inputs) => {
    const sync = () => { const wrap = form.querySelector('#copyModeWrap'); wrap.style.display = inputs.start.value.startsWith('project:') ? '' : 'none'; };
    inputs.start.addEventListener('change', sync); if (preselectId) inputs.start.value = 'project:' + preselectId; sync();
  };
  const v = await formModal('New process', [
    { key: 'name', label: 'Process name', placeholder: 'e.g. Month-End Claims Reconciliation' },
    { key: 'description', label: 'Description (optional)', type: 'textarea' },
    { key: 'start', label: 'Start from', type: 'select', options: opts },
    { key: 'copy_mode', id: 'copyModeWrap', label: 'What to copy from the earlier process', type: 'radio', options: [
      { value: 'structure', label: 'Structure only – node types, titles, systems & roles (blank details, people names cleared)' },
      { value: 'full', label: 'Everything – all fields, people and contact details' }] },
  ], 'Create process');
  formModal.onRender = null;
  if (!v) return;
  if (!v.name.trim()) { toast('Process name is required', true); return newProjectDialog(preselectId); }
  const body = { name: v.name.trim(), description: v.description };
  if (v.start.startsWith('project:')) Object.assign(body, { start_from: 'project', source_project_id: +v.start.split(':')[1], copy_mode: v.copy_mode || 'structure' });
  else body.start_from = v.start;
  try { const p = await api('POST', '/api/projects', body); await loadProjects(); await openProject(p.id); toast('Process created'); } catch (e) { fail(e); }
}
async function renameDialog() {
  const p = S.project; if (!p) return;
  const v = await formModal('Rename process', [{ key: 'name', label: 'Process name', value: p.name }], 'Save');
  if (!v) return; if (!v.name.trim()) return toast('Process name cannot be empty', true);
  try { const r = await api('PATCH', '/api/projects/' + p.id, { name: v.name.trim() }); Object.assign(S.project, r); await loadProjects(); renderPanel(); document.title = r.name + ' · Flow KB'; } catch (e) { fail(e); }
}
async function duplicateDialog() {
  const p = S.project; if (!p) return;
  const v = await formModal('Duplicate process', [{ key: 'name', label: 'New process name', value: 'Copy of ' + p.name },
    { key: 'copy_mode', label: 'Copy', type: 'radio', options: [{ value: 'full', label: 'Everything' }, { value: 'structure', label: 'Structure only (blank details)' }] }], 'Duplicate');
  if (!v) return;
  flushAll();
  try { const r = await api('POST', `/api/projects/${p.id}/duplicate`, { name: v.name.trim(), copy_mode: v.copy_mode }); await loadProjects(); await openProject(r.id); toast('Duplicated'); } catch (e) { fail(e); }
}
async function deleteProjectDialog() {
  const p = S.project; if (!p) return;
  const v = await openModal('Delete process?', h('p', {}, 'Permanently delete ', h('b', { text: projectLabel(p) }), ` and its ${S.nodes.size} nodes? Export it as JSON first if you might need it again.`),
    [h('button', { text: 'Cancel', onclick: () => closeModal(null) }), h('button', { class: 'danger', text: 'Delete process', onclick: () => closeModal(true) })]);
  if (!v) return;
  try {
    await api('DELETE', '/api/projects/' + p.id); localStorage.removeItem('flowkb.view.' + p.id); S.project = null; await loadProjects();
    if (S.projects.length) await openProject(S.projects[0].id); else { S.nodes.clear(); S.edges.clear(); renderAll(); renderPanel(); }
    toast('Process deleted');
  } catch (e) { fail(e); }
}

/* ---------------- Export / import ---------------- */
async function doExport(kind) {
  if (kind === 'all') { location.href = '/api/export-all?download=1'; return; }
  if (!S.project) return;
  flushAll();
  await new Promise(r => setTimeout(r, 150));
  const url = `/api/projects/${S.project.id}/export?format=${kind}`;
  try {
    const text = await api('GET', url);
    const body = typeof text === 'string' ? text : JSON.stringify(text, null, 2);
    const titles = { markdown: 'Markdown report', mermaid: 'Mermaid flowchart', json: 'Process JSON' };
    const pre = h('pre', { text: body });
    const extra = kind === 'mermaid' ? h('p', { class: 'muted', html: 'Paste into <b>mermaid.live</b>, GitHub, Azure DevOps, Notion, Obsidian or VS Code to render.' }) :
      kind === 'markdown' ? h('p', { class: 'muted', text: 'Follows the DSL starter template sections 0–6 plus the quick-start checklist, generated from the canvas.' }) : null;
    openModal(titles[kind], h('div', {}, extra, pre), [
      h('button', { text: 'Copy to clipboard', onclick: async () => { try { await navigator.clipboard.writeText(body); toast('Copied'); } catch (e) { const r = document.createRange(); r.selectNodeContents(pre); getSelection().removeAllRanges(); getSelection().addRange(r); document.execCommand('copy'); toast('Copied'); } } }),
      h('a', { href: url + '&download=1' }, h('button', { class: 'primary', text: 'Download file' }))], true);
  } catch (e) { fail(e); }
}
async function doImport(file) {
  try {
    const doc = JSON.parse(await file.text());
    const r = await api('POST', '/api/import', doc);
    await loadProjects();
    if (r.imported_project_ids && r.imported_project_ids.length) await openProject(r.imported_project_ids[r.imported_project_ids.length - 1]);
    toast(`Imported ${r.imported_project_ids.length} process(es)`);
  } catch (e) { fail(e.message.includes('JSON') ? new Error('That file is not valid Flow KB JSON') : e); }
}

/* ---------------- Cross-project search ---------------- */
const PRESETS = [
  { label: 'Human validation & contacts', type: 'human_validation', group: 'responsibility' },
  { label: 'Sign-off owners', type: 'human_validation', field: 'responsibility', value: 'Sign-off owner', group: 'project_name' },
  { label: 'Checks', type: 'check', group: 'project_name' },
  { label: 'Verifications', type: 'verification', group: 'project_name' },
  { label: 'Deliveries', type: 'delivery', group: 'project_name' },
  { label: 'Input sources by source system', type: 'input', group: 'source_system' },
  { label: 'Manual process steps', type: 'process', field: 'manual', value: 'Y', group: 'project_name' },
  { label: 'Process steps by tool', type: 'process', group: 'tool' },
  { label: 'Artifacts / outputs', type: 'output', group: 'project_name' },
];
function searchDialog() {
  const typeSel = h('select'); typeSel.append(h('option', { value: '', text: 'All node types' }));
  for (const t of Object.keys(S.schema.node_types)) typeSel.append(h('option', { value: t, text: T(t).label }));
  const q = h('input', { type: 'search', placeholder: 'Search text (titles & all fields), e.g. SAP, claims, reconcil…' });
  const groupSel = h('select', { title: 'Group results by' });
  [['', 'No grouping'], ['project_name', 'Group by process'], ['type', 'Group by type'], ['source_system', 'Group by source system'], ['owner', 'Group by owner'], ['tool', 'Group by tool'], ['responsibility', 'Group by responsibility'], ['organisation', 'Group by organisation']].forEach(([v, l]) => groupSel.append(h('option', { value: v, text: l })));
  const out = h('div', { class: 'muted', text: 'Pick a preset or search…' });
  let field = '', value = '';
  const run = async () => {
    const params = new URLSearchParams({ type: typeSel.value, q: q.value, field, value });
    try { renderResults(out, await api('GET', '/api/search?' + params), groupSel.value, typeSel.value); } catch (e) { fail(e); }
  };
  const presets = h('div', { class: 'presets' }, PRESETS.map(p => h('button', { text: p.label, onclick: () => { typeSel.value = p.type; field = p.field || ''; value = p.value || ''; groupSel.value = p.group || ''; q.value = ''; run(); } })));
  let t; q.addEventListener('input', () => { field = ''; value = ''; clearTimeout(t); t = setTimeout(run, 250); });
  [typeSel, groupSel].forEach(s => s.addEventListener('change', () => { if (s !== groupSel) { field = ''; value = ''; } run(); }));
  openModal('Search the knowledge base (all processes)', h('div', {}, presets, h('div', { class: 'searchbar' }, q, typeSel, groupSel), out), [], true);
  setTimeout(() => q.focus(), 0);
}
function resultCols(type) {
  if (type === 'delivery') return [['payload', 'What is delivered'], ['channel', 'Channel'], ['trigger', 'Trigger']];
  if (type === 'check') return [['description', 'What is compared'], ['performed_by', 'Performed by'], ['frequency', 'Frequency']];
  if (type === 'human_validation') return [['role', 'Role'], ['organisation', 'Organisation'], ['responsibility', 'Responsibility'], ['email', 'Email'], ['phone', 'Phone']];
  if (type === 'input') return [['source_system', 'Source system'], ['owner', 'Owner'], ['format', 'Format'], ['refresh', 'Refresh']];
  if (type === 'process') return [['performed_by', 'Performed by'], ['tool', 'Tool'], ['time_taken', 'Time'], ['manual', 'Manual?']];
  if (type === 'output') return [['location', 'Location'], ['frequency', 'Frequency'], ['consumers', 'Consumers'], ['effort', 'Effort']];
  return [['__summary', 'Details']];
}
function renderResults(out, rows, group, type) {
  out.innerHTML = '';
  out.className = '';
  if (!rows.length) { out.append(h('p', { class: 'muted', text: 'No matches.' })); return; }
  const cols = resultCols(type);
  const tbl = h('table', { class: 'results' });
  tbl.append(h('thead', {}, h('tr', {}, h('th', { text: 'Type' }), h('th', { text: 'Title' }), cols.map(c => h('th', { text: c[1] })), h('th', { text: 'Process' }))));
  const tb = h('tbody'); tbl.append(tb);
  const gv = r => group === 'project_name' ? r.project_name : group === 'type' ? T(r.type).label : (r.data || {})[group];
  let list = rows.slice();
  if (group) list.sort((a, b) => String(gv(a) || '~').localeCompare(String(gv(b) || '~')));
  let last = null;
  for (const r of list) {
    if (group) { const g = gv(r) || '(not set)'; if (g !== last) { const n = list.filter(x => (gv(x) || '(not set)') === g).length; tb.append(h('tr', { class: 'group-head' }, h('td', { colspan: cols.length + 4, text: `${g}  (${n})` }))); last = g; } }
    tb.append(h('tr', { class: 'clickable', title: 'Open in its process', onclick: async () => { closeModal(null); await openProject(r.project_id, r.id); } },
      h('td', {}, h('span', { class: 'pill t-' + r.type, text: T(r.type).label })), h('td', { text: r.title || '(untitled)' }),
      cols.map(c => h('td', { html: c[0] === '__summary' ? summaryText(r) : esc((r.data || {})[c[0]] || '') })),
      h('td', { text: r.project_name })));
  }
  out.append(h('p', { class: 'muted', text: `${rows.length} result(s). Click a row to open it.` }), tbl);
}

/* ---------------- SQL console ---------------- */
const SQL_PRESETS = [
  ['Human validation across all processes', "SELECT project, name, role, responsibility, email, phone\nFROM v_human_validation ORDER BY project, responsibility, name;"],
  ['Input sheets by upstream system', "SELECT system, system_kind, supplying_team, extract_method, project, source, source_kind\nFROM v_source_systems ORDER BY system, supplying_team, project"],
  ['Sources by priority', "SELECT project, name, source_kind, provided_by, upstream_system, manual_hours_month,\n       downstream_nodes, downstream_outputs, priority\nFROM v_sources ORDER BY priority IS NULL, priority DESC;"],
  ['Outputs with no delivery', "SELECT project, title FROM v_outputs_missing_delivery ORDER BY project;"],
  ['Verification status', "SELECT project, verification, status, verifies_target, verifies, periods_run, failing_runs, signed_off_by\nFROM v_verifications ORDER BY project;"],
  ['Agent changes to review', "SELECT project, at, actor, event, detail FROM v_review_queue ORDER BY at DESC;"],
  ['Inputs by source system', "SELECT source_system, COUNT(*) AS uses, COUNT(DISTINCT project_id) AS processes\nFROM v_inputs GROUP BY source_system ORDER BY uses DESC;"],
  ['Manual effort by process', "SELECT project, COUNT(*) AS steps,\n       SUM(manual = 'Y') AS manual_steps,\n       GROUP_CONCAT(json_extract(data, '$.time_taken'), '; ') AS time_taken\nFROM v_processes GROUP BY project_id ORDER BY manual_steps DESC;"],
  ['Lineage (all edges)', "SELECT project, source_type, source, label, target_type, target\nFROM v_edges ORDER BY project;"],
  ['Processes & node counts', "SELECT p.id, p.name, n.type, COUNT(n.id) AS nodes\nFROM projects p LEFT JOIN nodes n ON n.project_id = p.id\nGROUP BY p.id, n.type ORDER BY p.name;"],
];
function sqlDialog() {
  const ta = h('textarea', { class: 'code', spellcheck: 'false' }); ta.value = SQL_PRESETS[0][1];
  const out = h('div', { class: 'muted', text: 'Read-only. Tables (projects = processes): projects, nodes, edges, sources, delivery_recipients, check_runs, lifecycle_events. Views: v_nodes, v_inputs, v_processes, v_outputs, v_human_validation (v_validators), v_checks, v_verifications, v_edges, v_sources, v_source_reach, v_outputs_missing_delivery, v_live_nodes, v_check_runs, v_review_queue.' });
  let last = null;
  const run = async () => {
    try {
      const r = await api('POST', '/api/sql', { sql: ta.value }); last = r; out.innerHTML = ''; out.className = '';
      const tbl = h('table', { class: 'results' }, h('thead', {}, h('tr', {}, r.columns.map(c => h('th', { text: c })))),
        h('tbody', {}, r.rows.map(row => h('tr', {}, row.map(v => h('td', { text: v == null ? '' : String(v).length > 300 ? String(v).slice(0, 300) + '…' : v }))))));
      out.append(h('p', { class: 'muted', text: `${r.rows.length} row(s)${r.truncated ? ' (truncated at 5000)' : ''}` }), tbl);
    } catch (e) { out.innerHTML = ''; out.className = ''; out.append(h('p', { style: 'color:#dc2626', text: e.message })); }
  };
  const csv = () => {
    if (!last) return toast('Run a query first', true);
    const q = v => { const s = v == null ? '' : String(v); return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    const text = [last.columns.map(q).join(',')].concat(last.rows.map(r => r.map(q).join(','))).join('\r\n');
    const a = h('a', { href: URL.createObjectURL(new Blob(['\ufeff' + text], { type: 'text/csv' })), download: 'flowkb_query.csv' }); document.body.append(a); a.click(); a.remove();
  };
  ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); } });
  openModal('SQL query (read-only)', h('div', {},
    h('div', { class: 'presets' }, SQL_PRESETS.map(([l, s]) => h('button', { text: l, onclick: () => { ta.value = s; run(); } }))),
    ta, h('div', { class: 'row', style: 'margin:8px 0' }, h('button', { class: 'primary', text: 'Run (Ctrl+Enter)', onclick: run }), h('button', { text: 'Download CSV', onclick: csv })), out),
  [], true);
}

/* ---------------- Toolbar wiring ---------------- */
function wire() {
  $('#projectSelect').addEventListener('change', e => openProject(e.target.value).catch(fail));
  $('#btnNew').addEventListener('click', () => newProjectDialog());
  $('#btnRename').addEventListener('click', renameDialog);
  $('#btnDuplicate').addEventListener('click', duplicateDialog);
  $('#btnDeleteProject').addEventListener('click', deleteProjectDialog);
  $$('.add-node').forEach(b => b.addEventListener('click', () => addNode(b.dataset.type)));
  $('#btnTidy').addEventListener('click', tidy);
  $('#btnFit').addEventListener('click', fitView);
  $('#btnZoomIn').addEventListener('click', () => zoomAt(1.2));
  $('#btnZoomOut').addEventListener('click', () => zoomAt(1 / 1.2));
  const menus = [['#btnExport', '#exportMenu'], ['#btnProjectMenu', '#projectMenu']];
  for (const [b, m] of menus) $(b).addEventListener('click', e => {
    e.stopPropagation(); const menu = $(m), open = menu.classList.contains('open');
    $$('.menu-items.open').forEach(x => x.classList.remove('open'));
    if (!open) { const r = e.currentTarget.getBoundingClientRect(); menu.style.left = Math.min(r.left, innerWidth - 280) + 'px'; menu.style.top = (r.bottom + 4) + 'px'; menu.classList.add('open'); }
  });
  document.addEventListener('click', () => $$('#toolbar .menu-items.open').forEach(x => x.classList.remove('open')));
  $$('[data-export]').forEach(b => b.addEventListener('click', () => doExport(b.dataset.export)));
  $('#btnSeedFrom').addEventListener('click', () => S.project && newProjectDialog(S.project.id));
  $('#btnImport').addEventListener('click', () => $('#importFile').click());
  $('#importFile').addEventListener('change', e => { const f = e.target.files[0]; e.target.value = ''; if (f) doImport(f); });
  $('#btnSearch').addEventListener('click', searchDialog);
  $('#btnSql').addEventListener('click', sqlDialog);
  $('#btnOverview').addEventListener('click', () => toggleOverview().catch(fail));
  $('#btnChain').addEventListener('click', () => toggleChain().catch(fail));
  $('#btnSystems').addEventListener('click', () => { IN.tab = 'system'; inputsDialog(); });
  $('#btnInputs').addEventListener('click', () => { IN.tab = 'list'; inputsDialog(); });
  $('#btnMappings').addEventListener('click', () => mappingsDialog());
  $('#btnSources').addEventListener('click', togglePane);
  $('#btnReview').addEventListener('click', reviewDialog);
  window.addEventListener('resize', () => requestEdges());
}

/* ================= Sources, checks, verification, delivery, phases (schema 2) ================= */
function setExtras(p) {
  S.sources.clear(); (p.sources || []).forEach(s => S.sources.set(s.id, s));
  S.recipients.clear(); (p.recipients || []).forEach(r => { if (!S.recipients.has(r.node_id)) S.recipients.set(r.node_id, []); S.recipients.get(r.node_id).push(r); });
  S.progress = p.run_progress || {};
  S.links.clear(); (p.links || []).forEach(l => { if (!S.links.has(l.node_id)) S.links.set(l.node_id, []); S.links.get(l.node_id).push(l); });
  S.mapUses.clear(); (p.mapping_uses || []).forEach(u => { if (!S.mapUses.has(u.node_id)) S.mapUses.set(u.node_id, []); S.mapUses.get(u.node_id).push(u); });
}
function inPhase(n, ph) {
  if (ph === 'all') return true;
  const a = PH[n.phase_from || 'discovery'] || 0, z = n.phase_to ? PH[n.phase_to] : 99;
  return a <= PH[ph] && (S.showRetired || PH[ph] < z);
}
function isRetired(n) { return n.status === 'archived' || n.status === 'superseded'; }
function isVisible(n) { if (!n) return false; if (!inScope(n)) return false; if (isRetired(n) && !S.showRetired) return false; return inPhase(n, S.phaseView); }

/* ---------------- Drill-down (schema 8): sub-nodes inside a node, e.g. the sheets of one Excel workbook ---------------- */
function kidsOf(id) { return Array.from(S.nodes.values()).filter(n => n.parent_node_id === id); }
function inScope(n) { return (n.parent_node_id || null) === S.drill ? n.id !== S.drill : S.drillCtx.has(n.id); }
// like levelAnchor, but ignoring filters (Tidy lays out every node of the level, whatever phase is on screen)
function scopeAnchor(id) { let n = S.nodes.get(id), i = 0; while (n && i++ < 20) { if (inScope(n)) return n.id; n = S.nodes.get(n.parent_node_id); } return null; }
function liftedPairs() {
  const seen = new Set(), out = [];
  for (const e of S.edges.values()) { const a = scopeAnchor(e.source_id), b = scopeAnchor(e.target_id); if (!a || !b || a === b || seen.has(a + '>' + b)) continue; seen.add(a + '>' + b); out.push({ s: a, t: b }); }
  return out;
}
// the node that stands for id at the current drill level: itself, or the ancestor that contains it (null if neither is shown)
function levelAnchor(id) { let n = S.nodes.get(id), i = 0; while (n && i++ < 20) { if (isVisible(n)) return n.id; n = S.nodes.get(n.parent_node_id); } return null; }
function computeScope() {
  S.drillCtx = new Set();
  if (!S.drill) return;
  const kid = id => { const n = S.nodes.get(id); return !!n && n.parent_node_id === S.drill; };
  for (const e of S.edges.values()) {
    if (kid(e.target_id) && !kid(e.source_id) && e.source_id !== S.drill) S.drillCtx.add(e.source_id);
    if (kid(e.source_id) && !kid(e.target_id) && e.target_id !== S.drill) S.drillCtx.add(e.target_id);
  }
}
function drillPath() { const path = []; let id = S.drill; while (id && S.nodes.has(id) && path.length < 20) { path.unshift(S.nodes.get(id)); id = S.nodes.get(id).parent_node_id; } return path; }
function openLevel(id) {
  flushAll();
  S.drill = id || null; computeScope(); S.sel = null;
  afterChange(); renderPanel(); renderDrillBar(); fitView();
}
function revealNode(id) { const n = S.nodes.get(id); if (n && !inScope(n)) openLevel(n.parent_node_id || null); }
function renderDrillBar() {
  const bar = $('#drillBar'); if (!bar) return;
  bar.innerHTML = '';
  if (!S.drill || !S.project) { bar.hidden = true; return; }
  bar.hidden = false;
  bar.append(h('button', { class: 'up', text: '↑ Up', title: 'Back to the level above (Esc)', onclick: () => openLevel((S.nodes.get(S.drill) || {}).parent_node_id || null) }));
  bar.append(h('a', { text: S.project.name, onclick: () => openLevel(null) }));
  for (const n of drillPath()) { bar.append(h('span', { class: 'sep', text: '›' })); bar.append(h('a', { text: n.title || T(n.type).label, onclick: () => openLevel(n.id) })); }
  const k = kidsOf(S.drill).length, c = S.drillCtx.size;
  bar.append(h('span', { class: 'muted', text: `${k} sub-node${k === 1 ? '' : 's'}` + (c ? ` · ${c} connected from outside (faded)` : '') }));
}
function statusText(n) {
  if (n.status === 'signed_off') return 'Signed off by ' + (n.signed_off_by || '?') + ' on ' + (n.signed_off_at || '').slice(0, 10);
  if (n.status === 'archived') return 'Archived ' + (n.archived_at || '').slice(0, 10) + ' (signed off by ' + (n.signed_off_by || '?') + '). Hidden from the graph; results kept.';
  if (n.status === 'superseded') return 'Retired: this input has been replaced or eliminated. Hidden unless "show retired" is on.';
  return n.status;
}
let afterT = 0, badgeT = 0;
function afterChange() {
  for (const n of S.nodes.values()) refreshNode(n.id);
  refreshSysNodes(); renderEdges(); renderPhaseStrip(); renderRetiredCard();
  clearTimeout(afterT); afterT = setTimeout(() => { if (S.pane.open) loadPane(); }, 500);
  clearTimeout(badgeT); badgeT = setTimeout(refreshReviewBadge, 800);
}
async function reloadProject(selectId) {
  if (!S.project) return;
  flushAll();
  const id = S.project.id, keep = selectId || (S.sel && S.sel.kind === 'node' ? S.sel.id : null), view = Object.assign({}, S.view), hl = S.hl;
  const p = await api('GET', '/api/projects/' + id);
  S.project = p; S.nodes.clear(); S.edges.clear(); S.sel = null;
  p.nodes.forEach(n => S.nodes.set(n.id, n)); p.edges.forEach(e => S.edges.set(e.id, e));
  setExtras(p); setReviewBadge(p.review_count || 0);
  delete p.nodes; delete p.edges; delete p.sources; delete p.recipients; delete p.run_progress; delete p.links; delete p.mapping_uses;
  S.hl = hl ? new Set(Array.from(hl).filter(x => S.nodes.has(x))) : null;
  if (S.drill && !S.nodes.has(S.drill)) S.drill = null;
  computeScope();
  renderAll(); S.view = view; applyView();
  if (keep && S.nodes.has(keep)) select({ kind: 'node', id: keep }); else renderPanel();
  if (S.pane.open) loadPane();
}
function setReviewBadge(n) { const b = $('#reviewBadge'); b.textContent = n; b.hidden = !n; $('#btnReview').classList.toggle('attention', !!n); }
async function refreshReviewBadge() {
  if (!S.project) return;
  try { const r = await api('GET', `/api/projects/${S.project.id}/events?review=proposed&limit=1000`); setReviewBadge(r.length); } catch (e) { /* non-fatal */ }
}

/* ---------- phase strip & retired card ---------- */
function renderPhaseStrip() {
  const el = $('#phaseStrip'); el.innerHTML = ''; if (!S.project) return;
  const cur = S.project.phase || 'discovery';
  const retired = Array.from(S.nodes.values()).filter(isRetired).length;
  const chip = ph => h('button', { class: 'ph' + (S.phaseView === ph ? ' on' : '') + (ph === cur ? ' current' : ''), title: ph === cur ? 'Current process phase' : (ph === 'all' ? 'Show every phase' : 'Show the graph as it is in ' + PH_LABEL[ph]),
    onclick: () => { S.phaseView = ph; localStorage.setItem('flowkb.phase.' + S.project.id, ph); if (S.sel && S.sel.kind === 'node' && !isVisible(S.nodes.get(S.sel.id))) select(null); afterChange(); } },
    ph === cur ? h('span', { class: 'dot' }) : null, PH_LABEL[ph]);
  el.append(chip('discovery'), h('span', { class: 'arrow', text: '→' }), chip('automation'), h('span', { class: 'arrow', text: '→' }), chip('production'), chip('all'));
  if (S.phaseView !== 'all' && S.phaseView !== cur) el.append(h('button', { class: 'ph-set', text: 'Make ' + PH_LABEL[S.phaseView] + ' the process phase', onclick: () => setProjectPhase(S.phaseView) }));
  const cb = h('input', { type: 'checkbox' }); cb.checked = S.showRetired;
  cb.addEventListener('change', () => { S.showRetired = cb.checked; afterChange(); });
  el.append(h('label', { class: 'retired-toggle', title: 'Archived verifications and replaced / eliminated inputs are hidden, not greyed out' }, cb, ` Show retired (${retired})`));
  const sc = h('input', { type: 'checkbox' }); sc.checked = S.showSys;
  sc.addEventListener('change', () => { S.showSys = sc.checked; localStorage.setItem('flowkb.showSystems', sc.checked ? '1' : '0'); refreshSysNodes(); renderEdges(); });
  el.append(h('label', { class: 'retired-toggle', title: 'A node for each upstream system (SAP, TM1...) feeding the inputs' }, sc, ' Source systems'));
  if (S.procNodes.size) {
    const pc = h('input', { type: 'checkbox' }); pc.checked = S.showProcs;
    pc.addEventListener('change', () => { S.showProcs = pc.checked; localStorage.setItem('flowkb.showUpstreamProcesses', pc.checked ? '1' : '0'); refreshSysNodes(); renderEdges(); });
    el.append(h('label', { class: 'retired-toggle', title: 'A node for each other process whose output feeds an input here. Double-click it to open that process.' }, pc, ' Upstream processes'));
  }
  const lc = h('input', { type: 'checkbox' }); lc.checked = S.allLabels;
  lc.addEventListener('change', () => { S.allLabels = lc.checked; localStorage.setItem('flowkb.allLabels', lc.checked ? '1' : '0'); renderEdges(); });
  el.append(h('label', { class: 'retired-toggle', title: 'Edges in a bundle show their label when you hover them; tick to show every label' }, lc, ' All edge labels'));
}
async function setProjectPhase(ph) {
  try { const r = await api('PATCH', '/api/projects/' + S.project.id, { phase: ph }); Object.assign(S.project, r); toast('Process phase: ' + PH_LABEL[ph]); renderPhaseStrip(); renderPanel(); refreshReviewBadge(); } catch (e) { fail(e); }
}
function renderRetiredCard() {
  const el = $('#retiredCard'); el.innerHTML = '';
  const vs = Array.from(S.nodes.values()).filter(n => n.type === 'verification' && n.status === 'archived');
  if (!vs.length) { el.hidden = true; return; }
  let periods = 0, runs = 0, matched = 0; const who = new Set(); let last = '';
  for (const v of vs) { const p = S.progress[v.id] || {}; periods += p.periods_run || 0; runs += p.runs || 0; matched += p.matched_runs || 0; if (v.signed_off_by) who.add(v.signed_off_by); if ((v.signed_off_at || '') > last) last = v.signed_off_at; }
  el.hidden = false;
  el.append(h('div', { class: 'rc-head' }, h('b', { text: `✓ ${vs.length} verification${vs.length > 1 ? 's' : ''} archived` })),
    h('div', { class: 'rc-body', text: `${periods} period runs · ${runs ? Math.round(1000 * matched / runs) / 10 : 0}% matched · signed off by ${Array.from(who).join(', ') || '?'} ${last ? 'on ' + last.slice(0, 10) : ''}` }),
    h('div', { class: 'rc-foot', text: 'Show history ▸' }));
  el.onclick = retiredDialog;
}
async function retiredDialog() {
  const vs = Array.from(S.nodes.values()).filter(n => n.type === 'verification' && n.status !== 'active');
  const body = h('div', {});
  for (const v of vs) {
    const tg = S.nodes.get(v.verifies_node_id);
    const box = h('div', { class: 'vcard' }, h('div', { class: 'vc-head' }, h('b', { text: v.title || '(untitled)' }), h('span', { class: 'pill s-' + v.status, text: v.status.replace('_', ' ') })),
      h('div', { class: 'muted', text: `Verifies ${v.verifies_target || '?'}: ${tg ? tg.title : '(deleted)'} · signed off by ${v.signed_off_by || '?'} ${(v.signed_off_at || '').slice(0, 10)}` }));
    const runsBox = h('div', { class: 'muted', text: 'Loading runs…' }); box.append(runsBox);
    box.append(h('div', { class: 'row' }, h('button', { text: 'Reopen', onclick: async () => { closeModal(null); await lifecycle(v, 'reopen'); } }),
      h('button', { text: 'Select on canvas', onclick: () => { closeModal(null); S.showRetired = true; afterChange(); select({ kind: 'node', id: v.id }); centerOn(v.id); } })));
    body.append(box);
    api('GET', `/api/nodes/${v.id}/runs`).then(r => { runsBox.replaceWith(runsTable(r.runs)); }).catch(fail);
  }
  if (!vs.length) body.append(h('p', { class: 'muted', text: 'No signed-off or archived verifications yet.' }));
  openModal('Retired verification: evidence', body, [], true);
}

/* ---------- input: data source section ---------- */
const KIND_OPTS = () => S.schema.source_kinds.map(k => ({ value: k, label: S.schema.source_kind_labels[k] }));
function renderSourceSection(P, n) {
  const s = n.source_id ? S.sources.get(n.source_id) : null;
  if (s) renderMaturitySection(P, n, s);
  P.append(h('div', { class: 'section-title', text: 'Data source (migration)' }));
  if (!s) { P.append(h('p', { class: 'muted', text: 'Not linked to a data source.' })); return; }
  const box = h('div', { class: 'srcbox k-' + s.source_kind });
  const pending = {}; let timer;
  const save = () => { clearTimeout(timer); timer = setTimeout(async () => { const body = Object.assign({}, pending); for (const k in pending) delete pending[k]; try { const r = await api('PATCH', '/api/sources/' + s.id, body); S.sources.set(r.id, r); refreshNode(n.id); afterChange(); } catch (e) { fail(e); } }, 500); };
  const fld = (key, label, kind, opts) => {
    let inp;
    if (kind === 'select') { inp = h('select'); for (const o of opts) inp.append(h('option', { value: o.value, text: o.label })); }
    else if (kind === 'textarea') inp = h('textarea', { rows: 2 });
    else inp = h('input', { type: kind || 'text', step: kind === 'number' ? 'any' : null });
    inp.value = s[key] == null ? '' : s[key];
    const on = () => { s[key] = inp.value; pending[key] = inp.value === '' ? null : inp.value; save(); };
    inp.addEventListener(kind === 'select' ? 'change' : 'input', on);
    return panelField(label, inp);
  };
  const kindSel = h('select'); for (const o of KIND_OPTS()) kindSel.append(h('option', { value: o.value, text: o.label })); kindSel.value = s.source_kind;
  kindSel.addEventListener('change', async () => {
    const v = kindSel.value;
    if (v === 'eliminated') { kindSel.value = s.source_kind; return eliminateDialog(s); }
    try { await api('PATCH', '/api/sources/' + s.id, { source_kind: v }); await reloadProject(n.id); toast('Source is now: ' + S.schema.source_kind_labels[v]); } catch (e) { kindSel.value = s.source_kind; fail(e); }
  });
  box.append(panelField('Status', kindSel));
  if (n.replaces_node_id) { const o = S.nodes.get(n.replaces_node_id); box.append(h('div', { class: 'muted small' }, 'Replaces ', o ? h('a', { text: o.title || '(untitled)', onclick: () => gotoNode(o.id) }) : '(deleted input)')); }
  if (s.replaced_by_node_id && s.replaced_by_node_id !== n.id) { const o = S.nodes.get(s.replaced_by_node_id); box.append(h('div', { class: 'muted small' }, 'Replaced by ', o ? h('a', { text: o.title || '(untitled)', onclick: () => gotoNode(o.id) }) : '(deleted input)')); }
  if (s.source_kind === 'eliminated' && s.eliminated_reason) box.append(h('div', { class: 'muted small', text: 'Eliminated: ' + s.eliminated_reason }));
  renderOriginSection(box, s, n);
  renderFedBySection(box, s, n);
  box.append(fld('provided_by', 'Supplying team / person (who produces the extract)'), fld('provider_contact', 'Provider contact'),
    fld('extract_method', 'How the extract is produced', 'select', [{ value: '', label: '—' }].concat((S.schema.extract_methods || []).map(m => ({ value: m, label: methodLabel(m) })))),
    fld('upstream_system', 'Upstream system, free-text note'),
    fld('file_name', 'File name'), fld('file_location', 'File location (e.g. input/ folder)'),
    fld('frequency', 'Frequency', 'select', [{ value: '', label: '—' }].concat(S.schema.frequencies.map(f => ({ value: f, label: f.replace('_', ' ') })))),
    fld('manual_hours_month', 'Manual hours per month', 'number'),
    fld('db_target', 'DB target (table / view it should come from)'),
    fld('priority_override', 'Priority override (0-100, blank = computed)', 'number'), fld('notes', 'Notes', 'textarea'));
  if (s.baseline_hours_month != null) box.append(h('div', { class: 'muted small', text: `Hours before it moved off Excel: ${s.baseline_hours_month} / month` }));
  const acts = h('div', { class: 'row' });
  if ((s.source_kind === 'manual_excel' || s.source_kind === 'pending') && !s.replaced_by_node_id && !n.replaces_node_id && n.status === 'active') acts.append(h('button', { class: 'primary', text: 'Replace with DB connection…', onclick: () => replaceDialog(s) }));
  if (s.source_kind !== 'eliminated' && s.source_kind !== 'db_connection') acts.append(h('button', { text: 'Eliminate…', onclick: () => eliminateDialog(s) }));
  acts.append(h('button', { text: 'Sources view', onclick: () => { openPane(); } }));
  box.append(acts);
  P.append(box);
}
function gotoNode(id) { const n = S.nodes.get(id); if (!n) return; revealNode(id); if (!isVisible(n)) { S.showRetired = true; if (!inPhase(n, S.phaseView)) S.phaseView = 'all'; afterChange(); } select({ kind: 'node', id }); centerOn(id); }
async function replaceDialog(s) {
  const whs = S.systems.filter(x => x.kind === 'data_warehouse');
  const viaDefault = (s.systems || []).length && whs.length === 1 ? String(whs[0].id) : '';
  const v = await formModal('Replace "' + (s.name || 'source') + '" with a DB connection', [
    { key: 'title', label: 'New input name', value: (s.name || 'Source') + ' (DB)' },
    { key: 'db_target', label: 'DB target (table / view)', value: s.db_target || '', placeholder: 'e.g. claims_db.vw_paid_claims' },
    { key: 'upstream_system', label: 'Upstream system, free-text note', value: s.upstream_system || '' },
    { key: 'via_system', label: 'Fed from system (e.g. the warehouse). The lineage back to ' + ((s.systems || []).join(', ') || 'the original system') + ' is kept.', type: 'select', options: systemOptions('— keep lineage as is —'), value: viaDefault },
    { key: 'with_verification', label: 'Add a verification node (old Excel vs new DB, per period)', type: 'radio', options: [{ value: 'yes', label: 'Yes' }, { value: 'no', label: 'No' }] },
    { key: 'required_periods', label: 'Periods that must match before sign-off', value: String(S.schema.default_required_periods) },
    { key: 'tolerance', label: 'Tolerance (absolute difference, optional)', placeholder: 'e.g. 0.01' },
  ], 'Add DB input');
  if (!v) return;
  try {
    const r = await api('POST', `/api/sources/${s.id}/replace`, { title: v.title, db_target: v.db_target, upstream_system: v.upstream_system, via_system: v.via_system || undefined, with_verification: v.with_verification !== 'no', required_periods: v.required_periods, tolerance: v.tolerance });
    if (S.phaseView === 'discovery') S.phaseView = 'all';
    await reloadProject(r.db_node.id); toast('DB input added' + (r.verification ? ' with a verification' : '') + '. The source stays "Moving to DB" until the verification is signed off.');
  } catch (e) { fail(e); }
}
async function eliminateDialog(s) {
  const v = await formModal('Eliminate "' + (s.name || 'source') + '"', [{ key: 'reason', label: 'Why is this source no longer needed?', type: 'textarea' }], 'Eliminate');
  if (!v) return; if (!v.reason.trim()) return toast('A reason is required', true);
  try { await api('POST', `/api/sources/${s.id}/eliminate`, { reason: v.reason }); await reloadProject(); toast('Source eliminated; its input is retired (hidden unless "show retired" is on)'); } catch (e) { fail(e); }
}

/* ---------- check / verification runs and lifecycle ---------- */
function runsTable(runs) {
  if (!runs || !runs.length) return h('p', { class: 'muted', text: 'No runs recorded yet.' });
  const fmt = v => v == null ? '' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
  return h('table', { class: 'results runs' }, h('thead', {}, h('tr', {}, ['Period', 'Old', 'New', '', 'By', 'When'].map(c => h('th', { text: c })))),
    h('tbody', {}, runs.map(r => h('tr', { class: r.superseded ? 'superseded' : '', title: r.summary || '' },
      h('td', { text: r.period + (r.run_no > 1 ? ' #' + r.run_no : '') }), h('td', { text: fmt(r.old_value) }), h('td', { text: fmt(r.new_value) }),
      h('td', { class: r.matched ? 'ok' : 'bad', text: r.matched ? '✓' : '✗' }), h('td', { text: r.run_by || '' }), h('td', { text: (r.run_at || '').slice(0, 10) })))));
}
function nextPeriod(runs) {
  const last = (runs || []).map(r => r.period).sort().pop();
  if (!last) { const d = new Date(); d.setMonth(d.getMonth() - 1); return d.getFullYear() + String(d.getMonth() + 1).padStart(2, '0'); }
  let y = +last.slice(0, 4), m = +last.slice(4) + 1; if (m > 12) { m = 1; y++; } return y + String(m).padStart(2, '0');
}
const fmtPct = v => v == null ? '–' : (Math.round(v * 10) / 10) + '%';
const fmtNum = v => v == null || v === '' ? '' : (isNaN(+v) ? String(v) : Number(v).toLocaleString(undefined, { maximumFractionDigits: 6 }));
const TREND = { improving: ['↗', 'improving'], worsening: ['↘', 'worsening'], stable_pass: ['→', 'stable, passing'], stable_fail: ['→', 'stable, failing'], pass: ['', 'passed'], fail: ['', 'failed'] };
function renderTrend(box, p, type) {
  if (!box) return; box.innerHTML = '';
  if (!p || !p.runs || (type !== 'check' && type !== 'verification')) { box.style.display = 'none'; return; }
  box.style.display = '';
  for (const x of p.history) box.append(h('span', { class: 'dot ' + (x.matched ? 'ok' : 'bad'), title: x.period + (x.run_no > 1 ? ' #' + x.run_no : '') + (x.matched ? ' passed' : ' failed') }));
  const tr = TREND[p.trend] || ['', ''];
  box.append(h('span', { class: 'trend-txt ' + (p.last_result === 'pass' ? 'ok' : 'bad'), text: `${fmtPct(p.pass_rate)} pass ${tr[0]}`, title: `${p.runs} run(s) over ${p.periods_run} period(s); last ${p.last_period} ${p.last_result}; trend: ${tr[1]}` }));
}
function renderRunsSection(P, n) {
  const isV = n.type === 'verification';
  P.append(h('div', { class: 'section-title', text: isV ? 'Parallel run & sign-off' : 'Runs & pass rate (every period)' }));
  const head = h('div', { class: 'passrate' }), prog = h('div', { class: 'progress-line' }), hist = h('div', { class: 'muted', text: 'Loading runs…' });
  P.append(head, prog);
  const acts = h('div', { class: 'row' }); P.append(acts);
  P.append(h('div', { class: 'section-title', text: 'Run history (click a run for its details)' }), hist);
  const detail = h('div', { class: 'run-detail' }); P.append(detail);
  // record a run (manual entry; agents use the API / MCP with row results)
  const per = h('input', { type: 'text', placeholder: 'YYYYMM', maxlength: 6 }), oldv = h('input', { type: 'number', step: 'any', placeholder: 'right / old total' }), newv = h('input', { type: 'number', step: 'any', placeholder: 'left / new total' });
  const m = h('select'); [['', 'match: from values'], ['1', 'matched'], ['0', 'did not match']].forEach(([v, l]) => m.append(h('option', { value: v, text: l })));
  const note = h('input', { type: 'text', placeholder: 'summary (optional)' });
  const lref = h('input', { type: 'text', placeholder: 'left: file / query used' }), rref = h('input', { type: 'text', placeholder: 'right: file / query used' });
  const msg = h('input', { type: 'text', placeholder: 'message / error (optional)', class: 'span2' });
  const canRun = !isV || n.status === 'active';
  const rec = h('button', { text: 'Record run', disabled: !canRun, onclick: async () => {
    const body = { period: per.value.trim(), old_value: oldv.value, new_value: newv.value, summary: note.value, left_ref: lref.value, right_ref: rref.value, message: msg.value };
    if (m.value !== '') body.matched = m.value === '1';
    try { const r = await api('POST', `/api/nodes/${n.id}/runs`, body); S.progress[n.id] = r.progress; S.runSel[n.id] = r.run.id; toast(`Run ${r.run.period} recorded: ${r.run.matched ? 'matched' : 'did not match'}`); refreshNode(n.id); renderRetiredCard(); renderPanel(); afterChange(); } catch (e) { fail(e); }
  } });
  if (canRun) P.append(h('details', { class: 'recrun' }, h('summary', { text: 'Record a run by hand' }), h('div', { class: 'runform' }, per, oldv, newv, m, lref, rref, note, msg, rec)));
  api('GET', `/api/nodes/${n.id}/runs`).then(r => {
    S.progress[n.id] = r.progress; const p = r.progress;
    if (!per.value) per.value = nextPeriod(r.runs);
    const tr = TREND[p.trend] || ['', ''];
    head.append(
      h('div', { class: 'pr-big ' + (p.runs ? (p.last_result === 'pass' ? 'ok' : 'bad') : '') }, h('b', { text: fmtPct(p.pass_rate) }), h('span', { text: 'pass rate' })),
      h('div', { class: 'pr-big' }, h('b', { text: p.last_result ? (p.last_result === 'pass' ? '✓ ' : '✗ ') + p.last_period : '–' }), h('span', { text: 'last result' })),
      h('div', { class: 'pr-big' }, h('b', { text: (tr[0] || '') + ' ' + (tr[1] || '–') }), h('span', { text: 'trend' })),
      h('div', { class: 'trend inpanel' }));
    renderTrend($('.trend', head), p, n.type);
    if (isV) {
      const segs = h('div', { class: 'segs' });
      for (let i = 0; i < Math.max(p.required_periods, p.periods.length); i++) { const per_ = p.periods[i]; segs.append(h('span', { class: 'seg' + (per_ ? (p.failing_periods.includes(per_) ? ' bad' : ' ok') : ''), title: per_ || 'not run yet' })); }
      prog.append(segs, h('span', { text: ` ${p.periods_run - p.failing_periods.length} of ${p.required_periods} periods matched` + (p.failing_periods.length ? ` · failing: ${p.failing_periods.join(', ')}` : '') + (p.ready_for_signoff && n.status === 'active' ? ' · ready to sign off' : '') }));
      if (n.status === 'active') acts.append(h('button', { class: 'primary', text: 'Sign off…', disabled: !p.ready_for_signoff, title: p.ready_for_signoff ? 'Approve sign-off' : (p.failing_periods.length ? 'Failing periods must be rerun and pass first' : `Needs ${p.required_periods} matching periods`), onclick: () => signoffDialog(n) }));
      if (n.status === 'signed_off') acts.append(h('button', { class: 'primary', text: 'Archive (hide from graph)', onclick: () => lifecycle(n, 'archive') }));
      if (n.status !== 'active') acts.append(h('button', { text: 'Reopen', onclick: () => lifecycle(n, 'reopen') }));
    } else prog.append(h('span', { class: 'muted', text: p.runs ? `${p.runs} run(s) over ${p.periods_run} period(s) · ${p.failing_periods.length ? 'periods with a failing result: ' + p.failing_periods.join(', ') : 'no failing periods'}` : 'No runs yet. Checks are permanent: record a run every period.' }));
    const runs = r.runs.slice().reverse();
    if (!runs.length) { hist.replaceWith(h('p', { class: 'muted', text: 'No runs recorded yet.' })); refreshNode(n.id); return; }
    let sel = S.runSel[n.id]; if (!runs.some(x => x.id === sel)) sel = (runs.find(x => !x.superseded) || runs[0]).id;
    const tbl = h('table', { class: 'results runs' }, h('thead', {}, h('tr', {}, ['Period', 'Result', 'Rows', 'Failures', 'By', 'When'].map(c => h('th', { text: c })))));
    const tb = h('tbody'); tbl.append(tb);
    for (const x of runs) {
      const tr_ = h('tr', { class: 'clickable' + (x.superseded ? ' superseded' : '') + (x.id === sel ? ' sel' : ''), title: (x.superseded ? 'Superseded by a later run of this period. ' : '') + (x.summary || '') },
        h('td', { text: x.period + (x.run_no > 1 ? ' #' + x.run_no : '') }), h('td', { class: x.matched ? 'ok' : 'bad', text: x.matched ? '✓ pass' : '✗ fail' }),
        h('td', { text: x.rows_compared != null ? fmtNum(x.rows_compared) : '–' }), h('td', { class: x.failures ? 'bad' : '', text: x.rows_compared != null ? fmtNum(x.failures) : '–' }),
        h('td', { text: x.run_by || '' }), h('td', { text: (x.run_at || '').slice(0, 10) }));
      tr_.addEventListener('click', () => { S.runSel[n.id] = x.id; $$('tr.sel', tb).forEach(e => e.classList.remove('sel')); tr_.classList.add('sel'); renderRunDetail(detail, x.id, n, false); });
      tb.append(tr_);
    }
    hist.replaceWith(h('div', { class: 'runs-scroll' }, tbl));
    renderRunDetail(detail, sel, n, false);
    refreshNode(n.id);
  }).catch(fail);
}
/* ---------- one run: what was compared to what, summary, failure details, row-by-row table ---------- */
function sideCard(sd, which, run) {
  const c = h('div', { class: 'side-card' });
  c.append(h('div', { class: 'side-h' }, h('span', { class: 'side-tag', text: which === 'left' ? 'Left' : 'Right' }), h('b', { text: sd.label || (sd.node ? sd.node.title : '') || '(not recorded)' })));
  if (sd.node) {
    const nd = sd.node;
    c.append(h('div', { class: 'side-node' }, h('span', { class: 'pill t-' + nd.type, text: T(nd.type).short }), h('a', { text: nd.title || '(untitled)', title: 'Go to this node', onclick: () => gotoNode(nd.id) })));
    const d = nd.details || {};
    const loc = [d.platform, d.server, [d.database, d.table_name].filter(Boolean).join('.')].filter(Boolean).join(' · ');
    if (loc) c.append(h('div', { class: 'side-loc', text: loc }));
    if (!sd.ref && d.file_path) c.append(h('div', { class: 'side-loc' }, 'File: ', h('code', { text: d.file_path })));
  } else if (sd.node_missing) c.append(h('div', { class: 'warn', text: 'The node for this side has been deleted.' }));
  if (sd.ref) {
    c.append(h('div', { class: 'side-k', text: sd.ref_is_query ? 'Query used for this run' : 'File used for this run' }));
    if (sd.ref_is_query) c.append(h('pre', { class: 'code', text: sd.ref }));
    else if (sd.ref_href) c.append(h('a', { class: 'side-ref', href: sd.ref_href, target: '_blank', rel: 'noopener', text: sd.ref }));
    else c.append(h('div', { class: 'side-ref' }, h('code', { text: sd.ref }), h('button', { class: 'mini', text: 'Copy', title: 'Copy path', onclick: () => { navigator.clipboard && navigator.clipboard.writeText(sd.ref); toast('Path copied'); } })));
  } else if (sd.node && (sd.node.details || {}).sql) {
    c.append(h('div', { class: 'side-k', text: 'Query (from the node; not recorded on this run)' }), h('pre', { class: 'code', text: sd.node.details.sql }));
  }
  const meta = [sd.sheet ? 'sheet ' + sd.sheet : '', sd.modified ? 'modified ' + sd.modified.replace('T', ' ').slice(0, 16) : '', sd.hash ? sd.hash.slice(0, 22) + (sd.hash.length > 22 ? '…' : '') : ''].filter(Boolean);
  if (meta.length) c.append(h('div', { class: 'side-meta', text: meta.join(' · '), title: sd.hash || '' }));
  const links = sd.links || [];
  if (links.length) c.append(h('div', { class: 'side-links' }, links.map(l => linkChip(l))));
  return c;
}
async function renderRunDetail(box, runId, n, large) {
  box.innerHTML = ''; box.append(h('div', { class: 'muted', text: 'Loading run…' }));
  let run; try { run = await api('GET', '/api/runs/' + runId); } catch (e) { box.innerHTML = ''; return fail(e); }
  box.innerHTML = '';
  const fails = run.failures || 0;
  box.append(h('div', { class: 'run-h ' + (run.matched ? 'ok' : 'bad') },
    h('b', { text: `${run.matched ? '✓ Passed' : '✗ Failed'} · ${run.period}${run.run_no > 1 ? ' run #' + run.run_no : ''}` }),
    h('span', { class: 'muted', text: ` ${run.run_by || ''} · ${(run.run_at || '').slice(0, 16).replace('T', ' ')}${run.superseded ? ' · superseded by a later run' : ''}` }),
    !large ? h('button', { class: 'mini', text: 'Open large view', onclick: () => openRunModal(runId, n) }) : null));
  if (run.message) box.append(h('div', { class: 'run-msg ' + (run.matched ? 'info' : 'err'), text: run.message }));
  if (run.summary) box.append(h('div', { class: 'muted small', text: run.summary }));
  box.append(h('div', { class: 'section-title', text: 'What was compared' }));
  box.append(h('div', { class: 'sides' + (large ? ' large' : '') }, sideCard(run.left, 'left', run), h('div', { class: 'vs', text: 'vs' }), sideCard(run.right, 'right', run)));
  const tot = (run.old_value != null || run.new_value != null) ? h('div', { class: 'muted small', text: `Totals: left ${fmtNum(run.new_value)} · right ${fmtNum(run.old_value)}` + (run.old_value != null && run.new_value != null ? ` · difference ${fmtNum(run.new_value - run.old_value)}` : '') }) : null;
  if (run.rows_compared != null) {
    box.append(h('div', { class: 'section-title', text: 'Summary' }));
    const cell = (v, l, cls) => h('div', { class: 'sum-c ' + (cls || '') }, h('b', { text: fmtNum(v == null ? 0 : v) }), h('span', { text: l }));
    box.append(h('div', { class: 'sumgrid' }, cell(run.rows_compared, 'rows compared'), cell(run.rows_matched, 'matched', 'ok'), cell(run.rows_mismatched, 'mismatched', run.rows_mismatched ? 'bad' : ''),
      cell(run.missing_left, 'missing left', run.missing_left ? 'bad' : ''), cell(run.missing_right, 'missing right', run.missing_right ? 'bad' : ''), h('div', { class: 'sum-c' }, h('b', { text: run.tolerance_used == null ? '–' : fmtNum(run.tolerance_used) }), h('span', { text: 'tolerance used' }))));
  }
  if (tot) box.append(tot);
  if (run.truncated) box.append(h('div', { class: 'run-msg warnbox', text: `Truncated: ${fmtNum(run.rows_stored)} of ${fmtNum((run.rows_stored || 0) + run.rows_dropped)} row results are stored (${fmtNum(run.rows_dropped)} dropped by the server's per-run limit; failures are kept first). The counts above cover every row that was sent.` }));
  if (run.keys_hashed) box.append(h('div', { class: 'run-msg info', text: `Keys hashed${run.key_hash_alg ? ' (' + run.key_hash_alg + ')' : ''}: the row keys below are not the real keys. Look one up locally with the agent kit (tests/verification/verify_template.py --lookup-key <real key>).` }));
  if (run.masked_fields && run.masked_fields.length) box.append(h('div', { class: 'run-msg info', text: 'Masked before storage: ' + run.masked_fields.map(x => x === 'keys' ? 'row keys' : x + ' values').join(', ') + '.' }));
  box.append(h('div', { class: 'section-title', text: 'Row-by-row comparison' }));
  if (!run.rows_stored) { box.append(h('p', { class: 'muted', text: run.rows_compared ? 'Only summary counts were recorded for this run (no row-level results).' : 'No row-level results were recorded for this run.' })); return; }
  rowsTable(box, run, large, fails ? 'failures' : 'all');
}
function rowsTable(box, run, large, initial) {
  const st = { status: initial, q: '', offset: 0, limit: large ? 100 : 25 };
  const seg = h('div', { class: 'seg-btns' }), q = h('input', { type: 'search', placeholder: 'Find key or reason…' });
  const csv = h('a', { class: 'btnlink', text: '⇩ CSV' });
  const info = h('span', { class: 'muted small' }), prev = h('button', { class: 'mini', text: '‹ Prev' }), next = h('button', { class: 'mini', text: 'Next ›' });
  const wrap = h('div', { class: 'rows-wrap' + (large ? ' large' : '') });
  const kl = run.key_label || 'Key', vl = run.value_label ? ` (${run.value_label})` : '';
  const leftName = run.left.label || (run.left.node && run.left.node.title) || 'Left', rightName = run.right.label || (run.right.node && run.right.node.title) || 'Right';
  if (!large) box.append(h('div', { class: 'muted small rows-cap' }, h('b', { text: 'Left' }), ` = ${leftName} · `, h('b', { text: 'Right' }), ` = ${rightName}` + (run.value_label ? ` · values: ${run.value_label}` : '')));
  for (const [v, l] of [['all', 'All'], ['failures', 'Failures only'], ['mismatch', 'Mismatched'], ['missing_left', 'Missing left'], ['missing_right', 'Missing right']]) {
    if (!large && (v === 'missing_left' || v === 'missing_right' || v === 'mismatch')) continue;
    const b = h('button', { class: 'mini' + (st.status === v ? ' on' : ''), text: l, onclick: () => { st.status = v; st.offset = 0; $$('button', seg).forEach(x => x.classList.remove('on')); b.classList.add('on'); load(); } });
    seg.append(b);
  }
  let qt; q.addEventListener('input', () => { clearTimeout(qt); qt = setTimeout(() => { st.q = q.value.trim(); st.offset = 0; load(); }, 300); });
  prev.addEventListener('click', () => { st.offset = Math.max(0, st.offset - st.limit); load(); });
  next.addEventListener('click', () => { st.offset += st.limit; load(); });
  box.append(h('div', { class: 'rows-bar' }, seg, q, csv), wrap, h('div', { class: 'rows-pager' }, prev, info, next));
  const STL = { match: '✓ match', mismatch: '✗ mismatch', missing_left: '✗ missing left', missing_right: '✗ missing right' };
  async function load() {
    const qs = `status=${encodeURIComponent(st.status)}&q=${encodeURIComponent(st.q)}`;
    csv.href = `/api/runs/${run.id}/rows/csv?${qs}&download=1`;
    let r; try { r = await api('GET', `/api/runs/${run.id}/rows?${qs}&offset=${st.offset}&limit=${st.limit}`); } catch (e) { return fail(e); }
    wrap.innerHTML = '';
    const t = h('table', { class: 'results rowcmp' }, h('thead', {}, h('tr', {}, h('th', { text: kl }), h('th', { text: large ? leftName + vl : 'Left', title: 'Left: ' + leftName + vl }), h('th', { text: large ? rightName + vl : 'Right', title: 'Right: ' + rightName + vl }), h('th', { text: large ? 'Difference' : 'Diff' }), h('th', { text: 'Result' }), h('th', { text: 'Reason' }))));
    const tb = h('tbody'); t.append(tb);
    for (const x of r.rows) tb.append(h('tr', { class: 'st-' + x.status },
      h('td', { class: 'key', text: x.row_key }), h('td', { class: 'num', text: x.left_value == null ? '—' : fmtNum(x.left_value) }), h('td', { class: 'num', text: x.right_value == null ? '—' : fmtNum(x.right_value) }),
      h('td', { class: 'num', text: x.diff == null ? '' : fmtNum(x.diff) }), h('td', { class: x.status === 'match' ? 'ok' : 'bad', text: STL[x.status] || x.status }), h('td', { class: 'reason', text: x.reason || '' })));
    if (!r.rows.length) tb.append(h('tr', {}, h('td', { colspan: 6, class: 'muted', text: st.status === 'all' && !st.q ? 'No rows.' : 'No rows match this filter.' })));
    wrap.append(t);
    info.textContent = r.total ? `${fmtNum(r.offset + 1)}–${fmtNum(Math.min(r.offset + r.limit, r.total))} of ${fmtNum(r.total)}` : '0 rows';
    prev.disabled = r.offset <= 0; next.disabled = r.offset + r.limit >= r.total;
  }
  load();
}
function openRunModal(runId, n) {
  const body = h('div', { class: 'run-detail large' });
  openModal((n.title || T(n.type).label) + ' · run details', body, [h('button', { text: 'Close', onclick: () => closeModal(null) })], true);
  renderRunDetail(body, runId, n, true);
}
/* ---------- links on any node ---------- */
const LINK_ICON = { code: '⌨', input_file: '⇥', reference_file: '◎', validation_file: '✓', output_file: '⇤', doc: '📄', other: '🔗' };
function linkChip(l) {
  const text = (LINK_ICON[l.kind] || '🔗') + ' ' + (l.label || l.url || l.repo_path || l.repo) + (l.period ? ' · ' + l.period : '');
  const tip = [l.kind_label || l.kind, l.url, l.repo && (l.repo + (l.repo_path ? ' : ' + l.repo_path : '') + (l.commit_sha ? ' @ ' + l.commit_sha : ''))].filter(Boolean).join('\n');
  return l.href ? h('a', { class: 'chip link k-' + l.kind, href: l.href, target: '_blank', rel: 'noopener', text: text, title: tip })
    : h('span', { class: 'chip link k-' + l.kind, text: text, title: tip + '\n(click to copy the path)', onclick: () => { navigator.clipboard && navigator.clipboard.writeText(l.url || l.repo_path || ''); toast('Path copied'); } });
}
function renderLinksSection(P, n) {
  P.append(h('div', { class: 'section-title', text: 'Links: code, files and documents' }));
  const ls = S.links.get(n.id) || [];
  const ul = h('ul', { class: 'conn-list links' });
  if (!ls.length) ul.append(h('li', { class: 'muted', text: 'No links yet. Add the script as a code link (process_ / check_ / report_ / verify_ file), plus input / reference / validation / output files or documents.' }));
  for (const l of ls) {
    const where = l.kind === 'code' && l.repo ? `${l.repo}${l.repo_path ? ' : ' + l.repo_path : ''}${l.commit_sha ? ' @ ' + l.commit_sha.slice(0, 10) : ''}` : (l.url || '');
    ul.append(h('li', {}, h('span', { class: 'pill lk-' + l.kind, text: l.kind_label || l.kind }),
      h('div', { class: 'lk-body' }, l.href ? h('a', { href: l.href, target: '_blank', rel: 'noopener', text: l.label || where }) : h('b', { text: l.label || where }),
        h('div', { class: 'muted small mono', text: where + (l.period ? '  ·  ' + l.period : '') }),
        l.naming_warning ? h('div', { class: 'warn small naming-warn', title: 'Naming convention: process_ (steps), check_ (checks), report_ (outputs, deliveries), verify_ (verifications). This is a warning only.', text: '⚠ ' + l.naming_warning }) : null),
      h('button', { class: 'x', text: '✎', title: 'Edit link', onclick: () => linkDialog(n, l) }),
      h('button', { class: 'x', text: '✕', title: 'Remove link', onclick: async () => { try { await api('DELETE', '/api/links/' + l.id); S.links.set(n.id, ls.filter(x => x.id !== l.id)); refreshNode(n.id); renderPanel(); } catch (e) { fail(e); } } })));
  }
  P.append(ul, h('div', { class: 'row' }, h('button', { text: '＋ Add link…', onclick: () => linkDialog(n, null) })));
}
async function linkDialog(n, l) {
  const kinds = S.schema.link_kinds.map(k => ({ value: k, label: S.schema.link_kind_labels[k] || k }));
  const v = await formModal(l ? 'Edit link' : 'Add a link to "' + (n.title || T(n.type).label) + '"', [
    { key: 'kind', label: 'Kind', type: 'select', options: kinds, value: l ? l.kind : (n.type === 'process' ? 'code' : n.type === 'input' ? 'input_file' : n.type === 'output' ? 'output_file' : n.type === 'verification' ? 'validation_file' : 'doc') },
    { key: 'label', label: 'Label', value: l ? l.label : '', placeholder: 'e.g. Extract query, Claims extract (Oct)' },
    { key: 'url', label: 'URL or file path', value: l ? l.url || '' : '', placeholder: 'https://… or Automated Processes/<process>/<YYYYMM>/input/file.xlsx' },
    { key: 'period', label: 'Period (YYYYMM, optional)', value: l ? l.period || '' : '' },
    { key: 'repo', label: 'Code: GitHub repo (owner/name)', value: l ? l.repo || '' : '' },
    { key: 'repo_path', label: 'Code: path in the repo', value: l ? l.repo_path || '' : '', placeholder: 'e.g. sql/claims_paid.sql' },
    { key: 'commit_sha', label: 'Code: commit (optional)', value: l ? l.commit_sha || '' : '' },
    { key: 'notes', label: 'Notes', value: l ? l.notes || '' : '' },
  ], l ? 'Save' : 'Add link');
  if (!v) return;
  try {
    const r = l ? await api('PATCH', '/api/links/' + l.id, v) : await api('POST', `/api/nodes/${n.id}/links`, v);
    const ls = (S.links.get(n.id) || []).filter(x => x.id !== r.id); ls.push(r); S.links.set(n.id, ls);
    refreshNode(n.id); renderPanel(); toast(l ? 'Link saved' : 'Link added');
  } catch (e) { fail(e); }
}
async function signoffDialog(n) {
  const people = Array.from(S.nodes.values()).filter(x => x.type === 'human_validation');
  const v = await formModal('Sign off "' + (n.title || 'verification') + '"', [
    { key: 'signed_off_by', label: 'Signed off by', placeholder: 'Name' },
    { key: 'signed_off_by_node_id', label: 'Link to a human validation node (optional)', type: 'select', options: [{ value: '', label: '—' }].concat(people.map(p => ({ value: p.id, label: p.title || '(untitled)' }))) },
    { key: 'note', label: 'Note (optional)', type: 'textarea' },
  ], 'Sign off');
  if (!v) return; if (!v.signed_off_by.trim() && v.signed_off_by_node_id) v.signed_off_by = (S.nodes.get(v.signed_off_by_node_id) || {}).title || '';
  if (!v.signed_off_by.trim()) return toast('Who signed it off?', true);
  try {
    const r = await api('POST', `/api/nodes/${n.id}/signoff`, { signed_off_by: v.signed_off_by.trim(), signed_off_by_node_id: v.signed_off_by_node_id || null, note: v.note });
    await reloadProject(n.id); toast('Signed off' + (r.source ? `; "${r.source.name}" is now a DB connection` : '') + '. Archive it to hide it from the graph.');
  } catch (e) { fail(e); }
}
async function lifecycle(n, action) {
  try { await api('POST', `/api/nodes/${n.id}/${action}`, {}); await reloadProject(action === 'archive' ? null : n.id); toast(action === 'archive' ? 'Archived: hidden from the graph, results kept on the archive card' : 'Reopened'); } catch (e) { fail(e); }
}

/* ---------- delivery ---------- */
function deliveriesOf(outId) { return Array.from(S.edges.values()).filter(e => e.source_id === outId).map(e => S.nodes.get(e.target_id)).filter(d => d && d.type === 'delivery'); }
function renderOutputDeliverySection(P, n) {
  P.append(h('div', { class: 'section-title', text: 'Delivery (who receives it)' }));
  const ds = deliveriesOf(n.id);
  if (!ds.length) P.append(h('div', { class: 'status-line s-fail', text: 'No delivery yet: who needs to be informed when this output is run?' }));
  const ul = h('ul', { class: 'conn-list' });
  for (const d of ds) { const rs = S.recipients.get(d.id) || []; ul.append(h('li', {}, h('span', { class: 'pill t-delivery', text: 'Delivery' }), h('a', { text: d.title || '(untitled)', onclick: () => gotoNode(d.id) }), h('span', { class: 'muted', text: rs.length ? rs.map(r => r.recipient).join(', ') : 'no recipients' }))); }
  if (ds.length) P.append(ul);
  P.append(h('div', { class: 'row' }, h('button', { class: ds.length ? '' : 'primary', text: 'Add delivery…', onclick: () => addDeliveryDialog(n) })));
}
function parseRecipients(text) {
  return (text || '').split(/\n/).map(l => l.trim()).filter(Boolean).map(l => {
    const m = l.match(/^(.*?)\s*[<(,]\s*([^>),]+)[>)]?\s*$/); return m ? { recipient: m[1].trim() || m[2].trim(), address: m[2].trim() } : { recipient: l };
  });
}
async function addDeliveryDialog(out) {
  const v = await formModal('Add a delivery for "' + (out.title || 'output') + '"', [
    { key: 'title', label: 'Delivery name', value: 'Send ' + (out.title || 'output') },
    { key: 'payload', label: 'What is delivered', value: out.title || '' },
    { key: 'channel', label: 'Channel', type: 'select', options: S.schema.delivery_channels.map(c => ({ value: c, label: c.replace('_', ' ') })) },
    { key: 'trigger', label: 'Trigger', type: 'select', options: S.schema.triggers.map(c => ({ value: c, label: { on_run: 'every time it runs', on_signoff: 'after sign-off', schedule: 'on a schedule' }[c] || c })) },
    { key: 'recipients', label: 'Recipients, one per line (e.g. Finance team <finance@client.co.nz>)', type: 'textarea' },
  ], 'Add delivery');
  if (!v) return;
  try {
    const d = await api('POST', `/api/nodes/${out.id}/delivery`, { title: v.title, payload: v.payload, channel: v.channel, trigger: v.trigger, recipients: parseRecipients(v.recipients).map(r => Object.assign(r, { channel: v.channel })) });
    await reloadProject(d.id); toast('Delivery added');
  } catch (e) { fail(e); }
}
function renderRecipientsSection(P, n) {
  P.append(h('div', { class: 'section-title', text: 'Recipients' }));
  const rs = S.recipients.get(n.id) || [];
  const ul = h('ul', { class: 'conn-list' });
  if (!rs.length) ul.append(h('li', { class: 'muted', text: 'No recipients yet' }));
  for (const r of rs) ul.append(h('li', {}, h('b', { text: r.recipient }), h('span', { class: 'muted', text: `${r.recipient_kind} · ${r.channel}${r.address ? ' · ' + r.address : ''}` }),
    h('button', { class: 'x', title: 'Remove recipient', text: '✕', onclick: async () => { try { await api('DELETE', '/api/recipients/' + r.id); S.recipients.set(n.id, rs.filter(x => x.id !== r.id)); refreshNode(n.id); renderPanel(); } catch (e) { fail(e); } } })));
  P.append(ul);
  const who = h('input', { type: 'text', placeholder: 'Person, team or list' }), addr = h('input', { type: 'text', placeholder: 'email / folder / channel' });
  const kind = h('select'); S.schema.recipient_kinds.forEach(k => kind.append(h('option', { value: k, text: k })));
  const ch = h('select'); S.schema.delivery_channels.forEach(k => ch.append(h('option', { value: k, text: k.replace('_', ' ') }))); ch.value = (n.data || {}).channel || 'email';
  P.append(h('div', { class: 'runform' }, who, kind, ch, addr, h('button', { text: 'Add recipient', onclick: async () => {
    if (!who.value.trim()) return toast('Recipient name is required', true);
    try { const r = await api('POST', `/api/nodes/${n.id}/recipients`, { recipient: who.value, recipient_kind: kind.value, channel: ch.value, address: addr.value }); S.recipients.set(n.id, rs.concat([r])); refreshNode(n.id); renderPanel(); } catch (e) { fail(e); }
  } })));
}

/* ---------- project panel: phase & migration summary ---------- */
function renderProjectPrivacy(P, p) {
  const box = h('details', { class: 'privacy' }); box.open = false;
  box.append(h('summary', { text: 'Row-result privacy' }));
  const body = h('div', { class: 'privacy-body muted', text: 'Loading…' }); box.append(body); P.append(box);
  const draw = s => {
    body.className = 'privacy-body'; body.innerHTML = '';
    body.append(h('div', { class: 'hint', text: `Applied on the server before row results are stored, for every caller (the app, the API and MCP). At most ${fmtNum(s.max_run_rows)} rows are stored per run (${s.max_run_rows_source}); extra rows are dropped, failures first, and the counts stay complete.` }));
    const cur = s.settings, boxes = {};
    const row = (key, label, on) => { const c = h('input', { type: 'checkbox' }); c.checked = on; boxes[key] = c; return h('label', { class: 'chk' }, c, ' ' + label); };
    body.append(row('left', 'Mask left values', cur.mask_fields.includes('left')), row('right', 'Mask right values', cur.mask_fields.includes('right')),
      row('diff', 'Mask differences', cur.mask_fields.includes('diff')), row('reason', 'Mask failure reasons', cur.mask_fields.includes('reason')),
      row('keys', 'Mask row keys (stored as row-1, row-2…)', cur.mask_keys));
    const ex = h('input', { type: 'checkbox' }); ex.checked = true;
    body.append(h('label', { class: 'chk' }, ex, ' Also mask rows already stored for this process'));
    if (s.runs_with_unmasked_rows) body.append(h('div', { class: 'warn small', text: `${s.runs_with_unmasked_rows} run(s) have stored rows that are not masked to the current setting.` }));
    body.append(h('div', { class: 'row' }, h('button', { class: 'primary', text: 'Save privacy settings', onclick: async () => {
      const fields = ['left', 'right', 'diff', 'reason'].filter(k => boxes[k].checked);
      try { const r = await api('PATCH', `/api/projects/${p.id}/settings`, { mask_fields: fields, mask_keys: boxes.keys.checked, apply_to_existing: ex.checked }); p.settings = r.settings; draw(r); toast(r.existing_runs_masked ? `Saved; ${r.existing_runs_masked} existing run(s) masked` : 'Saved'); } catch (e) { fail(e); }
    } })));
    body.append(h('div', { class: 'muted small', text: 'Turning masking off does not restore values that were already masked. Agents (MCP) can add masking but cannot remove it.' }));
  };
  api('GET', `/api/projects/${p.id}/settings`).then(draw).catch(() => { body.textContent = ''; });
}
function renderProjectMigration(P, p) {
  const ph = h('select'); S.schema.phases.forEach(x => ph.append(h('option', { value: x, text: PH_LABEL[x] }))); ph.value = p.phase || 'discovery';
  ph.addEventListener('change', () => setProjectPhase(ph.value));
  P.append(panelField('Process phase', ph));
  const box = h('div', { class: 'migmini muted', text: 'Loading data-source status…' }); P.append(box);
  api('GET', `/api/projects/${p.id}/migration`).then(m => {
    const s = m.summary; box.className = 'migmini'; box.innerHTML = '';
    box.append(h('div', {}, h('b', { text: `${s.off_excel} of ${s.sources}` }), ' data sources off Excel'),
      segBar(s), h('div', { class: 'muted small', text: `${num(s.hours_left)} h/month still manual · ${num(s.hours_saved)} h/month saved` }),
      h('div', { class: 'migmat' }, h('div', {}, h('b', { text: (s.maturity.progress_pct || 0) + '%' }), ' to database · ', ragCounts(s.maturity)), ragBar(s.maturity)),
      ...(s.outputs_missing_delivery ? [h('div', { class: 'warn small', text: `${s.outputs_missing_delivery} output(s) have no delivery` })] : []),
      h('div', { class: 'row' }, h('button', { class: 'primary', text: 'Open sources view', onclick: openPane }), s.review_pending ? h('button', { text: `Review agent changes (${s.review_pending})`, onclick: reviewDialog }) : ''));
  }).catch(() => { box.textContent = ''; });
}
const num = v => (Math.round((v || 0) * 10) / 10).toString();
function segBar(s) {
  const tot = s.sources || 1, bar = h('div', { class: 'segbar', title: `${s.manual_excel} Excel · ${s.pending} moving · ${s.db_connection} DB · ${s.eliminated} eliminated` });
  [['db_connection', s.db_connection], ['eliminated', s.eliminated], ['pending', s.pending], ['manual_excel', s.manual_excel]].forEach(([k, v]) => { if (v) bar.append(h('span', { class: 'k-' + k, style: `width:${100 * v / tot}%` })); });
  return bar;
}

/* ---------- data-source migration view (bottom pane) ---------- */
function openPane() { hideOverview(true); S.pane.open = true; $('#sourcesPane').hidden = false; $('#btnSources').classList.add('on'); loadPane(); requestEdges(); }
function closePane() { S.pane.open = false; $('#sourcesPane').hidden = true; $('#btnSources').classList.remove('on'); setHighlight(null); }
function togglePane() { if (S.pane.open) closePane(); else openPane(); }
async function loadPane() {
  if (!S.project) return;
  try { S.pane.data = await api('GET', S.pane.scope === 'all' ? '/api/migration' : `/api/projects/${S.project.id}/migration`); renderPane(); } catch (e) { fail(e); }
}
const PANE_COLS = [
  ['priority', 'Priority', r => r.priority == null ? -1 : r.priority], ['name', 'Source', r => (r.name || '').toLowerCase()],
  ['kind', 'Status', r => S.schema.source_kinds.indexOf(r.source_kind)], ['stage', 'Stage', r => r.maturity_active ? MAT_STAGES.indexOf(r.maturity) : 9], ['provided_by', 'Provided by', r => (r.provided_by || '~').toLowerCase()],
  ['upstream_system', 'Comes from', r => ((r.systems || []).join(',') || r.upstream_system || '~').toLowerCase()], ['file', 'File', r => (r.file_name || r.file_location || '~').toLowerCase()],
  ['frequency', 'Freq', r => r.frequency || '~'], ['hrs', 'Hrs/mo', r => r.manual_hours_month || 0],
  ['down', 'Downstream', r => r.downstream_nodes * 10 + r.downstream_outputs], ['verify', 'Input verify', r => r.verification ? r.verification.label : '~'],
  ['target', 'DB target', r => (r.db_target || '~').toLowerCase()],
];
function renderPane() {
  const el = $('#sourcesPane'), m = S.pane.data; el.innerHTML = ''; if (!m) return;
  const s = m.summary;
  const scope = h('div', { class: 'seg-toggle' }, ...[['project', 'This process'], ['all', 'All processes']].map(([v, l]) => h('button', { class: S.pane.scope === v ? 'on' : '', text: l, onclick: () => { S.pane.scope = v; loadPane(); } })));
  const filters = h('div', { class: 'chips' }, ...[['all', 'All'], ['open', 'Still on Excel'], ['pending', 'Moving to DB'], ['db_connection', 'DB connection'], ['eliminated', 'Eliminated']].map(([v, l]) => h('button', { class: 'chip' + (S.pane.filter === v ? ' on' : ''), text: l, onclick: () => { S.pane.filter = v; renderPane(); } })));
  const q = h('input', { type: 'search', placeholder: 'Filter sources…', value: S.pane.q });
  q.addEventListener('input', () => { S.pane.q = q.value; clearTimeout(q._t); q._t = setTimeout(() => { renderPane(); const nq = $('#sourcesPane input[type=search]'); nq.focus(); nq.setSelectionRange(nq.value.length, nq.value.length); }, 200); });
  const stageChips = h('div', { class: 'chips' }, ...[['all', 'Any stage'], ['red', 'Red'], ['amber', 'Amber'], ['green', 'Green']].map(([v, l]) => h('button', { class: 'chip rag-chip' + (v !== 'all' ? ' r-' + v : '') + (S.pane.stage === v ? ' on' : ''), title: v === 'all' ? '' : MAT_HELP[v], text: l, onclick: () => { S.pane.stage = v; renderPane(); } })));
  el.append(h('div', { class: 'pane-head' }, h('b', { text: 'Data-source migration' }), scope, filters, stageChips, q, h('button', { class: 'close', text: '✕', title: 'Close', onclick: closePane })));
  const miss = m.outputs_missing_delivery;
  el.append(h('div', { class: 'pane-summary' },
    h('div', { class: 'big' }, h('b', { text: `${s.off_excel} of ${s.sources}` }), ' sources off Excel'), segBar(s),
    ragProgress(s.maturity),
    h('div', { class: 'legend-k' }, ...[['manual_excel', 'Excel', s.manual_excel], ['pending', 'Moving', s.pending], ['db_connection', 'DB', s.db_connection], ['eliminated', 'Eliminated', s.eliminated]].map(([k, l, v]) => h('span', {}, h('i', { class: 'k-' + k }), `${l} ${v}`))),
    h('div', {}, h('b', { text: num(s.hours_left) }), ' h/mo still manual · ', h('b', { text: num(s.hours_saved) }), ' h/mo saved'),
    h('div', {}, 'Verifications: ', `${s.verifications.active || 0} running · ${s.verifications.signed_off || 0} signed off · ${s.verifications.archived || 0} archived`),
    S.pane.scope === 'all' && s.maturity.by_process.length > 1 ? h('details', { class: 'mat-byproc' }, h('summary', { text: 'Maturity by process' }), ...s.maturity.by_process.map(p => h('div', { class: 'mat-row' }, h('span', { class: 'nm', text: p.process }), ragBar(p, true), h('span', { class: 'muted small', text: p.progress_pct + '%' })))) : null,
    miss.length ? h('div', { class: 'warn' }, `${miss.length} output(s) without delivery: `, ...miss.map(o => h('a', { class: 'chip warn', text: o.title || '(untitled)', title: o.project_name, onclick: () => openAt(o.project_id, o.id) }))) : h('div', { class: 'ok', text: 'Every output has a delivery' })));
  let rows = m.sources.slice();
  const f = S.pane.filter;
  if (f === 'open') rows = rows.filter(r => r.still_on_excel); else if (f !== 'all') rows = rows.filter(r => r.source_kind === f);
  if (S.pane.stage !== 'all') rows = rows.filter(r => r.maturity_active && r.maturity === S.pane.stage);
  if (S.pane.q) { const t = S.pane.q.toLowerCase(); rows = rows.filter(r => [r.name, r.provided_by, r.upstream_system, r.file_name, r.db_target, r.project_name].some(x => (x || '').toLowerCase().includes(t))); }
  const col = PANE_COLS.find(c => c[0] === S.pane.sort) || PANE_COLS[0];
  rows.sort((a, b) => { const x = col[2](a), y = col[2](b); return (x < y ? -1 : x > y ? 1 : 0) * S.pane.dir; });
  const tbl = h('table', { class: 'results srctable' });
  tbl.append(h('thead', {}, h('tr', {}, ...PANE_COLS.map(c => h('th', { class: 'sortable' + (S.pane.sort === c[0] ? ' sorted' : ''), text: c[1] + (S.pane.sort === c[0] ? (S.pane.dir < 0 ? ' ▾' : ' ▴') : ''), onclick: () => { if (S.pane.sort === c[0]) S.pane.dir *= -1; else { S.pane.sort = c[0]; S.pane.dir = ['priority', 'hrs', 'down'].includes(c[0]) ? -1 : 1; } renderPane(); } })), h('th', { text: '' }))));
  const tb = h('tbody'); tbl.append(tb);
  for (const r of rows) {
    const sel = S.pane.sel === r.id;
    const pr = r.priority == null ? h('span', { class: 'muted', text: '—' }) : h('div', { class: 'prio' }, h('b', { text: r.priority }), h('span', { class: 'muted', text: ' #' + r.rank }), h('div', { class: 'pbar' }, h('span', { style: `width:${r.priority}%` })));
    const acts = h('td', { class: 'acts' });
    if (r.still_on_excel && !r.db_node_id && r.excel_node_id) acts.append(h('button', { text: 'Replace…', onclick: ev => { ev.stopPropagation(); openAt(r.project_id, null).then(() => replaceDialog(S.sources.get(r.id) || r)); } }));
    if (r.still_on_excel) acts.append(h('button', { text: 'Eliminate…', onclick: ev => { ev.stopPropagation(); openAt(r.project_id, null).then(() => eliminateDialog(S.sources.get(r.id) || r)); } }));
    const v = r.verification;
    tb.append(h('tr', { class: 'clickable k-' + r.source_kind + (sel ? ' sel' : ''), title: 'Click to highlight everything downstream of this source', onclick: () => pickSource(r) },
      h('td', {}, pr), h('td', {}, h('b', { text: r.name || '(unnamed)' }), S.pane.scope === 'all' ? h('div', { class: 'muted small', text: r.project_name }) : null),
      h('td', {}, h('span', { class: 'kpill k-' + r.source_kind, text: r.kind_label })),
      h('td', { class: 'stagecell' }, r.maturity_active ? h('a', { class: 'ragA', title: 'Change stage: ' + (r.maturity_location || matLabel(r.maturity)), onclick: ev => { ev.stopPropagation(); maturityDialog(r); } }, ragPill(r.maturity), r.maturity_incomplete ? h('span', { class: 'warn small', title: 'No location recorded', text: ' !' }) : null) : h('span', { class: 'muted', text: 'n/a' }), r.maturity_location ? h('div', { class: 'muted small mat-loc', text: r.maturity_location, title: r.maturity_location }) : null),
      h('td', { text: r.provided_by || '' }), h('td', {}, ...((r.system_chips || []).map(x => sysChip(x))), (r.system_chips || []).length ? null : (r.upstream_system || ''), r.extract_method_label ? h('div', { class: 'muted small', text: r.extract_method_label }) : null),
      h('td', { class: 'small', text: [r.file_name, r.file_location].filter(Boolean).join(' · ') }), h('td', { text: (r.frequency || '').replace('_', ' ') }),
      h('td', { text: r.still_on_excel ? num(r.manual_hours_month) : (r.hours_saved_month ? '−' + num(r.hours_saved_month) + ' saved' : '0') }),
      h('td', { text: `${r.downstream_nodes} nodes · ${r.downstream_outputs} out`, title: r.downstream_output_titles.join(', ') }),
      h('td', {}, v ? h('span', { class: 'vpill s-' + v.status + (v.progress.failing_periods.length ? ' s-fail' : ''), text: v.label }) : h('span', { class: 'muted', text: r.source_kind === 'eliminated' ? 'n/a' : (r.db_node_id ? 'none yet' : '—') })),
      h('td', { class: 'small', text: (r.db_target || '') + (r.db_target && r.db_target_confirmed ? ' ✓' : '') }), acts));
  }
  if (!rows.length) tb.append(h('tr', {}, h('td', { colspan: PANE_COLS.length + 1, class: 'muted', text: 'No sources match.' })));
  el.append(h('div', { class: 'pane-table' }, tbl));
}
async function openAt(pid, nodeId) {
  if (!S.project || S.project.id !== pid) await openProject(pid, nodeId || undefined);
  else if (nodeId) gotoNode(nodeId);
}
async function pickSource(r) {
  if (S.pane.sel === r.id) { S.pane.sel = null; setHighlight(null); renderPane(); return; }
  if (!S.project || S.project.id !== r.project_id) await openProject(r.project_id);
  S.pane.sel = r.id;
  const ids = new Set(r.downstream_node_ids); r.node_ids.forEach(i => ids.add(i));
  setHighlight(ids); renderPane();
  const start = [r.db_node_id, r.excel_node_id].concat(r.node_ids).find(i => i && S.nodes.has(i) && isVisible(S.nodes.get(i)));
  if (start) centerOn(start);
}
function setHighlight(ids) { S.hl = ids; for (const n of S.nodes.values()) refreshNode(n.id); renderEdges(); }

/* ---------- agent changes to review ---------- */
function eventText(ev) {
  const d = ev.detail && typeof ev.detail === 'object' ? ev.detail : {};
  const bits = [];
  for (const k of ['title', 'name', 'type', 'from', 'to', 'period', 'matched', 'signed_off_by', 'recipient', 'output', 'db_target', 'note', 'location', 'fields']) if (d[k] !== undefined && d[k] !== null && d[k] !== '') bits.push(k === 'matched' ? (d[k] ? 'matched' : 'NOT matched') : (Array.isArray(d[k]) ? d[k].join(', ') : String(d[k])));
  if (d.changed) bits.push(Object.keys(d.changed).join(', '));
  return bits.join(' · ');
}
async function reviewDialog() {
  if (!S.project) return;
  const body = h('div', {}), list = h('div', { class: 'muted', text: 'Loading…' });
  let mode = 'proposed';
  const load = async () => {
    try {
      const evs = await api('GET', `/api/projects/${S.project.id}/events?review=${mode}&limit=300`);
      const tbl = h('table', { class: 'results' }, h('thead', {}, h('tr', {}, ['When', 'Who', 'Change', 'Details', 'Node', ''].map(c => h('th', { text: c })))));
      const tb = h('tbody'); tbl.append(tb);
      for (const ev of evs) tb.append(h('tr', {}, h('td', { class: 'small', text: (ev.at || '').slice(0, 16).replace('T', ' ') }), h('td', { text: ev.actor || '' }), h('td', { text: ev.event.replace(/_/g, ' ') }),
        h('td', { class: 'small', text: eventText(ev) }), h('td', {}, ev.node_id && S.nodes.has(ev.node_id) ? h('a', { text: ev.node_title || '(untitled)', onclick: () => { closeModal(null); gotoNode(ev.node_id); } }) : h('span', { class: 'muted', text: ev.node_title || '' })),
        h('td', {}, ev.review_state === 'proposed' ? h('button', { text: 'Approve', onclick: async () => { try { await api('POST', `/api/events/${ev.id}/approve`, {}); load(); refreshReviewBadge(); } catch (e) { fail(e); } } }) : h('span', { class: 'muted small', text: ev.review_state ? 'approved by ' + (ev.reviewed_by || '?') : '' }))));
      list.innerHTML = ''; list.className = '';
      list.append(h('p', { class: 'muted', text: evs.length ? `${evs.length} change(s).` : (mode === 'proposed' ? 'Nothing waiting for review.' : 'No changes logged yet.') }), evs.length ? tbl : '');
    } catch (e) { fail(e); }
  };
  body.append(h('p', { class: 'muted', text: 'Changes made through the API with an X-FlowKB-Actor header (agents) wait here until you approve them. Your own edits in the app are logged but need no approval.' }),
    h('div', { class: 'row', style: 'margin-bottom:8px' },
      h('button', { text: 'Waiting for review', onclick: () => { mode = 'proposed'; load(); } }), h('button', { text: 'Full history', onclick: () => { mode = 'all'; load(); } }),
      h('button', { class: 'primary', text: 'Approve all', onclick: async () => { try { const r = await api('POST', `/api/projects/${S.project.id}/events/approve-all`, {}); toast(`Approved ${r.approved}`); load(); refreshReviewBadge(); } catch (e) { fail(e); } } })), list);
  openModal('Agent changes to review', body, [], true);
  load();
}

/* =====================================================================================================
   Cross-process views: overview map, data-input ranking, reusable mappings
   ===================================================================================================== */
const FORM_CLS = { excel: 'k-manual_excel', db: 'k-db_connection', moving: 'k-pending', mixed: 'k-pending', eliminated: 'k-eliminated' };
const chip = (text, attrs) => h('span', Object.assign({ class: 'chip2', text }, attrs || {}));
async function goTo(pid, nodeId) { closeModal(null); hideOverview(true); await openAt(pid, nodeId || null); }

/* ---------- process overview: each process is one collapsed node, shared inputs connect to several ---------- */
function hideOverview(quiet) {
  S.overview.open = false; const o = $('#overview'); if (o) o.hidden = true;
  $('#btnOverview').classList.remove('on');
  hideChain(true);
  $('#canvas').style.display = '';
  if (!quiet) { requestEdges(); }
}
async function toggleOverview() {
  if (S.overview.open) return hideOverview();
  hideChain(true);
  S.overview.open = true; closePane(); $('#canvas').style.display = 'none'; $('#overview').hidden = false; $('#btnOverview').classList.add('on');
  await loadOverview();
}
async function loadOverview() {
  try { S.overview.data = await api('GET', '/api/overview' + (S.overview.elim ? '?include_eliminated=1' : '')); renderOverview(); } catch (e) { fail(e); }
}
function renderOverview() {
  const el = $('#overview'), d = S.overview.data; el.innerHTML = ''; if (!d) return;
  let srcs = d.sources.slice(); if (S.overview.shared) srcs = srcs.filter(x => x.shared);
  const keep = new Set(srcs.map(x => x.id));
  const links = d.links.filter(l => keep.has(l.group_id));
  const procs = d.processes.slice();
  const pIdx = new Map(), sIdx = new Map();
  // order: shared first (by score), then reduce crossings with two barycentre sweeps
  srcs.sort((a, b) => (b.shared - a.shared) || (b.score - a.score) || a.name.localeCompare(b.name));
  srcs.forEach((x, i) => sIdx.set(x.id, i)); procs.forEach((x, i) => pIdx.set(x.id, i));
  const bary = (items, idx, other, key, okey) => { items.sort((a, b) => { const f = it => { const ls = links.filter(l => l[key] === it.id); return ls.length ? ls.reduce((t, l) => t + (other.get(l[okey]) || 0), 0) / ls.length : 1e6; }; return f(a) - f(b); }); items.forEach((x, i) => idx.set(x.id, i)); };
  for (let k = 0; k < 2; k++) { bary(procs, pIdx, sIdx, 'process_id', 'group_id'); bary(srcs, sIdx, pIdx, 'group_id', 'process_id'); }
  // upstream systems: leftmost columns (one per feed depth), then the inputs, then the processes
  const sysAll = d.systems || [], showSys = S.overview.sys && sysAll.length > 0, syss = showSys ? sysAll : [];
  const maxD = syss.reduce((m, x) => Math.max(m, x.depth), 0), YW = 150, YH = 44, YG = 12, YCOL = 190;
  const SW = 260, SH = showSys ? 70 : 58, SG = 14, PW = 300, PH_ = 134, PG = 22, X1 = showSys ? 28 + (maxD + 1) * YCOL : 28, X2 = X1 + 442, TOP = 64;
  const totalS = srcs.length * (SH + SG), totalP = procs.length * (PH_ + PG);
  let H = Math.max(totalS, totalP) + TOP + 30;
  const offS = (Math.max(totalS, totalP) - totalS) / 2, offP = (Math.max(totalS, totalP) - totalP) / 2;
  const sy = id => TOP + offS + sIdx.get(id) * (SH + SG), py = id => TOP + offP + pIdx.get(id) * (PH_ + PG);
  const sysById = new Map(syss.map(x => [x.id, x])), sysUp = new Map(syss.map(x => [x.id, []]));
  (d.system_edges || []).forEach(e => { if (sysUp.has(e.to_id) && sysById.has(e.from_id)) sysUp.get(e.to_id).push(e.from_id); });
  const sysAnc = ids => { const seen = new Set(), st = ids.slice(); while (st.length) { const i = st.pop(); if (seen.has(i) || !sysById.has(i)) continue; seen.add(i); (sysUp.get(i) || []).forEach(j => st.push(j)); } return seen; };
  const sysReach = new Map(syss.map(x => [x.id, new Set()]));          // system id -> input group ids it reaches (directly or through a chain)
  srcs.forEach(x => sysAnc(x.system_ids || []).forEach(i => sysReach.get(i).add(x.id)));
  const sysPos = new Map(), colNext = new Map();
  if (showSys) {
    const want = x => { const ys = Array.from(sysReach.get(x.id)).filter(g => sIdx.has(g)).map(g => sy(g) + SH / 2); return ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length - YH / 2 : 1e6; };
    for (let c = 0; c <= maxD; c++) {
      let y = TOP;
      syss.filter(x => x.depth === c).sort((a, b) => want(a) - want(b) || a.name.localeCompare(b.name)).forEach(x => { const w = want(x); y = Math.max(w > 1e5 ? y : w, y); sysPos.set(x.id, { x: 28 + c * YCOL, y }); y += YH + YG; });
      colNext.set(c, y);
    }
    H = Math.max(H, ...Array.from(colNext.values()).map(v => v + 30));
  }
  const head = h('div', { class: 'ov-head' },
    h('b', { text: `All processes${d.summary.site_client ? ' · ' + d.summary.site_client : ''}` }),
    h('span', { class: 'muted', text: `${d.summary.processes} process(es) · ${d.summary.sources} data inputs · ${d.summary.shared_sources} shared by more than one process` }),
    d.summary.maturity && d.summary.maturity.total ? h('span', { class: 'ov-mat', title: 'Maturity of the inputs (every process): red = sheet in the reference Excel, amber = file on SharePoint, green = database table' }, ragBar(d.summary.maturity, true), ragCounts(d.summary.maturity), ' ' + d.summary.maturity.progress_pct + '% to database') : null,
    h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.overview.shared, onchange: e => { S.overview.shared = e.target.checked; renderOverview(); } }), ' Shared inputs only'),
    h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.overview.elim, onchange: e => { S.overview.elim = e.target.checked; loadOverview(); } }), ' Include eliminated'),
    sysAll.length ? h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.overview.sys, onchange: e => { S.overview.sys = e.target.checked; renderOverview(); } }), ' Show source systems') : null,
    sysAll.length ? h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.overview.colour, onchange: e => { S.overview.colour = e.target.checked; renderOverview(); } }), ' Colour inputs by system') : null,
    h('button', { text: 'Ranked list of inputs', onclick: () => { IN.tab = 'list'; inputsDialog(); } }),
    h('button', { text: 'By system…', title: 'How many input sheets come from each system, manual versus automated', onclick: () => { IN.tab = 'system'; inputsDialog(); } }),
    h('button', { text: 'Process chain ▸', title: 'Which process feeds which: every process collapsed, expand any of them', onclick: () => toggleChain().catch(fail) }),
    h('button', { class: 'primary', text: S.project ? 'Back to “' + S.project.name + '”' : 'Back to flow', onclick: () => hideOverview() }));
  const stage = h('div', { class: 'ov-stage', style: `height:${H}px;min-width:${X2 + PW + 40}px` });
  const sv = svg('svg', { class: 'ov-edges', width: X2 + PW + 40, height: H });
  if (showSys) for (let c = 0; c <= maxD; c++) stage.append(h('div', { class: 'ov-col-title', style: `left:${28 + c * YCOL}px;top:30px`, text: c === 0 ? 'SOURCE SYSTEMS' : 'FED BY THE ABOVE' }));
  stage.append(sv, h('div', { class: 'ov-col-title', style: `left:${X1}px;top:30px`, text: 'DATA INPUTS (shared ones appear once)' }), h('div', { class: 'ov-col-title', style: `left:${X2}px;top:30px`, text: 'PROCESSES (each collapsed to one node)' }));
  const edgeEls = [];
  for (const l of links) {
    const x1 = X1 + SW, y1 = sy(l.group_id) + SH / 2, x2 = X2, y2 = py(l.process_id) + PH_ / 2, dx = (x2 - x1) * 0.5;
    const pth = svg('path', { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`, class: 'ov-edge' });
    pth.dataset.g = l.group_id; pth.dataset.p = l.process_id; sv.append(pth); edgeEls.push(pth);
  }
  const sysEdgeEls = [];
  if (showSys) {
    for (const e of (d.system_edges || [])) {
      const a = sysPos.get(e.from_id), b = sysPos.get(e.to_id); if (!a || !b) continue;
      const x1 = a.x + YW, y1 = a.y + YH / 2, x2 = b.x, y2 = b.y + YH / 2, dx = (x2 - x1) * 0.5;
      const pth = svg('path', { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`, class: 'ov-sedge', style: 'stroke:' + (sysById.get(e.from_id).color || '#6b7280') }); pth.dataset.from = e.from_id; sv.append(pth);
    }
    for (const x of srcs) for (const sid of (x.system_ids || [])) {
      const a = sysPos.get(sid); if (!a) continue;
      const x1 = a.x + YW, y1 = a.y + YH / 2, x2 = X1, y2 = sy(x.id) + SH / 2, dx = (x2 - x1) * 0.5;
      const pth = svg('path', { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`, class: 'ov-sedge', style: 'stroke:' + (sysById.get(sid).color || '#6b7280') }); pth.dataset.from = sid; pth.dataset.g = x.id; sv.append(pth); sysEdgeEls.push(pth);
    }
  }
  const hi = (gids, pids) => { edgeEls.forEach(e => { const on = !gids && !pids ? false : (gids ? gids.has(e.dataset.g) : true) && (pids ? pids.has(+e.dataset.p) : true); e.classList.toggle('on', on); e.classList.toggle('dim', (gids || pids) && !on); }); $$('.ov-src,.ov-proc', stage).forEach(n => n.classList.toggle('dim', !!(gids || pids) && !((n.dataset.g && gids && gids.has(n.dataset.g)) || (n.dataset.p && pids && pids.has(+n.dataset.p))))); };
  for (const x of srcs) {
    const pg = new Set(links.filter(l => l.group_id === x.id).map(l => l.process_id));
    const sc = S.overview.colour && x.systems && x.systems[0] ? x.systems[0].color : null;
    const node = h('div', { class: 'ov-src k-form ' + (FORM_CLS[x.form_code] || '') + (x.shared ? ' shared' : '') + (sc ? ' by-sys' : ''), 'data-g': x.id, style: `left:${X1}px;top:${sy(x.id)}px;width:${SW}px;height:${SH}px` + (sc ? `;border-left:7px solid ${sc}` : ''), title: 'Click for the ranked list, matches and where it is used' },
      x.maturity ? h('span', { class: 'rag rag-' + x.maturity + ' ov-rag', title: matLabel(x.maturity) + (x.maturity_counts && x.process_count > 1 ? ` (the least mature of ${x.maturity_counts.total} copies: ${x.maturity_counts.red} red, ${x.maturity_counts.amber} amber, ${x.maturity_counts.green} green)` : '') }, h('i'), ragWord(x.maturity)) : null,
      h('div', { class: 'nm', text: x.name }),
      h('div', { class: 'sm' }, h('span', { class: 'kpill ' + (FORM_CLS[x.form_code] || ''), text: x.form }), ...(x.systems || []).slice(0, 2).map(t => sysChip(t)), ` feeds ${x.process_count} process${x.process_count === 1 ? '' : 'es'}`, x.needs_confirmation ? h('span', { class: 'tc', text: ' · match to confirm' }) : (x.confirmed ? h('span', { class: 'ok', text: ' · ✓ confirmed' }) : '')));
    node.addEventListener('mouseenter', () => hi(new Set([x.id]), pg)); node.addEventListener('mouseleave', () => hi(null, null));
    node.addEventListener('click', () => inputsDialog(x.id));
    stage.append(node);
  }
  for (const x of syss) {
    const pos = sysPos.get(x.id), reach = sysReach.get(x.id), ps = new Set(links.filter(l => reach.has(l.group_id)).map(l => l.process_id));
    const node = h('div', { class: 'ov-sys', 'data-sys': x.id, style: `left:${pos.x}px;top:${pos.y}px;width:${YW}px;height:${YH}px;border-color:${x.color || '#6b7280'}`, title: `${x.name}: ${x.kind.replace('_', ' ')}${x.owning_team ? ' · ' + x.owning_team : ''}. Click for the by-system rollup.` },
      h('div', { class: 'nm' }, h('i', { style: 'background:' + (x.color || '#6b7280') }), x.name), h('div', { class: 'sm', text: `${x.sources} input${x.sources === 1 ? '' : 's'} · ${x.kind.replace('_', ' ')}` }));
    node.addEventListener('mouseenter', () => { hi(reach, ps); sv.querySelectorAll('.ov-sedge').forEach(e => e.classList.toggle('on', sysAnc([+e.dataset.from]).has(x.id) || +e.dataset.from === x.id)); });
    node.addEventListener('mouseleave', () => { hi(null, null); sv.querySelectorAll('.ov-sedge').forEach(e => e.classList.remove('on')); });
    node.addEventListener('click', () => { IN.tab = 'system'; IN.openSys = 's' + x.id; inputsDialog(); });
    stage.append(node);
  }
  for (const p of procs) {
    const gs = new Set(links.filter(l => l.process_id === p.id).map(l => l.group_id)), c = p.counts;
    const node = h('div', { class: 'ov-proc' + (S.project && S.project.id === p.id ? ' current' : ''), 'data-p': p.id, style: `left:${X2}px;top:${py(p.id)}px;width:${PW}px;height:${PH_}px`, title: 'Open this process' },
      h('div', { class: 'nm', text: p.name }),
      h('div', { class: 'sm' }, h('span', { class: 'pill ph-' + p.phase, text: PH_LABEL[p.phase] || p.phase })),
      h('div', { class: 'cnt' }, `${c.steps} step${c.steps === 1 ? '' : 's'} · ${c.outputs} output${c.outputs === 1 ? '' : 's'} · ${c.checks} check${c.checks === 1 ? '' : 's'}`),
      h('div', { class: 'cnt' }, `${p.sources_fed} data input${p.sources_fed === 1 ? '' : 's'}`, p.sources_shared ? ` (${p.sources_shared} shared)` : '', p.sources_on_excel ? ` · ${p.sources_on_excel} on Excel` : ''),
      p.maturity && p.maturity.total ? h('div', { class: 'ov-pmat', title: `${p.maturity.red} red · ${p.maturity.amber} amber · ${p.maturity.green} green` }, ragBar(p.maturity, true), h('span', { text: p.maturity.progress_pct + '%' })) : null,
      h('div', { class: 'open', text: 'Open full flow ▸' }));
    node.addEventListener('mouseenter', () => hi(gs, new Set([p.id]))); node.addEventListener('mouseleave', () => hi(null, null));
    node.addEventListener('click', () => { hideOverview(true); openProject(p.id).catch(fail); });
    stage.append(node);
  }
  if (!procs.length) stage.append(h('p', { class: 'muted', style: 'padding:90px 28px', text: 'No processes yet. Use “＋ New process”.' }));
  el.append(head, h('div', { class: 'ov-scroll' }, stage));
}

/* ---------- upstream-process nodes (3.5.0): another process whose output feeds an input of this one ---------- */
/* Derived from the inputs' "Fed by another process" (fed_by), never stored. One node per upstream process, left of the inputs it
   feeds, beside the source systems; double-click it to open that process at the output. "Upstream processes" hides them. */
function buildProcNodes() {
  for (const pn of S.procNodes.values()) { const el = S.els.get(pn.id); if (el) el.remove(); S.els.delete(pn.id); }
  S.procNodes.clear();
  for (const n of S.nodes.values()) {
    if (n.type !== 'input' || !n.source_id) continue;
    const src = S.sources.get(n.source_id); if (!src) continue;
    for (const f of src.fed_by || []) {
      const id = 'proc:' + f.process_id;
      if (!S.procNodes.has(id)) S.procNodes.set(id, { id, type: 'upproc', pid: f.process_id, name: f.process_name, inputs: [], feeds: [], x: 0, y: 0, visible: false });
      const pn = S.procNodes.get(id);
      if (!pn.inputs.includes(n.id)) pn.inputs.push(n.id);
      pn.feeds.push({ input: n.id, node: f.node_id, title: f.node_title || '', note: f.note || '' });
    }
  }
  for (const pn of S.procNodes.values()) {
    const outs = Array.from(new Set(pn.feeds.map(f => f.title).filter(Boolean)));
    const el = h('div', { class: 'node t-upproc', 'data-id': pn.id, title: pn.name + (outs.length ? ' · ' + outs.join(', ') : '') + '. Double-click to open this process.' },
      h('div', { class: 'head' }, h('span', { text: 'Upstream process' }), h('span', { class: 'sk', text: '↗' })), h('div', { class: 'title', text: pn.name }), h('div', { class: 'summary' }));
    el.addEventListener('pointerdown', onNodePointerDown);
    el.addEventListener('dblclick', ev => { ev.stopPropagation(); const f = pn.feeds.find(x => x.node); openProject(pn.pid, f ? f.node : null).catch(fail); });
    S.els.set(pn.id, el); nodeLayer.append(el);
  }
  refreshProcNodes();
}
function refreshProcNodes() {
  for (const pn of S.procNodes.values()) {
    const live = pn.feeds.filter(f => isVisible(S.nodes.get(f.input)));
    pn.visible = S.showProcs && live.length > 0;
    const el = S.els.get(pn.id); if (!el) continue;
    el.hidden = !pn.visible;
    const outs = Array.from(new Set(live.map(f => f.title).filter(Boolean)));
    const t = (outs.length ? outs.join(', ') + ' → ' : '') + plural(new Set(live.map(f => f.input)).size, 'input');
    const sm = $('.summary', el); if (sm.textContent !== t) sm.textContent = t;
  }
}

/* the "Fed by another process" section of an input's side panel */
function renderFedBySection(box, s, n) {
  const fed = s.fed_by || [];
  box.append(h('div', { class: 'section-title', text: 'Fed by another process' }));
  box.append(h('div', { class: 'hint small', text: 'When this input is an output of another process (a sheet pasted in or linked from another workbook), say which one. The Chain view then shows the processes as a chain, and this input counts as having a known origin.' }));
  const row = h('div', { class: 'sys-row' });
  if (!fed.length) row.append(h('span', { class: 'muted small', text: 'Not fed by another process.' }));
  for (const f of fed) {
    row.append(h('span', { class: 'proc-chip-x' },
      h('a', { class: 'proc-chip', title: 'Open ' + f.process_name + (f.note ? ' · ' + f.note : ''), onclick: () => openProject(f.process_id, f.node_id || null).catch(fail) }, '↗ ', f.process_name, f.node_title ? h('span', { class: 'muted', text: ' › ' + f.node_title }) : null),
      h('button', { class: 'x', text: '✕', title: 'This input is not fed by that process', onclick: async () => { try { await api('POST', `/api/sources/${s.id}/fed-by`, { from_process_id: f.process_id, mode: 'remove' }); await reloadProject(n.id); } catch (e) { fail(e); } } })));
  }
  box.append(row);
  box.append(h('button', { class: 'sys-add fedby-add', text: '＋ Fed by another process…', onclick: () => fedByDialog(s, n) }));
}
async function fedByDialog(s, n) {
  let ch; try { ch = await api('GET', '/api/process-chain'); } catch (e) { return fail(e); }
  const procs = ch.processes.filter(p => p.id !== S.project.id);
  if (!procs.length) return toast('There is no other process yet.', true);
  const psel = h('select'), osel = h('select'), note = h('input', { type: 'text', placeholder: 'e.g. values pasted from Results; external-link formula' });
  procs.forEach(p => psel.append(h('option', { value: p.id, text: p.name })));
  const fill = () => {
    const p = procs.find(x => String(x.id) === psel.value); osel.innerHTML = '';
    osel.append(h('option', { value: '', text: '— the process in general —' }));
    (p ? p.outputs : []).forEach(o => osel.append(h('option', { value: o.id, text: (o.type === 'output' ? 'Output: ' : 'Step: ') + (o.title || '(untitled)') })));
    const firstOut = p && p.outputs.find(o => o.type === 'output'); if (firstOut) osel.value = firstOut.id;
  };
  psel.addEventListener('change', fill); fill();
  const body = h('div', {}, h('p', { class: 'hint', text: 'Pick the process this input comes from, then the output (or step) it is taken from.' }),
    panelField('Process', psel), panelField('Its output', osel), panelField('How it arrives (optional)', note));
  const ok = async () => {
    try { await api('POST', `/api/sources/${s.id}/fed-by`, { from_process_id: Number(psel.value), from_node_id: osel.value || null, note: note.value || null }); closeModal(true); await reloadProject(n.id); toast('Linked to ' + psel.options[psel.selectedIndex].text); }
    catch (e) { fail(e); }
  };
  openModal('This input is fed by another process', body, [h('button', { text: 'Cancel', onclick: () => closeModal(null) }), h('button', { class: 'primary', text: 'Link', onclick: ok })]);
}
/* on an output (or step): which other processes take it as an input */
function renderFeedsOutSection(P, n) {
  const outs = ((S.project && S.project.feeds_out) || []).filter(f => f.node_id === n.id);
  const general = n.type === 'output' ? ((S.project && S.project.feeds_out) || []).filter(f => !f.node_id) : [];
  if (!outs.length && !general.length) return;
  P.append(h('div', { class: 'section-title', text: 'Feeds other processes' }));
  const ul = h('ul', { class: 'conn-list' });
  for (const f of outs.concat(general)) ul.append(h('li', {}, h('span', { class: 'pill t-upproc', text: 'Process' }),
    h('a', { text: f.to_process_name + ' › ' + f.source_name, onclick: () => openProject(f.to_process_id, null).catch(fail) }),
    f.node_id ? null : h('span', { class: 'muted', text: '(the process in general)' })));
  P.append(ul);
}

/* ---------- process chain (3.5.0): collapse every process into one node, expand any of them inline ---------- */
const CX = { PW: 260, PH: 136, NW: 178, NH: 46, HEAD: 40, PAD: 18 };
function hideChain(quiet) {
  if (!S.chain.open) return;
  S.chain.open = false; const c = $('#chain'); if (c) c.hidden = true; document.body.classList.remove('chain-open');
  $('#btnChain').classList.remove('on');
  if (!S.overview.open) $('#canvas').style.display = '';
  if (!quiet) requestEdges();
}
async function toggleChain() {
  if (S.chain.open) { hideChain(); return; }
  if (S.overview.open) { S.overview.open = false; $('#overview').hidden = true; $('#btnOverview').classList.remove('on'); }
  closePane();
  S.chain.open = true; $('#canvas').style.display = 'none'; $('#chain').hidden = false; $('#btnChain').classList.add('on'); document.body.classList.add('chain-open');
  await loadChain();
}
async function loadChain() {
  try {
    S.chain.data = await api('GET', '/api/process-chain'); S.chain.graphs.clear();
    const ids = new Set(S.chain.data.processes.map(p => p.id));
    for (const id of Array.from(S.chain.expanded)) if (!ids.has(id)) S.chain.expanded.delete(id);
    await Promise.all(Array.from(S.chain.expanded).map(chainGraph));
    renderChain();
  } catch (e) { fail(e); }
}
function saveChainState() { localStorage.setItem('flowkb.chain.expanded', JSON.stringify(Array.from(S.chain.expanded))); }
async function chainGraph(pid) {
  if (S.chain.graphs.has(pid)) return S.chain.graphs.get(pid);
  const p = await api('GET', '/api/projects/' + pid);
  const nodes = p.nodes.filter(n => !isRetired(n)), keep = new Set(nodes.map(n => n.id));
  const edges = p.edges.filter(e => keep.has(e.source_id) && keep.has(e.target_id));
  const lay = FlowLayout.compute({ nodes: nodes.map(n => ({ id: n.id, type: n.type, x: n.x, y: n.y, w: CX.NW, h: CX.NH, partner: n.type === 'verification' ? n.verifies_node_id : null })),
    edges: edges.map(e => ({ s: e.source_id, t: e.target_id })), systems: [], aspect: 1.6, opts: { gapX: 44, gapY: 14, subGap: 16, bandGap: 30, minRows: 3, maxRows: 8 } });
  const g = { pid, nodes, edges, pos: lay.pos, w: Math.max(CX.PW, lay.width + 2 * CX.PAD), h: (nodes.length ? lay.height + 2 * CX.PAD : 40) + CX.HEAD,
              sources: new Map((p.sources || []).map(s => [s.id, s])) };
  S.chain.graphs.set(pid, g); return g;
}
async function expandProcess(pid, on) {
  if (on) { await chainGraph(pid); S.chain.expanded.add(pid); } else S.chain.expanded.delete(pid);
  saveChainState(); renderChain();
}
async function expandAll(on) {
  const d = S.chain.data; if (!d) return;
  if (on) { await Promise.all(d.processes.map(p => chainGraph(p.id))); d.processes.forEach(p => S.chain.expanded.add(p.id)); } else S.chain.expanded.clear();
  saveChainState(); S.chain.k = null; renderChain();
}
function renderChain() {
  const el = $('#chain'), d = S.chain.data; el.innerHTML = ''; if (!d) return;
  const exp = id => S.chain.expanded.has(id) && S.chain.graphs.has(id);
  const procs = d.processes.map(p => { const g = exp(p.id) ? S.chain.graphs.get(p.id) : null; return { id: 'p' + p.id, pid: p.id, p, g, w: g ? g.w : CX.PW, h: g ? g.h : CX.PH }; });
  const pById = new Map(procs.map(x => [x.pid, x]));
  const links = d.links.map(l => ({ s: 'p' + l.from_process_id, t: 'p' + l.to_process_id, l }));
  // upstream: source systems (furthest left) and shared inputs, each pointing at the processes it feeds
  const showSys = S.chain.sys && d.systems.length > 0, showShared = S.chain.shared && d.shared_inputs.length > 0;
  const maxDepth = showSys ? Math.max(0, ...d.systems.map(x => x.depth || 0)) : 0;
  const ups = [];
  if (showSys) for (const sy of d.systems) ups.push({ id: 'sys' + sy.id, kind: 'sys', sy, w: 190, h: 56, col: -((showShared ? 2 : 1) + (maxDepth - (sy.depth || 0))), targets: sy.feeds.map(f => 'p' + f.process_id) });
  if (showShared) for (const x of d.shared_inputs) ups.push({ id: 'sh' + x.id, kind: 'shared', x, w: 210, h: 54, col: -1, targets: x.processes.map(q => 'p' + q.process_id) });
  const lay = FlowLayout.chain({ procs, links, upstream: ups, opts: { gapX: 170, upGap: 70 } });
  const backIdx = new Set(lay.back);
  const W = lay.width + 80, H = lay.height + 80;
  // header: what is on screen and the controls
  const sm = d.summary;
  const head = h('div', { class: 'ov-head' },
    h('b', { text: 'Process chain' }),
    h('span', { class: 'muted', text: `${plural(sm.processes, 'process', 'processes')} · ${plural(sm.links, 'link')} between processes · ${plural(sm.inputs_fed_by_process, 'input')} fed by another process` + (sm.orphans ? ` · ${sm.orphans} not linked` : '') }),
    h('button', { text: 'Expand all', onclick: () => expandAll(true).catch(fail) }),
    h('button', { text: 'Collapse all', onclick: () => expandAll(false).catch(fail) }),
    d.systems.length ? h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.chain.sys, onchange: e => { S.chain.sys = e.target.checked; localStorage.setItem('flowkb.chain.sys', e.target.checked ? '1' : '0'); renderChain(); } }), ' Source systems') : null,
    d.shared_inputs.length ? h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: S.chain.shared, onchange: e => { S.chain.shared = e.target.checked; localStorage.setItem('flowkb.chain.shared', e.target.checked ? '1' : '0'); renderChain(); } }), ' Shared inputs') : null,
    h('span', { class: 'cx-zoom' }, h('button', { text: '−', title: 'Zoom out', onclick: () => zoomChain(1 / 1.2) }), h('button', { class: 'cx-k', text: 'Fit', title: 'Zoom to fit', onclick: () => { S.chain.k = null; renderChain(); } }), h('button', { text: '＋', title: 'Zoom in', onclick: () => zoomChain(1.2) })),
    h('button', { class: 'primary', text: S.project ? 'Back to “' + S.project.name + '”' : 'Back to flow', onclick: () => hideChain() }));
  el.append(head);
  if (d.cycles.length) el.append(h('div', { class: 'cx-banner warn', text: '⚠ Loop: ' + d.cycles.map(c => c.map(id => (pById.get(id) || { p: { name: id } }).p.name).join(' → ') + ' → …').join('; ') + '. Each feeds the next and the last feeds the first again (often last period\'s output used this period). The link that closes the loop is drawn in red.' }));
  if (!sm.links && d.processes.length > 1) el.append(h('div', { class: 'cx-banner', text: 'No process feeds another yet. Open an input that is another process\'s output and use “＋ Fed by another process…” in its side panel (or link_input_to_process over MCP).' }));
  const scroll = h('div', { class: 'ov-scroll cx-scroll' });
  const stage = h('div', { class: 'cx-stage', style: `width:${W}px;height:${H}px` });
  const sizer = h('div', { class: 'cx-sizer' }, stage);
  scroll.append(sizer); el.append(scroll);
  const edges = svg('svg', { class: 'ov-edges cx-edges', width: W, height: H });
  edges.innerHTML = '<defs><marker id="cxArrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#64748b"/></marker>' +
    '<marker id="cxArrowP" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="10" markerHeight="10" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#7c3aed"/></marker>' +
    '<marker id="cxArrowC" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="10" markerHeight="10" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#dc2626"/></marker></defs>';
  stage.append(edges);
  const boxes = new Map();          // element id -> {x, y, w, h} in stage coordinates
  const P = id => lay.pos[id];
  if (lay.orphanTop != null && lay.orphans.length && lay.orphans.length < procs.length) stage.append(h('div', { class: 'ov-col-title', style: `left:40px;top:${lay.orphanTop - 22}px`, text: 'NOT LINKED TO OTHER PROCESSES' }));
  // processes: a collapsed card, or a frame with the process's own graph inside
  for (const x of procs) {
    const p = x.p, at = P(x.id); if (!at) continue;
    boxes.set(x.id, { x: at.x, y: at.y, w: x.w, h: x.h });
    const c = p.counts, inp = p.inputs;
    const inTxt = `${plural(inp.total, 'input')}` + (inp.from_process ? ` · ${inp.from_process} from a process` : '') + (inp.unresolved ? ` · ${inp.unresolved} origin unknown` : '');
    const openBtn = h('a', { class: 'open', text: 'Open ▸', title: 'Open the full flow in the editor', onclick: ev => { ev.stopPropagation(); hideChain(true); openProject(p.id).catch(fail); } });
    if (!x.g) {
      const card = h('div', { class: 'ov-proc cx-proc' + (S.project && S.project.id === p.id ? ' current' : ''), 'data-pid': p.id, style: `left:${at.x}px;top:${at.y}px;width:${x.w}px;height:${x.h}px`, title: 'Click to expand ' + p.name + ' here' },
        h('div', { class: 'nm', text: p.name }),
        h('div', { class: 'sm' }, h('span', { class: 'pill ph-' + p.phase, text: PH_LABEL[p.phase] || p.phase })),
        h('div', { class: 'cnt' }, `${plural(c.steps, 'step')} · ${plural(c.outputs, 'output')} · ${plural(c.checks, 'check')}`),
        h('div', { class: 'cnt' + (inp.unresolved ? ' warn' : '') }, inTxt),
        h('div', { class: 'cx-foot' }, h('span', { class: 'cx-exp', text: '▸ Expand' }), openBtn));
      card.addEventListener('click', () => expandProcess(p.id, true).catch(fail));
      stage.append(card);
    } else {
      const g = x.g;
      const frame = h('div', { class: 'cx-frame' + (S.project && S.project.id === p.id ? ' current' : ''), 'data-pid': p.id, style: `left:${at.x}px;top:${at.y}px;width:${x.w}px;height:${x.h}px` },
        h('div', { class: 'cx-fhead' }, h('button', { class: 'cx-col', text: '▾', title: 'Collapse', onclick: ev => { ev.stopPropagation(); expandProcess(p.id, false).catch(fail); } }),
          h('span', { class: 'nm', text: p.name, title: p.name }), h('span', { class: 'pill ph-' + p.phase, text: PH_LABEL[p.phase] || p.phase }), openBtn));
      frame.querySelector('.cx-fhead').addEventListener('click', () => expandProcess(p.id, false).catch(fail));
      if (!g.nodes.length) frame.append(h('div', { class: 'muted small', style: 'padding:6px 12px', text: 'Empty process.' }));
      stage.append(frame);
      for (const n of g.nodes) {
        const q = g.pos[n.id]; if (!q) continue;
        const nx = at.x + CX.PAD + q.x - 40, ny = at.y + CX.HEAD + CX.PAD + q.y - 40, t = T(n.type);
        const src = n.source_id ? g.sources.get(n.source_id) : null, fed = !!(src && src.fed_by && src.fed_by.length);
        const nid = 'n' + n.id; boxes.set(nid, { x: nx, y: ny, w: CX.NW, h: CX.NH });
        const ne = h('div', { class: 'cx-node t-' + n.type + (fed ? ' fed' : '') + (src && !fed && !(src.systems || []).length ? ' unresolved' : ''), 'data-nid': n.id, style: `left:${nx}px;top:${ny}px;width:${CX.NW}px;height:${CX.NH}px;--tc:${t.color}`,
          title: (t.label || n.type) + ': ' + (n.title || '(untitled)') + (fed ? '\nFed by ' + src.fed_by.map(f => f.process_name + (f.node_title ? ' › ' + f.node_title : '')).join(', ') : '') + '\nDouble-click to open it in the editor.' },
          h('div', { class: 'k', text: (t.short || t.label) + (fed ? ' · from a process' : '') }), h('div', { class: 'tt', text: n.title || '(untitled)' }));
        ne.addEventListener('dblclick', ev => { ev.stopPropagation(); hideChain(true); openProject(p.id, n.id).catch(fail); });
        stage.append(ne);
      }
    }
  }
  // upstream nodes
  for (const u of ups) {
    const at = P(u.id); if (!at) continue;
    boxes.set(u.id, { x: at.x, y: at.y, w: u.w, h: u.h });
    if (u.kind === 'sys') {
      const sy = u.sy;
      stage.append(h('div', { class: 'ov-sys cx-up', style: `left:${at.x}px;top:${at.y}px;width:${u.w}px;height:${u.h}px;border-color:${sy.color || '#6b7280'}`, title: sy.name + ' (' + sy.kind_label + ')' },
        h('div', { class: 'nm' }, h('i', { style: 'background:' + (sy.color || '#6b7280') }), sy.name), h('div', { class: 'sm', text: (sy.kind_label || '') + (sy.feeds.length ? ' · ' + plural(sy.feeds.length, 'process', 'processes') : '') })));
    } else {
      const x = u.x;
      stage.append(h('div', { class: 'ov-src cx-up k-' + (x.form_code === 'db' ? 'db_connection' : x.form_code === 'moving' ? 'pending' : x.form_code === 'eliminated' ? 'eliminated' : 'manual_excel') + ' shared', style: `left:${at.x}px;top:${at.y}px;width:${u.w}px;height:${u.h}px`, title: x.name + ' · shared by ' + plural(x.processes.length, 'process', 'processes') },
        h('div', { class: 'nm', text: x.name }), h('div', { class: 'sm', text: 'Shared input · ' + plural(x.processes.length, 'process', 'processes') })));
    }
  }
  // edges
  const centre = b => [b.x + b.w / 2, b.y + b.h / 2];
  const path = (a, b) => {
    const [ax, ay] = centre(a), [bx, by] = centre(b);
    let p1, p2, c1, c2;
    if (b.x >= a.x + a.w - 4) { p1 = [a.x + a.w, ay]; p2 = [b.x, by]; const o = Math.max(30, (p2[0] - p1[0]) / 2); c1 = [p1[0] + o, p1[1]]; c2 = [p2[0] - o, p2[1]]; }
    else if (b.x + b.w <= a.x + 4) { p1 = [a.x, ay]; p2 = [b.x + b.w, by]; const o = Math.max(60, (p1[0] - p2[0]) / 2); c1 = [p1[0] - o, p1[1] - 80]; c2 = [p2[0] + o, p2[1] - 80]; }
    else { const down = by > ay; p1 = [ax, down ? a.y + a.h : a.y]; p2 = [bx, down ? b.y : b.y + b.h]; const o = Math.max(30, Math.abs(p2[1] - p1[1]) / 2) * (down ? 1 : -1); c1 = [p1[0], p1[1] + o]; c2 = [p2[0], p2[1] - o]; }
    return { d: `M${p1[0]},${p1[1]} C${c1[0]},${c1[1]} ${c2[0]},${c2[1]} ${p2[0]},${p2[1]}`, mid: [(p1[0] + 3 * c1[0] + 3 * c2[0] + p2[0]) / 8, (p1[1] + 3 * c1[1] + 3 * c2[1] + p2[1]) / 8] };
  };
  const draw = (a, b, cls, marker, label, tip) => {
    const A = boxes.get(a), B = boxes.get(b); if (!A || !B) return;
    const g = path(A, B), grp = svg('g', { class: 'cx-e ' + cls });
    grp.append(svg('path', { class: 'line', d: g.d, 'marker-end': `url(#${marker})` }));
    if (label) { const t = svg('text', { x: g.mid[0], y: g.mid[1] - 6, 'text-anchor': 'middle' }); t.textContent = label.length > 24 ? label.slice(0, 23) + '…' : label; grp.append(t); }
    if (tip) { const ti = svg('title', {}); ti.textContent = tip; grp.append(ti); }
    edges.append(grp);
  };
  // inside expanded processes
  for (const x of procs) if (x.g) for (const e of x.g.edges) {
    const sn = x.g.nodes.find(n => n.id === e.source_id), tn = x.g.nodes.find(n => n.id === e.target_id);
    draw('n' + e.source_id, 'n' + e.target_id, 'inner' + ((sn && sn.type === 'human_validation') || (tn && tn.type === 'human_validation') ? ' validator' : ''), 'cxArrow', '', e.label || '');
  }
  // process -> process: from the output node when that process is expanded, into each fed input when the other one is
  links.forEach((L, i) => {
    const l = L.l, a = pById.get(l.from_process_id), b = pById.get(l.to_process_id); if (!a || !b) return;
    const cls = 'proc' + (backIdx.has(i) || l.cycle ? ' cycle' : ''), mk = backIdx.has(i) || l.cycle ? 'cxArrowC' : 'cxArrowP';
    if (!a.g && !b.g) {
      const lab = l.feeds.length === 1 ? (l.feeds[0].from_node_title || l.feeds[0].source_name) : plural(l.feeds.length, 'input');
      draw(a.id, b.id, cls, mk, lab, l.feeds.map(f => (f.from_node_title || a.p.name) + ' → ' + f.source_name + (f.note ? ' (' + f.note + ')' : '')).join('\n'));
      return;
    }
    for (const f of l.feeds) {
      const from = a.g && f.from_node_id && a.g.nodes.some(n => n.id === f.from_node_id) ? 'n' + f.from_node_id : a.id;
      const tos = b.g ? f.input_node_ids.filter(id => b.g.nodes.some(n => n.id === id)).map(id => 'n' + id) : [b.id];
      for (const to of (tos.length ? tos : [b.id])) draw(from, to, cls, mk, from === a.id ? (f.from_node_title || '') : (to === b.id ? f.source_name : ''), (f.from_node_title || a.p.name) + ' → ' + f.source_name + (f.note ? ' (' + f.note + ')' : ''));
    }
  });
  // upstream -> processes (or their inputs when expanded)
  const intoProc = (uid, pid, nodeIds, cls) => {
    const b = pById.get(pid); if (!b) return;
    if (b.g) { const ids = (nodeIds || []).filter(id => b.g.nodes.some(n => n.id === id)); if (ids.length) { ids.forEach(id => draw(uid, 'n' + id, cls, 'cxArrow')); return; } }
    draw(uid, b.id, cls, 'cxArrow');
  };
  for (const u of ups) {
    if (u.kind === 'sys') for (const f of u.sy.feeds) intoProc(u.id, f.process_id, f.input_node_ids, 'up sysup');
    else for (const q of u.x.processes) intoProc(u.id, q.process_id, q.input_node_ids, 'up shared');
  }
  if (showSys) for (const e of d.system_edges) draw('sys' + e.from_id, 'sys' + e.to_id, 'up sysup chainsys', 'cxArrow', '', e.method || '');
  if (!procs.length) stage.append(h('p', { class: 'muted', style: 'padding:90px 28px', text: 'No processes yet. Use “＋ New process”.' }));
  // zoom: fit the whole chain on first draw, then keep what the user picked
  const avail = scroll.getBoundingClientRect();
  if (S.chain.k == null) S.chain.k = Math.max(0.25, Math.min(1, (avail.width - 10) / W, (avail.height - 10) / H)) || 1;
  applyChainZoom();
}
function applyChainZoom() {
  const st = $('#chain .cx-stage'), sz = $('#chain .cx-sizer'); if (!st) return;
  const k = S.chain.k || 1, W = parseFloat(st.style.width), H = parseFloat(st.style.height);
  st.style.transform = `scale(${k})`; sz.style.width = Math.ceil(W * k) + 'px'; sz.style.height = Math.ceil(H * k) + 'px';
  const kb = $('#chain .cx-k'); if (kb) kb.textContent = Math.round(k * 100) + '%';
}
function zoomChain(f) { S.chain.k = Math.max(0.2, Math.min(2, (S.chain.k || 1) * f)); applyChainZoom(); }

/* ---------- ranked data inputs: which inputs feed which processes ---------- */
const IN = { q: '', shared: false, elim: false, open: null, tab: 'list', sel: new Set(), roots: false, openSys: null, openTeams: new Set() };
async function inputsDialog(focusId) {
  if (focusId) { IN.open = focusId; IN.q = ''; IN.tab = 'list'; }
  const body = h('div', { class: 'inputs-view' });
  const draw = async () => {
    const tabs = h('div', { class: 'seg-toggle tabs' }, ...[['list', 'Ranked list'], ['system', 'By system']].map(([v, l]) => h('button', { class: IN.tab === v ? 'on' : '', text: l, onclick: () => { IN.tab = v; draw(); } })));
    if (IN.tab === 'system') return systemRollupInto(body, tabs, draw);
    let r; try { r = await api('GET', '/api/source-usage?' + new URLSearchParams({ include_eliminated: IN.elim ? 1 : 0, shared_only: IN.shared ? 1 : 0, q: IN.q })); } catch (e) { return fail(e); }
    const keepQ = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.k === 'q';
    body.innerHTML = ''; body.append(tabs);
    const s = r.summary;
    const q = h('input', { type: 'search', placeholder: 'Filter by input or process name…', value: IN.q, 'data-k': 'q' });
    q.addEventListener('input', () => { IN.q = q.value; clearTimeout(q._t); q._t = setTimeout(draw, 250); });
    body.append(h('div', { class: 'pane-head' },
      h('span', { class: 'muted', text: `${s.groups} data inputs across ${s.processes} process(es); ${s.shared_groups} feed more than one; ${s.needs_confirmation} match(es) to confirm.` }),
      s.maturity ? h('span', { class: 'ov-mat', title: 'Least mature copy of each input' }, ragCounts(s.maturity), ' by maturity') : null, q,
      h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: IN.shared, onchange: e => { IN.shared = e.target.checked; draw(); } }), ' Shared only'),
      h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: IN.elim, onchange: e => { IN.elim = e.target.checked; draw(); } }), ' Include eliminated')));
    body.append(h('div', { class: 'hint', text: 'Ranked by usefulness: ' + r.scoring + '. Inputs of different processes are matched on the same database table, then the same file name, then a similar name; confirm a match to lock it in, or say a source is not the same.' }));
    const tbl = h('table', { class: 'results srctable inputs-table' });
    tbl.append(h('thead', {}, h('tr', {}, ['', '#', 'Data input', 'Comes from', 'Processes fed', 'Outputs', 'Checks', 'Form / status', 'Maturity', 'Hrs/mo', 'Score', ''].map(c => h('th', { text: c })))));
    const tb = h('tbody'); tbl.append(tb);
    for (const g of r.groups) {
      const open = IN.open === g.id;
      const match = g.confirmed ? h('span', { class: 'ok small', text: '✓ confirmed' }) : (g.members.length > 1 ? h('span', { class: 'conf-' + g.confidence + ' small', text: g.match_label + ' · ' + g.confidence }) : null);
      const acts = h('td', { class: 'acts' });
      if (g.needs_confirmation) acts.append(h('button', { class: 'primary', text: 'Confirm match', onclick: ev => { ev.stopPropagation(); confirmGroup([g.id], g.name); } }));
      tb.append(h('tr', { class: 'clickable k-' + (g.kinds[0] || ''), onclick: () => { IN.open = open ? null : g.id; draw(); } },
        h('td', { class: 'selcol' }, h('input', { type: 'checkbox', title: 'Select to link several inputs to a system at once', checked: IN.sel.has(g.id), onclick: ev => ev.stopPropagation(), onchange: e => { e.target.checked ? IN.sel.add(g.id) : IN.sel.delete(g.id); draw(); } })),
        h('td', { text: g.rank }),
        h('td', {}, h('b', { text: g.name }), g.aliases.length > 1 ? h('div', { class: 'muted small', text: 'also: ' + g.aliases.filter(a => a !== g.name).join(' · ') }) : null, match),
        h('td', {}, ...(g.systems.length ? g.systems.map(x => sysChip(x)) : [h('span', { class: 'muted small', text: 'not recorded' })]), g.team || g.extract_methods.length ? h('div', { class: 'muted small', text: [g.team, g.extract_methods.map(methodLabel).join(', ')].filter(Boolean).join(' · ') }) : null),
        h('td', {}, h('b', { text: g.process_count }), ' ', ...g.processes.map(p => h('a', { class: 'chip2 link', text: p.name, title: 'Open this process at this input', onclick: ev => { ev.stopPropagation(); goTo(p.id, p.node_ids[0]); } }))),
        h('td', { text: g.downstream_outputs }), h('td', { text: g.downstream_checks }),
        h('td', {}, h('span', { class: 'kpill ' + (FORM_CLS[g.form_code] || ''), text: g.form }), g.platforms.length ? h('div', { class: 'muted small', text: g.platforms.join(', ') }) : null),
        h('td', {}, g.maturity ? ragPill(g.maturity) : h('span', { class: 'muted', text: 'n/a' }), g.maturity_counts && g.maturity_counts.total > 1 ? h('div', { class: 'muted small' }, ragCounts(g.maturity_counts)) : null),
        h('td', { text: g.manual_hours_month ? num(g.manual_hours_month) : '' }),
        h('td', {}, h('div', { class: 'prio' }, h('b', { text: g.score }), h('div', { class: 'pbar' }, h('span', { style: `width:${g.score}%` })))), acts));
      if (open) tb.append(h('tr', { class: 'detail' }, h('td', { colspan: 12 }, groupDetail(g, r.groups, draw))));
    }
    if (!r.groups.length) tb.append(h('tr', {}, h('td', { colspan: 12, class: 'muted', text: 'No data inputs match.' })));
    if (IN.sel.size) body.append(h('div', { class: 'bulk-bar' }, h('b', { text: plural(IN.sel.size, 'input') + ' selected' }), h('button', { class: 'primary', text: 'Link to a system…', onclick: () => bulkLinkDialog(Array.from(IN.sel), () => inputsDialog()) }), h('button', { text: 'Clear', onclick: () => { IN.sel.clear(); draw(); } })));
    body.append(h('div', { class: 'pane-table' }, tbl));
    if (keepQ) { const nq = $('input[data-k=q]', body); nq.focus(); nq.setSelectionRange(nq.value.length, nq.value.length); }
  };
  openModal('Data inputs: which inputs feed which processes, and where they come from', body, [], true);
  draw();
}
function groupDetail(g, all, redraw) {
  const box = h('div', { class: 'grp' });
  const ul = h('ul', { class: 'conn-list' });
  for (const m of g.members) ul.append(h('li', {}, h('span', { class: 'kpill k-' + m.source_kind, text: m.kind_label }),
    h('a', { text: m.process_name + ' › ' + (m.name || '(unnamed)'), onclick: () => goTo(m.project_id, m.node_ids[0]) }),
    h('span', { class: 'muted small', text: [m.file_name, m.db_target, m.key_basis ? 'matched on ' + m.key_basis : '', m.auto_joined ? '(joined a confirmed group automatically)' : ''].filter(Boolean).join(' · ') }),
    g.members.length > 1 ? h('button', { class: 'x', text: 'Not the same', title: 'Take this source out of the group and keep it apart', onclick: async () => { try { await api('POST', '/api/source-usage/unlink', { source_id: m.source_id }); toast('Kept apart'); redraw(); } catch (e) { fail(e); } } }) : null));
  box.append(ul);
  const row = h('div', { class: 'row' });
  const sel = h('select'); sel.append(h('option', { value: '', text: 'Merge with another input…' }));
  all.filter(x => x.id !== g.id).forEach(x => sel.append(h('option', { value: x.id, text: x.name + ' (' + x.process_count + ' process' + (x.process_count === 1 ? '' : 'es') + ')' })));
  sel.addEventListener('change', () => { if (sel.value) confirmGroup([g.id, sel.value], g.name); });
  row.append(sel);
  if (g.canonical_id) row.append(h('button', { text: 'Rename group…', onclick: async () => { const v = await formModal('Rename this data input', [{ key: 'name', label: 'Name', value: g.name }], 'Save'); if (!v || !v.name.trim()) return inputsDialog(); try { await api('PATCH', '/api/source-groups/' + g.canonical_id, { name: v.name.trim() }); } catch (e) { fail(e); } inputsDialog(); } }));
  box.append(row);
  return box;
}
async function confirmGroup(ids, name) {
  try { await api('POST', '/api/source-usage/confirm', { group_ids: ids, name }); toast('Match confirmed'); if (!$('#modalBackdrop').hidden) inputsDialog(); if (S.overview.open) loadOverview(); } catch (e) { fail(e); }
}

/* ---------- upstream systems: where the data really comes from (SAP, TM1, Cognos, a warehouse...) ---------- */
const ROUTE_CLS = { manual: 'k-manual_excel', moving: 'k-pending', automated: 'k-db_connection', eliminated: 'k-eliminated' };
const ROUTE_LABEL = { manual: 'Manual (Excel)', moving: 'Moving to DB', automated: 'Automated', eliminated: 'Eliminated' };
const methodLabel = m => (S.schema.extract_method_labels || {})[m] || m;
const plural = (n, w, pl) => n + ' ' + (n === 1 ? w : (pl || w + 's'));
function systemOptions(first) { return [{ value: '', label: first || '— none —' }].concat(S.systems.map(x => ({ value: String(x.id), label: x.name + ' (' + (x.kind_label || x.kind) + ')' }))); }

/* the "Upstream systems" section of an input's side panel */
function renderOriginSection(box, s, n) {
  const names = s.systems || [];
  box.append(h('div', { class: 'section-title', text: 'Upstream systems' }));
  box.append(h('div', { class: 'hint small', text: 'Where this data really comes from. The input itself stays what it is (an Excel sheet is manual); the systems are the lineage behind it, e.g. SAP, or SAP then Google BigQuery.' }));
  const row = h('div', { class: 'sys-row' });
  if (!names.length) row.append(h('span', { class: 'muted small', text: 'No system recorded yet.' }));
  for (const nm of names) row.append(h('span', { class: 'sys-chip-x' }, sysChip(nm), h('button', { class: 'x', text: '✕', title: 'Remove this system from the input', onclick: async () => { try { await api('PATCH', '/api/sources/' + s.id, { systems: names.filter(x => x !== nm) }); await reloadProject(n.id); } catch (e) { fail(e); } } })));
  box.append(row);
  const add = h('select', { class: 'sys-add' }, h('option', { value: '', text: '＋ Add a system…' }), ...S.systems.filter(x => !names.includes(x.name)).map(x => h('option', { value: x.name, text: x.name })), h('option', { value: '__new', text: 'New system…' }));
  add.addEventListener('change', async () => {
    let v = add.value; if (!v) return;
    if (v === '__new') { const ok = await systemEditDialog(null); await refreshSystems(); if (!ok) return renderPanel(); v = ok; }
    try { await api('PATCH', '/api/sources/' + s.id, { systems: names.concat([v]) }); await reloadProject(n.id); toast('Linked to ' + v); } catch (e) { fail(e); }
  });
  box.append(add);
  // chain read-out: who feeds the linked systems
  const chain = []; for (const nm of names) { const sy = sysByName(nm); if (sy && sy.feeds_from.length) chain.push(sy.feeds_from.join(', ') + ' → ' + sy.name); }
  if (chain.length) box.append(h('div', { class: 'muted small', text: 'Lineage: ' + chain.join(' · ') }));
}

/* add / edit one system; resolves to its name (or null when cancelled) */
async function systemEditDialog(sys) {
  const v = await formModal(sys ? 'Edit system: ' + sys.name : 'Add a system', [
    { key: 'name', label: 'Name (e.g. SAP, TM1, Cognos, Google BigQuery)', value: sys ? sys.name : '' },
    { key: 'kind', label: 'Kind', type: 'select', options: (S.schema.system_kinds || []).map(k => ({ value: k, label: (S.schema.system_kind_labels || {})[k] || k })), value: sys ? sys.kind : 'erp' },
    { key: 'owning_team', label: 'Owning team (who administers it)', value: sys ? sys.owning_team || '' : '' },
    { key: 'contact', label: 'Contact', value: sys ? sys.contact || '' : '' },
    { key: 'aliases', label: 'Other names, comma-separated (used to recognise older free-text entries)', value: sys ? sys.aliases || '' : '' },
    { key: 'description', label: 'Description', type: 'textarea', value: sys ? sys.description || '' : '' },
  ].concat(sys ? [] : [{ key: 'feeds_from', label: 'Fed by (optional, e.g. a warehouse that SAP loads into)', type: 'select', options: systemOptions('— nothing —') }]), sys ? 'Save' : 'Add system');
  if (!v) return null;
  if (!v.name.trim()) { toast('A name is required', true); return null; }
  try {
    const body = { name: v.name.trim(), kind: v.kind, owning_team: v.owning_team, contact: v.contact, aliases: v.aliases, description: v.description };
    if (sys) await api('PATCH', '/api/systems/' + sys.id, body);
    else { if (v.feeds_from) body.feeds_from = [v.feeds_from]; await api('POST', '/api/systems', body); }
    await refreshSystems(); return body.name;
  } catch (e) { fail(e); return null; }
}

async function systemsDialog() {
  await refreshSystems();
  const body = h('div', { class: 'sys-manager' });
  body.append(h('div', { class: 'hint', text: 'One node per site, shared by every process. A system can feed another (SAP → Google BigQuery), so an input can be traced back through any number of steps. The team that supplies each sheet and how it is extracted are recorded on the input, not here.' }));
  const tbl = h('table', { class: 'results srctable' });
  tbl.append(h('thead', {}, h('tr', {}, ['System', 'Kind', 'Owning team', 'Contact', 'Fed by', 'Feeds', 'Inputs', ''].map(c => h('th', { text: c })))));
  const tb = h('tbody'); tbl.append(tb);
  for (const x of S.systems) {
    tb.append(h('tr', {}, h('td', {}, sysChip(x), x.agent_added ? h('span', { class: 'pill', text: 'added by ' + x.created_by, title: 'Created by an agent: check it is right' }) : null, x.aliases ? h('div', { class: 'muted small', text: 'also: ' + x.aliases }) : null),
      h('td', { text: x.kind_label }), h('td', { text: x.owning_team || '' }), h('td', { text: x.contact || '' }), h('td', { class: 'small', text: x.feeds_from.join(', ') }), h('td', { class: 'small', text: x.feeds_to.join(', ') }),
      h('td', { text: x.sheets ? `${x.sheets} sheet${x.sheets === 1 ? '' : 's'} (${x.manual} manual)` : (x.inputs_direct ? x.inputs_direct + ' linked' : '') }),
      h('td', { class: 'acts' }, h('button', { text: 'Edit', onclick: async () => { await systemEditDialog(x); systemsDialog(); } }),
        h('button', { class: 'x', text: 'Delete', onclick: async () => {
          const doIt = async force => { try { await api('DELETE', '/api/systems/' + x.id + (force ? '?force=1' : '')); await refreshSystems(); toast('Deleted ' + x.name); } catch (e) { if (!force && /force=true/.test(e.message || '')) { if (confirm(e.message.replace('Pass force=true to remove the system and unlink them (their inputs stay).', 'Delete it anyway? The inputs stay but lose this link.'))) return doIt(true); } else fail(e); } };
          await doIt(false); systemsDialog(); } }))));
  }
  body.append(h('div', { class: 'pane-table' }, tbl), h('div', { class: 'row' }, h('button', { class: 'primary', text: '＋ Add a system', onclick: async () => { await systemEditDialog(null); systemsDialog(); } })));
  body.append(h('div', { class: 'section-title', text: 'Feeds between systems' }));
  const ul = h('ul', { class: 'conn-list' });
  if (!S.feeds.length) ul.append(h('li', { class: 'muted', text: 'None yet. Add one, e.g. SAP feeds Google BigQuery.' }));
  for (const f of S.feeds) ul.append(h('li', {}, h('b', { text: f.from }), ' → ', h('b', { text: f.to }), f.method ? h('span', { class: 'muted small', text: ' · ' + f.method }) : null,
    h('button', { class: 'x', text: '✕', title: 'Remove this feed', onclick: async () => { try { await api('POST', '/api/systems/feeds/delete', { from: f.from_id, to: f.to_id }); } catch (e) { fail(e); } systemsDialog(); } })));
  body.append(ul, h('div', { class: 'row' }, h('button', { text: '＋ Add a feed…', onclick: async () => {
    const v = await formModal('A system feeds another', [{ key: 'from', label: 'Feeding system', type: 'select', options: systemOptions('Choose…') }, { key: 'to', label: 'Fed system', type: 'select', options: systemOptions('Choose…') }, { key: 'method', label: 'How (optional)', placeholder: 'e.g. nightly load' }], 'Add feed');
    if (v) { if (!v.from || !v.to) toast('Choose both systems', true); else { try { await api('POST', '/api/systems/feeds', { from: v.from, to: v.to, method: v.method }); } catch (e) { fail(e); } } }
    systemsDialog(); } })));
  openModal('Upstream systems', body, [], true);
}

/* link several inputs (groups) to a system, optionally setting their team and extract method in the same step */
async function bulkLinkDialog(groupIds, after) {
  const v = await formModal('Link ' + plural(groupIds.length, 'input') + ' to a system', [
    { key: 'sys1', label: 'Comes from system', type: 'select', options: systemOptions('Choose…') },
    { key: 'sys2', label: 'Also from (optional)', type: 'select', options: systemOptions('— none —') },
    { key: 'mode', label: 'Existing systems on these inputs', type: 'radio', options: [{ value: 'add', label: 'Keep and add' }, { value: 'replace', label: 'Replace' }] },
    { key: 'provided_by', label: 'Supplying team (optional, applied to all)' },
    { key: 'extract_method', label: 'How the extract is produced (optional)', type: 'select', options: [{ value: '', label: '— leave as is —' }].concat((S.schema.extract_methods || []).map(m => ({ value: m, label: methodLabel(m) }))) },
  ], 'Apply');
  if (!v) return after && after();
  const systems = [v.sys1, v.sys2].filter(Boolean);
  if (!systems.length && !v.provided_by.trim() && !v.extract_method) { toast('Choose a system, a team or an extract method', true); return after && after(); }
  try {
    const body = { group_ids: groupIds, systems, mode: v.mode }; if (v.provided_by.trim()) body.provided_by = v.provided_by.trim(); if (v.extract_method) body.extract_method = v.extract_method;
    const r = await api('POST', '/api/systems/link-sources', body); IN.sel.clear(); toast(`Updated ${plural(r.updated, 'input')}`);
    await refreshSystems(); if (S.project) reloadProject().catch(() => {});
  } catch (e) { fail(e); }
  after && after();
}

/* the "By system" tab: how many sheets come from each system, manual versus automated */
async function systemRollupInto(body, tabs, redraw) {
  let r; try { r = await api('GET', '/api/systems/rollup?' + new URLSearchParams({ include_eliminated: IN.elim ? 1 : 0, roots_only: IN.roots ? 1 : 0 })); } catch (e) { return fail(e); }
  body.innerHTML = ''; body.append(tabs);
  const s = r.summary;
  body.append(h('div', { class: 'pane-head' },
    h('span', { class: 'muted', text: `${s.with_system} of ${s.sheets} input sheets have a system recorded (${s.manual_with_system} manual from a system; ${s.manual_without_system} manual with none recorded).` }),
    h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: IN.roots, onchange: e => { IN.roots = e.target.checked; redraw(); } }), ' Source systems only (hide warehouses)'),
    h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: IN.elim, onchange: e => { IN.elim = e.target.checked; redraw(); } }), ' Include eliminated'),
    h('button', { text: 'Manage systems…', onclick: () => systemsDialog() })));
  body.append(h('div', { class: 'hint', text: 'A sheet counts under a system when the system supplies it directly or through a chain (SAP → Google BigQuery → the input). Excel sheets are manual even when the data started in SAP; a database input fed from a warehouse is automated. “Left to migrate” is the manual sheets plus those still moving.' }));
  const bar = d => { const t = Math.max(1, d.sheets); return h('div', { class: 'sys-bar', title: `${d.manual} manual · ${d.moving} moving · ${d.automated} automated · ${d.eliminated} eliminated` }, ...[['manual', 'k-manual_excel'], ['moving', 'k-pending'], ['automated', 'k-db_connection'], ['eliminated', 'k-eliminated']].map(([k, c]) => d[k] ? h('span', { class: c, style: `width:${100 * d[k] / t}%`, text: d[k] }) : null)); };
  const sheetRows = (d, tm, sel) => h('ul', { class: 'conn-list sys-sheets' }, ...tm.sheet_list.map(v => h('li', {},
    sel ? h('input', { type: 'checkbox', checked: IN.sel.has(v.id), onchange: e => { e.target.checked ? IN.sel.add(v.id) : IN.sel.delete(v.id); redraw(); } }) : null,
    h('span', { class: 'kpill ' + ROUTE_CLS[v.route], text: ROUTE_LABEL[v.route] }), v.maturity ? ragPill(v.maturity) : null, h('b', { text: v.name }),
    v.chain && v.chain.length ? h('span', { class: 'sys-chain', text: v.chain.join(' → ') + ' → input' }) : null,
    v.via_warehouse.length ? h('span', { class: 'pill', text: 'via ' + v.via_warehouse.join(', ') }) : null,
    v.extract_methods.length ? h('span', { class: 'muted small', text: v.extract_methods.map(methodLabel).join(', ') }) : null,
    h('span', { class: 'muted small', text: ' feeds ' }), ...v.processes.map(p => h('a', { class: 'chip2 link', text: p.name, onclick: () => goTo(p.id, v.node_ids.find(id => (S.nodes.get(id) || {}).project_id === p.id) || null) })),
    !v.chain || !v.chain.length ? (v.upstream_text.length ? h('span', { class: 'muted small', text: ' · notes say: ' + v.upstream_text.join('; ') }) : null) : null,
    h('span', { class: 'muted small', text: ' score ' + v.score }))));
  const card = (d, id, isUn) => {
    const open = IN.openSys === id;
    const c = h('div', { class: 'sys-card' + (open ? ' open' : '') + (isUn ? ' unassigned' : ''), style: 'border-left-color:' + (d.color || '#9ca3af') },
      h('div', { class: 'sys-head', onclick: () => { IN.openSys = open ? null : id; redraw(); } },
        h('div', { class: 'sys-title' }, isUn ? h('b', { text: 'No system recorded' }) : sysChip(d), isUn ? null : h('span', { class: 'pill', text: d.kind_label }), !isUn && d.feeds_from.length ? h('span', { class: 'muted small', text: 'fed by ' + d.feeds_from.join(', ') }) : null, !isUn && d.feeds_to.length ? h('span', { class: 'muted small', text: 'feeds ' + d.feeds_to.join(', ') }) : null),
        h('div', { class: 'sys-headline', text: d.headline }), bar(d), d.red + d.amber + d.green ? h('div', { class: 'sys-mat', title: 'Maturity of the inputs: red = sheet in the reference Excel, amber = file on SharePoint, green = database table' }, ragBar(d, true), ragCounts(d)) : null,
        h('div', { class: 'sys-stats' }, h('span', {}, h('b', { text: d.sheets }), d.sheets === 1 ? ' sheet' : ' sheets'), h('span', {}, h('b', { text: d.left_to_migrate }), ' left to migrate'), h('span', {}, h('b', { text: d.processes_count }), d.processes_count === 1 ? ' process' : ' processes'), d.via_warehouse ? h('span', {}, h('b', { text: d.via_warehouse }), ' via a warehouse') : null,
          d.manual_hours ? h('span', {}, h('b', { text: num(d.manual_hours) }), ' h/mo manual') : null, h('span', { class: 'muted', text: open ? '▾' : '▸' }))));
    if (open) {
      const det = h('div', { class: 'sys-detail' });
      if (d.opportunity) det.append(h('div', { class: 'opp', text: '▶ ' + d.opportunity }));
      if (!isUn && (d.owning_team || d.contact)) det.append(h('div', { class: 'muted small', text: 'Owned by ' + [d.owning_team, d.contact].filter(Boolean).join(' · ') }));
      const tt = h('table', { class: 'results srctable' }); tt.append(h('thead', {}, h('tr', {}, ['Supplying team', 'Contact', 'Sheets', 'Manual', 'Moving', 'Automated', 'Extract', ''].map(x => h('th', { text: x })))));
      const tbd = h('tbody'); tt.append(tbd);
      for (const tm of d.teams) {
        const k = id + '|' + tm.team, o = IN.openTeams.has(k) || isUn;
        tbd.append(h('tr', { class: 'clickable', onclick: () => { IN.openTeams.has(k) ? IN.openTeams.delete(k) : IN.openTeams.add(k); redraw(); } },
          h('td', {}, h('b', { text: tm.team })), h('td', { text: tm.contact || '' }), h('td', { text: tm.sheets }), h('td', { text: tm.manual }), h('td', { text: tm.moving }), h('td', { text: tm.automated }),
          h('td', { class: 'small', text: tm.extract_methods.map(methodLabel).join(', ') }), h('td', { class: 'muted', text: o ? '▾' : '▸' })));
        if (o) tbd.append(h('tr', { class: 'detail' }, h('td', { colspan: 8 }, sheetRows(d, tm, isUn || true))));
      }
      det.append(tt); c.append(det);
    }
    return c;
  };
  if (IN.sel.size) body.append(h('div', { class: 'bulk-bar' }, h('b', { text: plural(IN.sel.size, 'input') + ' selected' }), h('button', { class: 'primary', text: 'Link to a system…', onclick: () => bulkLinkDialog(Array.from(IN.sel), () => inputsDialog()) }), h('button', { text: 'Clear', onclick: () => { IN.sel.clear(); redraw(); } })));
  const list = h('div', { class: 'sys-cards' });
  if (!r.systems.length) list.append(h('p', { class: 'muted', text: 'No input sheet is linked to a system yet. Link them from the ranked list (tick several, then “Link to a system…”), from an input’s side panel, or ask the decomposer agent to record them.' }));
  for (const d of r.systems) list.append(card(d, 's' + d.id, false));
  if (r.unassigned.sheets) list.append(card(r.unassigned, 'none', true));
  body.append(list);
}

/* ---------- input maturity: red (sheet in the reference Excel) -> amber (file on SharePoint) -> green (database table) ---------- */
const MAT_STAGES = ['red', 'amber', 'green'];
const MAT_HELP = { red: 'A sheet inside the reference Excel workbook the client provided', amber: 'Saved as its own file on SharePoint, where the automations pick it up', green: 'Read straight from a database table' };
const ragWord = s => s.charAt(0).toUpperCase() + s.slice(1);
const matShort = s => (S.schema.maturity_short || {})[s] || s;
const matLabel = s => (S.schema.maturity_labels || {})[s] || s;
function ragPill(stage, where) { return h('span', { class: 'rag rag-' + stage, title: matLabel(stage) + (where ? ': ' + where : '') }, h('i'), matShort(stage)); }
function ragBar(c, nums) {
  const tot = Math.max(1, (c.red || 0) + (c.amber || 0) + (c.green || 0));
  const bar = h('div', { class: 'ragbar', title: `${c.red || 0} red (reference Excel) · ${c.amber || 0} amber (SharePoint) · ${c.green || 0} green (database)` });
  MAT_STAGES.forEach(k => { if (c[k]) bar.append(h('span', { class: 'r-' + k, style: `width:${100 * c[k] / tot}%`, text: nums ? c[k] : '' })); });
  if (!(c.red || c.amber || c.green)) bar.classList.add('empty');
  return bar;
}
function ragCounts(c) { return h('span', { class: 'rag-counts' }, ...MAT_STAGES.map(k => h('span', { title: matLabel(k) }, h('i', { class: 'r-' + k }), c[k] || 0))); }
function ragProgress(c) { return h('div', { class: 'rag-summary' }, h('div', { class: 'big' }, h('b', { text: (c.progress_pct || 0) + '%' }), ' of the way to a database'), ragBar(c, true), h('div', { class: 'legend-k' }, ...MAT_STAGES.map(k => h('span', { title: MAT_HELP[k] }, h('i', { class: 'r-' + k }), `${matShort(k)} ${c[k] || 0}`)), c.incomplete ? h('span', { class: 'warn small', title: 'Amber or green inputs with no SharePoint path / table recorded yet' }, `${c.incomplete} without a location`) : null)); }
async function afterMaturity() {
  if (S.project) await reloadProject(); else if (S.pane.open) loadPane();
  if (S.overview.open) loadOverview();
  if (!$('#modalBackdrop').hidden && $('#modal .inputs-view')) inputsDialog();
}
function matHistoryList(s) {
  const box = h('div', { class: 'mat-history' }, h('div', { class: 'muted small', text: 'Loading history…' }));
  api('GET', '/api/sources/' + s.id + '/maturity').then(r => {
    box.innerHTML = '';
    box.append(h('div', { class: 'section-title small', text: 'Stage history' }));
    for (const x of r.history) {
      const loc = x.location ? Object.entries(x.location).filter(([k]) => k !== 'maturity_system_id').map(([, v]) => v).join(' · ') : '';
      box.append(h('div', { class: 'mat-h ' + (x.direction || '') },
        x.kind === 'moved' ? h('span', { class: 'mh-stages' }, ragPill(x.from), '→', ragPill(x.to)) : (x.kind === 'added' ? h('span', { class: 'mh-stages' }, 'Added as', ragPill(x.to)) : h('span', { class: 'mh-stages' }, 'Details updated', ragPill(x.to))),
        h('span', { class: 'muted small', text: ' ' + (x.at || '').slice(0, 10) + ' · ' + x.by }), x.note ? h('div', { class: 'small', text: x.note }) : null, loc ? h('div', { class: 'muted small', text: loc }) : null));
    }
  }).catch(() => { box.textContent = ''; });
  return box;
}
/* the form: pick the stage, say where the input lives at that stage, add a note */
function maturityForm(s, done) {
  const sel = { stage: s.maturity || 'red' };
  const vals = { workbook: s.maturity_workbook || '', sheet: s.maturity_sheet || '', url: s.maturity_url || '', table: s.db_target || '', connection: s.maturity_connection || '', system: s.maturity_system_id ? String(s.maturity_system_id) : '', note: '' };
  const wrap = h('div', { class: 'matform' }), btns = h('div', { class: 'mat-stages' }), fields = h('div', { class: 'mat-fields' });
  const txt = (key, label, ph) => { const i = h('input', { type: 'text', placeholder: ph || '' }); i.value = vals[key]; i.addEventListener('input', () => { vals[key] = i.value; }); return panelField(label, i); };
  const draw = () => {
    btns.innerHTML = ''; fields.innerHTML = '';
    MAT_STAGES.forEach(k => btns.append(h('button', { type: 'button', class: 'mat-btn r-' + k + (sel.stage === k ? ' on' : '') + (s.maturity === k ? ' current' : ''), title: MAT_HELP[k], onclick: () => { sel.stage = k; draw(); } }, h('i'), h('b', { text: matShort(k) }), h('span', { text: { red: 'sheet in reference Excel', amber: 'file on SharePoint', green: 'database table' }[k] }))));
    if (sel.stage === 'red') fields.append(txt('workbook', 'Reference workbook (file name)', 'e.g. the workbook the client sent'), txt('sheet', 'Sheet (tab) in that workbook'));
    else if (sel.stage === 'amber') fields.append(txt('url', 'SharePoint path or URL of the file', 'https://…sharepoint.com/…/file.xlsx'));
    else {
      const sy = h('select'); sy.append(h('option', { value: '', text: '— not linked —' })); S.systems.forEach(x => sy.append(h('option', { value: String(x.id), text: x.name + ' (' + (x.kind_label || x.kind) + ')' }))); sy.value = vals.system;
      sy.addEventListener('change', () => { vals.system = sy.value; });
      fields.append(txt('table', 'Table (schema.table)', 'e.g. finance.gl_trial_balance'), txt('connection', 'Connection / database / dataset (no passwords)'), panelField('System the table lives in', sy));
    }
    fields.append(txt('note', 'Note (why it moved, what changed)'));
    save.textContent = sel.stage === s.maturity ? 'Save details' : 'Move to ' + matShort(sel.stage);
    save.className = 'primary';
  };
  const save = h('button', { type: 'button' });
  save.addEventListener('click', async () => {
    const body = { stage: sel.stage, note: vals.note || null };
    if (sel.stage === 'red') Object.assign(body, { workbook: vals.workbook || null, sheet: vals.sheet || null });
    else if (sel.stage === 'amber') body.url = vals.url || null;
    else Object.assign(body, { table: vals.table || null, connection: vals.connection || null, system: vals.system || null });
    try {
      const r = await api('PATCH', '/api/sources/' + s.id + '/maturity', body);
      toast(r.result === 'unchanged' ? 'Nothing changed' : (r.result === 'moved' ? `Now ${matShort(r.maturity)}` : 'Details saved') + (r.warnings && r.warnings.length ? ' · ' + r.warnings[0] : ''));
      if (done) await done(r);
    } catch (e) { fail(e); }
  });
  draw();
  wrap.append(btns, fields, h('div', { class: 'row' }, save));
  return wrap;
}
function renderMaturitySection(P, n, s) {
  P.append(h('div', { class: 'section-title', text: 'Maturity (red · amber · green)' }));
  if (s.source_kind === 'eliminated') { P.append(h('p', { class: 'muted small', text: 'This input is eliminated, so it has no stage.' })); return; }
  const box = h('div', { class: 'matbox m-' + s.maturity });
  box.append(h('div', { class: 'hint small', text: 'How far this input has come: a sheet in the reference Excel (red), its own file on SharePoint (amber), or a table read from a database (green).' }));
  if (s.maturity_incomplete) box.append(h('div', { class: 'warn small', text: s.maturity === 'amber' ? 'No SharePoint path recorded yet.' : 'No schema.table recorded yet.' }));
  box.append(maturityForm(s, afterMaturity), matHistoryList(s));
  P.append(box);
}
function maturityDialog(s) {
  const body = h('div', { class: 'matdlg' }, h('div', { class: 'muted small', text: s.project_name ? 'Process: ' + s.project_name : '' }), maturityForm(s, async () => { closeModal(null); await afterMaturity(); }), matHistoryList(s));
  openModal('Maturity: ' + (s.name || '(unnamed input)'), body, []);
}

/* ---------- reusable mappings: node panel section, library and suggestions ---------- */
function kindLabel(k) { return (S.schema.mapping_kind_labels || {})[k] || k; }
function labelChips(labels, onpick) { return h('span', { class: 'labels' }, ...(labels || []).map(l => h('a', { class: 'tagchip', text: '#' + l, onclick: ev => { ev.stopPropagation(); onpick && onpick(l); } }))); }
function covPill(c) {
  const t = { ok: ['✓ no stale keys', 's-ok'], stale: ['✗ stale / unmapped keys', 's-fail'], no_runs: ['check not run yet', 's-none'], no_check: ['no stale-mapping check', 's-none'] }[c.status] || ['', ''];
  return h('span', { class: 'cov ' + t[1], text: t[0] + (c.pass_rate != null ? ` · ${fmtPct(c.pass_rate)} pass` : ''), title: c.last_summary || '' });
}
function renderMappingsSection(P, n) {
  const uses = S.mapUses.get(n.id) || [];
  P.append(h('div', { class: 'section-title', text: 'Reusable mappings' }));
  const ul = h('ul', { class: 'conn-list maps' });
  if (!uses.length) ul.append(h('li', { class: 'muted', text: 'None attached. A mapping (lookup, field mapping, join rule) can be labelled and reused across processes.' }));
  for (const u of uses) ul.append(h('li', {}, h('span', { class: 'pill mp', text: kindLabel(u.kind) }),
    h('a', { text: u.name, title: 'Open in the mapping library', onclick: () => mappingsDialog({ open: u.mapping_id }) }),
    u.role === 'coverage_check' ? h('span', { class: 'pill', text: 'tests this mapping' }) : null, labelChips(u.labels, l => mappingsDialog({ label: l })),
    h('button', { class: 'x', text: '✕', title: 'Detach from this node', onclick: async () => { try { await api('DELETE', '/api/mapping-uses/' + u.id); await reloadProject(n.id); } catch (e) { fail(e); } } })));
  P.append(ul);
  const sug = h('div', { class: 'map-sug' }); P.append(sug);
  P.append(h('div', { class: 'row' }, h('button', { text: '＋ Attach mapping…', onclick: () => attachMappingDialog(n) }),
    h('button', { text: 'New mapping from this node…', onclick: () => mappingFormDialog(null, [n.id], n) })));
  if (n.type === 'process' || n.type === 'check') api('GET', `/api/nodes/${n.id}/mapping-suggestions`).then(r => {
    if (!S.sel || S.sel.id !== n.id) return;
    const ms = r.mappings.slice(0, 2), sim = r.similar_nodes.filter(x => !(x.mapping_ids || []).length).slice(0, 2);
    if (!ms.length && !sim.length) return;
    sug.append(h('div', { class: 'hint', text: 'Looks reusable' }));
    for (const m of ms) sug.append(h('div', { class: 'sug-row' }, h('span', { text: 'Looks like mapping ' }), h('a', { text: m.name, onclick: () => mappingsDialog({ open: m.mapping_id }) }), h('span', { class: 'muted small', text: ' (' + m.reasons[0] + ')' }),
      h('button', { text: 'Attach', onclick: async () => { try { await api('POST', `/api/mappings/${m.mapping_id}/uses`, { node_id: n.id }); await reloadProject(n.id); toast('Attached'); } catch (e) { fail(e); } } })));
    for (const x of sim) sug.append(h('div', { class: 'sug-row muted small' }, 'Similar step in ', h('a', { text: x.process_name + ' › ' + x.title, onclick: () => goTo(x.project_id, x.node_id) }), ' (' + (x.reasons[0] || 'similar') + ')'));
  }).catch(() => { });
}
async function attachMappingDialog(n) {
  let r; try { r = await api('GET', '/api/mappings'); } catch (e) { return fail(e); }
  const have = new Set((S.mapUses.get(n.id) || []).map(u => u.mapping_id));
  const opts = r.mappings.filter(m => !have.has(m.id)).map(m => ({ value: m.id, label: `${m.name}  [${kindLabel(m.kind)}${m.labels.length ? ' · ' + m.labels.map(l => '#' + l).join(' ') : ''}]` }));
  if (!opts.length) { toast('No other mappings in the library yet; create one'); return mappingFormDialog(null, [n.id], n); }
  const fields = [{ key: 'mapping', label: 'Mapping', type: 'select', options: opts }];
  if (n.type === 'check') fields.push({ key: 'role', label: 'This check…', type: 'select', options: [{ value: 'coverage_check', label: 'tests the mapping for stale / unmapped keys' }, { value: 'use', label: 'applies the mapping' }] });
  fields.push({ key: 'note', label: 'Note (optional)' });
  const v = await formModal('Attach a mapping to “' + (n.title || T(n.type).label) + '”', fields, 'Attach');
  if (!v) return;
  try { await api('POST', `/api/mappings/${v.mapping}/uses`, { node_id: n.id, role: v.role || 'use', note: v.note }); await reloadProject(n.id); toast('Mapping attached'); } catch (e) { fail(e); }
}
async function mappingFormDialog(m, nodeIds, fromNode, back) {
  const kinds = Object.entries(S.schema.mapping_kind_labels).map(([value, label]) => ({ value, label }));
  const v = await formModal(m ? 'Edit mapping' : 'New reusable mapping', [
    { key: 'name', label: 'Name', value: m ? m.name : (fromNode ? fromNode.title : ''), placeholder: 'e.g. Product code to reporting category' },
    { key: 'kind', label: 'Kind', type: 'select', options: kinds, value: m ? m.kind : 'lookup' },
    { key: 'labels', label: 'Labels (comma-separated tags, searchable)', value: m ? (m.labels || []).join(', ') : '', placeholder: 'e.g. product, category, finance' },
    { key: 'description', label: 'What it maps', type: 'textarea', value: m ? m.description || '' : (fromNode && fromNode.data ? fromNode.data.description || '' : '') },
    { key: 'definition', label: 'The rule (shape of the lookup / join / field mapping)', type: 'textarea', value: m ? m.definition || '' : (fromNode && fromNode.data ? fromNode.data.business_rules || '' : '') },
    { key: 'reference', label: 'Where it lives (table, file path or repo path)', value: m ? m.reference || '' : '' },
  ], m ? 'Save' : 'Create mapping');
  if (!v) { if (back) mappingsDialog(); return; }
  if (!v.name.trim()) { toast('A mapping needs a name', true); return mappingFormDialog(m, nodeIds, fromNode, back); }
  const body = { name: v.name.trim(), kind: v.kind, labels: v.labels, description: v.description, definition: v.definition, reference: v.reference };
  try {
    if (m) await api('PATCH', '/api/mappings/' + m.id, body); else await api('POST', '/api/mappings', Object.assign(body, { node_ids: nodeIds || [] }));
    toast(m ? 'Mapping saved' : 'Mapping created');
    if (S.project) await reloadProject(S.sel && S.sel.kind === 'node' ? S.sel.id : undefined);
    if (back) mappingsDialog({ open: m ? m.id : undefined });
  } catch (e) { fail(e); if (back) mappingsDialog(); }
}
const MP = { q: '', label: '', kind: '', status: '', reusable: false, open: null, tab: 'library' };
async function mappingsDialog(opts) {
  if (opts) { if (opts.label !== undefined) { MP.label = opts.label; MP.q = ''; } if (opts.open !== undefined) { MP.open = opts.open; MP.q = ''; MP.label = ''; MP.kind = ''; MP.status = ''; MP.reusable = false; } if (opts.tab) MP.tab = opts.tab; }
  const body = h('div', { class: 'mappings-view' });
  const tabs = () => h('div', { class: 'seg-toggle' }, ...[['library', 'Library'], ['suggest', 'Suggestions across processes']].map(([v, l]) => h('button', { class: MP.tab === v ? 'on' : '', text: l, onclick: () => { MP.tab = v; draw(); } })));
  const draw = async () => { body.innerHTML = ''; if (MP.tab === 'suggest') await drawSuggest(); else await drawLibrary(); };
  const drawLibrary = async () => {
    let r; try { r = await api('GET', '/api/mappings?' + new URLSearchParams({ q: MP.q, label: MP.label, kind: MP.kind, status: MP.status, reusable: MP.reusable ? 1 : 0 })); } catch (e) { return fail(e); }
    const keepQ = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.k === 'q';
    body.innerHTML = '';
    const q = h('input', { type: 'search', placeholder: 'Search name, rule, labels, where used…', value: MP.q, 'data-k': 'q' });
    q.addEventListener('input', () => { MP.q = q.value; clearTimeout(q._t); q._t = setTimeout(draw, 250); });
    const kindSel = h('select'); kindSel.append(h('option', { value: '', text: 'All kinds' })); Object.entries(r.kinds).forEach(([k, l]) => kindSel.append(h('option', { value: k, text: l }))); kindSel.value = MP.kind;
    kindSel.addEventListener('change', () => { MP.kind = kindSel.value; draw(); });
    const stSel = h('select'); [['', 'Any check status'], ['stale', 'Stale / unmapped keys'], ['ok', 'No stale keys'], ['no_check', 'No stale-mapping check'], ['no_runs', 'Check not run']].forEach(([v, l]) => stSel.append(h('option', { value: v, text: l }))); stSel.value = MP.status;
    stSel.addEventListener('change', () => { MP.status = stSel.value; draw(); });
    body.append(h('div', { class: 'pane-head' }, tabs(), q, kindSel, stSel,
      h('label', { class: 'chk' }, h('input', { type: 'checkbox', checked: MP.reusable, onchange: e => { MP.reusable = e.target.checked; draw(); } }), ' Used in 2+ processes'),
      h('button', { class: 'primary', text: '＋ New mapping', onclick: () => mappingFormDialog(null, [], null, true) })));
    body.append(h('div', { class: 'chips' }, h('span', { class: 'muted small', text: `${r.summary.total} mapping(s) · ${r.summary.reusable} reused across processes · ${r.summary.stale} with stale / unmapped keys · ${r.summary.without_check} without a stale-mapping check   Labels: ` }),
      ...r.labels.map(l => h('button', { class: 'chip' + (MP.label === l.label ? ' on' : ''), text: `#${l.label} ${l.count}`, onclick: () => { MP.label = MP.label === l.label ? '' : l.label; draw(); } }))));
    const tbl = h('table', { class: 'results srctable maps-table' });
    tbl.append(h('thead', {}, h('tr', {}, ['Mapping', 'Kind', 'Labels', 'Used in', 'Stale-mapping check', ''].map(c => h('th', { text: c })))));
    const tb = h('tbody'); tbl.append(tb);
    for (const m of r.mappings) {
      const open = MP.open === m.id;
      tb.append(h('tr', { class: 'clickable' + (open ? ' sel' : ''), onclick: () => { MP.open = open ? null : m.id; draw(); } },
        h('td', {}, h('b', { text: m.name }), m.description ? h('div', { class: 'muted small', text: m.description }) : null),
        h('td', {}, h('span', { class: 'pill mp', text: m.kind_label })), h('td', {}, labelChips(m.labels, l => { MP.label = l; draw(); })),
        h('td', {}, h('b', { text: m.process_count }), m.process_count === 1 ? ' process ' : ' processes ', ...m.processes.map(p => h('a', { class: 'chip2 link', text: p.name, onclick: ev => { ev.stopPropagation(); goTo(p.id, p.node_ids[0]); } }))),
        h('td', {}, covPill(m.coverage), m.coverage.last_summary ? h('div', { class: 'muted small', text: (m.coverage.last_period || '') + ': ' + m.coverage.last_summary }) : null),
        h('td', { class: 'acts' }, h('button', { text: 'Edit', onclick: ev => { ev.stopPropagation(); mappingFormDialog(m, null, null, true); } }),
          h('button', { class: 'danger-ghost', text: 'Delete', onclick: async ev => { ev.stopPropagation(); if (!confirm('Delete the mapping “' + m.name + '” from the library? Nodes keep working; only the attachment goes.')) return; try { await api('DELETE', '/api/mappings/' + m.id); if (S.project) await reloadProject(); draw(); } catch (e) { fail(e); } } }))));
      if (open) tb.append(h('tr', { class: 'detail' }, h('td', { colspan: 6 }, mappingDetail(m, draw))));
    }
    if (!r.mappings.length) tb.append(h('tr', {}, h('td', { colspan: 6, class: 'muted', text: 'No mappings match. Create one from a step (panel → Reusable mappings) or from the Suggestions tab.' })));
    body.append(h('div', { class: 'pane-table' }, tbl));
    if (keepQ) { const nq = $('input[data-k=q]', body); nq.focus(); nq.setSelectionRange(nq.value.length, nq.value.length); }
  };
  const drawSuggest = async () => {
    let r; try { r = await api('GET', '/api/mappings/candidates'); } catch (e) { return fail(e); }
    body.innerHTML = '';
    body.append(h('div', { class: 'pane-head' }, tabs(), h('span', { class: 'muted', text: `${r.total} candidate(s) across processes` })), h('div', { class: 'hint', text: r.how }));
    for (const c of r.candidates) {
      const free = c.nodes.filter(x => !x.attached);
      body.append(h('div', { class: 'cand' },
        h('div', { class: 'cand-head' }, h('b', { text: c.suggested_name }), h('span', { class: 'muted small', text: ` similarity ${Math.round(c.score * 100)}% · ${c.process_count} processes` })),
        h('ul', { class: 'conn-list' }, ...c.nodes.map(x => h('li', {}, h('span', { class: 'pill t-' + x.type, text: T(x.type).short || T(x.type).label }), h('a', { text: x.process_name + ' › ' + (x.title || '(untitled)'), onclick: () => goTo(x.project_id, x.node_id) }), x.attached ? h('span', { class: 'ok small', text: ' ✓ in a mapping' }) : null))),
        h('div', { class: 'muted small', text: 'Why: ' + c.reasons.join(' · ') }),
        h('div', { class: 'row' },
          c.existing_mapping_id ? h('button', { class: 'primary', text: `Add to “${c.existing_mapping_name}”`, onclick: async () => { try { await api('POST', `/api/mappings/${c.existing_mapping_id}/uses`, { node_ids: free.map(x => x.node_id) }); toast('Attached'); if (S.project) await reloadProject(); draw(); } catch (e) { fail(e); } } })
            : h('button', { class: 'primary', text: 'Create mapping…', onclick: async () => {
              const kinds = Object.entries(S.schema.mapping_kind_labels).map(([value, label]) => ({ value, label }));
              const v = await formModal('New reusable mapping from ' + free.length + ' similar steps', [{ key: 'name', label: 'Name', value: c.suggested_name }, { key: 'kind', label: 'Kind', type: 'select', options: kinds, value: c.suggested_kind }, { key: 'labels', label: 'Labels (comma-separated)', value: c.suggested_labels.join(', ') }], 'Create and attach');
              if (!v || !v.name.trim()) return mappingsDialog({ tab: 'suggest' });
              try { await api('POST', '/api/mappings', { name: v.name.trim(), kind: v.kind, labels: v.labels, node_ids: free.map(x => x.node_id) }); toast('Mapping created'); if (S.project) await reloadProject(); mappingsDialog({ tab: 'library' }); } catch (e) { fail(e); mappingsDialog({ tab: 'suggest' }); } } }),
          h('button', { text: 'Not a match', onclick: async () => { try { await api('POST', '/api/mappings/candidates/dismiss', { node_ids: free.map(x => x.node_id) }); draw(); } catch (e) { fail(e); } } }))));
    }
    if (!r.candidates.length) body.append(h('p', { class: 'muted', text: 'No repeated steps found across processes yet. As more processes are mapped, similar lookups and joins will be suggested here.' }));
  };
  openModal('Reusable mappings', body, [], true);
  draw();
}
function mappingDetail(m, redraw) {
  const box = h('div', { class: 'grp' });
  if (m.definition) box.append(h('pre', { class: 'code', text: m.definition }));
  if (m.reference) box.append(h('div', { class: 'muted small mono', text: 'Lives in: ' + m.reference }));
  const ul = h('ul', { class: 'conn-list' });
  for (const u of m.uses) ul.append(h('li', {}, h('span', { class: 'pill t-' + u.node_type, text: T(u.node_type).short || T(u.node_type).label }), h('a', { text: u.process_name + ' › ' + (u.node_title || '(untitled)'), onclick: () => goTo(u.project_id, u.node_id) }),
    u.role === 'coverage_check' ? h('span', { class: 'pill', text: 'tests this mapping' }) : null,
    h('button', { class: 'x', text: '✕', title: 'Detach', onclick: async () => { try { await api('DELETE', '/api/mapping-uses/' + u.id); if (S.project) await reloadProject(); redraw(); } catch (e) { fail(e); } } })));
  if (!m.uses.length) ul.append(h('li', { class: 'muted', text: 'Not attached to any node yet. Open a step and use “Attach mapping…”.' }));
  box.append(h('div', { class: 'section-title', text: 'Where it is used' }), ul);
  box.append(h('div', { class: 'section-title', text: 'Stale-mapping checks' }));
  if (!m.coverage.checks.length) box.append(h('div', { class: 'muted small', text: 'No check node tests this mapping yet. Attach a check node with “tests the mapping”; it should record unmapped keys, counts and amounts, new keys since last period and unused entries each period (check_mapping_coverage.py in the agent kit).' }));
  for (const c of m.coverage.checks) box.append(h('div', { class: 'cov-row' }, h('a', { text: c.process_name + ' › ' + c.title, onclick: () => goTo(c.project_id, c.node_id) }), ' ', covPill({ status: c.last_result === 'pass' ? 'ok' : c.last_result === 'fail' ? 'stale' : 'no_runs', pass_rate: c.pass_rate, last_summary: c.last_summary }),
    c.last_summary ? h('div', { class: 'muted small', text: (c.last_period || '') + ': ' + c.last_summary }) : null));
  return box;
}

async function init() {
  wire();
  try {
    S.schema = await api('GET', '/api/schema');
    await loadProjects(); await refreshSystems();
    const last = localStorage.getItem('flowkb.lastProject');
    const target = S.projects.find(p => String(p.id) === last) || S.projects[0];
    if (target) await openProject(target.id);
    else { renderPanel(); newProjectDialog(); }
    if (S.schema && S.schema.version && S.schema.version !== APP_JS_VERSION)
      toast('This page\'s script (' + APP_JS_VERSION + ') does not match the server (' + S.schema.version + '). Reload the page; if this stays, clear this site\'s data in the browser.', true);
  } catch (e) {
    // only a failed request means the server was unreachable; anything else is a drawing problem
    fail(new Error((e && (e.status || e.name === 'TypeError' && /fetch|network|load failed/i.test(e.message)) ? 'Could not reach the Flow KB server: ' : 'Flow KB could not draw this screen (script ' + APP_JS_VERSION + '; try reloading the page): ') + (e && e.message)));
    console.error(e);
  }
}
init();
