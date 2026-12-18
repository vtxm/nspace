// The animated SVG export: one small self-contained file, every step's caption in it, animated by CSS only.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const os = require('os');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { exportSVG, timeline } = require('../src/svgexport.js');

const FIX = path.join(__dirname, 'fixtures');
const fixtures = fs.readdirSync(FIX).filter((f) => f.endsWith('.json'));
const compiled = (f) => { const m = dsl.compile(JSON.parse(fs.readFileSync(path.join(FIX, f), 'utf8'))).model; return { m, L: engine.layout(m) }; };
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

for (const f of fixtures) {
  test(`${f}: exports a small, script-free animated SVG with every caption`, () => {
    const { m, L } = compiled(f);
    const svg = exportSVG(m, L);
    assert.match(svg, /^<svg xmlns="http:\/\/www.w3.org\/2000\/svg"/);
    assert.ok(svg.trimEnd().endsWith('</svg>'));
    assert.ok(!/<script|javascript:|on\w+=/i.test(svg), 'no script');
    // ~2-4 KB per step: a 10-step scenario with nested containers stays well under 100 KB
    assert.ok(Buffer.byteLength(svg) < 100 * 1024, `small: ${Buffer.byteLength(svg)} bytes`);
    // tags balance
    const open = (svg.match(/<g[\s>]/g) || []).length, close = (svg.match(/<\/g>/g) || []).length;
    assert.equal(open, close);
    // every step and intro phrase is in a caption (first words, as wrapped)
    for (const s of m.steps) assert.ok(svg.includes(esc(s.text.split(/\s+/).slice(0, 3).join(' '))), s.text);
    for (const it of m.intro) assert.ok(svg.includes(esc(it.text.split(/\s+/).slice(0, 2).join(' '))), it.text);
    // one clock for everything; keyframes stay inside 0..100 %
    const total = timeline(m, null).total;
    assert.ok(svg.includes(`animation-duration:${Math.round(total * 100) / 100}s`));
    for (const p of svg.match(/[\d.]+%\{/g) || []) { const v = parseFloat(p); assert.ok(v >= 0 && v <= 100, p); }
    // without CSS animation the file still shows one clean picture: the final state, no message, one caption
    const shown = (re) => (svg.match(re) || []).filter((g) => !/opacity="0"/.test(g)).length;
    assert.equal(shown(/<g class="a c\w+"[^>]*>/g), 1, 'one caption without animation');
    assert.equal(shown(/<g class="a [mf]\w+"[^>]*>/g), 0, 'no message or flash without animation');
  });
}

test('the timeline follows the voice-over when there is one, and only for matching text', () => {
  const { m } = compiled('demo.json');
  const base = timeline(m, null);
  const voice = { intro: m.intro.map((it) => ({ dur: 6, src: it.text })), steps: m.steps.map((s, k) => ({ dur: k === 0 ? 9 : 1, src: k === 1 ? 'other text' : s.text })) };
  const t = timeline(m, voice);
  const st = (tl, k) => tl.items.find((i) => i.kind === 'step' && i.k === k);
  assert.equal(st(t, 0).len, 9 + engine.TIMING.voicePause);
  assert.equal(st(t, 1).len, engine.TIMING.step);              // voice of another text: ignored
  assert.equal(t.items.find((i) => i.kind === 'intro').len, 6 + engine.TIMING.voicePause);
  assert.ok(t.total > base.total);
});

test('tools/export-svg.js writes the file', () => {
  const out = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'execviz-svg-')), 'demo.svg');
  const msg = execFileSync(process.execPath, [path.join(__dirname, '..', 'tools', 'export-svg.js'), path.join(FIX, 'demo.json'), '--out', out]).toString();
  assert.match(msg, /wrote .*demo\.svg/);
  assert.ok(fs.readFileSync(out, 'utf8').includes('</svg>'));
});
