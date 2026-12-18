// The pure parts of embedding (src/embed.js): options, the postMessage protocol, the code events for an editor.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const embed = require('../src/embed.js');

test('options: URL < data-attributes < code; booleans, enums and numbers checked; unknown keys skipped', () => {
  const o = embed.parseOptions('?mode=2d&autoplay=1&voice=0&theme=light&lang=ru&speed=1.25&code-panel=external&bogus=1&mode2=x',
    { header: 'false', scenario: 'BUG-1', mode: '3d' }, { lang: 'en' });
  assert.equal(o.mode, '3d');          // the data-attribute wins over the URL
  assert.equal(o.autoplay, true);
  assert.equal(o.voice, false);
  assert.equal(o.theme, 'light');
  assert.equal(o.lang, 'en');          // code wins over both
  assert.equal(o.speed, 1.25);
  assert.equal(o.codePanel, 'external');
  assert.equal(o.header, false);
  assert.equal(o.scenario, 'BUG-1');
  assert.deepEqual(o.ignored, ['bogus', 'mode2']);
  // a bad value keeps the default; a take name in ?voice= is not a boolean
  const d = embed.parseOptions('mode=4d&voice=kokoro&speed=100', null);
  assert.equal(d.mode, '3d'); assert.equal(d.voice, null); assert.equal(d.speed, 1);
  // data-attributes arrive camel-cased: data-code-panel -> codePanel, data-audio-base -> audioBase
  assert.equal(embed.parseOptions('', { codePanel: 'both', audioBase: 'https://x/a/' }).codePanel, 'both');
  assert.equal(embed.parseOptions('', { audioBase: 'https://x/a/' }).audioBase, 'https://x/a/');
});

test('messages: execviz.* commands run on the player, the rest is left alone', () => {
  const calls = [];
  const player = new Proxy({}, { get: (t, k) => (...a) => { calls.push([k, ...a]); return k === 'getState' ? { step: 3 } : undefined; } });
  assert.deepEqual(embed.handleMessage(player, { type: 'other.play' }), { handled: false });
  assert.deepEqual(embed.handleMessage(player, null), { handled: false });
  assert.deepEqual(embed.handleMessage(player, { type: 'execviz.nope' }), { handled: false });
  embed.handleMessage(player, { type: 'execviz.load', scenario: { id: 'X' } });
  embed.handleMessage(player, { type: 'execviz.load', url: 'scenarios/X.json' });
  embed.handleMessage(player, { type: 'execviz.seek', step: '4' });
  embed.handleMessage(player, { type: 'execviz.setVersion', version: 'now' });
  embed.handleMessage(player, { type: 'execviz.setAlternative', alternative: 'lock' });
  embed.handleMessage(player, { type: 'execviz.setNarration', narration: 'sequential' });
  embed.handleMessage(player, { type: 'execviz.panels', steps: false });
  embed.handleMessage(player, { type: 'execviz.gotoCode', file: 'A.java', line: '12', side: 'after' });
  const r = embed.handleMessage(player, { type: 'execviz.getState', id: 1 });
  assert.equal(r.handled, true); assert.deepEqual(r.reply, { step: 3 });
  assert.deepEqual(calls, [['load', { id: 'X' }], ['load', 'scenarios/X.json'], ['seek', 4], ['setAlternative', 'now'], ['setAlternative', 'lock'], ['setNarration', 'sequential'],
    ['togglePanels', { type: 'execviz.panels', steps: false }], ['gotoCode', 'A.java', 12, 'after'], ['getState']]);
  assert.deepEqual(embed.eventMessage('step', { step: 2 }), { type: 'execviz.step', step: 2 });
});

const SRC = {
  id: 'X', mode: 'files', base: 'b1', head: 'h1',
  files: [
    { path: 'mod/src/a/Resolver.java', before: 'class R {\n  void go() {\n    old();\n  }\n}\n', after: 'class R {\n  void go() {\n    sender.send(req);\n  }\n}\n' },
    { path: 'mod/src/a/Sender.java', before: '', after: 'class S {\n  void send(Req r) {\n    net.invoke(r);\n  }\n}\n' }
  ]
};
const STEP4 = { code: [{ file: 'Resolver.java', side: 'after', from: 2, to: 4 }], transition: { file: 'Resolver.java', side: 'after', line: 3, text: 'sender.send' } };
const STEP5 = { code: [{ file: 'Sender.java', side: 'after', from: 2, to: 3 }, { file: 'Resolver.java', side: 'before', from: 3, to: 3 }] };

test('code events: the step\'s lines, then the call that leads on (line, start, end), then the next step\'s lines', () => {
  const base = { k: 4, step: STEP4, next: STEP5, version: 'after', id: 'X', src: SRC, source: { mode: 'files', root: 'examples/x/base', patch: 'examples/x/x.diff' } };
  const s = embed.codeEvent(Object.assign({ phase: 'step' }, base));
  assert.equal(s.type, 'execviz.code');
  assert.equal(s.step, 4);
  assert.deepEqual(s.refs, [{ file: 'mod/src/a/Resolver.java', name: 'Resolver.java', side: 'after', lines: [2, 4] }]);
  assert.deepEqual(s.highlights, []);
  assert.deepEqual(s.focus, { file: 'mod/src/a/Resolver.java', side: 'after', line: 2 });
  assert.equal(s.source.root, 'examples/x/base'); assert.equal(s.source.base, 'b1');
  const b = embed.codeEvent(Object.assign({ phase: 'transition-blink' }, base));
  assert.deepEqual(b.highlights, [{ file: 'mod/src/a/Resolver.java', name: 'Resolver.java', side: 'after', line: 3, text: 'sender.send', start: 4, end: 15, kind: 'call' }]);
  assert.deepEqual(b.focus, { file: 'mod/src/a/Resolver.java', side: 'after', line: 3 });
  const g = embed.codeEvent(Object.assign({ phase: 'transition-go' }, base));
  assert.equal(g.step, 5);
  assert.deepEqual(g.refs.map((r) => [r.file, r.side, r.lines]), [['mod/src/a/Sender.java', 'after', [2, 3]], ['mod/src/a/Resolver.java', 'before', [3, 3]]]);
  assert.deepEqual(g.focus, { file: 'mod/src/a/Sender.java', side: 'after', line: 2 });
  // without the file texts: names stay as written, the substring has no columns
  const n = embed.codeEvent(Object.assign({}, base, { phase: 'transition-blink', src: null }));
  assert.equal(n.highlights[0].file, 'Resolver.java'); assert.equal(n.highlights[0].start, null);
});

test('the step of a line of code (the editor\'s cursor -> the player): the narrowest range that covers it', () => {
  const steps = [STEP4, STEP5, { code: [{ file: 'Resolver.java', side: 'after', from: 1, to: 5 }] }];
  assert.equal(embed.stepAtCode(steps, SRC, 'mod/src/a/Resolver.java', 3, 'after'), 1);
  assert.equal(embed.stepAtCode(steps, SRC, 'mod/src/a/Resolver.java', 5, 'after'), 3);
  assert.equal(embed.stepAtCode(steps, SRC, 'Sender.java', 2, 'after'), 2);
  assert.equal(embed.stepAtCode(steps, SRC, 'mod/src/a/Resolver.java', 3, 'before'), 2);
  assert.equal(embed.stepAtCode(steps, SRC, 'Other.java', 1), 0);
});

test('the layout follows the player\'s size, not the window\'s', () => {
  assert.equal(embed.sizeClass(1500, 900), '');
  assert.equal(embed.sizeClass(860, 520), 'narrow');
  assert.equal(embed.sizeClass(600, 400), 'narrow small');
  assert.equal(embed.sizeClass(420, 300), 'narrow small tiny');
});

test('UI strings: every English key has a Russian one', () => {
  const en = embed.strings('en'), ru = embed.strings('ru');
  assert.deepEqual(Object.keys(ru).sort(), Object.keys(en).sort());
  assert.equal(embed.strings('xx'), en);
});

test('embeddable: CSS scoped under .execviz, no inline handlers or eval, no style="" in markup, SVG ids prefixed', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'src', 'style.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  // every rule's selectors start at the root (keyframes and their steps aside)
  const sels = [];
  css.replace(/@keyframes[^{]*\{(?:[^{}]*\{[^}]*\})*[^}]*\}/g, '').replace(/([^{}]+)\{[^}]*\}/g, (m, s) => { sels.push(...s.split(',').map((x) => x.trim()).filter(Boolean)); return ''; });
  assert.ok(sels.length > 100);
  for (const s of sels) assert.ok(s.startsWith('.execviz'), s);
  for (const s of sels) assert.ok(!/#[a-z]/i.test(s), 'an id selector: ' + s);
  for (const f of ['app.js', 'diffview.js', 'render2d.js', 'render3d.js', 'hb.js', 'embed.js', 'boot.js']) {
    const js = fs.readFileSync(path.join(__dirname, '..', 'src', f), 'utf8');
    assert.ok(!/\son(click|load|error|input|change|mouse\w+)="/.test(js), f + ': an inline handler');
    assert.ok(!/\beval\(|new Function\(/.test(js), f + ': eval');
    assert.ok(!/style="/.test(js), f + ': style="" in markup (a strict CSP drops it)');
    assert.ok(!/\bid="(glow|arr\w*|hb\w|sceneclip)"/.test(js), f + ': an unprefixed SVG id');
  }
  const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
  assert.ok(!/<script>(?!<)|<script(?![^>]*\ssrc=)[^>]*>/.test(html), 'an inline script in index.html');
  assert.ok(!/<style/.test(html), 'an inline style in index.html');
});
