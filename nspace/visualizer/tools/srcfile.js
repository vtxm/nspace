// The code of a diff scenario (its "source" resolved: files before and after, the diff) next to it as
// scenarios/<ID>.src.js, which the player loads when the code is shown. One scenario, the one given.
// Usage: node tools/srcfile.js ID        (EXECVIZ_DATA: the data folder, else the player's own)
// Prints {"ok", "file", "kb"} or {"ok": true, "file": null} for a scenario without code to show.
const fs = require('fs');
const path = require('path');
const DATA = process.env.EXECVIZ_DATA || path.join(__dirname, '..');
const id = process.argv[2];
const out = (o, code = 0) => { process.stdout.write(JSON.stringify(o) + '\n'); process.exit(code); };
if (!id || !/^[A-Za-z0-9_.-]+$/.test(id)) out({ ok: false, error: 'usage: node tools/srcfile.js ID' }, 2);
const dir = path.join(DATA, 'scenarios');
let sc;
try { sc = JSON.parse(fs.readFileSync(path.join(dir, `${id}.json`), 'utf8')); } catch (e) { out({ ok: false, error: e.message }, 1); }
if (sc.kind !== 'diff' || !sc.source) out({ ok: true, file: null });
try {
  const diffsrc = require('./diffsrc.js');
  const js = diffsrc.sidecar(sc.id || id, diffsrc.resolve(sc));
  const f = path.join(dir, `${id}.src.js`);
  if (!fs.existsSync(f) || fs.readFileSync(f, 'utf8') !== js) fs.writeFileSync(f, js);
  out({ ok: true, file: `scenarios/${id}.src.js`, kb: Math.round(js.length / 1024) });
} catch (e) { out({ ok: false, error: `source not resolved: ${e.message}` }, 1); }
