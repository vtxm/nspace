// The execution graph (happens-before) the compiler derives, the claims it checks, and its picture.
const test = require('node:test');
const assert = require('node:assert');
const dsl = require('../src/dsl.js');
const { renderHB, geometry } = require('../src/hb.js');

const base = (steps, claims, kind = 'proof') => ({
  dsl: 'execviz/1', kind, title: 't', claims,
  actors: [{ id: 'A', type: 'node' }, { id: 'B', type: 'node' }, { id: 't1', type: 'thread', in: 'A' }, { id: 't2', type: 'thread', in: 'A' }],
  objects: [{ id: 'x', type: 'value', at: 'A', state: '0' }, { id: 'f', type: 'future', at: 'A', state: 'pending' }, { id: 'm', type: 'lock', at: 'A', state: 'free' }],
  steps
});

test('edges: program order per actor, message send -> receipt, release -> acquire, completion -> wake, "after"', () => {
  const r = dsl.compile(base([
    { text: 's1', ops: [{ op: 'acquire', by: 't1', lock: 'm', ev: 'a1' }, { op: 'set', id: 'x', state: '1', by: 't1', ev: 'w' }, { op: 'release', by: 't1', lock: 'm', ev: 'r1' }] },
    { text: 's2', ops: [{ op: 'acquire', by: 't2', lock: 'm', ev: 'a2' }, { op: 'send', from: 't2', to: 'B', id: 'q', label: 'q' }] },
    { text: 's3', ops: [{ op: 'wait', by: 'B', on: 'f' }, { op: 'complete', id: 'f', by: 't1', ev: 'done' }, { op: 'wake', by: 'B', on: 'f', ev: 'woke' }] },
    { text: 's4', ops: [{ op: 'set', id: 'x', state: '2', by: 't2', after: 'done', ev: 'cont' }, { op: 'success', text: 'ok' }] }
  ], [
    { id: 'C1', text: 'write before the second lock owner', before: ['w', 'a2'] },
    { id: 'C2', text: 'the message arrives after the write', before: ['w', 'recv:q'] },
    { id: 'C3', text: 'the completion wakes B', before: ['done', 'woke'] },
    { id: 'C4', text: 'continuation after completion', before: ['done', 'cont'] }
  ]));
  assert.deepEqual(r.errors, []);
  const { hb } = r.model;
  const types = new Set(hb.edges.map((e) => e.type));
  for (const t of ['po', 'msg', 'sync', 'after']) assert.ok(types.has(t), t);
  assert.equal(hb.events[hb.names.w].lane, 't1');           // "by": the doer's lane, not where x lives
  assert.ok(hb.claims.every((c) => c.holds));
  assert.ok(hb.claims[0].path.length >= 2);
  // the proof's claims become the result's successes
  assert.equal(r.model.snaps[r.model.snaps.length - 1].successes.filter((s) => s.claim).length, 4);
});

test('a claim that does not hold is an error that says why; "expect": "fails" turns it into a bug demonstration', () => {
  const steps = [
    { text: 's1', ops: [{ op: 'set', id: 'x', state: '1', by: 't1', ev: 'w1' }] },
    { text: 's2', ops: [{ op: 'set', id: 'x', state: '2', by: 't2', ev: 'w2' }, { op: 'success', text: 'ok' }] }
  ];
  const bad = dsl.compile(base(steps, [{ text: 'ordered', before: ['w1', 'w2'] }]));
  assert.ok(bad.errors.some((e) => /claim C1 does not hold.*concurrent/.test(e)), bad.errors.join('\n'));
  const race = dsl.compile(base(steps, [{ text: 'they race', concurrent: ['w1', 'w2'] }]));
  assert.deepEqual(race.errors, []);
  const bug = dsl.compile(base([steps[0], { text: 's2', ops: [steps[1].ops[0], { op: 'violation', text: 'lost update' }] }], [{ text: 'should be ordered', before: ['w1', 'w2'], expect: 'fails' }], 'bug'));
  assert.deepEqual(bug.errors, []);
  assert.equal(bug.model.hb.claims[0].holds, false);
});

test('a proof needs claims and no violation; unknown event names are reported', () => {
  const steps = [{ text: 's1', ops: [{ op: 'set', id: 'x', state: '1', ev: 'w' }] }];
  assert.ok(dsl.compile(base(steps, undefined)).errors.some((e) => /needs "claims"/.test(e)));
  assert.ok(dsl.compile(base(steps, [{ text: 'c', before: ['w', 'nope'] }])).errors.some((e) => /no event named "nope"/.test(e)));
  assert.ok(dsl.compile(base([{ text: 's', ops: [{ op: 'set', id: 'x', state: '1', after: 'zzz' }] }], [{ text: 'c', before: ['w', 'w'] }])).errors.some((e) => /no earlier event named "zzz"/.test(e)));
});

test('the picture: a lane per actor with events, claim paths in green, the step in focus lit', () => {
  const sc = require('./data/IGN-VACUUM.json');
  const { model } = dsl.compile(sc);
  const svg = renderHB(model, { step: 6 });
  assert.match(svg, /^<svg/);
  for (const id of model.hb.lanes) assert.ok(svg.includes(model.decl[id].name.slice(0, 10)), id);
  assert.ok((svg.match(/data-claim="/g) || []).length > 4);
  assert.match(svg, /data-step="6"[^>]*stroke="#4fd8ff"/);
  const g = geometry(model);
  assert.ok(g.bands[0][0] < g.bands[1][0]);
  const open = (svg.match(/<g[\s>]/g) || []).length, close = (svg.match(/<\/g>/g) || []).length;
  assert.equal(open, close);
});
