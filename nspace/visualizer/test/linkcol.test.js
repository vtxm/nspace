// A link always shows the colour of its kind (holds, waits, refers... differ), also in an alternative run where the
// link is the run's own: the mark of the run (violet / grey) is a sheath around it, not its colour.
const test = require('node:test');
const assert = require('node:assert');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { renderSVG } = require('../src/render2d.js');

const scenario = () => ({
  dsl: 'execviz/1', id: 'LINKCOL', kind: 'bug', title: 't', initial: 'N — node.',
  baseline: { name: 'base' },
  alternatives: [{ id: 'fix', name: 'fix', kind: 'normal', objects: [{ id: 'L', type: 'lock', name: 'lock', at: 'N', state: 'free' }] }],
  actors: [{ id: 'N', type: 'node', name: 'N' }, { id: 'T1', type: 'thread', name: 'T1', in: 'N' }, { id: 'T2', type: 'thread', name: 'T2', in: 'N' }],
  objects: [{ id: 'c', type: 'counter', name: 'c', at: 'N', state: '0' }],
  steps: [
    { baseline: { text: 'a', ops: [{ op: 'note', at: 'c', text: 'x' }] },
      fix: { text: 'a', ops: [{ op: 'acquire', by: 'T1', lock: 'L' }, { op: 'wait', by: 'T2', on: 'L' }] } },
    { baseline: { text: 'b', result: true, ops: [{ op: 'violation', at: 'c', text: 'v' }] },
      fix: { text: 'b', result: true, ops: [{ op: 'success', at: 'c', text: 's' }] } }
  ]
});

test('holds and waits keep their own colours in an alternative run; the run mark is a sheath', () => {
  const r = dsl.compile(scenario());
  assert.deepEqual(r.errors, []);
  const m = r.model.alt.models.fix;
  const L = engine.layout(m);
  const svg = renderSVG(m, L, engine.frameAt(m, L, 1), {});
  const groups = [...svg.matchAll(/<g data-link="([^"]+)"( data-diff="([^"]+)")?>([\s\S]*?)<\/g>/g)];
  assert.ok(groups.length >= 2, 'both links drawn');
  const col = (body) => [...body.matchAll(/stroke="(#[0-9a-f]{6})"[^>]*marker-end/g)].map((x) => x[1])[0];
  const kinds = groups.map((g) => ({ id: g[1], diff: g[3], col: col(g[4]), sheath: /data-sheath/.test(g[4]) }));
  const cols = new Set(kinds.map((k) => k.col));
  assert.equal(cols.size, kinds.length, 'holds and waits differ in colour: ' + JSON.stringify(kinds));
  for (const k of kinds) {
    assert.ok(k.diff, 'the fix\'s own link is marked');
    assert.ok(k.sheath, 'with a sheath');
    assert.notEqual(k.col, '#b46cff', 'not painted violet');
  }
});
