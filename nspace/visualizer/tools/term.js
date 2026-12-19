#!/usr/bin/env node
// Plays a scenario in a real terminal: the 3D scene as real pixels (sixel or kitty graphics) or as braille characters
// in truecolor (src/renderterm.js).
// Usage: node tools/term.js <ID | path/to/scenario.json> [options]
//   --glyphs pixel|braille   pixel (default): the picture itself, drawn by the terminal: kitty graphics (Ghostty,
//                     kitty, WezTerm, Konsole) or sixel (Windows Terminal 1.22+, foot, WezTerm, mlterm, xterm -ti vt340);
//                     braille: 2×4 dots a character, any font. Without graphics in the terminal: braille
//   --gfx kitty|sixel which picture protocol (default: asked from the terminal, then guessed from its environment)
//   --scale <n>       pixels: 1 = one picture pixel per screen pixel (default), 2 = half the resolution, faster
//   --cell <W>x<H>    pixels: the size of a character cell in screen pixels (default: asked from the terminal, else 10x20)
//   --run <id>        with alternatives: the run to play (baseline, or an alternative's id); Tab switches while playing
//   --speed <x>       1 = the player's pace at 1×
//   --fps <n>         frames per second at most (default 30; pixels: as fast as the terminal takes them)
//   --frame <pos>     print one picture and exit: pos 0 is the start, k the end of step k (2.5: the middle of step 3)
//   --size <C>x<R>    the picture's size in characters (default: the terminal's, or 120x40 for --frame)
//   --voice on|off    the voice-over (audio/<ID>/, made by tools/voice.py), played by ffplay, mpv, paplay or Python
//                     (soundfile + sounddevice); a step lasts as long as its voice. Default: on when there is one
// Keys: Space pause · ←/→ previous/next step · Home/End · A/D turn and W/S (↑/↓) tilt the camera ·
//       +/− zoom · C camera back to auto · G pixels/braille · [ ] speed · Tab next run · L labels · V voice · Q quit
'use strict';
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const rt = require('../src/renderterm.js');

const ROOT = path.join(__dirname, '..');
const DATA = process.env.EXECVIZ_DATA || ROOT;   // nspace: the user's data folder
const args = process.argv.slice(2);
const flag = (f) => { const i = args.indexOf(f); if (i < 0) return null; const v = args[i + 1]; args.splice(i, 2); return v; };
let glyphs = flag('--glyphs') || 'pixel';
let gfx = flag('--gfx');
const scale = Math.max(1, Math.min(4, +(flag('--scale') || 1) || 1));
const cellArg = flag('--cell');
let runArg = flag('--run');
let speed = +(flag('--speed') || 1) || 1;
const fps = Math.max(5, Math.min(60, +(flag('--fps') || 30) || 30));
const frameArg = flag('--frame');
const sizeArg = flag('--size');
const voiceArg = flag('--voice');
let showLabels = !args.includes('--no-labels');
const pos0 = args.filter((a) => !a.startsWith('--'));
if (pos0.length !== 1 || !rt.GLYPHS[glyphs] || (gfx && gfx !== 'kitty' && gfx !== 'sixel')) {
  console.error('usage: node tools/term.js <ID | file.json> [--glyphs pixel|braille] [--gfx kitty|sixel] [--scale N] [--cell WxH] [--run ID] [--speed X] [--fps N] [--frame POS] [--size CxR]');
  process.exit(2);
}
const file = fs.existsSync(pos0[0]) ? pos0[0] : path.join(DATA, 'scenarios', pos0[0] + '.json');
if (!fs.existsSync(file)) { console.error(`no scenario ${pos0[0]} (looked for ${file})`); process.exit(1); }
const res = dsl.compile(JSON.parse(fs.readFileSync(file, 'utf8')));
if (!res.model) { console.error('scenario is not valid:\n  ' + res.errors.join('\n  ')); process.exit(1); }

// the runs: one, or the baseline and its alternatives (each on its own layout, as tools/export-svg.js does)
const alt = res.model.alt;
const runs = alt ? alt.runs.slice() : [null];
let run = alt ? (runs.includes(runArg) ? runArg : runs[0]) : null;
let model, L, n;
function setRun(r) {
  run = r;
  model = alt ? alt.models[r] : res.model;
  L = engine.layout(model);
  n = model.steps.length;
}
setRun(run);

const TAG = { added: [0.71, 0.42, 1], added2: [0.18, 0.84, 0.63] };
const runCol = () => (alt && alt.tags && TAG[alt.tags[run]]) || null;
const st = rt.createState();
const size = () => {
  if (sizeArg) { const [c, r] = sizeArg.split('x').map(Number); return { cols: c || 120, rows: r || 40 }; }
  return { cols: process.stdout.columns || 120, rows: process.stdout.rows || 40 };
};

// ---- text rows around the picture: a header, the step caption, the keys ------------------------------------------
const WHITE = [0.86, 0.92, 0.98], DIM = [0.45, 0.55, 0.65], CYAN = [0.31, 0.85, 1], RED = [1, 0.33, 0.4], GREEN = [0.3, 0.9, 0.55], AMBER = [1, 0.7, 0.28];
const BAR = [0.04, 0.06, 0.09];
function wrap(text, width, lines) {
  const words = String(text || '').split(/\s+/).filter(Boolean), out = [];
  let cur = '';
  for (const w of words) {
    if ((cur + ' ' + w).trim().length > width) { if (cur) out.push(cur); cur = w; if (out.length >= lines) break; } else cur = (cur + ' ' + w).trim();
  }
  if (out.length < lines && cur) out.push(cur);
  if (out.length === lines && words.join(' ').length > out.join(' ').length) out[lines - 1] = out[lines - 1].slice(0, Math.max(0, width - 1)) + '…';
  return out;
}
function bar(cells, row, parts) {
  rt.putText(cells, 0, row, ' '.repeat(cells.cols), WHITE, { bg: BAR });
  let x = 1;
  for (const [t, c] of parts) { rt.putText(cells, x, row, t, c, { bg: BAR }); x += Array.from(t).length; }
}
function decorate(cells, fr, playing) {
  const id = model.meta.id || path.basename(file, '.json');
  const runName = alt ? ' · ' + (alt.names[run] || run) : '';
  bar(cells, 0, [['execviz ', CYAN], [id + runName + ' — ', WHITE], [model.meta.title || '', DIM]]);
  const text = fr.caption === 0 ? (model.meta.initial || model.meta.title || '') : fr.step ? fr.step.text : '';
  const head = fr.caption === 0 ? 'Начало' : `Шаг ${fr.caption}/${fr.total}`;
  const bad = fr.final && fr.violations && fr.violations.length ? fr.violations[fr.violations.length - 1].text : null;
  const good = fr.final && fr.successes && fr.successes.length ? fr.successes[fr.successes.length - 1].text || '' : null;
  const lines = wrap(text, cells.cols - head.length - 4, 2);
  const r0 = cells.rows - 4;
  bar(cells, r0, [[head + '  ', fr.step && fr.step.result ? (bad ? RED : GREEN) : AMBER], [lines[0] || '', WHITE]]);
  bar(cells, r0 + 1, [[' '.repeat(head.length + 2), WHITE], [lines[1] || '', WHITE]]);
  bar(cells, r0 + 2, bad ? [['▲ ' + bad, RED]] : good != null ? [['√ ' + good, GREEN]] : [['', WHITE]]);
  const keys = `${playing ? '▶' : '‖'} ${speed}× · ${VOICE && PLAYER ? (voiceOn ? 'голос V · ' : 'без голоса V · ') : ''}${glyphs === 'pixel' ? 'пиксели: ' + (gfx || '?') : rt.GLYPHS[glyphs].title} · Пробел пауза · ←/→ шаги · A/D W/S камера · +/− зум · C авто · G пиксели/Брайль · [ ] скорость${alt ? ' · Tab вариант' : ''} · Q выход`;
  bar(cells, r0 + 3, [[keys, DIM]]);
}

/** Which picture protocol the terminal's environment suggests (before asking it). */
function guessGfx() {
  const e = process.env, tp = (e.TERM_PROGRAM || '').toLowerCase(), term = (e.TERM || '').toLowerCase();
  if (e.KITTY_WINDOW_ID || tp === 'ghostty' || term.includes('kitty') || term.includes('ghostty') || tp === 'wezterm' || e.KONSOLE_VERSION) return 'kitty';
  if (e.WT_SESSION || term.includes('foot') || tp === 'mlterm') return 'sixel';
  return null;
}
// pixels: the terminal's cell in screen pixels; a cell of the picture is that divided by --scale
let cell = cellArg ? (([w, h]) => ({ w: w || 10, h: h || 20 }))(cellArg.split('x').map(Number)) : null;
const PIC = { top: 1, bottom: 4 };   // the rows above and below the picture (header, caption, keys)
function frameCells(pos, dt, playing, sz) {
  const fr = engine.frameAt(model, L, pos);
  const c = cell || { w: 10, h: 20 };
  const px = glyphs === 'pixel' ? { gx: Math.max(1, Math.floor(c.w / scale)), gy: Math.max(1, Math.floor(c.h / scale)) } : null;
  const cells = rt.renderCells(st, model, L, fr, { glyphs, px, cellAspect: px ? c.h / c.w : 2, cols: sz.cols, rows: sz.rows, dt, runCol: runCol(), labels: showLabels, ...PIC });
  decorate(cells, fr, playing);
  return cells;
}

// ---- pixels: the picture rows as an image, the rest as text ---------------------------------------------------------
const esc = (rgb) => `${rgb[0]};${rgb[1]};${rgb[2]}`;
/** The text of the given rows (whole rows) and of the text cells of the picture rows, as escape codes. */
function textOver(cells, wholeRows, prevText) {
  const out = [];
  // the labels of the last frame go first (kitty: the picture shows again under them)
  if (prevText) for (const k of prevText) out.push(`\x1b[${Math.floor(k / cells.cols) + 1};${(k % cells.cols) + 1}H\x1b[0m `);
  const now = [];
  for (let y = 0; y < cells.rows; y++) {
    const whole = wholeRows(y);
    let at = -1;
    for (let x = 0; x < cells.cols; x++) {
      const k = y * cells.cols + x;
      if (!whole && !cells.text[k]) continue;
      if (!whole) now.push(k);
      if (at !== x) out.push(`\x1b[${y + 1};${x + 1}H`);
      out.push(`\x1b[48;2;${esc(cells.bg.subarray(k * 3, k * 3 + 3))};38;2;${esc(cells.fg.subarray(k * 3, k * 3 + 3))}m${cells.ch[k]}`);
      at = x + 1;
    }
  }
  out.push('\x1b[0m');
  return { text: out.join(''), labels: now };
}
/** The picture rows of the frame as an image at the cursor: sixel or kitty graphics. */
function image(cells) {
  const G = cells.G, R = st.R, y0 = PIC.top * G.gy, y1 = (cells.rows - PIC.bottom) * G.gy;
  if (gfx === 'kitty') {
    const data = zlib.deflateSync(rt.toRGB(R, y0, y1), { level: 1 }).toString('base64');
    const parts = [];
    for (let i = 0; i < data.length; i += 4096) {
      const more = i + 4096 < data.length ? 1 : 0;
      parts.push(i === 0
        ? `\x1b_Ga=T,f=24,o=z,s=${R.W},v=${y1 - y0},c=${cells.cols},r=${cells.rows - PIC.top - PIC.bottom},i=7,p=1,q=2,C=1,z=-1,m=${more};${data.slice(i, i + 4096)}\x1b\\`
        : `\x1b_Gm=${more},q=2;${data.slice(i, i + 4096)}\x1b\\`);
    }
    return parts.join('');
  }
  return rt.toSixel(R, { y0, y1, scale });
}
const isBar = (cells) => (y) => y < PIC.top || y >= cells.rows - PIC.bottom;

// ---- the voice-over: audio/<ID>/voice.js (its manifest) and a clip per step ----------------------------------------
const { spawn, spawnSync } = require('child_process');
const VOICE = (() => {
  if (voiceArg === 'off') return null;
  const id = res.model.meta.id || path.basename(file, '.json');
  const mf = path.join(DATA, 'audio', id, 'voice.js');
  if (!fs.existsSync(mf)) return null;
  try { const t = fs.readFileSync(mf, 'utf8'); return JSON.parse(t.slice(t.indexOf('= {') + 2).trim().replace(/;$/, '')); } catch (e) { return null; }
})();
// a command that plays an audio file: the first one found on PATH
const PLAYER = (() => {
  if (!VOICE) return null;
  const has = (cmd) => { try { return spawnSync(process.platform === 'win32' ? 'where' : 'which', [cmd], { stdio: 'ignore' }).status === 0; } catch (e) { return false; } };
  if (has('ffplay')) return (f) => ['ffplay', ['-nodisp', '-autoexit', '-loglevel', 'quiet', f]];
  if (has('mpv')) return (f) => ['mpv', ['--no-video', '--really-quiet', f]];
  if (has('paplay')) return (f) => ['paplay', [f]];
  const py = process.env.EXECVIZ_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const code = 'import sys,soundfile as f,sounddevice as d;a,r=f.read(sys.argv[1]);d.play(a,r);d.wait()';
  if (spawnSync(py, ['-c', 'import soundfile, sounddevice'], { stdio: 'ignore' }).status === 0) return (f) => [py, ['-c', code, f]];
  return null;
})();
let voiceOn = !!(VOICE && PLAYER), clip = null;
/** The clip of step k (0-based) of the run on screen: only when its text is the step's text (not a stale one). */
function clipOf(kk) {
  if (!VOICE || (alt && run !== runs[0])) return null;
  const v = (VOICE.steps || [])[kk], step = model.steps[kk];
  if (!v || !step || (v.src != null && step.text != null && v.src !== step.text)) return null;
  const f = path.join(DATA, v.file);
  return fs.existsSync(f) ? { file: f, dur: +v.dur || 0 } : null;
}
function hush() { if (clip) { try { clip.kill(); } catch (e) { /* gone */ } clip = null; } }
function say(kk) {
  hush();
  const c = voiceOn && clipOf(kk);
  if (!c) return;
  const [cmd, a] = PLAYER(c.file);
  try { clip = spawn(cmd, a, { stdio: 'ignore', windowsHide: true }); clip.on('error', () => { clip = null; }); } catch (e) { clip = null; }
}

// ---- one picture --------------------------------------------------------------------------------------------------
if (frameArg != null || !process.stdout.isTTY || !process.stdin.isTTY) {
  const sz = sizeArg ? size() : { cols: 120, rows: 40 };
  const pos = frameArg == null ? n : Math.max(0, Math.min(n, +frameArg || 0));
  if (glyphs === 'pixel' && !gfx) gfx = guessGfx() || 'sixel';
  const cells = frameCells(pos, 0, false, sz);
  // a pipe takes the text in parts: exit once it is all written
  if (glyphs !== 'pixel') { process.stdout.write(rt.toANSI(cells) + '\x1b[0m\n', () => process.exit(0)); return; }
  // the header, the picture, the caption: one after the other (the labels are not written over the picture here)
  const rowsText = (a, b) => rt.toANSI({ ...cells, rows: b - a, ch: cells.ch.slice(a * cells.cols, b * cells.cols), fg: cells.fg.subarray(a * cells.cols * 3, b * cells.cols * 3), bg: cells.bg.subarray(a * cells.cols * 3, b * cells.cols * 3) });
  process.stdout.write(rowsText(0, PIC.top) + '\n' + image(cells).replace(',C=1', '') + (gfx === 'kitty' ? '\n' : '') + rowsText(cells.rows - PIC.bottom, cells.rows) + '\x1b[0m\n', () => process.exit(0));
  return;
}

// ---- playing --------------------------------------------------------------------------------------------------------
// the step clock of the player (app.js): a step lasts TIMING.step × phaseK seconds at 1×, its motion takes
// TRANSITION of that, the rest holds; with the voice-over on, at least as long as its clip and a pause after it
const stepLen = (k) => {
  const base = (engine.TIMING.step * engine.phaseK(model.steps[k])) / speed;
  const c = voiceOn && clipOf(k);
  return c ? Math.max(base, c.dur + (engine.TIMING.voicePause || 0.6)) : base;
};
const animLen = (k) => Math.min((engine.TIMING.step * engine.TRANSITION * engine.phaseK(model.steps[k])) / speed, stepLen(k));
let k = 0, t = 0, playing = true, hold = 1.2;   // k: the step playing (0-based), t: seconds into it; hold: a pause at the start
let said = -1;                                   // the step whose clip was started
const pos = () => (k >= n ? n : k + engine.stepU(t, stepLen(k), animLen(k)));
const goTo = (kk) => { k = Math.max(0, Math.min(n, kk)); t = 0; said = -1; hush(); };

const out = process.stdout;
let quitting = false;
const clearImages = () => (gfx === 'kitty' ? '\x1b_Ga=d,d=A,q=2\x1b\\' : '');
function quit() {
  if (quitting) return;
  quitting = true;
  hush();
  out.write(clearImages() + '\x1b[0m\x1b[?25h\x1b[?1049l');
  process.exit(0);
}
process.on('SIGINT', quit);
process.on('exit', () => { hush(); if (!quitting) out.write(clearImages() + '\x1b[0m\x1b[?25h\x1b[?1049l'); });
let prev = null, fresh = true, touched = true, prevLabels = null;   // the last frame on screen
out.on('resize', () => { out.write('\x1b[2J'); fresh = true; });

function onKey(s) {
  const u = st.cam.user;
  touched = true;
  // Q (й in the Russian layout), Esc, Ctrl+C; also as the kitty keyboard protocol sends them (CSI 27 u, CSI 99;5 u)
  if (s === 'q' || s === 'Q' || s === 'й' || s === 'Й' || s === '\x03' || s === '\x1b' || /^\x1b\[(27|99;5|1081)(;\d+)?u$/.test(s)) return quit();
  if (s === ' ') { if (k >= n) goTo(0); playing = !playing; if (!playing) hush(); else { t = 0; said = -1; } }
  else if ((s === 'v' || s === 'V' || s === 'м' || s === 'М') && VOICE && PLAYER) { voiceOn = !voiceOn; if (!voiceOn) hush(); else said = -1; }
  else if (s === '\x1b[C') { goTo(k + 1); playing = false; }
  else if (s === '\x1b[D') { goTo(t > 0.3 ? k : k - 1); playing = false; }
  else if (s === '\x1b[H' || s === '\x1b[1~') { goTo(0); }
  else if (s === '\x1b[F' || s === '\x1b[4~') { goTo(n); playing = false; }
  else if (s === 'a' || s === 'A' || s === 'ф' || s === 'Ф') u.yaw += 0.12;
  else if (s === 'd' || s === 'D' || s === 'в' || s === 'В') u.yaw -= 0.12;
  else if (s === 'w' || s === 'W' || s === 'ц' || s === 'Ц' || s === '\x1b[A') u.pitch += 0.08;
  else if (s === 's' || s === 'S' || s === 'ы' || s === 'Ы' || s === '\x1b[B') u.pitch -= 0.08;
  else if (s === '+' || s === '=') u.zoom = Math.max(0.25, u.zoom / 1.15);
  else if (s === '-' || s === '_') u.zoom = Math.min(4, u.zoom * 1.15);
  else if (s === 'c' || s === 'C' || s === 'с' || s === 'С') st.cam.user = { yaw: 0, pitch: 0, zoom: 1, pan: [0, 0, 0] };
  else if (s === 'g' || s === 'G' || s === 'п' || s === 'П') { glyphs = glyphs === 'pixel' || !gfx ? 'braille' : 'pixel'; out.write('\x1b[2J'); fresh = true; }
  else if (s === 'l' || s === 'L' || s === 'д' || s === 'Д') showLabels = !showLabels;
  else if (s === ']' || s === 'ъ') speed = Math.min(4, +(speed * 1.5).toFixed(2));
  else if (s === '[' || s === 'х') speed = Math.max(0.25, +(speed / 1.5).toFixed(2));
  else if (s === '\t' && alt) { setRun(runs[(runs.indexOf(run) + 1) % runs.length]); goTo(0); hold = 0.8; playing = true; st.cam.init = false; }
}

/**
 * Asks the terminal (answers come on stdin): the cell size in pixels (CSI 16 t; else the text area, CSI 14 t),
 * kitty graphics (a query that only a kitty-graphics terminal answers) and sixel (attribute 4 of the device attributes,
 * CSI c, which every terminal answers last).
 */
function ask(done) {
  let buf = '', over = false;
  const finish = () => {
    if (over) return;
    over = true;
    process.stdin.off('data', got);
    let m = /\x1b\[6;(\d+);(\d+)t/.exec(buf);
    if (!cell && m && +m[1] > 0) cell = { w: +m[2], h: +m[1] };
    m = /\x1b\[4;(\d+);(\d+)t/.exec(buf);
    if (!cell && m && +m[1] > 0) { const sz = size(); cell = { w: Math.floor(+m[2] / sz.cols), h: Math.floor(+m[1] / sz.rows) }; }
    const kitty = /\x1b_Gi=31;OK/.test(buf), da = /\x1b\[\?([\d;]*)c/.exec(buf), sixel = !!(da && da[1].split(';').includes('4'));
    if (!gfx) gfx = kitty ? 'kitty' : sixel ? 'sixel' : guessGfx();
    if (!gfx && glyphs === 'pixel') glyphs = 'braille';   // no pictures in this terminal
    process.stdin.on('data', onKey);
    done();
  };
  const got = (s) => { buf += s; if (/\x1b\[\?[\d;]*c/.test(buf)) finish(); };
  process.stdin.on('data', got);
  out.write('\x1b[16t\x1b[14t\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c');
  setTimeout(finish, 800);
}

process.stdin.setRawMode(true);
process.stdin.resume();
process.stdin.setEncoding('utf8');
out.write('\x1b[?1049h\x1b[?25l\x1b[2J');
let last = Date.now();
function loop() {
  const now = Date.now(), dt = Math.min(0.1, (now - last) / 1000);
  last = now;
  const advancing = playing && k < n;
  if (playing && k < n) {
    if (hold > 0) hold -= dt;
    else {
      if (said !== k) { said = k; say(k); }
      t += dt;
      if (t >= stepLen(k)) { k += 1; t = 0; }
    }
  }
  if (k >= n) playing = false;
  const sz = size();
  if (glyphs !== 'pixel') {
    const cells = frameCells(pos(), dt, playing, sz);
    out.write(rt.toANSI(cells, { home: true, prev: fresh ? null : prev }));
    prev = rt.snapshot(cells); fresh = false; prevLabels = null;
  } else if (advancing || st.moving || touched || fresh) {
    // pixels: a new picture only when something moved; written in one go (synchronized output where supported)
    const cells = frameCells(pos(), dt, playing, sz);
    const tx = textOver(cells, isBar(cells), fresh || gfx !== 'kitty' ? null : prevLabels);   // sixel: the new picture already covers them
    out.write('\x1b[?2026h' + `\x1b[${PIC.top + 1};1H` + image(cells) + tx.text + '\x1b[?2026l');
    prevLabels = tx.labels; fresh = false; prev = null; touched = false;
  }
  setTimeout(loop, Math.max(1, 1000 / fps - (Date.now() - now)));
}
ask(loop);
