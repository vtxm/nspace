// Run: node --test test/
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { renderSVG } = require('../src/render2d.js');
const { validate } = require('./mini-jsonschema.js');

const ROOT = path.join(__dirname, '..');
const schema = JSON.parse(fs.readFileSync(path.join(ROOT, 'schema', 'execviz.schema.json'), 'utf8'));
// scenarios/ is local data (not in git): test it when it is there; the fixture in test/fixtures always runs
const FIX = path.join(__dirname, 'fixtures');
const SCN = path.join(ROOT, 'scenarios');
const listJson = (d) => (fs.existsSync(d) ? fs.readdirSync(d).filter((f) => f.endsWith('.json')).map((f) => path.join(d, f)) : []);
const files = [...listJson(FIX), ...listJson(SCN)];
const load = (f) => JSON.parse(fs.readFileSync(path.isAbsolute(f) ? f : path.join(FIX, f), 'utf8'));
const label = (f) => path.relative(ROOT, f).split(path.sep).join('/');
const clone = (o) => JSON.parse(JSON.stringify(o));

test('the test fixture is there', () => assert.ok(listJson(FIX).length >= 1));

for (const f of files) {
  test(`${label(f)}: matches the JSON Schema`, () => {
    assert.deepEqual(validate(schema, load(f)), []);
  });

  test(`${label(f)}: compiles, ends in a violation (bug) or a success (normal, proof) and animates every step`, () => {
    const sc0 = load(f);
    const { errors, model: m0 } = dsl.compile(sc0);
    assert.deepEqual(errors, []);
    // alternatives (and a diff): every run is checked as a scenario of its own kind
    const keys = m0.alt ? m0.alt.runs.concat('now') : [];
    const runSteps = (run) => sc0.steps.map((r) => (!Object.keys(r).some((k) => keys.includes(k)) ? r : run in r ? r[run] : 'baseline' in r ? r.baseline : r.now)).filter((s) => s != null);
    const runs = m0.alt ? m0.alt.runs.map((run) => [{ kind: m0.alt.kinds[run], steps: runSteps(run) }, m0.alt.models[run]]) : [[sc0, m0]];
    for (const [sc, model] of runs) checkRun(sc, model);
  });
}

function checkRun(sc, model) {
  {
    const n = model.steps.length;
    assert.equal(model.snaps.length, n + 1);
    const end = sc.kind === 'bug' ? 'violation' : 'success';
    assert.ok(model.snaps[n][end === 'success' ? 'successes' : 'violations'].length > 0, `final snapshot has a ${end}`);
    if (sc.kind !== 'proof') assert.ok(model.steps[n - 1].events.some((e) => e.kind === end), `last step shows the ${end}`);
    // a proof: every claim holds on the execution graph
    if (sc.kind === 'proof') { assert.ok(model.hb.claims.length > 0); for (const c of model.hb.claims) assert.ok(c.holds, c.id); }
    // every step except a pure-violation result gets a plain description of what changes
    model.steps.forEach((s, i) => {
      assert.ok(Array.isArray(s.desc), `step ${i + 1} has desc`);
      for (const line of s.desc) assert.ok(typeof line === 'string' && line && !/\bundefined\b/.test(line), `step ${i + 1}: ${line}`);
      const acts = sc.steps[i].ops.filter((o) => !['note', 'violation', 'success'].includes(o.op));
      if (acts.length) assert.ok(s.desc.length > 0, `step ${i + 1} describes its ops`);
    });
    const L = engine.layout(model);
    // no two entities share a slot inside a block
    for (const t of L.tops) assert.equal(new Set(L.slots[t]).size, L.slots[t].length);
    for (let k = 0; k <= n; k++) {
      // at integer positions the frame equals snapshot k
      const fr = engine.frameAt(model, L, k);
      const alive = Object.entries(model.snaps[k].ents).filter(([, e]) => e.alive).map(([id]) => id).sort();
      // (a change dims what only the other run uses: it is alive here all the same)
      const live = (e) => (e.ghost ? !!(model.snaps[k].ents[e.id] && model.snaps[k].ents[e.id].alive) : e.alpha > 0.999);
      assert.deepEqual(fr.ents.filter(live).map((e) => e.id).sort(), alive, `snapshot ${k}`);
      if (k === n) break;
      // in-between frames are finite and messages move along their path
      for (const u of [0.1, 0.3, 0.5, 0.8, 0.99]) {
        const g = engine.frameAt(model, L, k + u);
        for (const e of g.ents) for (const v of [e.x, e.y, e.alpha]) assert.ok(Number.isFinite(v), `${e.id} at ${k + u}`);
        for (const m of g.msgs) assert.ok(m.t >= 0 && m.t <= 1 && Number.isFinite(m.x1 + m.y1 + m.x2 + m.y2));
      }
      // every message sent in step k+1 is visible while the step animates (an exchange: in its phase's turn)
      const slot = engine.MSG_FLIGHT / (model.steps[k].phases || 1);
      for (const e of model.steps[k].events.filter((x) => x.kind === 'send')) {
        const mid = engine.frameAt(model, L, k + slot * ((e.phase || 0) + 0.35)).msgs.map((m) => m.id);
        assert.ok(mid.includes(e.id), `message ${e.id} visible in step ${k + 1}`);
      }
    }
    // the 2D renderer produces a well-formed SVG for start, middle and end
    for (const p of [0, n / 2, n]) {
      const svg = renderSVG(model, L, engine.frameAt(model, L, p));
      assert.match(svg, /^<svg[\s\S]*<\/svg>$/);
      assert.equal((svg.match(/<g\b/g) || []).length, (svg.match(/<\/g>/g) || []).length);
      assert.ok(!svg.includes('NaN') && !svg.includes('undefined'));
    }
  }
}

// ---- the DSL rejects what does not exist -----------------------------------
const base = () => clone(load('demo.json'));
const errorsOf = (sc) => dsl.compile(sc).errors;
const schemaErrors = (sc) => validate(schema, sc);

test('rejects an invented actor type', () => {
  const sc = base(); sc.actors[0].type = 'wizard';
  assert.match(errorsOf(sc).join('\n'), /unknown actor type "wizard"/);
  assert.ok(schemaErrors(sc).length > 0);
});

test('rejects an invented object type', () => {
  const sc = base(); sc.steps[1].ops.push({ op: 'create', id: 'x', type: 'hologram', at: 'B' });
  assert.match(errorsOf(sc).join('\n'), /unknown object type "hologram"/);
  assert.ok(schemaErrors(sc).length > 0);
});

test('rejects an invented op and an invented field', () => {
  const sc = base(); sc.steps[0].ops.push({ op: 'teleport', id: 'tx0' });
  assert.match(errorsOf(sc).join('\n'), /unknown op "teleport"/);
  assert.ok(schemaErrors(sc).length > 0);
  const sc2 = base(); sc2.steps[0].ops[0].colour = 'red';
  assert.match(errorsOf(sc2).join('\n'), /unknown field "colour"/);
  assert.ok(schemaErrors(sc2).length > 0);
  const sc3 = base(); sc3.actors[0].role = 'leader';
  assert.match(errorsOf(sc3).join('\n'), /unknown field "role"/);
  assert.ok(schemaErrors(sc3).length > 0);
});

test('rejects references to entities that do not exist or were destroyed', () => {
  const sc = base(); sc.steps[0].ops.push({ op: 'send', from: 'C', to: 'Z', label: 'x' });
  assert.match(errorsOf(sc).join('\n'), /receiver "Z" does not exist/);
  const sc2 = base();
  sc2.steps[0].ops.push({ op: 'destroy', id: 'r0' });
  sc2.steps[1].ops.push({ op: 'set', id: 'r0', state: 'x' });
  assert.match(errorsOf(sc2).join('\n'), /"r0" does not exist \(or was destroyed\)/);
});

test('rejects an actor state outside the closed list', () => {
  const sc = base(); sc.steps[0].ops.push({ op: 'set', id: 'B', state: 'sleepy' });
  assert.match(errorsOf(sc).join('\n'), /actor state "sleepy"/);
});

test('requires a violation', () => {
  const sc = base();
  for (const s of sc.steps) s.ops = s.ops.filter((o) => o.op !== 'violation');
  assert.match(errorsOf(sc).join('\n'), /no "violation" op/);
});

test('scenario kind is required: a bug needs a violation, a normal run a success and no violation', () => {
  const sc = base(); delete sc.kind;
  assert.match(errorsOf(sc).join('\n'), /"kind" is required/);
  const sc2 = base(); sc2.kind = 'story';
  assert.match(errorsOf(sc2).join('\n'), /"kind" is required/);
  const ok = load('normal.json');
  assert.deepEqual(errorsOf(ok), []);
  const r = dsl.compile(ok);
  const last = r.model.snaps[r.model.snaps.length - 1];
  assert.equal(last.successes.length, 1);
  assert.ok(last.ents.e5.succeeded && last.ents.f5.succeeded);
  assert.ok(r.model.steps[r.model.steps.length - 1].events.some((e) => e.kind === 'success'));
  const noSucc = clone(ok); for (const s of noSucc.steps) s.ops = s.ops.filter((o) => o.op !== 'success');
  assert.match(errorsOf(noSucc).join('\n'), /no "success" op/);
  const withVio = clone(ok); withVio.steps[2].ops.push({ op: 'violation', text: 'x' });
  assert.match(errorsOf(withVio).join('\n'), /normal scenario has no "violation"/);
  const badAnchor = clone(ok); badAnchor.steps[3].ops[3].at = ['nope'];
  assert.match(errorsOf(badAnchor).join('\n'), /success anchor "nope" is unknown/);
  // a bug scenario may show successes on the way
  const bugOk = base(); bugOk.steps[0].ops.push({ op: 'success', at: 'm', text: 'J1 got the mutex' });
  assert.deepEqual(errorsOf(bugOk), []);
});

test('tones: green for done, yellow for under way, orange for waiting, red for failure', () => {
  const t = dsl.toneOf;
  assert.equal(t('committed'), 'good'); assert.equal(t('applied'), 'good'); assert.equal(t('acked by F'), 'good'); assert.equal(t('ok'), 'good');
  assert.equal(t('uncommitted'), 'progress'); assert.equal(t('pending'), 'progress'); assert.equal(t('in flight'), 'progress'); assert.equal(t('incomplete'), 'progress');
  assert.equal(t('waiting'), 'warn'); assert.equal(t('pending forever'), 'warn'); assert.equal(t('restarted'), 'warn');
  assert.equal(t('aborted'), 'bad'); assert.equal(t('commit failed'), 'bad');
  assert.equal(t('leader'), 'ok'); assert.equal(t('held'), 'ok');
  assert.equal(t('v7'), 'neutral'); assert.equal(t('waiting', 'good'), 'good');
});

test('2D view marks success anchors with a check and green', () => {
  const sc = load('normal.json'); const r = dsl.compile(sc); const L = engine.layout(r.model);
  const svg = renderSVG(r.model, L, engine.frameAt(r.model, L, r.model.steps.length));
  assert.match(svg, /✓/); assert.match(svg, /#46e08c/);
});

test('crash drops volatile objects and in-flight messages to the actor; durable ones stay', () => {
  const sc = {
    dsl: dsl.VERSION, kind: 'bug', title: 't',
    actors: [{ id: 'a', type: 'node' }, { id: 'b', type: 'node' }],
    objects: [{ id: 'v', type: 'state', at: 'b', volatile: true }, { id: 'd', type: 'record', at: 'b' }],
    steps: [
      { text: 's1', ops: [{ op: 'send', id: 'm', from: 'a', to: 'b', arrive: false }] },
      { text: 's2', ops: [{ op: 'crash', id: 'b' }, { op: 'violation', text: 'x' }] }
    ]
  };
  const { errors, model } = dsl.compile(sc);
  assert.deepEqual(errors, []);
  const last = model.snaps[2];
  assert.equal(last.ents.v.alive, false);
  assert.equal(last.ents.d.alive, true);
  assert.equal(last.msgs.m.status, 'dropped');
  assert.equal(last.ents.b.state, 'down');
});

test('a message in flight is drawn half-way and finishes on deliver', () => {
  const sc = {
    dsl: dsl.VERSION, kind: 'bug', title: 't',
    actors: [{ id: 'a', type: 'node' }, { id: 'b', type: 'node' }],
    steps: [
      { text: 's1', ops: [{ op: 'send', id: 'm', from: 'a', to: 'b', arrive: false }] },
      { text: 's2', ops: [{ op: 'note', text: 'wait' }] },
      { text: 's3', ops: [{ op: 'deliver', id: 'm' }, { op: 'violation', text: 'x' }] }
    ]
  };
  const { model } = dsl.compile(sc);
  const L = engine.layout(model);
  assert.equal(engine.frameAt(model, L, 1.5).msgs[0].t, 0.5);
  const mid = engine.frameAt(model, L, 2.5).msgs[0];
  assert.ok(mid.t > 0.5 && mid.t < 1 && mid.alpha === 1, 'still flying, fully visible, half-way through the step');
  assert.ok(engine.frameAt(model, L, 2.9).msgs[0].t > 0.99);
  // after the step it rests at the receiver so its label can be read
  const end = engine.frameAt(model, L, 3).msgs;
  assert.equal(end.length, 1); assert.equal(end[0].t, 1); assert.equal(end[0].alpha, 1);
});

test('a delivered message stays readable into the next step, then fades', () => {
  const sc = {
    dsl: dsl.VERSION, kind: 'bug', title: 't',
    actors: [{ id: 'a', type: 'node' }, { id: 'b', type: 'node' }],
    steps: [
      { text: 's1', ops: [{ op: 'send', id: 'm', from: 'a', to: 'b', label: 'hello' }] },
      { text: 's2', ops: [{ op: 'note', text: 'later' }, { op: 'violation', text: 'x' }] }
    ]
  };
  const { model } = dsl.compile(sc);
  const L = engine.layout(model);
  const at = (p) => engine.frameAt(model, L, p).msgs;
  assert.equal(at(0.99)[0].alpha, 1);
  assert.equal(at(1)[0].t, 1);
  assert.equal(at(1.05)[0].t, 1); assert.ok(at(1.05)[0].alpha > 0 && at(1.05)[0].alpha < 1);
  assert.equal(at(1.5).length, 0);
});

test('step clock: the animation keeps its length, a long voice-over only lengthens the hold', () => {
  const anim = 2.6;
  for (const len of [4.2, 9, 17.5]) {
    for (const t of [0, 0.5, 1.3, 2.6, 3, 4.1, len]) {
      const tt = Math.min(t, len);
      const u = engine.stepU(tt, len, anim);
      assert.ok(u >= 0 && u <= 1);
      assert.ok(Math.abs(engine.stepT(u, len, anim) - tt) < 1e-9, `round trip at t=${tt}, len=${len}`);
    }
    assert.equal(engine.stepU(len, len, anim), 1);
    assert.ok(Math.abs(engine.stepU(anim, len, anim) - engine.TRANSITION) < 1e-9, 'motion ends after `anim` seconds');
  }
});

test('voice-over reads the step text itself; only single words can get a pronunciation', () => {
  const sc = load('demo.json');
  assert.deepEqual(dsl.compile(sc).errors, []);
  const say = clone(sc); say.steps[0].say = 'другой текст';
  assert.ok(dsl.compile(say).errors.some((e) => e.includes('"say"')), 'no separate spoken text');
  const bad = clone(sc); bad.pronounce = { queue: '' };
  assert.ok(dsl.compile(bad).errors.some((e) => e.startsWith('pronounce')));
  // the written version keeps the English terms
  assert.ok(sc.steps.some((s) => /mutex M/.test(s.text)));
});

test('voice-over transliteration is deterministic and leaves no Latin letters or digits', { skip: (() => { try { require('child_process').execFileSync('python3', ['--version']); return false; } catch (e) { return 'python3 not found'; } })() }, () => {
  const { execFileSync } = require('child_process');
  const out = execFileSync('python3', ['-I', path.join(ROOT, 'tools', 'translit.py'), '--selftest'], { encoding: 'utf8' });
  assert.match(out, /translit ok/);
});

test('generated files are up to date', () => {
  const { execFileSync } = require('child_process');
  execFileSync(process.execPath, [path.join(ROOT, 'tools', 'gen-schema.js'), '--check']);
  execFileSync(process.execPath, [path.join(ROOT, 'tools', 'stamp.js'), '--check']);
});

test('validate.js answers in JSON for good and bad scenarios', () => {
  const { spawnSync } = require('child_process');
  const run = (input) => spawnSync(process.execPath, [path.join(ROOT, 'tools', 'validate.js')], { input, encoding: 'utf8' });
  const good = run(fs.readFileSync(path.join(FIX, 'demo.json'), 'utf8'));
  assert.equal(good.status, 0);
  assert.deepEqual(JSON.parse(good.stdout), { ok: true, id: 'DEMO-1', steps: 5, errors: [], warnings: [] });
  for (const bad of ['{}', 'not json', '[]', '{"dsl":"execviz/1","title":"x","actors":"A","steps":[]}']) {
    const r = run(bad);
    assert.equal(r.status, 1, bad);
    const o = JSON.parse(r.stdout);
    assert.equal(o.ok, false); assert.ok(o.errors.length > 0, bad);
    assert.ok(!o.errors.some((e) => e.startsWith('internal')), o.errors.join('; '));
  }
});

test('add.py: one JSON in, one JSON out; saves it, refuses to replace a different scenario', { skip: (() => { try { require('child_process').execFileSync('python3', ['--version']); return false; } catch (e) { return 'python3 not found'; } })() }, () => {
  // runs on a throwaway copy in the temp folder: the real scenarios/ are never touched
  const os = require('os');
  const { spawnSync } = require('child_process');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'execviz-add-'));
  try {
    for (const d of ['src', 'tools']) fs.cpSync(path.join(ROOT, d), path.join(tmp, d), { recursive: true, filter: (f) => !f.includes('__pycache__') });
    const add = (input, ...args) => spawnSync('python3', ['-I', path.join(tmp, 'tools', 'add.py'), '-', ...args], { input, encoding: 'utf8', cwd: tmp });
    const bad = add('{"dsl":"execviz/1"}');
    assert.equal(bad.status, 1);
    assert.equal(JSON.parse(bad.stdout).ok, false);
    const id = 'ZZ-ADD-SELFTEST-' + process.pid + '-' + Date.now();
    const file = path.join(tmp, 'scenarios', id + '.json');
    const sc = load('demo.json');
    sc.id = id;
    const r = add(JSON.stringify({ scenario: sc, voice: false }));
    assert.equal(r.status, 0, r.stderr + r.stdout);
    const o = JSON.parse(r.stdout);
    assert.equal(o.ok, true); assert.equal(o.created, true); assert.equal(o.file, `scenarios/${id}.json`); assert.equal(o.voice, null);
    assert.ok(fs.existsSync(file));
    assert.ok(!fs.existsSync(path.join(tmp, 'scenarios.bundle.js')), 'no bundle of all the scenarios');
    sc.title = 'changed';
    const clash = add(JSON.stringify(sc), '--no-voice');
    assert.equal(clash.status, 2);
    const over = add(JSON.stringify({ scenario: sc, voice: false, overwrite: true }));
    assert.equal(over.status, 0);
    assert.equal(JSON.parse(fs.readFileSync(file, 'utf8')).title, 'changed');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('intro: one phrase per top-level actor, from intro, else initial, else a template', () => {
  const sc = load('demo.json');
  assert.deepEqual(dsl.introOf(sc), [
    { id: 'C', text: 'Нода C — worker.' },
    { id: 'B', text: 'Нода B — storage с файлом F и mutex M на него.' }
  ]);
  const own = clone(sc); own.intro = { C: 'Тот, кто упадёт', B: '' };
  assert.deepEqual(dsl.introOf(own), [{ id: 'C', text: 'Тот, кто упадёт.' }]);
  const bare = clone(sc); delete bare.initial;
  assert.deepEqual(dsl.introOf(bare).map((x) => x.text), ['Нода C: worker C.', 'Нода B: storage B. Здесь job J1 — running, job J2 — running, file F — v7, mutex M — free.']);
  assert.deepEqual(dsl.compile(sc).model.intro, dsl.introOf(sc));
  const bad = clone(sc); bad.intro = { Z: 'x', C: 5 };
  const errs = dsl.compile(bad).errors.join('\n');
  assert.match(errs, /intro: "Z" is not an actor id/);
  assert.match(errs, /intro: "C": must be a string/);
});
