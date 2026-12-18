// The code panel lights a call by the text the browser drew, not by a count of characters: the call's characters are
// found among the text nodes of the line (syntax and word-diff spans split a line in pieces).
const test = require('node:test');
const assert = require('node:assert');
const { locate } = require('../src/diffview.js');

// the pieces of a line and the substring [from, from + len): the same text cut back out of the pieces
function cut(pieces, from, len) {
  const at = locate(pieces.map((p) => p.length), from, len);
  if (!at) return null;
  const [s, so, e, eo] = at;
  if (s === e) return pieces[s].slice(so, eo);
  return pieces[s].slice(so) + pieces.slice(s + 1, e).join('') + pieces[e].slice(0, eo);
}

test('a substring inside one piece, at its start, at its end', () => {
  const p = ['\t\tif (', 'a', ' < b && c) { ', 'doIt', '(x); }'];
  const line = p.join('');
  for (const w of ['doIt', '\t\tif', '(x); }', ' < b && c', 'a']) assert.strictEqual(cut(p, line.indexOf(w), w.length), w, w);
});

test('a substring across syntax and word-diff spans', () => {
  const p = ['return ', 'replica', 'Service', '.', 'invoke', '(req);'];
  const line = p.join('');
  for (const w of ['replicaService.invoke', 'Service.inv', 'return replica', 'invoke(req);']) assert.strictEqual(cut(p, line.indexOf(w), w.length), w, w);
});

test('tabs and entities count as one character each, as in the text nodes', () => {
  // the browser's text nodes hold "<" and "&" (not &lt; &amp;) and a tab as one character
  const p = ['\t', 'if', ' (a ', '<', ' b ', '&&', ' c) ', 'call', '();'];
  const line = p.join('');
  assert.strictEqual(cut(p, line.indexOf('call'), 4), 'call');
  assert.strictEqual(cut(p, line.indexOf('< b &&'), 6), '< b &&');
});

test('the nth occurrence and out of range', () => {
  const p = ['f(x); ', 'f', '(y);'];
  const line = p.join('');
  const second = line.indexOf('f(', 1);
  assert.deepStrictEqual(locate(p.map((x) => x.length), second, 2), [1, 0, 2, 1]);
  assert.strictEqual(locate(p.map((x) => x.length), line.length - 1, 5), null);
  assert.strictEqual(locate([], 0, 1), null);
});
