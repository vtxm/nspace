// index.html: every script and style sheet with a hash of its content in the URL (?v=), so a browser never runs an
// old copy of changed code from its cache; the hash changes only when the file does.
// Usage: node tools/stamp.js [--check]   (after a change to src/ or vendor/)
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const ROOT = path.join(__dirname, '..');
const page = path.join(ROOT, 'index.html');
const html = fs.readFileSync(page, 'utf8');
const stamped = html.replace(/(<(?:script|link)\b[^>]*?\s(?:src|href)=")((?:src|vendor)\/[\w./-]+\.(?:js|css))(?:\?v=\w*)?(")/g, (m, a, f, z) => {
  const file = path.join(ROOT, f);
  if (!fs.existsSync(file)) return a + f + z;
  return a + f + '?v=' + crypto.createHash('sha1').update(fs.readFileSync(file, 'latin1').replace(/\r\n/g, '\n'), 'latin1').digest('hex').slice(0, 8) + z;
});
if (process.argv.includes('--check')) {
  if (stamped !== html) { console.error('index.html: code versions are out of date: run node tools/stamp.js'); process.exit(1); }
  console.log('index.html: code versions up to date');
} else if (stamped !== html) {
  fs.writeFileSync(page, stamped);
  console.log('index.html: code versions updated');
}
