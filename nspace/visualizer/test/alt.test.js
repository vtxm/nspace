// Alternatives: the baseline and up to two other runs of one story; the order the story tells them in (narration)
const test = require('node:test');
const assert = require('node:assert');
const dsl = require('../src/dsl.js');

const note = (t) => [{ op: 'note', at: 'A', text: t }];
const step = (text, extra) => Object.assign({ text, ops: note(text) }, extra || {});
const end = (text, ok) => ({ text, result: true, ops: [{ op: ok ? 'success' : 'violation', at: ['A'], text }] });

// 10 rows: alternative "fix" differs in rows 3 and 7-8 (and the result), "alt" in rows 2-9 (long)
function scenario(extra) {
  const steps = [];
  for (let i = 1; i <= 9; i++) steps.push(step('s' + i));
  steps[2] = { baseline: step('b3'), fix: step('f3') };
  steps[6] = { baseline: step('b7'), fix: step('f7') };
  steps[7] = { baseline: step('b8'), fix: null };
  steps.push({ baseline: end('bad'), fix: end('ok', true) });
  return Object.assign({
    dsl: 'execviz/1', id: 'ALT-1', kind: 'bug', title: 't', initial: 'A — a node.',
    baseline: { name: 'master' },
    alternatives: [{ id: 'fix', name: 'fix' }],
    actors: [{ id: 'A', type: 'node' }],
    steps
  }, extra || {});
}
const tell = (alt, o) => dsl.story(alt, o).map((s) => (s.t === 'say' ? '[' + s.key + ']' : s.run[0] + (s.k + 1))).join(' ');

test('alternatives: runs, kinds, rows; a run without its key does the baseline\'s step', () => {
  const r = dsl.compile(scenario());
  assert.deepEqual(r.errors, []);
  const a = r.model.alt;
  assert.deepEqual(a.runs, ['baseline', 'fix']);
  assert.deepEqual(a.kinds, { baseline: 'bug', fix: 'normal' });   // a bug's alternative is normal by default
  assert.equal(a.names.fix, 'fix');
  assert.equal(a.models.baseline.steps.length, 10);
  assert.equal(a.models.fix.steps.length, 9);                       // row 8 is not in "fix"
  assert.equal(a.rows[1].kind, 'common');
  assert.equal(a.rows[2].kind, 'varied');
  assert.equal(a.rows[7].runs.fix, -1);
});

test('narration: no blocks -> sequential by default; inline derives the stretches, without phrases', () => {
  const a = dsl.compile(scenario()).model.alt;
  assert.equal(dsl.narrationMode(a), 'sequential');
  assert.equal(tell(a), 'b1 b2 b3 b4 b5 b6 b7 b8 b9 b10 f1 f2 f3 f4 f5 f6 f7 f8 f9');
  assert.deepEqual(dsl.diffRanges(a, 'fix'), [{ from: 3, to: 3 }, { from: 7, to: 8 }, { from: 10, to: 10 }]);
  assert.equal(tell(a, { mode: 'inline' }), 'b1 b2 b3 f3 b4 b5 b6 b7 b8 f7 b9 b10 f9');
  assert.equal(tell(a, { run: 'fix' }), 'f1 f2 f3 f4 f5 f6 f7 f8 f9');
  assert.equal(tell(a, { mode: 'replay' }), tell(a, { mode: 'sequential' }));   // "replay" is the old name
});

test('narration: blocks -> inline by default, with the intro and outro phrases; sequential says none', () => {
  const sc = scenario({ narration: { blocks: [
    { alternative: 'fix', from: 3, to: 3, intro: 'А с фиксом так.', outro: 'Вернёмся.' },
    { alternative: 'fix', from: 7, to: 10, intro: 'И конец с фиксом.' }
  ] } });
  const r = dsl.compile(sc);
  assert.deepEqual(r.errors, []);
  const a = r.model.alt;
  assert.equal(dsl.narrationMode(a), 'inline');
  assert.equal(tell(a), 'b1 b2 b3 [narr-01-intro] f3 [narr-01-outro] b4 b5 b6 b7 b8 b9 b10 [narr-02-intro] f7 f8 f9');
  const says = dsl.story(a).filter((s) => s.t === 'say');
  assert.deepEqual(says.map((s) => [s.run, s.at, s.text]), [['fix', 2, 'А с фиксом так.'], ['baseline', 3, 'Вернёмся.'], ['fix', 6, 'И конец с фиксом.']]);
  assert.ok(!/narr/.test(tell(a, { mode: 'sequential' })));
});

test('narration: blocks alone decide the mode, with no advice warnings; bad blocks are errors', () => {
  // a short alternative without blocks: no warning, sequential
  const short = dsl.compile(scenario());
  assert.ok(!short.warnings.some((w) => /narration/.test(w)));
  // a long alternative told inline: allowed, no warning, inline
  const long = scenario();
  for (let i = 1; i < 9; i++) long.steps[i] = { baseline: step('b' + (i + 1)), fix: step('f' + (i + 1)) };
  long.narration = { blocks: [{ alternative: 'fix', from: 2, to: 10, intro: 'x' }] };
  const lr = dsl.compile(long);
  assert.ok(!lr.warnings.some((w) => /narration/.test(w)));
  assert.equal(dsl.narrationMode(lr.model.alt), 'inline');
  const bad = (n) => dsl.compile(scenario({ narration: n })).errors.join('\n');
  assert.match(bad({ blocks: [{ alternative: 'nope', from: 1, to: 2 }] }), /"alternative" is the id/);
  assert.match(bad({ blocks: [{ alternative: 'fix', from: 4, to: 99 }] }), /"from" and "to"/);
  assert.match(bad({ blocks: [{ alternative: 'fix', from: 7, to: 8 }, { alternative: 'fix', from: 3, to: 7 }] }), /in order and do not overlap/);
  assert.match(bad({ mode: 'sideways' }), /"mode"/);
  assert.match(bad({ blocks: [{ alternative: 'fix', from: 3, to: 3, extra: 1 }] }), /unknown field "extra"/);
});

test('an alternative with its own actors and without others: marks and ghosts in both directions', () => {
  const sc = scenario({
    alternatives: [{ id: 'fix', name: 'fix' }, { id: 'q', name: 'queue', kind: 'normal', without: ['B'], actors: [{ id: 'Q', type: 'component', in: 'A' }] }],
    actors: [{ id: 'A', type: 'node' }, { id: 'B', type: 'thread', in: 'A' }]
  });
  sc.steps[1] = { baseline: { text: 'b2', ops: [{ op: 'note', at: 'B', text: 'b' }] }, q: { text: 'q2', ops: [{ op: 'note', at: 'Q', text: 'q' }] } };
  sc.steps[9] = { baseline: end('bad'), fix: end('ok', true), q: end('ok', true) };
  const r = dsl.compile(sc);
  assert.deepEqual(r.errors, []);
  const a = r.model.alt;
  assert.deepEqual(a.tags, { baseline: null, fix: 'added', q: 'added2' });
  assert.equal(a.models.q.diffMark.ents.Q, 'added');   // marks: violet / grey only; the run's own colour is for chips and tint
  assert.equal(a.models.baseline.diffMark.ents.B, 'removed');
  assert.ok(a.models.baseline.ghosts.ents.Q);
  assert.ok(a.models.q.ghosts.ents.B);
  assert.equal(tell(a), 'b1 b2 b3 b4 b5 b6 b7 b8 b9 b10 f1 f2 f3 f4 f5 f6 f7 f8 f9 q1 q2 q3 q4 q5 q6 q7 q8 q9 q10');
});

test('old names: "now" rows and a diff\'s "runs" still compile, with warnings', () => {
  const sc = scenario();
  sc.steps[2] = { now: step('b3'), fix: step('f3') };
  const r = dsl.compile(sc);
  assert.deepEqual(r.errors, []);
  assert.ok(r.warnings.some((w) => /"now" is the old name of "baseline"/.test(w)));
  assert.equal(r.model.alt.models.baseline.steps[2].text, 'b3');
  assert.ok(dsl.compile(scenario({ alternatives: [{ id: 'fix', name: 'a' }, { id: 'b', name: 'b' }, { id: 'c', name: 'c' }] })).errors.length);   // at most two
});
