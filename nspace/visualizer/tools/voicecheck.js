// The voice-over of a scenario against its steps: which steps stay silent in the player and why. A step plays only
// when its recording was made from the text it has now (voice.js "src"), so an edited step is silent until the voice
// is made again (python tools/voice.py <ID>). Used by tools/check.js.
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');

/** The voice.js of a scenario, or null. */
function load(root, id) {
  const f = path.join(root, 'audio', id, 'voice.js');
  if (!fs.existsSync(f)) return null;
  const win = {};
  vm.runInNewContext(fs.readFileSync(f, 'utf8'), { window: win });
  return (win.EXECVIZ_VOICE || {})[id] || null;
}

/** [{run, step (1-based), why}] for every step of the compiled model that has no matching recording. */
function silent(voice, model, root) {
  const out = [];
  if (!voice) return out;
  const runs = model.alt ? model.alt.runs : [''];
  for (const run of runs) {
    const ms = (run ? model.alt.models[run] : model).steps;
    const vs = run ? (voice.runs && voice.runs[run] ? voice.runs[run].steps : run === 'baseline' ? voice.steps || [] : []) : voice.steps || [];
    ms.forEach((m, k) => {
      const v = vs[k];
      const why = !v ? 'no recording' : v.src != null && v.src !== m.text ? 'made from other text' : root && v.file && !fs.existsSync(path.join(root, v.file)) ? 'file missing' : null;
      if (why) out.push({ run: run || '-', step: k + 1, why });
    });
  }
  return out;
}

module.exports = { load, silent };
