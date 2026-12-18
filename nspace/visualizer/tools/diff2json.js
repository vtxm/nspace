#!/usr/bin/env node
/*
 * A unified diff (git diff, or a pull request's .diff) -> the scopes it touches and its hunks as JSON, for the
 * "change.hunks" of a diff scenario. A scenario covers one scope (a method, a request path), not the whole PR:
 *
 *   git diff BASE HEAD | node tools/diff2json.js - --list                 scopes: file, method, +/-, hunk ids
 *   git diff BASE HEAD | node tools/diff2json.js - --scope resolveTxState  hunks of the scopes that match (regex;
 *                                                                          repeat --scope for several)
 *   ... --hunk PartitionReplicaListener#7                                  add single hunks by id
 * Options: --tests (keep test files; left out by default), --context N (context lines kept around changes, default 3),
 *          --out FILE (write instead of printing).
 * Hunk ids are stable: <file name without extension>#<n-th hunk of that file>.
 * Scopes: the method (or class / function) each changed line is in, from the diff's own section headers and the
 * declarations seen in the hunk; for Java, Kotlin, C#, C++, JS/TS, Python, Go.
 */
'use strict';
const fs = require('fs');
const path = require('path');

const KEYWORDS = new Set(['if', 'for', 'while', 'switch', 'catch', 'return', 'new', 'else', 'do', 'try', 'synchronized', 'throw', 'assert', 'super', 'this']);
// a declaration line: "... name(" for methods/functions; "class|interface|record|enum Name" for types
const METHOD = /^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|protected|static|final|abstract|synchronized|native|default|override|async|virtual|inline|export|func|def|fun)\s+)*(?:<[^>]+>\s+)?(?:[\w$.<>[\],?\s]+?\s+)?([A-Za-z_$][\w$]*)\s*\([^;]*$/;
const TYPE = /^\s*(?:(?:public|private|protected|static|final|abstract|sealed)\s+)*(?:class|interface|record|enum|struct)\s+([A-Za-z_$][\w$]*)/;

function declOf(line) {
  const t = TYPE.exec(line);
  if (t) return { kind: 'type', name: t[1] };
  const m = METHOD.exec(line);
  if (m && !KEYWORDS.has(m[1]) && !/^\s*(?:return|new|throw|else|case)\b/.test(line) && !/[=]\s*[^=]/.test(line.split('(')[0]) && !/^\s*[\w$.]+\s*\(/.test(line)) return { kind: 'method', name: m[1] };
  // a JS/TS method or constructor without modifiers: "name(args) {" (a call does not end with "{"; a lambda has an arrow)
  const js = /^\s*(?:get\s+|set\s+|async\s+|\*\s*)?([A-Za-z_$][\w$]*)\s*\([^;]*\)\s*(?::\s*[^={;]+)?\{\s*$/.exec(line);
  if (js && !KEYWORDS.has(js[1]) && !/=>|->/.test(line)) return { kind: 'method', name: js[1] };
  return null;
}

function parse(text) {
  const files = [];
  let file = null, hunk = null;
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (l.startsWith('diff --git ')) { file = { path: null, old: null, hunks: [] }; files.push(file); hunk = null; continue; }
    if (l.startsWith('--- ')) { if (!file) { file = { path: null, old: null, hunks: [] }; files.push(file); } file.old = l.slice(4).replace(/^a\//, ''); continue; }
    if (l.startsWith('+++ ')) { file.path = l.slice(4).replace(/^b\//, ''); if (file.path === '/dev/null') file.path = file.old; continue; }
    const h = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/.exec(l);
    if (h && file) { hunk = { oldStart: +h[1], newStart: +h[3], header: h[5] || '', lines: [] }; file.hunks.push(hunk); continue; }
    if (!hunk) continue;
    if (l.startsWith('\\')) continue;   // "\ No newline at end of file"
    const t = l[0];
    if (t === ' ' || t === '+' || t === '-') hunk.lines.push([t, l.slice(1)]);
    else if (l === '') hunk.lines.push([' ', '']);
  }
  return files.filter((f) => f.path);
}

const isTest = (p) => /(^|\/)(test|tests|integrationTest|testFixtures|__tests__)\//.test(p) || /Test\.\w+$|_test\.\w+$|\.test\.\w+$/.test(p);

/** Line numbers, the scope of every line, trimmed context; one entry per hunk. */
function hunksOf(file, context) {
  const base = path.basename(file.path).replace(/\.[^.]+$/, '');
  let scopeBefore = null;   // what the previous hunk of this file ended in
  return file.hunks.map((h, k) => {
    let o = h.oldStart, n = h.newStart;
    const fromHeader = declOf(h.header);
    let cur = fromHeader ? fromHeader.name : scopeBefore;
    let typeName = fromHeader && fromHeader.kind === 'type' ? fromHeader.name : null;
    const rows = h.lines.map(([t, text]) => {
      const d = declOf(text);
      if (d && d.kind === 'type') typeName = d.name;
      if (d && t !== '-') cur = d.name;
      else if (d && t === '-' && !h.lines.some(([t2, x]) => t2 !== '-' && declOf(x) && declOf(x).name === d.name)) cur = d.name;   // a removed method
      const row = { t, text, old: t === '+' ? null : o, new: t === '-' ? null : n, scope: cur };
      if (t !== '+') o++;
      if (t !== '-') n++;
      return row;
    });
    scopeBefore = cur;
    // keep `context` lines around changes
    const keep = rows.map(() => false);
    rows.forEach((r, i) => { if (r.t !== ' ') for (let j = Math.max(0, i - context); j <= Math.min(rows.length - 1, i + context); j++) keep[j] = true; });
    const kept = rows.filter((r, i) => keep[i]);
    const scopes = [...new Set(rows.filter((r) => r.t !== ' ').map((r) => r.scope || '(top of file)'))];
    const byScope = Object.create(null);   // scope names such as constructor or toString are plain keys
    for (const r of rows) if (r.t !== ' ') { const k = r.scope || '(top of file)'; byScope[k] = byScope[k] || [0, 0]; byScope[k][r.t === '+' ? 0 : 1]++; }
    return {
      id: `${base}#${k + 1}`,
      file: file.path,
      scope: scopes.join(', '),
      header: h.header.trim(),
      lines: kept.map((r) => [r.t, r.text, r.t === '-' ? r.old : r.new]),
      plus: rows.filter((r) => r.t === '+').length,
      minus: rows.filter((r) => r.t === '-').length,
      scopes,
      byScope
    };
  });
}

function main(argv) {
  const args = argv.slice(2);
  const opt = { list: false, scopes: [], hunks: [], tests: false, context: 3, out: null, src: null };
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === '--list') opt.list = true;
    else if (a === '--scope') opt.scopes.push(new RegExp(args[++i]));
    else if (a === '--hunk') opt.hunks.push(args[++i]);
    else if (a === '--tests') opt.tests = true;
    else if (a === '--context') opt.context = Math.max(0, +args[++i] || 0);
    else if (a === '--out') opt.out = args[++i];
    else if (!opt.src) opt.src = a;
    else { console.error(`unknown argument ${a}`); process.exit(2); }
  }
  if (!opt.src) { console.error('usage: git diff A B | node tools/diff2json.js - [--list | --scope REGEX ...] [--tests] [--context N] [--out FILE]'); process.exit(2); }
  const text = opt.src === '-' ? fs.readFileSync(0, 'utf8') : fs.readFileSync(opt.src, 'utf8');
  const files = parse(text).filter((f) => opt.tests || !isTest(f.path));
  // a file the scopes cannot be read from is listed with a warning, never stops the rest
  const all = files.flatMap((f) => {
    try { return hunksOf(f, opt.context); } catch (e) { console.error(`warning: ${f.path}: ${e.message}; skipped`); return []; }
  });
  if (opt.list) {
    const byScope = new Map();
    for (const h of all) for (const [sc, [p, m]] of Object.entries(h.byScope)) {
      const key = h.file + '\t' + sc;
      const e = byScope.get(key) || { file: h.file, scope: sc, plus: 0, minus: 0, hunks: [] };
      e.plus += p; e.minus += m; if (!e.hunks.includes(h.id)) e.hunks.push(h.id);
      byScope.set(key, e);
    }
    const rows = [...byScope.values()];
    const out = rows.map((r) => `${String('+' + r.plus).padStart(5)} ${String('-' + r.minus).padStart(5)}  ${path.basename(r.file)} :: ${r.scope}  [${r.hunks.join(' ')}]`).join('\n');
    if (opt.out) fs.writeFileSync(opt.out, JSON.stringify(rows, null, 1)); else console.log(out);
    return;
  }
  const picked = opt.scopes.length || opt.hunks.length
    ? all.filter((h) => opt.hunks.includes(h.id) || opt.scopes.some((re) => re.test(h.file) || h.scopes.some((s) => re.test(s)) || re.test(h.header)))
    : all;
  const hunks = picked.map(({ id, file, scope, header, lines }) => ({ id, file, scope, header, lines }));
  const json = JSON.stringify({ hunks }, null, 1).replace(/\[\n\s+"([ +-])",\n\s+(".*?"),\n\s+(\d+|null)\n\s+\]/g, '["$1", $2, $3]');
  if (opt.out) { fs.writeFileSync(opt.out, json + '\n'); console.error(`wrote ${opt.out}: ${hunks.length} hunks`); } else console.log(json);
}

if (require.main === module) main(process.argv);
module.exports = { parse, hunksOf, declOf, isTest };
