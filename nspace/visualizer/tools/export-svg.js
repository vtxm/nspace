// Exports a scenario as one self-contained animated SVG (the 2D view with step captions, no audio):
// for a ticket or for anyone without the tool. Timing follows the voice-over when there is one.
// Usage: node tools/export-svg.js <ID | path/to/scenario.json> [--out file.svg] [--no-voice]
//        with alternatives (a diff too) one file per run: <ID>.baseline.svg, <ID>.<alternative id>.svg
//        default output: export/<ID>.svg
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dsl = require('../src/dsl.js');
const engine = require('../src/engine.js');
const { exportSVG } = require('../src/svgexport.js');

const ROOT = path.join(__dirname, '..');
const DATA = process.env.EXECVIZ_DATA || ROOT;   // nspace: the user's data folder
const args = process.argv.slice(2);
const flag = (f) => { const i = args.indexOf(f); if (i < 0) return null; const v = args[i + 1]; args.splice(i, 2); return v; };
const out0 = flag('--out');
const noVoice = args.includes('--no-voice');
const pos = args.filter((a) => !a.startsWith('--'));
if (pos.length !== 1) { console.error('usage: node tools/export-svg.js <ID | file.json> [--out file.svg] [--no-voice]'); process.exit(2); }

const arg = pos[0];
const file = fs.existsSync(arg) ? arg : path.join(DATA, 'scenarios', arg + '.json');
if (!fs.existsSync(file)) { console.error(`no scenario ${arg} (looked for ${file})`); process.exit(1); }
const sc = JSON.parse(fs.readFileSync(file, 'utf8'));
const res = dsl.compile(sc);
if (!res.model) { console.error('scenario is not valid:\n  ' + res.errors.join('\n  ')); process.exit(1); }
const id = res.model.meta.id || path.basename(file, '.json');

// voice.js only for its timings: window.EXECVIZ_VOICE[id] = {intro: [{dur, src}], steps: [...]}
let voice = null;
const vjs = path.join(DATA, 'audio', id, 'voice.js');
if (!noVoice && fs.existsSync(vjs)) {
  const ctx = { window: {} };
  try { vm.runInNewContext(fs.readFileSync(vjs, 'utf8'), ctx); voice = (ctx.window.EXECVIZ_VOICE || {})[id] || null; } catch (e) { console.error('voice.js unreadable, default timing: ' + e.message); }
}

// alternatives: one SVG per run, on the same layout (<ID>.baseline.svg, <ID>.<alternative>.svg)
const alt = res.model.alt;
const runs = alt ? alt.runs.map((r) => [r, alt.models[r]]) : [[null, res.model]];
const stepsOf = (run) => (voice.runs && voice.runs[run] ? voice.runs[run].steps : voice[run === 'baseline' ? 'now' : run] ? voice[run === 'baseline' ? 'now' : run].steps : null);
for (const [side, model] of runs) {
  const vs = side && voice ? stepsOf(side) : null;
  const v = side && voice ? (vs ? Object.assign({}, voice, { steps: vs }) : null) : voice;
  const svg = exportSVG(model, engine.layout(model), { voice: v });
  const base = out0 || path.join(DATA, 'export', id + '.svg');
  const out = side ? base.replace(/\.svg$/i, '') + '.' + side + '.svg' : base;
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, svg);
  console.log(`wrote ${out} (${(Buffer.byteLength(svg) / 1024).toFixed(1)} KB${v ? ', timed by the voice-over' : ''})`);
}
