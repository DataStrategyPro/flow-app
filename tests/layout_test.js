// Self-tests for static/layout.js (the Tidy layout): node tests/layout_test.js. Synthetic graphs only.
const assert = require('assert');
const L = require('../static/layout.js');

let seed = 7; const rnd = () => (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;
const mk = (id, type, h) => ({ id, type, x: 0, y: 0, w: 220, h: h || 72 });
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

function graph(nIn, nStep, nCheck, nVal, withSys) {
  const nodes = [], edges = [], systems = [];
  for (let i = 0; i < nIn; i++) nodes.push(mk('i' + i, 'input', 80 + (i % 3) * 30));
  for (let i = 0; i < nStep; i++) nodes.push(mk('s' + i, 'process', 90));
  for (let i = 0; i < nCheck; i++) nodes.push(mk('c' + i, 'check', 70));
  nodes.push(mk('o', 'output', 80), mk('d', 'delivery', 70));
  for (let i = 0; i < nIn; i++) edges.push({ s: 'i' + i, t: 's' + Math.min(nStep - 1, Math.floor(i / 3)) });
  for (let i = 1; i < nStep; i++) edges.push({ s: 's' + (i - 1), t: 's' + i });
  for (let i = 0; i < nCheck; i++) { edges.push({ s: 's' + (nStep - 1), t: 'c' + i }); edges.push({ s: 'c' + i, t: 'o' }); }
  if (!nCheck) edges.push({ s: 's' + (nStep - 1), t: 'o' });
  edges.push({ s: 'o', t: 'd' });
  for (let i = 0; i < nVal; i++) { nodes.push(mk('v' + i, 'human_validation', 110)); edges.push({ s: 'v' + i, t: i % 2 ? 's' + (i % nStep) : 'i' + (i % nIn) }); }
  if (withSys) for (let k = 0; k < 4; k++) systems.push({ id: 'sys:' + k, w: 176, h: 46, inputs: Array.from({ length: nIn }, (_, i) => i).filter(i => i % 5 === k).map(i => 'i' + i), feeds: [] });
  return { nodes, edges, systems };
}
const rects = (g, lay) => [...g.nodes, ...g.systems].filter(n => lay.pos[n.id]).map(n => ({ id: n.id, type: n.type || 'system', x: lay.pos[n.id].x, y: lay.pos[n.id].y, w: n.w, h: n.h }));

// 1. no overlaps, deterministic, everything placed, across random shapes
for (let t = 0; t < 40; t++) {
  const g = graph(2 + Math.floor(rnd() * 20), 1 + Math.floor(rnd() * 9), Math.floor(rnd() * 14), Math.floor(rnd() * 12), rnd() > 0.3);
  const lay = L.compute(Object.assign({ aspect: 1.7 }, g)), again = L.compute(Object.assign({ aspect: 1.7 }, g));
  assert.deepStrictEqual(lay.pos, again.pos, 'layout is deterministic');
  const r = rects(g, lay);
  assert.strictEqual(r.length, g.nodes.length + g.systems.filter(s => s.inputs.length).length, 'every node placed');
  for (let i = 0; i < r.length; i++) for (let j = i + 1; j < r.length; j++) assert(!overlap(r[i], r[j]), `overlap ${r[i].id} ${r[j].id} in case ${t}`);
}

// 2. a rank with many nodes wraps into sub-columns: the graph is much shorter than one tall column
{
  const g = graph(14, 4, 12, 0, false);
  const lay = L.compute(Object.assign({ aspect: 1.7 }, g)), r = rects(g, lay);
  const checkXs = new Set(r.filter(q => q.type === 'check').map(q => q.x)), inXs = new Set(r.filter(q => q.type === 'input').map(q => q.x));
  assert(checkXs.size >= 2, '12 checks wrap into 2 or more columns');
  assert(inXs.size >= 2, '14 inputs wrap into 2 or more columns');
  const naive = 14 * (80 + 30) + 14 * 22; assert(lay.height < naive * 0.7, `height ${lay.height} well under one column (${naive})`);
  // a rank with 3 nodes does not wrap
  const small = graph(3, 2, 3, 0, false), l2 = L.compute(Object.assign({ aspect: 1.7 }, small)), r2 = rects(small, l2);
  assert.strictEqual(new Set(r2.filter(q => q.type === 'check').map(q => q.x)).size, 1);
}

// 3. human validations sit in a band above the whole flow, over the node they validate; verifications above them
{
  const g = graph(6, 4, 3, 4, false); g.nodes.push(mk('ver', 'verification', 70)); g.nodes.find(n => n.id === 'ver').partner = 's1';
  const lay = L.compute(Object.assign({ aspect: 1.7 }, g)), r = rects(g, lay);
  const flowTop = Math.min(...r.filter(q => ['input', 'process', 'output', 'check', 'delivery'].includes(q.type)).map(q => q.y));
  for (const v of r.filter(q => q.type === 'human_validation')) assert(v.y + v.h <= flowTop, 'validation above the flow');
  const ver = r.find(q => q.id === 'ver'), vals = r.filter(q => q.type === 'human_validation');
  assert(ver.y + ver.h <= Math.min(...vals.map(v => v.y)), 'verification band is above the validation band');
  const target = r.find(q => q.id === 's1'), v1 = r.find(q => q.id === 'v1');   // v1 validates s1
  assert.strictEqual(v1.x, target.x, 'validation is aligned with the step it validates');
}

// 4. source systems: left of every input, one node per system, level with their inputs
{
  const g = graph(10, 3, 0, 0, true), lay = L.compute(Object.assign({ aspect: 1.7 }, g)), r = rects(g, lay);
  const minIn = Math.min(...r.filter(q => q.type === 'input').map(q => q.x));
  const sys = r.filter(q => q.type === 'system'); assert.strictEqual(sys.length, 4);
  for (const s of sys) assert(s.x + s.w <= minIn, 'system left of the inputs');
  // chain: a system that feeds another sits further left
  const ps = L.placeSystems([{ id: 'a', w: 176, h: 46, inputs: ['i'], feeds: ['b'] }, { id: 'b', w: 176, h: 46, inputs: ['i'], feeds: [] }], id => ({ x: 500, y: 100, w: 220, h: 72 }), 500);
  assert(ps.a.x < ps.b.x && ps.b.x + 176 <= 500, 'a feeds b: a is further left');
  // two systems feeding the same input do not overlap
}

// 5. a graph with nothing in it and one with a lone node
assert.deepStrictEqual(L.compute({ nodes: [], edges: [], systems: [] }).pos, {});
assert.strictEqual(Object.keys(L.compute({ nodes: [mk('x', 'input')], edges: [], systems: [] }).pos).length, 1);
// an unknown node type is laid out with the flow, not left behind
{ const l = L.compute({ nodes: [mk('a', 'input'), mk('b', 'mystery'), mk('c', 'process')], edges: [{ s: 'a', t: 'b' }, { s: 'b', t: 'c' }], systems: [] }); assert(l.pos.a.x < l.pos.b.x && l.pos.b.x < l.pos.c.x); }
console.log('layout tests passed');
