// Validates one scenario given as JSON on stdin; prints {ok, id, steps, errors, warnings} as JSON.
// Used by tools/add.py; also handy on its own: node tools/validate.js < my.json
const { compile } = require('../src/dsl.js');
const { layout, frameAt } = require('../src/engine.js');
let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => (raw += d));
process.stdin.on('end', () => {
  const out = { ok: false, id: null, steps: 0, errors: [], warnings: [] };
  let sc;
  try { sc = JSON.parse(raw); } catch (e) { out.errors.push('invalid JSON: ' + e.message); return done(out); }
  try {
    let src = null;
    if (sc && sc.kind === 'diff' && sc.source) { try { src = require('./diffsrc.js').resolve(sc); } catch (e) { out.errors.push('source: ' + e.message); return done(out); } }
    const r = compile(sc, { src });
    out.errors = r.errors; out.warnings = r.warnings || [];
    if (r.model) {
      out.id = r.model.meta.id || null; out.steps = r.model.steps.length;
      if (!r.errors.length) { const L = layout(r.model); for (let x = 0; x <= r.model.steps.length; x += 0.25) frameAt(r.model, L, x); }
    }
  } catch (e) { out.errors.push('internal: ' + e.message); }
  out.ok = !out.errors.length;
  done(out);
});
function done(o) { process.stdout.write(JSON.stringify(o)); process.exit(o.ok ? 0 : 1); }
