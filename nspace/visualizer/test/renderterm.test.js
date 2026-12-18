// The terminal view: the glyph tables, the software 3D picture of every frame, the text it writes.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const rt = require('../src/renderterm.js');

const FIX = path.join(__dirname, 'fixtures');
const SC = path.join(__dirname, '..', 'scenarios');
const files = [
  ...fs.readdirSync(FIX).filter((f) => f.endsWith('.json')).map((f) => path.join(FIX, f)),
  ...(fs.existsSync(SC) ? fs.readdirSync(SC).filter((f) => f.endsWith('.json')).map((f) => path.join(SC, f)) : []),
];

test('styles: real pixels and braille (one distinct character for every mask)', () => {
  assert.deepEqual(rt.GLYPH_ORDER, ['pixel', 'braille']);
  assert.ok(rt.GLYPHS.pixel.pixel);
  const G = rt.GLYPHS.braille, n = 1 << (G.gx * G.gy);
  assert.equal(G.ch.length, n);
  assert.equal(new Set(G.ch).size, n);
  assert.equal(G.ch[0], '⠀');
  for (const ch of G.ch) assert.equal(Array.from(ch).length, 1);
  assert.equal(G.ch[0xff], '⣿'); assert.equal(G.ch[1], '⠁'); assert.equal(G.ch[1 << 6], '⡀');
});

for (const file of files) {
  const name = path.basename(file);
  test(`${name}: every step draws as character cells`, () => {
    const res = dsl.compile(JSON.parse(fs.readFileSync(file, 'utf8')));
    if (!res.model) return;
    const models = res.model.alt ? res.model.alt.runs.map((r) => res.model.alt.models[r]) : [res.model];
    for (const m of models) {
      const L = engine.layout(m), st = rt.createState();
      for (let p = 0; p <= m.steps.length; p += 0.5) {
        const fr = engine.frameAt(m, L, p);
        const cells = rt.renderCells(st, m, L, fr, { glyphs: rt.GLYPH_ORDER[(p * 2) % rt.GLYPH_ORDER.length], cols: 72, rows: 22, dt: 0.05 });
        assert.equal(cells.ch.length, 72 * 22);
        assert.ok(cells.fg.every((v) => v >= 0 && v <= 255));
        // something is drawn: not one flat colour
        const seen = new Set();
        for (let k = 0; k < cells.ch.length; k++) seen.add(cells.ch[k] + cells.fg[k * 3] + ',' + cells.bg[k * 3] + ',' + cells.bg[k * 3 + 2]);
        assert.ok(seen.size > 10, `${name} @${p}: a picture`);
      }
    }
  });
}

test('the names are written as text into the cells', () => {
  const file = files.find((f) => /fixtures/.test(f));
  const m = dsl.compile(JSON.parse(fs.readFileSync(file, 'utf8'))).model, L = engine.layout(m);
  const cells = rt.renderCells(rt.createState(), m, L, engine.frameAt(m, L, m.steps.length), { glyphs: 'braille', cols: 160, rows: 50 });
  const text = [];
  for (let r = 0; r < cells.rows; r++) text.push(cells.ch.slice(r * cells.cols, (r + 1) * cells.cols).map((c, i) => (cells.text[r * cells.cols + i] ? c : ' ')).join(''));
  const all = text.join('\n');
  const tops = engine.frameAt(m, L, m.steps.length).ents.filter((e) => e.top).map((e) => e.name);
  assert.ok(tops.some((nm) => all.includes(nm.slice(0, 10))), 'a top-level name is on screen');
});

test('ANSI: 24-bit colours, one line per row; a second frame writes only what changed', () => {
  const file = files.find((f) => /fixtures/.test(f));
  const m = dsl.compile(JSON.parse(fs.readFileSync(file, 'utf8'))).model, L = engine.layout(m);
  const st = rt.createState();
  const a = rt.renderCells(st, m, L, engine.frameAt(m, L, 1), { cols: 60, rows: 20 });
  const s = rt.toANSI(a);
  assert.equal(s.split('\n').length, 20);
  assert.match(s, /\x1b\[48;2;\d+;\d+;\d+m/);
  const snap = rt.snapshot(a);
  assert.equal(rt.toANSI(a, { home: true, prev: snap }), '\x1b[0m', 'nothing changed: nothing written');
});

test('tools/term.js --frame prints one picture', () => {
  const file = files.find((f) => /fixtures/.test(f));
  const out = execFileSync(process.execPath, [path.join(__dirname, '..', 'tools', 'term.js'), file, '--frame', '1.5', '--size', '80x24', '--glyphs', 'braille'], { encoding: 'utf8' });
  const plain = out.replace(/\x1b\[[0-9;]*m/g, '');
  assert.equal(plain.trimEnd().split('\n').length, 24);
  assert.match(plain, /execviz/);
  assert.match(plain, /Шаг 2\//);
  // pixels: the header, a sixel picture of the rows between, the caption
  const six = execFileSync(process.execPath, [path.join(__dirname, '..', 'tools', 'term.js'), file, '--frame', '1.5', '--size', '80x24', '--gfx', 'sixel', '--cell', '8x16'], { encoding: 'utf8' });
  assert.match(six, /\x1bP0;1;0q"1;1;640;304#/);
  assert.match(six.replace(/\x1b\[[0-9;]*m/g, ''), /Шаг 2\//);
});

test('pixels: the cell size asked for, a sixel image and raw RGB of the picture rows', () => {
  const file = files.find((f) => /fixtures/.test(f));
  const m = dsl.compile(JSON.parse(fs.readFileSync(file, 'utf8'))).model, L = engine.layout(m);
  const st = rt.createState();
  const cells = rt.renderCells(st, m, L, engine.frameAt(m, L, 1), { glyphs: 'pixel', cols: 40, rows: 12, px: { gx: 6, gy: 12 }, cellAspect: 2 });
  assert.equal(st.R.W, 240); assert.equal(st.R.H, 144);
  assert.equal(cells.G.gx, 6);
  const six = rt.toSixel(st.R, { y0: 12, y1: 132, scale: 2 });
  assert.match(six, /^\x1bP0;1;0q"1;1;480;240#0;2;\d+;\d+;\d+/);
  assert.ok(six.endsWith('\x1b\\'));
  const regs = new Set(six.match(/#\d+;2;/g));
  assert.ok(regs.size > 8 && regs.size <= 255, 'a palette of up to 255 colours');
  assert.equal(six.split('-').length, Math.ceil(240 / 6), 'one band per 6 rows');
  assert.equal(rt.toRGB(st.R, 12, 132).length, 240 * 120 * 3);
});
