// Detail levels (semantic zoom): decided from the scenario's structure, deterministically.
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { renderSVG } = require('../src/render2d.js');

const load = (f) => { const r = dsl.compile(require(path.join(__dirname, 'fixtures', f))); assert.deepEqual(r.errors, []); return { m: r.model, L: engine.layout(r.model) }; };

test('nested actors that hold actors become smaller frames inside their parent', () => {
  const { L } = load('nested.json');
  assert.deepEqual(Object.keys(L.subs).sort(), ['cpool', 'eng']);
  assert.equal(L.subs.eng.parent, 'A');
  assert.equal(L.subs.cpool.parent, 'eng');
  assert.ok(L.subs.cpool.s < L.subs.eng.s && L.subs.eng.s < 1);
  // a sub frame lies inside its parent
  const e = L.subs.eng, c = L.subs.cpool, a = L.blocks.A;
  assert.ok(c.x >= e.x && c.y >= e.y && c.x + c.w <= e.x + e.w + 1e-9 && c.y + c.h <= e.y + e.h + 1e-9);
  assert.ok(e.x >= a.x && e.y >= a.y && e.x + e.w <= a.x + a.w + 1e-9 && e.y + e.h <= a.y + a.h + 1e-9);
});

test('a flat scenario has no nested frames', () => {
  const { L } = load('demo.json');
  assert.deepEqual(Object.keys(L.subs), []);
});

test('each step zooms onto the deepest frame all its action is in; the result shows the whole scene', () => {
  const { m, L } = load('nested.json');
  assert.deepEqual(L.focus.map((f) => (f ? f.id : '-')), ['-', '-', '-', '-', 'eng', 'eng', 'eng', 'eng', '-']);
  assert.equal(L.focus.length, m.steps.length + 1);
  // the same layout twice: the same focus (deterministic)
  assert.deepEqual(engine.layout(m).focus, L.focus);
});

test('frames carry the view and the scale of every entity', () => {
  const { m, L } = load('nested.json');
  const fr = engine.frameAt(m, L, 6);
  assert.equal(fr.zoom, 'eng');
  assert.deepEqual(fr.view, { x: L.subs.eng.x, y: L.subs.eng.y, w: L.subs.eng.w, h: L.subs.eng.h });
  const by = Object.fromEntries(fr.ents.map((e) => [e.id, e]));
  assert.equal(by.A.s, 1);
  assert.equal(by.mf.s, L.subs.eng.s);
  assert.equal(by.job.s, L.subs.cpool.s);
  assert.ok(by.eng.frame && by.cpool.frame);
  // half-way through step 4 the view is between the whole scene and eng's frame
  const mid = engine.frameAt(m, L, 3 + engine.TRANSITION / 2).view;
  assert.ok(mid.w < L.bounds.w && mid.w > L.subs.eng.w);
});

test('2D: zooms its viewBox onto the frame, draws nested frames scaled, or the whole scene when asked', () => {
  const { m, L } = load('nested.json');
  const fr = engine.frameAt(m, L, 6);
  const svg = renderSVG(m, L, fr);
  const vb = svg.match(/viewBox="([^"]+)"/)[1].split(' ').map(Number);
  const W = L.bounds.w * 64 + 80;
  assert.ok(vb[2] < W * 0.7, 'zoomed in');   // the view keeps the scene's proportions: a wide, low scene zooms less
  assert.match(svg, /data-id="eng" data-sub="1"[^>]*scale\(0\.42\)/);
  const whole = renderSVG(m, L, fr, { zoom: false }).match(/viewBox="([^"]+)"/)[1].split(' ').map(Number);
  assert.equal(whole[2], Math.round(W * 10) / 10);
  // by hand
  const hand = renderSVG(m, L, fr, { viewBox: { x: 10, y: 20, w: 300, h: 200 } });
  assert.match(hand, /viewBox="10 20 300 200"/);
});

test('grouping: an actor with what is at it or only it uses, in a thin frame; shared things in a row of their own', () => {
  const sc = {
    dsl: 'execviz/1', id: 'G-1', kind: 'normal', title: 't', initial: 'A — node.',
    actors: [{ id: 'A', type: 'node', name: 'A' }, { id: 'c', type: 'component', name: 'c', in: 'A' },
      { id: 't1', type: 'thread', name: 't1', in: 'A' }, { id: 't2', type: 'thread', name: 't2', in: 'A' }],
    objects: [{ id: 'own', type: 'counter', name: 'own', at: 't2' }, { id: 'buf', type: 'state', name: 'buf', at: 'A' },
      { id: 'log', type: 'log', name: 'log', at: 'A' }],
    links: [{ type: 'refers', from: 't1', to: 'buf' }, { type: 'refers', from: 't1', to: 'log' }, { type: 'refers', from: 't2', to: 'log' }],
    steps: [{ text: 'x', result: true, ops: [{ op: 'success', text: 'ok', at: 'own' }] }],
  };
  const r = dsl.compile(sc); assert.deepEqual(r.errors, []);
  const L = engine.layout(r.model);
  assert.deepEqual(Object.keys(L.groups).sort(), ['t1', 't2']);           // c has nothing of its own: no frame
  const P = (id) => L.slotPos[id + '@A'];
  const inside = (id, g) => { const b = L.groups[g]; return P(id).x > b.x && P(id).x < b.x + b.w && P(id).y > b.y && P(id).y < b.y + b.h; };
  assert.ok(inside('t1', 't1') && inside('buf', 't1'), 'buf is used by t1 only');
  assert.ok(inside('t2', 't2') && inside('own', 't2'), 'own is at t2');
  assert.ok(!inside('log', 't1') && !inside('log', 't2'), 'log is shared');
  assert.ok(P('log').y > Math.max(P('own').y, P('buf').y), 'shared things below the groups');
  assert.ok(P('c').x < P('t1').x || P('c').y < P('t1').y, 'a component before the threads');
});

test('the other run: its links and messages, and links to dimmed entities, are not drawn', () => {
  const sc = {
    dsl: 'execviz/1', id: 'G-2', kind: 'bug', title: 't', initial: 'A — node.',
    baseline: { name: 'b' }, alternatives: [{ id: 'fix', name: 'f', kind: 'normal' }],
    actors: [{ id: 'A', type: 'node', name: 'A' }, { id: 't', type: 'thread', name: 't', in: 'A' }],
    objects: [{ id: 'x', type: 'state', name: 'x', at: 'A' }],
    steps: [
      { baseline: { text: 'a', ops: [{ op: 'set', id: 'x', state: 's' }] },
        fix: { text: 'b', ops: [{ op: 'create', id: 'q', type: 'state', name: 'q', at: 't' }, { op: 'link', type: 'refers', from: 't', to: 'q', id: 'tq' }] } },
      { baseline: { text: 'c', result: true, ops: [{ op: 'violation', text: 'v', at: 'x' }] },
        fix: { text: 'd', result: true, ops: [{ op: 'success', text: 's', at: 'q' }] } },
    ],
  };
  const r = dsl.compile(sc); assert.deepEqual(r.errors, []);
  const base = r.model.alt.models.baseline, fix = r.model.alt.models.fix;
  const L = engine.layout(r.model);
  const fb = engine.frameAt(base, L, 2), ff = engine.frameAt(fix, L, 2);
  assert.ok(fb.ents.some((e) => e.id === 'q' && e.ghost), 'q is shown dimmed in the baseline');
  assert.ok(!fb.links.some((l) => l.id === 'tq'), 'but not its link');
  assert.ok(ff.links.some((l) => l.id === 'tq'), 'the fix draws it');
});

test('shapes: the kind\'s square tile fits inside the top face of every flat shape, with a margin', () => {
  const S = engine.shapes, r = 0.45;
  const flat = ['lock', 'counter', 'log', 'storage', 'snapshot', 'future', 'state', 'record', 'value', 'transaction'];
  for (const type of flat) {
    const shape = S.of('object', type), top = shape === 'box' ? [[-r, -r], [r, -r], [r, r], [-r, r]] : S.top(shape, r);
    const half = S.square(top);
    const tile = shape === 'box' ? r * 2 * 0.6 / 2 : half * 0.88;   // the 3D renderer's tile (half its side)
    assert.ok(tile <= half * 0.9 + 1e-9, `${type}: tile within the top face`);
    assert.ok(tile >= r * 0.45, `${type} (${shape}): the tile is not tiny (${tile.toFixed(3)} of ${r})`);
    // every corner of the tile strictly inside the polygon
    for (const [x, z] of [[tile, tile], [-tile, tile], [tile, -tile], [-tile, -tile]]) {
      let sign = 0;
      for (let i = 0; i < top.length; i++) {
        const [ax, az] = top[i], [bx, bz] = top[(i + 1) % top.length];
        const c = Math.sign((bx - ax) * (z - az) - (bz - az) * (x - ax));
        if (!sign) sign = c; else assert.equal(c, sign, `${type}: corner ${x.toFixed(2)},${z.toFixed(2)} outside`);
      }
    }
  }
  // no round shapes, and kinds that differ look different
  assert.notEqual(S.of('actor', 'thread'), S.of('actor', 'component'));
  assert.equal(new Set(['lock', 'counter', 'log', 'state'].map((t) => S.of('object', t))).size, 4);
});

test('grouping: each kind of actor is a band of its own; kinds never share a row', () => {
  const actors = [{ id: 'A', type: 'node', name: 'A' }];
  const kinds = ['thread', 'component', 'thread', 'service', 'thread', 'component', 'timer'];
  kinds.forEach((k, i) => actors.push({ id: 'a' + i, type: k, name: 'a' + i, in: 'A' }));
  const sc = { dsl: 'execviz/1', id: 'G-3', kind: 'normal', title: 't', initial: 'A — node.', actors,
    objects: [{ id: 'o', type: 'state', name: 'o', at: 'a0' }],
    steps: [{ text: 'x', result: true, ops: [{ op: 'success', text: 'ok', at: 'o' }] }] };
  const r = dsl.compile(sc); assert.deepEqual(r.errors, []);
  const L = engine.layout(r.model);
  const rows = {};
  kinds.forEach((k, i) => { const y = L.slotPos['a' + i + '@A'].y.toFixed(2); (rows[y] = rows[y] || new Set()).add(k); });
  for (const [y, ks] of Object.entries(rows)) assert.equal(ks.size, 1, `row ${y}: ${[...ks]}`);
  const yOf = (k) => Math.min(...kinds.map((kk, i) => (kk === k ? L.slotPos['a' + i + '@A'].y : Infinity)));
  assert.ok(yOf('component') < yOf('thread'), 'components before threads');
});

test('layout: the most compact shape; frames flat or standing; kinds well apart; the same every time', () => {
  const { m, L } = load('grouping.json');
  const P = (id) => L.slotPos[id + '@A'];
  // the components lie flat in one row, the three threads stand (the actor above its thing), side by side
  assert.equal(P('g1').y, P('lk').y); assert.ok(P('lk').x > P('g1').x);
  assert.equal(P('g1').y, P('g2').y);
  for (const [a, o] of [['rpc', 'buf'], ['S', 'ringS']]) { assert.equal(P(a).x, P(o).x); assert.ok(P(o).y > P(a).y, `${o} below ${a}`); }
  assert.equal(P('rpc').y, P('ap').y); assert.equal(P('ap').y, P('S').y);
  // more compact than every frame lying flat in a row of three (11.3 x 8.7 before)
  assert.ok(L.blocks.A.w * L.blocks.A.h < 0.9 * 11.3 * 8.7, `area ${L.blocks.A.w * L.blocks.A.h}`);
  // the gap between the components' band and the threads' band is wider than between two frames of a band
  const G = L.groups;
  const inBand = G.g2.x - (G.g1.x + G.g1.w), between = G.rpc.y - (G.g1.y + G.g1.h);
  assert.ok(between > 2.5 * inBand, `${between} vs ${inBand}`);
  // deterministic
  assert.deepEqual(engine.layout(m).slotPos, L.slotPos);
});

test('happens-before: a wake is caused by the last change of what it waited on, made by another actor', () => {
  const { m } = load('grouping.json');
  const hb = m.alt.models.after.hb, lane = (i) => hb.events[i].lane;
  const cross = hb.edges.filter((e) => e.type !== 'po').map((e) => `${lane(e.from)}>${lane(e.to)}:${e.type}`);
  assert.ok(cross.includes('ap>rpc:sync'), 'apply frees ring F, raft RPC wakes: ' + cross);
  assert.ok(cross.includes('S>ap:sync'), 'release -> acquire');
  assert.ok(cross.includes('K>rpc:msg'));
});

test('ownership frames never overlap each other, in every scenario', () => {
  const fs = require('fs');
  const files = fs.readdirSync(path.join(__dirname, 'fixtures')).map((f) => path.join(__dirname, 'fixtures', f));
  const sd = path.join(__dirname, '..', 'scenarios');
  if (fs.existsSync(sd)) fs.readdirSync(sd).filter((f) => f.endsWith('.json') && !f.endsWith('.src.json')).forEach((f) => files.push(path.join(sd, f)));
  for (const f of files) {
    let r; try { r = dsl.compile(JSON.parse(fs.readFileSync(f, 'utf8'))); } catch (e) { continue; }
    if (r.errors.length) continue;
    const G = Object.entries(engine.layout(r.model).groups);
    for (let i = 0; i < G.length; i++) for (let j = i + 1; j < G.length; j++) {
      const [ia, a] = G[i], [ib, b] = G[j];
      if (a.parent !== b.parent) continue;
      const cross = a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
      assert.ok(!cross, `${path.basename(f)}: frames ${ia} and ${ib} overlap`);
    }
  }
});

test('timeline: a link there from the start shows up with its first step; the other run\'s things when that run makes them', () => {
  const { m, L } = load('grouping.json');
  const base = m.alt.models.baseline;
  const at = (pos) => engine.frameAt(base, L, pos);
  assert.equal(at(0).links.filter((l) => l.alpha > 0.01).length, 0, 'nothing linked before step 1');
  const own = (fr) => fr.links.find((l) => l.from === 'rpc' && l.to === 'buf');
  assert.ok(own(at(0.6)) && own(at(0.6)).alpha > 0.5, 'rpc owns its buffer from step 1');
  assert.ok(!at(0.6).links.some((l) => l.from === 'ap' && l.to === 'rf'), 'apply drains ring F only from step 3');
  assert.ok(at(2.6).links.some((l) => l.from === 'ap' && l.to === 'rf'));
  // the apply queue is made in the 5th step of "after": in the baseline it is not there before that step
  assert.ok(!at(3.6).ents.some((e) => e.id === 'aq'), 'no ghost before the step');
  assert.ok(at(4.8).ents.some((e) => e.id === 'aq' && e.ghost));
});

test('layout: a band with frames frames every actor of it, all alike, in one row unless it is very wide', () => {
  const { L } = load('bands.json');
  const P = (id) => L.slotPos[id + '@N'];
  const threads = ['rpc', 'S', 'F', 'P'];
  for (const t of threads) assert.ok(L.groups[t], `${t} has a frame, things of its own or not`);
  const sizes = new Set(threads.map((t) => `${L.groups[t].w.toFixed(3)}x${L.groups[t].h.toFixed(3)}`));
  assert.equal(sizes.size, 1, 'one size: ' + [...sizes]);
  assert.equal(new Set(threads.map((t) => P(t).y.toFixed(3))).size, 1, 'four threads in one row');
  assert.ok(threads.every((t, i) => !i || P(t).x > P(threads[i - 1]).x), 'in their order');
  assert.equal(P('rS').x, P('S').x); assert.ok(P('rS').y > P('S').y, 'standing frames: the ring under its stripe');
  // seven threads: still one size of frame, wrapped into two rows of a grid
  const sc = require('./fixtures/bands.json'), more = JSON.parse(JSON.stringify(sc));
  for (let i = 0; i < 3; i++) more.actors.push({ id: 'x' + i, type: 'thread', name: 'x' + i, in: 'N' });
  const r = dsl.compile(more); assert.deepEqual(r.errors, []);
  const L2 = engine.layout(r.model), ys = new Set(['rpc', 'S', 'F', 'P', 'x0', 'x1', 'x2'].map((t) => L2.slotPos[t + '@N'].y.toFixed(3)));
  assert.equal(ys.size, 2);
});

test('layout: frames and bands do not depend on threads: services, timers, components, nodes in a cluster', () => {
  const { L } = load('nothreads.json');
  assert.deepEqual(Object.keys(L.subs).sort(), ['n1', 'n2'], 'nodes inside the cluster are frames of their own');
  const P = (id, c) => L.slotPos[id + '@' + c];
  // services with things of their own: frames, of one size in a band, in one row
  for (const s of ['api1', 'wal1', 'api2', 'wal2', 'tm1', 'tm2']) assert.ok(L.groups[s], s + ' has a frame');
  assert.equal(L.groups.api1.w.toFixed(3) + 'x' + L.groups.api1.h.toFixed(3), L.groups.wal1.w.toFixed(3) + 'x' + L.groups.wal1.h.toFixed(3));
  assert.equal(P('api1', 'n1').y, P('wal1', 'n1').y);
  // a band of its own per kind: services, then the component, the timer, the client
  const y = (id) => P(id, 'n1').y;
  assert.ok(y('api1') < y('cmp1') && y('cmp1') < y('tm1') && y('tm1') < y('cl1'), 'kind by kind');
  // things placed in a thing (segments in a log) stand right after it, inside its owner's frame
  assert.ok(P('wal1', 'n1').x === P('log1', 'n1').x && y('log1') < y('seg1') && y('seg1') < y('seg2'));
  // the shared store: in the cluster, below the nodes
  assert.ok(P('db', 'C') && P('db', 'C').y > L.subs.n1.y + L.subs.n1.h);
});

test('layout: an actor that changes a thing ("by") uses it: linked by one and changed by another, it is shared', () => {
  const sc = {
    dsl: 'execviz/1', id: 'BY-USE', kind: 'bug', title: 'by', initial: 'N — нода.',
    actors: [{ id: 'N', type: 'node', name: 'N' }, { id: 'c', type: 'component', name: 'c', in: 'N' }, { id: 't1', type: 'thread', name: 't1', in: 'c' }, { id: 't2', type: 'thread', name: 't2', in: 'c' }],
    objects: [{ id: 'st', type: 'storage', name: 'st', at: 'c' }, { id: 'q', type: 'counter', name: 'q', at: 'c' }],
    steps: [
      { text: 'a', ops: [{ op: 'link', type: 'refers', from: 't1', to: 'st' }, { op: 'link', type: 'refers', from: 't1', to: 'q' }] },
      { text: 'b', result: true, ops: [{ op: 'set', id: 'st', state: 'x', by: 't2' }, { op: 'violation', at: ['st'], text: 'x' }] }
    ]
  };
  const r = dsl.compile(sc); assert.deepEqual(r.errors, []);
  const L = engine.layout(r.model), P = (id) => L.slotPos[id + '@c'];
  const inside = (id, g) => { const f = L.groups[g], p = P(id); return p.x > f.x && p.x < f.x + f.w && p.y > f.y && p.y < f.y + f.h; };
  assert.equal(P('t1').y, P('t2').y, 'the threads in one row');
  assert.ok(inside('q', 't1'), 'q, used by t1 alone, is in its frame');
  assert.ok(!inside('st', 't1') && !inside('st', 't2'), 'st, linked by t1 and changed by t2, is in no frame');
  assert.ok(P('st').y > L.groups.t1.y + L.groups.t1.h, 'the shared one below the frames');
});
