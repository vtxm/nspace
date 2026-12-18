'use strict';
// a step whose text changed after its recording stays silent in the player; tools/voicecheck.js finds those
const test = require('node:test');
const assert = require('node:assert');
const dsl = require('../src/dsl.js');
const { silent } = require('../tools/voicecheck.js');

const sc = {
  dsl: 'execviz/1', id: 'V-1', kind: 'bug', title: 't', initial: 'A — node.',
  baseline: { name: 'b' }, alternatives: [{ id: 'fix', name: 'f', kind: 'normal' }],
  actors: [{ id: 'A', type: 'node', name: 'A' }], objects: [{ id: 'x', type: 'state', name: 'x', at: 'A' }],
  steps: [
    { text: 'one', ops: [{ op: 'set', id: 'x', state: '1' }] },
    { baseline: { text: 'two', result: true, ops: [{ op: 'violation', text: 'v', at: 'x' }] }, fix: { text: 'two fixed', result: true, ops: [{ op: 'success', text: 's', at: 'x' }] } },
  ],
};
const rec = (src) => ({ file: 'a.ogg', dur: 1, text: src, src });

test('voicecheck: steps whose recording is of another text, or missing, are reported per run', () => {
  const m = dsl.compile(sc).model;
  const ok = { steps: [rec('one'), rec('two')], runs: { baseline: { steps: [rec('one'), rec('two')] }, fix: { steps: [rec('one'), rec('two fixed')] } } };
  assert.deepEqual(silent(ok, m), []);
  const edited = { steps: [], runs: { baseline: { steps: [rec('one (old)'), rec('two')] }, fix: { steps: [rec('one (old)')] } } };
  assert.deepEqual(silent(edited, m), [
    { run: 'baseline', step: 1, why: 'made from other text' },
    { run: 'fix', step: 1, why: 'made from other text' },
    { run: 'fix', step: 2, why: 'no recording' },
  ]);
});
