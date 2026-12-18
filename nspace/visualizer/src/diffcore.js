/*
 * Diffs for the change view, in the browser and in Node (no dependencies):
 *  - parsePatch(text): a unified diff (git diff, a pull request's .diff, a .patch) -> files with their hunks
 *  - applyPatch(before, file): the text after the change
 *  - rowsOf(before, after, file): the two sides aligned row by row, as an IDE shows them side by side
 *    (eq: the same line on both sides; add: only on the right; del: only on the left; mod: a changed line, paired)
 *  - wordDiff(a, b): the changed words of a changed line, as [start, end) ranges on each side
 *  - highlight(lines, lang): syntax classes per line (keywords, strings, comments, numbers, annotations, types)
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else (root.ExecViz = root.ExecViz || {}).diffcore = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const splitLines = (text) => {
    if (text == null || text === '') return [];
    const ls = String(text).split(/\r?\n/);
    if (ls[ls.length - 1] === '') ls.pop();       // the newline at the end of the file
    return ls;
  };

  // ---- unified diff -> [{old, path, status, hunks: [{oldStart, oldLines, newStart, newLines, header, lines: [[t, text]]}], text}]
  function parsePatch(text) {
    const files = [];
    let file = null, hunk = null, chunk = [];
    const lines = String(text).split(/\r?\n/);
    const close = () => { if (file) file.text = chunk.join('\n') + '\n'; };
    for (const l of lines) {
      if (l.startsWith('diff --git ')) {
        close();
        const m = /^diff --git a\/(.*) b\/(.*)$/.exec(l);
        file = { old: m ? m[1] : null, path: m ? m[2] : null, status: 'modified', hunks: [] };
        files.push(file); hunk = null; chunk = [l];
        continue;
      }
      if (file && !hunk && l.startsWith('--- ')) { const p = l.slice(4).replace(/\t.*$/, ''); file.old = p === '/dev/null' ? null : p.replace(/^a\//, ''); if (p === '/dev/null') file.status = 'added'; chunk.push(l); continue; }
      if (file && !hunk && l.startsWith('+++ ')) { const p = l.slice(4).replace(/\t.*$/, ''); if (p === '/dev/null') { file.status = 'deleted'; file.path = file.old; } else file.path = p.replace(/^b\//, ''); chunk.push(l); continue; }
      if (!file && l.startsWith('--- ')) {                     // a plain diff without the git header
        close();
        file = { old: l.slice(4).replace(/\t.*$/, '').replace(/^a\//, ''), path: null, status: 'modified', hunks: [] };
        files.push(file); hunk = null; chunk = [l];
        continue;
      }
      const h = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/.exec(l);
      if (h && file) {
        hunk = { oldStart: +h[1], oldLines: h[2] == null ? 1 : +h[2], newStart: +h[3], newLines: h[4] == null ? 1 : +h[4], header: h[5] || '', lines: [] };
        file.hunks.push(hunk); chunk.push(l);
        continue;
      }
      if (!file) continue;
      if (/^(new|deleted) file mode/.test(l)) { file.status = l.startsWith('new') ? 'added' : 'deleted'; chunk.push(l); continue; }
      if (/^rename to /.test(l)) { file.path = l.slice(10); file.status = 'renamed'; chunk.push(l); continue; }
      if (!hunk) { chunk.push(l); continue; }
      if (l.startsWith('\\')) { chunk.push(l); continue; }      // "\ No newline at end of file"
      const t = l[0];
      // a hunk ends when it has all its lines; what follows is the next file's header (or trailing text)
      const o = hunk.lines.filter((x) => x[0] !== '+').length, n = hunk.lines.filter((x) => x[0] !== '-').length;
      if (o >= hunk.oldLines && n >= hunk.newLines) { hunk = null; chunk.push(l); continue; }
      if (t === ' ' || t === '+' || t === '-') hunk.lines.push([t, l.slice(1)]);
      else if (l === '') hunk.lines.push([' ', '']);
      chunk.push(l);
    }
    close();
    for (const f of files) if (!f.path) f.path = f.old;
    return files.filter((f) => f.path);
  }

  // ---- apply one file's hunks; a hunk whose context moved is looked for nearby (like patch's offset)
  function applyPatch(before, file) {
    const src = splitLines(before);
    const out = [];
    let i = 0;   // next source line (0-based)
    for (const h of file.hunks) {
      const old = h.lines.filter(([t]) => t !== '+').map(([, x]) => x);
      let at = Math.max(0, h.oldStart - 1);
      if (h.oldLines === 0) at = h.oldStart;               // an insertion after line oldStart
      const fits = (p) => p >= i && old.every((x, k) => src[p + k] === x);
      if (!fits(at)) {
        let found = -1;
        for (let d = 1; d < 2000 && found < 0; d++) { if (fits(at - d)) found = at - d; else if (fits(at + d)) found = at + d; }
        if (found < 0) throw new Error(`${file.path}: hunk @@ -${h.oldStart},${h.oldLines} @@ does not apply`);
        at = found;
      }
      while (i < at) out.push(src[i++]);
      for (const [t, x] of h.lines) {
        if (t === ' ') { out.push(src[i++]); } else if (t === '-') i++; else out.push(x);
      }
    }
    while (i < src.length) out.push(src[i++]);
    return out.length ? out.join('\n') + '\n' : '';
  }

  // ---- rows side by side: {k: 'eq'|'add'|'del'|'mod', l: left line (1-based) or 0, r: right line or 0, b: block index}
  function rowsOf(before, after, file) {
    const L = splitLines(before), R = splitLines(after);
    const rows = [], blocks = [];
    let l = 1, r = 1;
    const eqTo = (lEnd) => { while (l < lEnd) rows.push({ k: 'eq', l: l++, r: r++, b: -1 }); };
    for (const h of file.hunks) {
      eqTo(h.oldLines === 0 ? h.oldStart + 1 : h.oldStart);
      let dels = [], adds = [];
      const flush = () => {
        if (!dels.length && !adds.length) return;
        const k = dels.length && adds.length ? 'mod' : dels.length ? 'del' : 'add';
        const b = blocks.length, start = rows.length;
        for (let j = 0; j < Math.max(dels.length, adds.length); j++) rows.push({ k, l: j < dels.length ? dels[j] : 0, r: j < adds.length ? adds[j] : 0, b });
        blocks.push({ k, start, end: rows.length });
        dels = []; adds = [];
      };
      for (const [t] of h.lines) {
        if (t === ' ') { flush(); rows.push({ k: 'eq', l: l++, r: r++, b: -1 }); } else if (t === '-') { if (adds.length) flush(); dels.push(l++); } else adds.push(r++);
      }
      flush();
    }
    while (l <= L.length || r <= R.length) rows.push({ k: 'eq', l: l <= L.length ? l++ : 0, r: r <= R.length ? r++ : 0, b: -1 });
    return { rows, blocks, left: L, right: R };
  }

  // ---- word diff of a changed line: LCS over words, spaces and punctuation
  const tokens = (s) => s.match(/[A-Za-z_$0-9]+|\s+|./g) || [];
  function wordDiff(a, b) {
    const A = tokens(a), B = tokens(b);
    // common prefix / suffix first: most changed lines differ in a few words
    let p = 0;
    while (p < A.length && p < B.length && A[p] === B[p]) p++;
    let s = 0;
    while (s < A.length - p && s < B.length - p && A[A.length - 1 - s] === B[B.length - 1 - s]) s++;
    const a2 = A.slice(p, A.length - s), b2 = B.slice(p, B.length - s);
    const n = a2.length, m = b2.length;
    const keepA = new Array(n).fill(false), keepB = new Array(m).fill(false);
    if (n && m && n * m <= 250000) {
      const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
      for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = a2[i] === b2[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      let i = 0, j = 0;
      while (i < n && j < m) {
        if (a2[i] === b2[j]) { keepA[i++] = true; keepB[j++] = true; } else if (dp[i + 1][j] >= dp[i][j + 1]) i++; else j++;
      }
    }
    const ranges = (all, mid, keep) => {
      const out = [];
      let pos = all.slice(0, p).join('').length;
      mid.forEach((t, k) => {
        if (!keep[k] && !/^\s+$/.test(t)) {
          const last = out[out.length - 1];
          if (last && last[1] === pos) last[1] = pos + t.length; else out.push([pos, pos + t.length]);
        } else if (!keep[k] && out.length && out[out.length - 1][1] === pos) out[out.length - 1][1] = pos + t.length;
        pos += t.length;
      });
      for (const rg of out) while (rg[1] > rg[0] && /\s/.test((all.join(''))[rg[1] - 1])) rg[1]--;
      return out.filter((rg) => rg[1] > rg[0]);
    };
    return { a: ranges(A, a2, keepA), b: ranges(B, b2, keepB) };
  }

  // ---- syntax: [[start, end, cls]] per line; block comments carry over lines
  const KW = new Set(('abstract assert boolean break byte case catch char class const continue default do double else enum extends final finally float for goto if implements import instanceof int interface long native new package private protected public return short static strictfp super switch synchronized this throw throws transient try void volatile while var record yield sealed permits non-sealed ' +
    'true false null let function async await of in typeof undefined export from as def elif lambda pass None True False self fun val when object override func go defer chan struct type map range nil').split(' '));
  function langOf(path) {
    const ext = (String(path).match(/\.(\w+)$/) || [])[1] || '';
    if (['py'].includes(ext)) return 'py';
    if (['sh', 'yml', 'yaml', 'properties', 'gradle', 'toml'].includes(ext)) return 'hash';
    return 'c';   // Java, Kotlin, C#, C/C++, JS/TS, Go, Rust...
  }
  function highlight(lines, lang) {
    const out = [];
    let inBlock = false;
    const lineComment = lang === 'py' || lang === 'hash' ? '#' : '//';
    for (const line of lines) {
      const sp = [];
      let i = 0;
      const n = line.length;
      if (inBlock) {
        const e = line.indexOf('*/');
        if (e < 0) { sp.push([0, n, 'cm']); out.push(sp); continue; }
        sp.push([0, e + 2, 'cm']); i = e + 2; inBlock = false;
      }
      while (i < n) {
        const c = line[i];
        if (line.startsWith(lineComment, i)) { sp.push([i, n, 'cm']); break; }
        if (lang === 'c' && line.startsWith('/*', i)) {
          const e = line.indexOf('*/', i + 2);
          if (e < 0) { sp.push([i, n, 'cm']); inBlock = true; break; }
          sp.push([i, e + 2, 'cm']); i = e + 2; continue;
        }
        if (c === '"' || c === "'" || c === '`') {
          let j = i + 1;
          while (j < n && line[j] !== c) j += line[j] === '\\' ? 2 : 1;
          sp.push([i, Math.min(n, j + 1), 'st']); i = j + 1; continue;
        }
        if (c === '@' && /[A-Za-z]/.test(line[i + 1] || '')) {
          const m = /^@[\w.]+/.exec(line.slice(i));
          sp.push([i, i + m[0].length, 'an']); i += m[0].length; continue;
        }
        if (/[0-9]/.test(c) && !/[\w$]/.test(line[i - 1] || '')) {
          const m = /^(0x[0-9a-fA-F_]+|[0-9][0-9_]*(\.[0-9_]+)?([eE][+-]?\d+)?)[lLfFdD]?/.exec(line.slice(i));
          sp.push([i, i + m[0].length, 'nu']); i += m[0].length; continue;
        }
        if (/[A-Za-z_$]/.test(c)) {
          const m = /^[\w$]+/.exec(line.slice(i));
          const w = m[0];
          if (KW.has(w)) sp.push([i, i + w.length, 'kw']);
          else if (/^[A-Z][a-z0-9]\w*$/.test(w) && w.length > 1) sp.push([i, i + w.length, 'ty']);
          else if (line[i + w.length] === '(') sp.push([i, i + w.length, 'fn']);
          i += w.length; continue;
        }
        i++;
      }
      out.push(sp);
    }
    return out;
  }

  /** HTML of one line: syntax spans plus changed-word ranges (class "wd"). */
  function lineHTML(text, spans, words) {
    const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const cuts = new Set([0, text.length]);
    for (const [a, b] of spans || []) { cuts.add(a); cuts.add(b); }
    for (const [a, b] of words || []) { cuts.add(a); cuts.add(b); }
    const pts = [...cuts].filter((x) => x >= 0 && x <= text.length).sort((a, b) => a - b);
    let html = '';
    for (let k = 0; k + 1 < pts.length; k++) {
      const a = pts[k], b = pts[k + 1];
      const seg = text.slice(a, b);
      const syn = (spans || []).find(([x, y]) => x <= a && b <= y);
      const wd = (words || []).some(([x, y]) => x <= a && b <= y);
      const cls = [syn ? syn[2] : '', wd ? 'wd' : ''].filter(Boolean).join(' ');
      html += cls ? `<span class="${cls}">${esc(seg)}</span>` : esc(seg);
    }
    return html;
  }

  return { splitLines, parsePatch, applyPatch, rowsOf, wordDiff, highlight, lineHTML, langOf };
});
