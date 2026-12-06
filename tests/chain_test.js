// Self-tests for FlowLayout.chain (the process chain view, 3.5.0): node tests/chain_test.js. Synthetic graphs only.
const assert = require('assert');
const L = require('../static/layout.js');
const P = (id, w, h) => ({ id, w: w || 250, h: h || 112 });
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
function noOverlap(lay, items) {
  const r = items.map(it => Object.assign({ id: it.id, w: it.w, h: it.h }, lay.pos[it.id]));
  for (let i = 0; i < r.length; i++) for (let j = i + 1; j < r.length; j++) assert(!overlap(r[i], r[j]), `${r[i].id} overlaps ${r[j].id}`);
}

// a simple chain reads left to right
{
  const procs = [P('dash'), P('model'), P('extract')];
  const lay = L.chain({ procs, links: [{ s: 'extract', t: 'model' }, { s: 'model', t: 'dash' }] });
  assert.deepStrictEqual([lay.rank.extract, lay.rank.model, lay.rank.dash], [0, 1, 2]);
  assert(lay.pos.extract.x < lay.pos.model.x && lay.pos.model.x < lay.pos.dash.x, 'left to right');
  assert.deepStrictEqual(lay.orphans, []); assert.deepStrictEqual(lay.back, []);
  // a straight chain stays on one level
  assert(Math.abs(lay.pos.extract.y - lay.pos.dash.y) < 1, 'straight chain is level');
  noOverlap(lay, procs);
}
// expanded processes are bigger boxes; the next column starts after the widest one
{
  const procs = [P('a', 900, 400), P('b'), P('c')];
  const lay = L.chain({ procs, links: [{ s: 'a', t: 'b' }, { s: 'a', t: 'c' }] });
  assert(lay.pos.b.x >= lay.pos.a.x + 900, 'after the expanded box');
  assert.strictEqual(lay.pos.b.x, lay.pos.c.x);
  noOverlap(lay, procs);
}
// a longest path decides the rank (a -> b -> c and a -> c: c is in column 2)
{
  const procs = [P('a'), P('b'), P('c')];
  const lay = L.chain({ procs, links: [{ s: 'a', t: 'c' }, { s: 'a', t: 'b' }, { s: 'b', t: 'c' }] });
  assert.strictEqual(lay.rank.c, 2);
}
// a loop: one link is a back link, everything is still placed, nothing overlaps
{
  const procs = [P('a'), P('b'), P('c'), P('d')];
  const links = [{ s: 'a', t: 'b' }, { s: 'b', t: 'c' }, { s: 'c', t: 'a' }, { s: 'c', t: 'd' }];
  const lay = L.chain({ procs, links });
  assert.strictEqual(lay.back.length, 1);
  assert.deepStrictEqual(links[lay.back[0]], { s: 'c', t: 'a' });
  for (const p of procs) assert(lay.pos[p.id], 'placed ' + p.id);
  noOverlap(lay, procs);
  const self = L.chain({ procs: [P('x')], links: [{ s: 'x', t: 'x' }] });
  assert.deepStrictEqual(self.back, [0]);
}
// orphans sit in rows below the chain
{
  const procs = [P('a'), P('b'), P('o1'), P('o2'), P('o3', 600, 300)];
  const lay = L.chain({ procs, links: [{ s: 'a', t: 'b' }] });
  assert.deepStrictEqual(lay.orphans, ['o1', 'o2', 'o3']);
  const chainBottom = Math.max(lay.pos.a.y + 112, lay.pos.b.y + 112);
  for (const id of lay.orphans) assert(lay.pos[id].y > chainBottom, id + ' below the chain');
  assert(lay.orphanTop > chainBottom);
  noOverlap(lay, procs);
  // only orphans (a site with no links yet): a grid, nothing overlaps
  const many = Array.from({ length: 9 }, (_, i) => P('p' + i));
  const g = L.chain({ procs: many, links: [] });
  assert.strictEqual(g.orphans.length, 9); noOverlap(g, many);
  assert(g.width < 1500, 'orphans wrap into rows');
}
// upstream nodes sit left of the first column, level with what they feed, without overlapping
{
  const procs = [P('a'), P('b'), P('c')];
  const ups = [{ id: 'sys:1', w: 170, h: 46, col: -2, targets: ['a'] }, { id: 'sys:2', w: 170, h: 46, col: -2, targets: ['c'] },
               { id: 'sh:1', w: 200, h: 54, col: -1, targets: ['a', 'c'] }];
  const lay = L.chain({ procs, links: [{ s: 'a', t: 'b' }], upstream: ups });
  const firstX = Math.min(lay.pos.a.x, lay.pos.c.x);
  for (const u of ups) assert(lay.pos[u.id].x + u.w <= firstX, u.id + ' left of the processes');
  assert(lay.pos['sys:1'].x + 170 <= lay.pos['sh:1'].x, 'col -2 is left of col -1');
  noOverlap(lay, procs.concat(ups));
  assert(lay.pos.a.x >= 40 && lay.pos['sys:1'].x >= 40, 'normalised to the padding');
}
// empty input
{
  const lay = L.chain({ procs: [], links: [] });
  assert.deepStrictEqual(lay.pos, {});
}
// random graphs: never overlap, every process placed
{
  let seed = 11; const rnd = () => (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;
  for (let t = 0; t < 40; t++) {
    const n = 2 + Math.floor(rnd() * 14), procs = [];
    for (let i = 0; i < n; i++) procs.push(P('p' + i, rnd() < 0.2 ? 400 + rnd() * 600 : 250, rnd() < 0.2 ? 200 + rnd() * 400 : 112));
    const links = [];
    for (let i = 0; i < n * 1.2; i++) { const a = Math.floor(rnd() * n), b = Math.floor(rnd() * n); if (a !== b) links.push({ s: 'p' + a, t: 'p' + b }); }
    const lay = L.chain({ procs, links });
    for (const p of procs) assert(lay.pos[p.id], 'placed');
    noOverlap(lay, procs);
    for (const [i, l] of links.entries()) if (!lay.back.includes(i) && lay.rank[l.s] != null) assert(lay.rank[l.t] > lay.rank[l.s], 'forward links go right');
  }
}
console.log('chain layout tests passed');
