// Code anchors that survive edits elsewhere in the file: a thread remembers its lines *and* their text
// (snippet + a few lines of context before and after). To find the place again:
//   1. the snippet is still at the remembered line -> there;
//   2. else every place whose lines are similar enough (>= 0.6) is scored: similarity + matching context lines
//      - distance; exact copies count as similarity 1; a non-exact winner is flagged `fuzzy`;
//   3. else null: the code is gone; the thread is shown as outdated at its old line.
// While the file is edited in the editor, `shift` moves anchors by the line delta of each change.
// Pure functions: no vscode import (tested with node --test).
'use strict';

const CONTEXT = 3;
const norm = (s) => String(s).replace(/\s+/g, ' ').trim();

function capture(lines, startLine, endLine, ctx = CONTEXT) {
  const s = Math.max(0, Math.min(startLine, lines.length - 1));
  const e = Math.max(s, Math.min(endLine, lines.length - 1));
  return {
    start: { line: s }, end: { line: e },
    snippet: lines.slice(s, e + 1).join('\n'),
    before: lines.slice(Math.max(0, s - ctx), s),
    after: lines.slice(e + 1, e + 1 + ctx),
  };
}

function similarity(a, b) {
  a = norm(a); b = norm(b);
  if (a === b) return 1;
  if (!a || !b) return 0;
  // Dice coefficient over character bigrams: cheap and robust to small edits
  const grams = (s) => { const m = new Map(); for (let i = 0; i < s.length - 1; i++) { const g = s.slice(i, i + 2); m.set(g, (m.get(g) || 0) + 1); } return m; };
  const ga = grams(a), gb = grams(b);
  let inter = 0;
  for (const [g, n] of ga) inter += Math.min(n, gb.get(g) || 0);
  const total = Math.max(1, a.length - 1 + b.length - 1);
  return (2 * inter) / total;
}

function contextScore(lines, start, n, anchor) {
  let score = 0;
  const before = anchor.before || [], after = anchor.after || [];
  for (let k = 1; k <= before.length; k++) {
    const i = start - k;
    if (i >= 0 && norm(lines[i]) === norm(before[before.length - k])) score++;
  }
  for (let k = 0; k < after.length; k++) {
    const i = start + n + k;
    if (i < lines.length && norm(lines[i]) === norm(after[k])) score++;
  }
  return score;
}

function relocate(lines, anchor) {
  const snip = String(anchor.snippet ?? '').split('\n');
  const n = snip.length;
  const orig = anchor.start ? anchor.start.line : 0;
  const at = (i) => { for (let k = 0; k < n; k++) if (norm(lines[i + k] ?? '\u0000') !== norm(snip[k])) return false; return true; };
  const result = (i, how, score) => ({ start: { line: i }, end: { line: i + n - 1 }, how, score, moved: i !== orig });
  if (orig + n <= lines.length && at(orig)) return result(orig, 'same', 1);
  // every position whose lines are similar enough: score = similarity (an exact match is 1) weighted against
  // matching context lines, so an edited line at its old place beats an identical line elsewhere
  let best = null;
  for (let i = 0; i + n <= lines.length; i++) {
    let sim = 0;
    for (let k = 0; k < n; k++) sim += similarity(lines[i + k], snip[k]);
    sim /= n;
    if (sim < 0.6) continue;
    const sc = sim * 4 + contextScore(lines, i, n, anchor) - Math.abs(i - orig) / 100000;
    if (!best || sc > best.sc) best = { i, sc, sim };
  }
  if (best) return best.sim === 1 ? result(best.i, 'exact', 1) : { ...result(best.i, 'fuzzy', best.sim), fuzzy: true };
  return null;
}

// A text change replaced old lines [fromLine, toLine] with `newLineCount` lines.
// Returns the anchor's new range, or `dirty: true` when the change touched the anchored lines.
function shift(range, fromLine, toLine, newLineCount) {
  const delta = newLineCount - (toLine - fromLine + 1);
  if (fromLine > range.end.line) return { ...range, dirty: false };
  if (toLine < range.start.line) return { start: { line: range.start.line + delta }, end: { line: range.end.line + delta }, dirty: false };
  return { start: range.start, end: { line: Math.max(range.start.line, range.end.line + delta) }, dirty: true };
}

module.exports = { capture, relocate, shift, similarity, CONTEXT };
