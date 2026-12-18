// Usage: node tools/check.js [files...]  — validate scenarios, print errors.
const fs = require('fs'), path = require('path');
const { compile } = require('../src/dsl.js');
const diffsrc = require('./diffsrc.js');
const voicecheck = require('./voicecheck.js');
const { layout, frameAt } = require('../src/engine.js');
const dir = path.join(__dirname, '..', 'scenarios');
const files = process.argv.slice(2).length ? process.argv.slice(2) : (fs.existsSync(dir) ? fs.readdirSync(dir) : []).filter((f) => f.endsWith('.json')).map((f) => path.join(dir, f));
let bad = 0;
for (const f of files) {
  let sc; try { sc = JSON.parse(fs.readFileSync(f, 'utf8')); } catch (e) { console.log('✗', f, 'JSON:', e.message); bad++; continue; }
  let src = null;
  if (sc && sc.kind === 'diff' && sc.source) { try { src = diffsrc.resolve(sc); } catch (e) { bad++; console.log('✗', path.basename(f), 'source:', e.message); continue; } }
  const r = compile(sc, { src });
  if (r.errors.length) { bad++; console.log('✗', path.basename(f)); r.errors.forEach((e) => console.log('   ', e)); continue; }
  const L = layout(r.model);
  for (let x = 0; x <= r.model.steps.length; x += 0.25) frameAt(r.model, L, x);
  // the voice-over: steps whose recording was made from another text stay silent in the player
  const mute = voicecheck.silent(voicecheck.load(path.join(__dirname, '..'), r.model.meta.id), r.model, path.join(__dirname, '..'));
  const voiceNote = mute.length ? ` · voice: ${mute.length} step(s) silent (${mute.slice(0, 4).map((m) => `${m.run} ${m.step}: ${m.why}`).join(', ')}${mute.length > 4 ? ', …' : ''}); remake: python tools/voice.py ${r.model.meta.id}` : '';
  console.log('✓', path.basename(f), r.model.steps.length, 'steps', (r.warnings.length ? r.warnings.join('; ') : '') + voiceNote);
}
process.exit(bad ? 1 : 0);
