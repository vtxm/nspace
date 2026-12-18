// A change (kind "diff"): one list of steps marked common / changed / only in one version, two runs ("now" and
// "after") of their own kinds, code references to lines on either side of the diff, checked against the source;
// the source is local files + a patch, uncommitted changes, commits or a PR (tools/diffsrc.js);
// tools/diff2json.js lists the hunks of a unified diff.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const dc = require('../src/diffcore.js');
const { renderSVG } = require('../src/render2d.js');
const { exportSVG } = require('../src/svgexport.js');
const d2j = require('../tools/diff2json.js');
const diffsrc = require('../tools/diffsrc.js');

// ---- a small change, made in a throw-away git repository
const BEFORE = `package a;

public class Resolver {
    private final Storage storage;

    public CompletableFuture<Meta> resolve(UUID txId) {
        Meta m = storage.get(txId);
        if (m == null) return recover(txId);
        return completedFuture(m);
    }
}
`;
const AFTER = `package a;

public class Resolver {
    private final Storage storage;

    public CompletableFuture<Meta> resolve(UUID txId) {
        Meta m = storage.get(txId);
        if (m == null) {
            return askPrimary(txId);
        }
        return completedFuture(m);
    }

    private CompletableFuture<Meta> askPrimary(UUID txId) {
        return sender.send(primary(), txId);
    }
}
`;
const RES = 'src/main/java/a/Resolver.java';
const TST = 'src/test/java/a/ResolverTest.java';

let hasGit = true;
try { execFileSync('git', ['--version'], { stdio: 'ignore' }); } catch (e) { hasGit = false; }
const git = (cwd, ...a) => execFileSync('git', a, { cwd, stdio: ['ignore', 'pipe', 'pipe'] }).toString();
const write = (root, p, text) => { fs.mkdirSync(path.dirname(path.join(root, p)), { recursive: true }); fs.writeFileSync(path.join(root, p), text); };

/** {repo (with the change uncommitted), base (the files before), patch (file), text} */
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'execviz-diff-'));
  const repo = path.join(dir, 'repo');
  fs.mkdirSync(repo);
  git(repo, 'init', '-q');
  git(repo, 'config', 'user.email', 'test@example.com'); git(repo, 'config', 'user.name', 'test');
  git(repo, 'config', 'core.autocrlf', 'false');
  write(repo, RES, BEFORE);
  git(repo, 'add', '.'); git(repo, 'commit', '-q', '-m', 'base');
  write(repo, RES, AFTER);
  write(repo, TST, 'class ResolverTest {\n    @Test void x() {}\n}\n');
  git(repo, 'add', '-N', TST);
  const text = git(repo, 'diff', '--no-color', 'HEAD');
  const base = path.join(dir, 'base');
  write(base, RES, BEFORE);
  const patch = path.join(dir, 'change.diff');
  fs.writeFileSync(patch, text);
  return { dir, repo, base, patch, text };
}

const scenario = (source) => ({
  dsl: 'execviz/1', id: 'DIFF-T', kind: 'diff', title: 'a change', initial: 'c — client; s — server; p — primary.',
  source,
  baseline: { kind: 'bug', title: 'now' }, alternatives: [{ id: 'after', name: 'after the PR', kind: 'normal', title: 'after' }],
  actors: [{ id: 'c', type: 'client', name: 'client' }, { id: 's', type: 'node', name: 'server' }, { id: 'p', type: 'node', name: 'primary' }, { id: 'r', type: 'component', name: 'recovery', in: 's' }],
  objects: [{ id: 'st', type: 'state', name: 'tx state', at: 's', state: 'none' }],
  steps: [
    { baseline: { text: 'the client asks', code: ['Resolver.java:6-7'], ops: [{ op: 'send', from: 'c', to: 's', id: 'q', label: 'state?' }] } },
    { baseline: { text: 'no state: recovery', code: ['Resolver.java:8'], ops: [{ op: 'send', from: 's', to: 'r', id: 'rq', label: 'recover' }] },
      after: { text: 'no state: ask the primary', code: ['Resolver.java@after:8-10', { file: 'Resolver.java', side: 'after', lines: [14, 16] }], ops: [{ op: 'send', from: 's', to: 'p', id: 'pq', label: 'state?' }] } },
    { baseline: { text: 'recovery aborts', code: [], ops: [{ op: 'set', id: 'st', state: 'ABORTED', tone: 'bad' }] }, after: null },
    { after: { text: 'the primary answers', ops: [{ op: 'send', from: 'p', to: 's', id: 'pa', label: 'COMMITTED', kind: 'response' }, { op: 'set', id: 'st', state: 'COMMITTED', tone: 'good' }] } },
    { baseline: { text: 'wrong', result: true, ops: [{ op: 'violation', at: 'st', text: 'aborted a committed tx' }] },
      after: { text: 'right', result: true, ops: [{ op: 'success', at: 'st', text: 'the outcome is kept' }] } }
  ]
});

// ---- diffcore: patch, rows, words, syntax
test('diffcore: a patch parses into files and hunks and applies to the old text', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const files = dc.parsePatch(fx.text);
  assert.deepEqual(files.map((f) => [f.path, f.status]), [[RES, 'modified'], [TST, 'added']]);
  const f = files[0];
  assert.equal(f.hunks.length >= 1, true);
  assert.equal(dc.applyPatch(BEFORE, f), AFTER);
  assert.equal(dc.applyPatch('', files[1]), 'class ResolverTest {\n    @Test void x() {}\n}\n');
  // the context moved by a few lines (a file a bit different from the patch's base) still applies
  assert.equal(dc.applyPatch('// header\n// more\n' + BEFORE, f), '// header\n// more\n' + AFTER);
});

test('diffcore: rows align both sides; changed lines pair up, added and removed ones get a filler', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const f = dc.parsePatch(fx.text)[0];
  const R = dc.rowsOf(BEFORE, AFTER, f);
  const kinds = R.rows.map((r) => r.k);
  assert.ok(kinds.includes('eq') && kinds.includes('add'), kinds.join());
  assert.ok(kinds.includes('mod') || kinds.includes('del'), kinds.join());
  // every line of each side is on exactly one row, in order
  const left = R.rows.filter((r) => r.l).map((r) => r.l), right = R.rows.filter((r) => r.r).map((r) => r.r);   // 0: a filler
  assert.deepEqual(left, Array.from({ length: left.length }, (_, i) => left[0] + i));
  assert.deepEqual(right, Array.from({ length: right.length }, (_, i) => right[0] + i));
  assert.equal(left.length, dc.splitLines(BEFORE).length); assert.equal(right.length, dc.splitLines(AFTER).length);
  // the new method is an added block; blocks are the runs of non-equal rows
  assert.ok(R.blocks.length >= 2);
  for (const b of R.blocks) for (let i = b.start; i < b.end; i++) assert.notEqual(R.rows[i].k, 'eq');
});

test('diffcore: a word diff marks only the words that differ', () => {
  const a = 'return recover(txId);', b = 'return askPrimary(txId);';
  const w = dc.wordDiff(a, b);
  const pick = (s, rs) => rs.map(([x, y]) => s.slice(x, y)).join('|');
  assert.equal(pick(a, w.a), 'recover');
  assert.equal(pick(b, w.b), 'askPrimary');
  assert.deepEqual(dc.wordDiff('same text', 'same text'), { a: [], b: [] });
});

test('diffcore: syntax classes for keywords, strings, comments, numbers, annotations, types', () => {
  const [sp] = dc.highlight(['@Test public static String x = "s" + 42; // note'], 'c');
  const line = '@Test public static String x = "s" + 42; // note';
  const cls = Object.fromEntries(sp.map(([s, e, c]) => [line.slice(s, e), c]));
  assert.equal(cls['@Test'], 'an'); assert.equal(cls.public, 'kw'); assert.equal(cls.static, 'kw');
  assert.equal(cls.String, 'ty'); assert.equal(cls['"s"'], 'st'); assert.equal(cls['42'], 'nu'); assert.equal(cls['// note'], 'cm');
  assert.equal(dc.langOf('a/B.java'), 'c'); assert.equal(dc.langOf('x.py'), 'py');
  const html = dc.lineHTML('a <b> c', [], [[2, 5]]);
  assert.match(html, /&lt;b&gt;/); assert.match(html, /class="wd"/);
});

// ---- the code of one scenario: srcfile.js writes scenarios/<ID>.src.js next to it, nothing for the others
test('srcfile.js: the code of the diff given, next to it', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const data = path.join(fx.dir, 'data');
  fs.mkdirSync(path.join(data, 'scenarios'), { recursive: true });
  const sc = { ...scenario({ mode: 'files', root: fx.base, patch: fx.patch }), steps: [{ now: { text: 'x', ops: [] } }] };
  fs.writeFileSync(path.join(data, 'scenarios', 'DIFF-T.json'), JSON.stringify(sc));
  fs.writeFileSync(path.join(data, 'scenarios', 'OTHER.json'), JSON.stringify({ ...sc, id: 'OTHER' }));
  const { spawnSync } = require('child_process');
  const r = spawnSync(process.execPath, [path.join(__dirname, '..', 'tools', 'srcfile.js'), 'DIFF-T'], { encoding: 'utf8', env: { ...process.env, EXECVIZ_DATA: data } });
  assert.equal(r.status, 0, r.stderr + r.stdout);
  assert.equal(JSON.parse(r.stdout).file, 'scenarios/DIFF-T.src.js');
  const win = {}; new Function('window', fs.readFileSync(path.join(data, 'scenarios', 'DIFF-T.src.js'), 'utf8'))(win);
  assert.equal(win.EXECVIZ_SRC['DIFF-T'].files[0].after, AFTER);
  assert.ok(!fs.existsSync(path.join(data, 'scenarios', 'OTHER.src.js')), 'only the scenario given');
  assert.ok(!fs.existsSync(path.join(data, 'scenarios.bundle.js')));
});

// ---- the source: files + patch, uncommitted changes, commits
test('diffsrc: "files", "worktree" and "commits" give the same files; tests are left out unless named', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const sc = (source) => ({ ...scenario(source), steps: [{ now: { text: 'x', ops: [] } }] });
  const files = diffsrc.resolve(sc({ mode: 'files', root: fx.base, patch: fx.patch }));
  const work = diffsrc.resolve(sc({ mode: 'worktree', repo: fx.repo }));
  assert.equal(files.mode, 'files'); assert.equal(work.mode, 'worktree');
  for (const r of [files, work]) {
    assert.deepEqual(r.files.map((f) => f.path), [RES]);
    assert.deepEqual(r.all, [RES, TST]);
    assert.equal(r.files[0].before, BEFORE); assert.equal(r.files[0].after, AFTER);
  }
  git(fx.repo, 'add', '.'); git(fx.repo, 'commit', '-q', '-m', 'change');
  const commits = diffsrc.resolve(sc({ mode: 'commits', repo: fx.repo, base: 'HEAD~1', head: 'HEAD', files: [TST, 'Resolver.java'] }));
  assert.deepEqual(commits.files.map((f) => f.path).sort(), [RES, TST].sort());
  assert.equal(commits.files.find((f) => f.path === RES).after, AFTER);
  assert.equal(commits.files.find((f) => f.path === TST).status, 'added');
  // the sidecar the viewer loads
  const js = diffsrc.sidecar('DIFF-T', files);
  const win = {}; new Function('window', js)(win);
  assert.equal(win.EXECVIZ_SRC['DIFF-T'].files[0].after, AFTER);
  // an unchanged file named in "files" comes along as context (full path from the root)
  write(fx.base, 'src/main/java/a/Storage.java', 'interface Storage {}\n');
  const ctx = diffsrc.resolve(sc({ mode: 'files', root: fx.base, patch: fx.patch, files: ['src/main/java/a/Storage.java'] }));
  const st = ctx.files.find((f) => f.path === 'src/main/java/a/Storage.java');
  assert.ok(st && st.status === 'unchanged' && st.before === st.after && st.before === 'interface Storage {}\n');
  assert.throws(() => diffsrc.resolve(sc({ mode: 'files', root: fx.base, patch: fx.patch, files: ['Nope.java'] })), /neither a changed file/);
  assert.throws(() => diffsrc.resolve(sc({ mode: 'files', root: fx.base })), /patch/);
  assert.throws(() => diffsrc.resolve(sc({ mode: 'nope' })), /unknown mode/);
});

test('code references: checked against the source (file, side, line range)', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const sc = scenario({ mode: 'files', root: fx.base, patch: fx.patch });
  const src = diffsrc.resolve(sc);
  assert.deepEqual(dsl.compile(sc, { src }).errors, []);
  const bad = (edit, re) => { const s = scenario(sc.source); edit(s); const r = dsl.compile(s, { src: diffsrc.resolve(s) }); assert.ok(r.errors.some((e) => re.test(e)), r.errors.join('\n')); };
  bad((s) => { s.steps[1].after.code = ['Resolver.java@after:17-30']; }, /past its end/);
  bad((s) => { s.steps[1].baseline.code = ['Nope.java:1']; }, /not a changed file/);
  bad((s) => { s.steps[1].baseline.code = ['Resolver.java@sideways:1']; }, /File\.java/);
  bad((s) => { s.steps[1].baseline.code = [{ file: 'Resolver.java', lines: [5, 2] }]; }, /lines/);
  bad((s) => { s.source.files = [TST]; s.steps[1].baseline.code = ['ResolverTest.java@before:1']; }, /no before side/);
});

test('transition: the call that leads to the next step, checked on its line', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const sc = scenario({ mode: 'files', root: fx.base, patch: fx.patch });
  sc.steps[1].baseline.transition = { line: 8, text: 'recover' };
  sc.steps[1].after.transition = { line: 9, text: 'askPrimary' };
  sc.steps[0].baseline.transition = { file: 'Resolver.java', line: 7, text: 'storage.get' };
  let r = dsl.compile(sc, { src: diffsrc.resolve(sc) });
  assert.deepEqual(r.errors, []);
  const A = r.model, B = A.alt.models.baseline;
  assert.deepEqual(B.steps[1].transition, { file: RES, side: 'before', line: 8, text: 'recover' });
  assert.deepEqual(A.steps[1].transition, { file: RES, side: 'after', line: 9, text: 'askPrimary' });
  assert.deepEqual(A.steps[0].transition, { file: RES, side: 'before', line: 7, text: 'storage.get' });   // a common step: the code now
  assert.equal(A.steps[2].transition, null);
  const bad = (edit, re) => { const s = JSON.parse(JSON.stringify(sc)); edit(s); const x = dsl.compile(s, { src: diffsrc.resolve(s) }); assert.ok(x.errors.some((e) => re.test(e)), x.errors.join('\n')); };
  bad((s) => { s.steps[1].after.transition = { line: 9, text: 'recover' }; }, /is not on Resolver\.java@after:9/);
  bad((s) => { s.steps[1].after.transition = { line: 99, text: 'x' }; }, /has no line 99/);
  bad((s) => { s.steps[3].after.transition = { line: 1, text: 'package' }; }, /give "file"/);
  bad((s) => { s.steps[1].baseline.transition = { line: 0, text: 'x' }; }, /"line"/);
  bad((s) => { s.steps[1].baseline.transition = { line: 8, text: 'recover', at: 1 }; }, /unknown field "at"/);
  // the source carries the file a transition names
  const s2 = JSON.parse(JSON.stringify(sc)); s2.steps[3].after.transition = { file: 'Resolver.java', line: 15, text: 'sender.send' };
  assert.deepEqual(dsl.compile(s2, { src: diffsrc.resolve(s2) }).errors, []);
});

// ---- the steps: one list -> two runs
test('rows: common, changed and only-one-version steps become two runs with their row, variant and code', () => {
  const r = dsl.compile(scenario({ mode: 'files', root: 'x', patch: 'y' }));
  assert.deepEqual(r.errors, []);
  const A = r.model, B = A.alt.models.baseline;
  assert.equal(A.branch, 'after'); assert.equal(B.branch, 'baseline');
  assert.equal(A.meta.kind, 'normal'); assert.equal(B.meta.kind, 'bug');
  assert.deepEqual(B.steps.map((s) => s.text), ['the client asks', 'no state: recovery', 'recovery aborts', 'wrong']);
  assert.deepEqual(A.steps.map((s) => s.text), ['the client asks', 'no state: ask the primary', 'the primary answers', 'right']);
  assert.deepEqual(B.steps.map((s) => s.row), [0, 1, 2, 4]);
  assert.deepEqual(A.steps.map((s) => s.row), [0, 1, 3, 4]);
  assert.deepEqual(B.steps.map((s) => s.variant), ['common', 'changed', 'only', 'changed']);
  assert.deepEqual(A.steps.map((s) => s.variant), ['common', 'changed', 'only', 'changed']);
  assert.deepEqual(A.alt.rows.map((x) => x.kind), ['common', 'varied', 'varied', 'varied', 'varied']);
  assert.deepEqual(A.alt.rows.map((x) => [x.runs.baseline, x.runs.after]), [[0, 0], [1, 1], [2, -1], [-1, 2], [3, 3]]);
  // code: a common step points at the code now; a "now" step at the left side, an "after" step at the right
  assert.deepEqual(A.steps[0].code, [{ file: 'Resolver.java', side: 'before', from: 6, to: 7 }]);
  assert.deepEqual(B.steps[1].code, [{ file: 'Resolver.java', side: 'before', from: 8, to: 8 }]);
  assert.deepEqual(A.steps[1].code, [{ file: 'Resolver.java', side: 'after', from: 8, to: 10 }, { file: 'Resolver.java', side: 'after', from: 14, to: 16 }]);
  assert.deepEqual(A.alt.kinds, { baseline: 'bug', after: 'normal' });
  assert.deepEqual(A.alt.runs, ['baseline', 'after']);
  assert.equal(A.alt.names.after, 'after the PR'); assert.equal(A.alt.names.baseline, 'baseline');
  assert.equal(A.alt.isDiff, true); assert.equal(A.alt.tags.after, 'added');
});

test('rows: marks (added / removed), ghosts of the other version, the end state that differs', () => {
  const A = dsl.compile(scenario({ mode: 'files', root: 'x', patch: 'y' })).model, B = A.alt.models.baseline;
  // only the new code talks to the primary, only the old one runs recovery
  assert.equal(A.diffMark.ents.p, 'added'); assert.equal(A.diffMark.msgs.pq, 'added');
  assert.equal(B.diffMark.ents.r, 'removed'); assert.equal(B.diffMark.msgs.rq, 'removed');
  assert.equal(A.diffMark.msgs.q, undefined);
  assert.deepEqual(A.changed.ents.st, { before: 'ABORTED', after: 'COMMITTED' });
  assert.deepEqual(B.changed.ents.st, { before: 'ABORTED', after: 'COMMITTED' });
  // what only the other version has is drawn dimmed: recovery in "after", the primary in "now"
  const LA = engine.layout(A), LB = engine.layout(B);
  assert.deepEqual(LA.blocks, LB.blocks);
  assert.deepEqual(LA.slotPos, LB.slotPos);
  const ga = engine.frameAt(A, LA, 1).ents.find((e) => e.id === 'r');
  assert.ok(ga && ga.ghost && ga.alpha < 0.5 && ga.diff === 'removed', JSON.stringify(ga));
  const gb = engine.frameAt(B, LB, 1).ents.find((e) => e.id === 'p');
  assert.ok(gb && gb.ghost && gb.diff === 'added', JSON.stringify(gb));
  const fr = engine.frameAt(A, LA, 1.5);
  assert.equal(fr.ents.find((e) => e.id === 'p').diff, 'added');
  assert.match(renderSVG(A, LA, fr, {}), /data-diff="added"/);
  const end = engine.frameAt(A, LA, A.steps.length - 0.001);
  assert.deepEqual(end.ents.find((e) => e.id === 'st').changed, { before: 'ABORTED', after: 'COMMITTED' });
  const out = exportSVG(B, LB, {});
  assert.match(out, /before the change/);
  assert.match(out, /tx state: ABORTED → COMMITTED/);
});

test('rows: each run is checked by its own kind; the old diff format and bad rows are errors', () => {
  const sc = scenario({ mode: 'files', root: 'x', patch: 'y' });
  sc.steps[4].baseline = { text: 'no violation', result: true, ops: [] };
  let r = dsl.compile(sc);
  assert.ok(r.errors.some((e) => /^baseline/.test(e) && /violation/.test(e)), r.errors.join('\n'));
  const old = scenario({}); delete old.source; old.change = { hunks: [] }; old.before = { kind: 'bug', steps: [] };
  r = dsl.compile(old);
  assert.ok(r.errors.some((e) => /old diff format/.test(e)), r.errors.join('\n'));
  const noRuns = scenario({ mode: 'files' }); delete noRuns.baseline;
  assert.ok(dsl.compile(noRuns).errors.some((e) => /baseline/.test(e)));
  const noAlt = scenario({ mode: 'files' }); delete noAlt.alternatives;
  assert.ok(dsl.compile(noAlt).errors.some((e) => /"alternatives"/.test(e)));
  const empty = scenario({ mode: 'files' }); empty.steps.push({ baseline: null, after: null });
  assert.ok(dsl.compile(empty).errors.some((e) => /runs nowhere/.test(e)));
  const bug = scenario({ mode: 'files' }); bug.kind = 'bug';
  assert.ok(dsl.compile(bug).errors.length > 0);
});

// ---- diff2json (listing hunks of a unified diff, to pick what to show)
test('diff2json: files, hunks, line numbers, scopes; tests left out unless asked', { skip: !hasGit && 'git not found' }, () => {
  const fx = fixture();
  const files = d2j.parse(fx.text);
  assert.equal(files.length, 2);
  const hs = d2j.hunksOf(files[0], 3);
  assert.ok(hs.length >= 1);
  const minus = hs[0].lines.find((l) => l[0] === '-');
  assert.deepEqual(minus, ['-', '        if (m == null) return recover(txId);', 8]);   // old line number for removed lines
  assert.ok(hs.some((h) => h.scopes.includes('resolve')), hs.map((h) => h.scopes.join()).join(' / '));
  assert.ok(d2j.isTest(files[1].path) && !d2j.isTest(files[0].path));
  const run = (...a) => execFileSync(process.execPath, [path.join(__dirname, '..', 'tools', 'diff2json.js'), '-', ...a], { input: fx.text }).toString();
  assert.match(run('--list'), /Resolver\.java :: resolve/);
  assert.doesNotMatch(run('--list'), /ResolverTest/);
});

// ---- the PR scenarios, when they are there (local data)
const SCN = path.join(__dirname, '..', 'scenarios');
for (const id of ['IGN-27494', 'IGN-27494-EXPIRED', 'IGN-7527']) {
  const f = path.join(SCN, id + '.json');
  test(`${id}: compiles with its source; every code reference is inside the changed files`, { skip: !fs.existsSync(f) && 'local scenario not there' }, () => {
    const sc = JSON.parse(fs.readFileSync(f, 'utf8'));
    let src;
    try { src = diffsrc.resolve(sc); } catch (e) { return; }   // the example sources are not there
    const r = dsl.compile(sc, { src });
    assert.deepEqual(r.errors, []);
    const paths = new Set(src.files.map((x) => x.path));
    for (const m of Object.values(r.model.alt.models)) for (const st of m.steps) for (const c of st.code) assert.ok(paths.has(c.file), c.file);
  });
}

test('alternatives: steps map between the runs across the gaps (only baseline / only after)', () => {
  // rows: 0 common, 1 changed, 2 only now, 3 only after, 4 only after, 5 changed
  const now = [0, 1, 2, 5].map((row) => ({ row })), after = [0, 1, 3, 4, 5].map((row) => ({ row }));
  assert.deepEqual(dsl.mapStep(now, after, 0), { index: 0, exact: true });
  assert.deepEqual(dsl.mapStep(now, after, 1), { index: 1, exact: true });
  assert.deepEqual(dsl.mapStep(now, after, 2), { index: 2, exact: false });   // only now: the next step of after (row 3)
  assert.deepEqual(dsl.mapStep(now, after, 3), { index: 4, exact: true });
  assert.deepEqual(dsl.mapStep(after, now, 2), { index: 3, exact: false });   // only after: the next step of now (row 5)
  assert.deepEqual(dsl.mapStep(after, now, 3), { index: 3, exact: false });
  assert.deepEqual(dsl.mapStep(after, now, 4), { index: 3, exact: true });
  // past the end of the other run: its last step
  assert.deepEqual(dsl.mapStep([{ row: 0 }, { row: 1 }], [{ row: 0 }], 1), { index: 0, exact: false });
  assert.equal(dsl.mapStep(now, [], 0), null);
  const diff = { rows: [0, 1, 2, 3, 4, 5].map(() => ({})), models: { baseline: { steps: now }, after: { steps: after } } };
  assert.deepEqual(dsl.rowsOf(diff, 'baseline').map((r) => r.index), [0, 1, 2, -1, -1, 3]);
  assert.deepEqual(dsl.rowsOf(diff, 'after').map((r) => r.index), [0, 1, -1, 2, 3, 4]);
});

test('IGN-7527 has steps only in the baseline and only in after, and they map both ways', { skip: !fs.existsSync(path.join(SCN, 'IGN-7527.json')) && 'no scenario' }, () => {
  const sc = JSON.parse(fs.readFileSync(path.join(SCN, 'IGN-7527.json'), 'utf8'));
  const r = dsl.compile(sc, { src: diffsrc.resolve(sc) });
  assert.deepEqual(r.errors, []);
  const d = r.model.alt.models, alt = r.model.alt;
  const nowRows = dsl.rowsOf(alt, 'baseline'), afterRows = dsl.rowsOf(alt, 'after');
  assert.ok(nowRows.some((x) => x.index < 0) && afterRows.some((x) => x.index < 0));
  // every step of each run maps into the other one, in order (never backwards)
  for (const [a, b] of [['baseline', 'after'], ['after', 'baseline']]) {
    let last = -1;
    d[a].steps.forEach((s, k) => {
      const m = dsl.mapStep(d[a].steps, d[b].steps, k);
      assert.ok(m && m.index >= last, a + ' step ' + (k + 1));
      if (m.exact) assert.equal(d[b].steps[m.index].row, s.row);
      last = m.index;
    });
  }
});
