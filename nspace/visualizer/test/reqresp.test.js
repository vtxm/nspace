// request / response: an exchange of information. In one step the response flies after its request (and after what
// was asked while handling it); all other messages of a step fly together.
const test = require('node:test');
const assert = require('node:assert');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { renderSVG } = require('../src/render2d.js');

const base = () => JSON.parse(JSON.stringify(require('./fixtures/reqresp.json')));
const compile = (sc) => dsl.compile(sc);

test('request / response compile into messages with phases; the response goes back by default', () => {
  const r = compile(base());
  assert.deepEqual(r.errors, []);
  assert.deepEqual(r.warnings, []);
  const ev = r.model.steps[0].events.filter((e) => e.kind === 'send');
  const by = Object.fromEntries(ev.map((e) => [e.id, e]));
  assert.equal(by.r1.phase, 0);
  assert.equal(by.r2.phase, 1, 'asked while handling r1');
  assert.equal(by['r2.response'].phase, 2);
  assert.equal(by['r1.response'].phase, 3, 'after all that was nested in it');
  assert.equal(by['r1.response'].from, 'S'); assert.equal(by['r1.response'].to, 'C');
  assert.equal(ev.find((e) => e.label === 'heartbeat').phase || 0, 0, 'a plain message flies with the first phase');
  assert.equal(r.model.steps[0].phases, 4);
  assert.equal(r.model.steps[1].phases, 1);
  assert.ok(engine.phaseK(r.model.steps[0]) > engine.phaseK(r.model.steps[1]), 'the step with an exchange is longer');
  // a response in a later step flies in its own step from the start
  assert.equal(r.model.steps[2].events.find((e) => e.kind === 'send').phase, 0);
});

test('animation: the response starts when its request has arrived; other messages fly at once', () => {
  const r = compile(base()), m = r.model, L = engine.layout(m);
  const at = (u) => Object.fromEntries(engine.frameAt(m, L, u).msgs.map((x) => [x.id, x]));
  const hbId = m.steps[0].events.find((e) => e.label === 'heartbeat').id;
  const early = at(0.1);
  assert.ok(early.r1 && early[hbId], 'the request and the plain message fly from the start');
  assert.ok(!early['r1.response'] && !early.r2, 'the rest waits for its turn');
  const slot = engine.MSG_FLIGHT / 4;
  const mid = at(slot * 1.5);
  assert.ok(mid.r1.t > 0.99, 'r1 has arrived');
  assert.ok(mid.r2 && mid.r2.t > 0 && mid.r2.t < 1, 'r2 in flight');
  assert.ok(!mid['r2.response']);
  const late = at(slot * 3.5);
  assert.ok(late['r1.response'] && late['r1.response'].t < 1 && late['r1.response'].rr === 'response');
  assert.ok(late['r2.response'].t > 0.99);
  // drawn: the response as a ring, its label marked
  const svg = renderSVG(m, L, engine.frameAt(m, L, slot * 3.5), {});
  assert.ok(svg.includes('↩ x = 42'));
});

test('HB: request → handling → response → continuation', () => {
  const r = compile(base()), hb = r.model.hb;
  const reach = (a, b) => { const out = {}; for (const e of hb.edges) (out[e.from] = out[e.from] || []).push(e.to); const seen = new Set([a]), q = [a]; while (q.length) { const x = q.shift(); if (x === b) return true; for (const y of out[x] || []) if (!seen.has(y)) { seen.add(y); q.push(y); } } return false; };
  const n = hb.names;
  assert.ok(n['req:r1'] != null && n['resp:r1'] != null && n['recv:r1'] != null);
  assert.ok(reach(n['req:r1'], n['recv:r1']));
  assert.ok(reach(n['recv:r1'], n['req:r2']), 'the server asks the store after it got the request');
  assert.ok(reach(n['req:r1'], n['resp:r1']), 'the client gets the answer after it asked');
  assert.ok(reach(n['resp:r2'], n['resp:r1']), 'the server answers after the store did');
  // claims can name them
  const sc = base(); sc.kind = 'proof'; sc.claims = [{ text: 'ответ после запроса', before: ['req:r1', 'resp:r1'] }];
  sc.steps[2].ops = sc.steps[2].ops.filter((o) => o.op !== 'success');
  const p = compile(sc);
  assert.deepEqual(p.errors, []);
});

test('checks: unknown or twice-answered requests, duplicate ids, not arrived, wrong direction, no response', () => {
  const bad = (f) => { const sc = base(); f(sc); return compile(sc); };
  assert.match(bad((s) => { s.steps[2].ops[0].re = 'nope'; }).errors.join('\n'), /no request "nope"/);
  assert.match(bad((s) => { s.steps[2].ops.unshift({ op: 'response', re: 'r1' }); }).errors.join('\n'), /answered twice/);
  assert.match(bad((s) => { s.steps[1].ops.push({ op: 'request', id: 'r1', from: 'C', to: 'S' }); }).errors.join('\n'), /used twice/);
  assert.match(bad((s) => { s.steps[1].ops[0].arrive = false; s.steps[1].ops.push({ op: 'response', re: 'r3' }); s.steps[2].ops.shift(); }).errors.join('\n'), /has not arrived/);
  assert.match(bad((s) => { s.steps[2].ops[0].from = 'D'; }).warnings.join('\n'), /not back from S to C/);
  const w = bad((s) => { s.steps[2].ops.shift(); });
  assert.deepEqual(w.errors, []);
  assert.match(w.warnings.join('\n'), /request "r3" gets no response/);
});

test('alternatives: request / response in a run of its own', () => {
  const sc = base();
  sc.alternatives = [{ id: 'fix', name: 'другой путь', kind: 'normal' }];
  sc.steps[1] = { baseline: sc.steps[1], fix: { text: 'Клиент спрашивает напрямую хранилище.', ops: [{ op: 'request', id: 'r3', from: 'C', to: 'D', label: 'read x' }, { op: 'response', re: 'r3', label: '42' }] } };
  sc.steps[2] = { baseline: sc.steps[2], fix: { text: 'Готово.', result: true, ops: [{ op: 'success', text: 'клиент получил x', at: ['C'] }] } };
  const r = compile(sc);
  assert.deepEqual(r.errors, []);
  assert.equal(r.model.alt.models.fix.steps[1].phases, 2);
  assert.equal(r.model.alt.models.baseline.steps[1].phases, 1);
});
