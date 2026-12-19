// Markdown preview of the IDE window (Ctrl+P on a .md file): the text rendered beside the editor, the two scrolled
// together. Every block of the HTML carries data-line, the line of the source it starts at (1-based): the scrolls
// follow each other by these lines.

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

// the text of a line: code spans kept apart, then images, links, emphasis
export function inline(src) {
  const keep = [];
  const put = (html) => `\u0000${keep.push(html) - 1}\u0000`;
  let s = src.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, (_, __, c) => put(`<code>${esc(c.trim() || c)}</code>`));
  s = s.replace(/<(https?:\/\/[^\s>]+)>/g, (_, u) => put(`<a href="${esc(u)}">${esc(u)}</a>`));
  s = esc(s);
  s = s.replace(/!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\s*\)/g, (_, a, u) => put(`<img alt="${a}" src="${u}">`));
  s = s.replace(/\[([^\]]+)\]\(\s*([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\s*\)/g, (_, t, u) => `<a href="${u}">${t}</a>`);
  s = s.replace(/(\*\*|__)(?=\S)([\s\S]*?\S)\1/g, '<strong>$2</strong>');
  s = s.replace(/(^|[^*\w])\*(?=\S)([^*]*?\S)\*(?!\*)/g, '$1<em>$2</em>').replace(/(^|[^_\w])_(?=\S)([^_]*?\S)_(?![_\w])/g, '$1<em>$2</em>');
  s = s.replace(/~~(?=\S)([\s\S]*?\S)~~/g, '<del>$1</del>');
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, (_, p, u) => `${p}<a href="${u}">${u}</a>`);
  s = s.replace(/ {2,}\n|\\\n/g, '<br>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => keep[+i]);
}

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)/;
const HEAD = /^ {0,3}(#{1,6})(?:\s+|$)(.*?)(?:\s+#+\s*)?$/;
const HR = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])(\s+|$)/;
const QUOTE = /^ {0,3}>\s?/;
const TSEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const cells = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split(/(?<!\\)\|/).map((c) => c.trim());
const starts = (l, next) => FENCE.test(l) || HEAD.test(l) || HR.test(l) || QUOTE.test(l) || ITEM.test(l)
  || (l.includes('|') && next !== undefined && TSEP.test(next) && next.includes('-'));

// the blocks of lines[from..to): HTML, each block with data-line (base: the line number of lines[0])
function blocks(lines, base) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i], at = base + i;
    if (!l.trim()) { i++; continue; }
    let m;
    if ((m = FENCE.exec(l))) {
      const close = new RegExp(`^ {0,3}${m[1][0]}{${m[1].length},}\\s*$`);
      let j = i + 1;
      while (j < lines.length && !close.test(lines[j])) j++;
      const lang = m[2] ? ` class="language-${esc(m[2])}"` : '';
      out.push(`<pre data-line="${at}"><code${lang}>${esc(lines.slice(i + 1, j).join('\n'))}</code></pre>`);
      i = j + 1; continue;
    }
    if ((m = HEAD.exec(l))) {
      const n = m[1].length;
      out.push(`<h${n} data-line="${at}">${inline(m[2])}</h${n}>`);
      i++; continue;
    }
    if (HR.test(l)) { out.push(`<hr data-line="${at}">`); i++; continue; }
    if (QUOTE.test(l)) {
      let j = i;
      const inner = [];
      while (j < lines.length && lines[j].trim() && (QUOTE.test(lines[j]) || inner.length)) {
        if (!QUOTE.test(lines[j]) && starts(lines[j], lines[j + 1])) break;
        inner.push(lines[j].replace(QUOTE, '')); j++;
      }
      out.push(`<blockquote data-line="${at}">${blocks(inner, at)}</blockquote>`);
      i = j; continue;
    }
    if (l.includes('|') && i + 1 < lines.length && TSEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = cells(l), al = cells(lines[i + 1]).map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : ''));
      const td = (tag, c, k) => `<${tag}${al[k] ? ` style="text-align:${al[k]}"` : ''}>${inline(c)}</${tag}>`;
      let j = i + 2;
      const rows = [];
      while (j < lines.length && lines[j].trim() && lines[j].includes('|')) { rows.push(`<tr data-line="${base + j}">${cells(lines[j]).map((c, k) => td('td', c, k)).join('')}</tr>`); j++; }
      out.push(`<table data-line="${at}"><thead><tr>${head.map((c, k) => td('th', c, k)).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`);
      i = j; continue;
    }
    if ((m = ITEM.exec(l))) {
      const [html, j] = list(lines, i, base);
      out.push(html);
      i = j; continue;
    }
    // a paragraph, to an empty line or another block; a line of = or - under it makes it a heading
    let j = i + 1;
    while (j < lines.length && lines[j].trim() && !starts(lines[j], lines[j + 1]) && !/^ {0,3}=+\s*$/.test(lines[j])) j++;
    if (j < lines.length && /^ {0,3}(=+|-+)\s*$/.test(lines[j]) && lines[j].trim()) {
      const n = lines[j].trim()[0] === '=' ? 1 : 2;
      out.push(`<h${n} data-line="${at}">${inline(lines.slice(i, j).join('\n').trim())}</h${n}>`);
      i = j + 1; continue;
    }
    out.push(`<p data-line="${at}">${inline(lines.slice(i, j).map((x) => x.replace(/^\s+/, '')).join('\n'))}</p>`);
    i = j;
  }
  return out.join('\n');
}

// a list from lines[i]: its items (their own lines indented under them, nested lists among them)
function list(lines, i, base) {
  const m = ITEM.exec(lines[i]);
  const ind = m[1].length, ordered = /\d/.test(m[2]);
  const start = ordered ? parseInt(m[2], 10) : 1;
  const items = [];
  let j = i;
  while (j < lines.length) {
    const im = ITEM.exec(lines[j]);
    if (!im || im[1].length !== ind || /\d/.test(im[2]) !== ordered) break;
    const pad = im[0].length;
    const body = [lines[j].slice(pad)];
    const at = base + j;
    j++;
    // its lines: indented ones (and empty ones between them), or a lazy continuation of its text
    while (j < lines.length) {
      const l = lines[j];
      if (!l.trim()) {
        const k = lines.slice(j).findIndex((x) => x.trim());
        if (k < 0 || (lines[j + k].length - lines[j + k].trimStart().length) <= ind) break;
        body.push(''); j++; continue;
      }
      const lead = l.length - l.trimStart().length;
      if (lead > ind) { body.push(l.slice(Math.min(lead, pad))); j++; continue; }
      if (!starts(l, lines[j + 1]) && body[body.length - 1].trim()) { body.push(l.trim()); j++; continue; }
      break;
    }
    let first = body[0];
    let box = '';
    const t = /^\[([ xX])\]\s+/.exec(first);
    if (t) { box = `<input type="checkbox" disabled${t[1] !== ' ' ? ' checked' : ''}> `; first = first.slice(t[0].length); }
    body[0] = first;
    // a tight item: its first paragraph without <p>
    let inner = blocks(body, at);
    if (!body.slice(1).some((x) => !x.trim())) inner = inner.replace(/^<p data-line="\d+">([\s\S]*?)<\/p>/, '$1');
    items.push(`<li data-line="${at}"${t ? ' class="task"' : ''}>${box}${inner}</li>`);
  }
  const tag = ordered ? 'ol' : 'ul';
  return [`<${tag} data-line="${base + i}"${ordered && start !== 1 ? ` start="${start}"` : ''}>${items.join('')}</${tag}>`, j];
}

export function renderMarkdown(text) {
  let lines = String(text).replace(/\r\n?/g, '\n').split('\n');
  let base = 1;
  const fm = lines[0] === '---' ? lines.indexOf('---', 1) : -1;          // front matter: shown as code
  let head = '';
  if (fm > 0) {
    head = `<pre class="front" data-line="1"><code>${esc(lines.slice(1, fm).join('\n'))}</code></pre>`;
    lines = lines.slice(fm + 1); base = fm + 2;
  }
  return head + blocks(lines, base);
}

// ---------------------------------------------------------------- the two scrolls together
// editor: the Editor of editor.js (its CodeMirror view); el: the preview's scrolling element. Returns stop().
export function syncScroll(editor, el) {
  const view = editor.view, sd = view.scrollDOM;
  let marks = null;                                   // [{line, top}] of the preview's blocks, by line
  const measure = () => {
    const base = el.getBoundingClientRect().top - el.scrollTop;
    const xs = [...el.querySelectorAll('[data-line]')].map((b) => ({ line: +b.dataset.line, top: b.getBoundingClientRect().top - base }));
    xs.sort((a, b) => a.line - b.line || a.top - b.top);
    const out = [{ line: 1, top: 0 }];
    for (const x of xs) if (x.line > out[out.length - 1].line && x.top >= out[out.length - 1].top) out.push(x);
    out.push({ line: view.state.doc.lines + 1, top: el.scrollHeight });
    marks = out;
  };
  // the line at the top of the editor, with its fraction
  const edLine = () => {
    const b = view.lineBlockAtHeight(sd.scrollTop);
    const n = view.state.doc.lineAt(b.from).number;
    return n + Math.max(0, Math.min(1, (sd.scrollTop - b.top) / (b.height || 1)));
  };
  const edTopOf = (line) => {
    const doc = view.state.doc;
    const n = Math.max(1, Math.min(doc.lines, Math.floor(line)));
    const b = view.lineBlockAt(doc.line(n).from);
    return b.top + (line - n) * b.height;
  };
  const between = (arr, key, v) => {               // the two marks around v by key
    let k = 0;
    while (k < arr.length - 2 && arr[k + 1][key] <= v) k++;
    return [arr[k], arr[k + 1]];
  };
  let lead = null, leadT = 0;                       // who scrolls now: the other one follows and does not answer
  const take = (who) => { if (lead && lead !== who && performance.now() - leadT < 120) return false; lead = who; leadT = performance.now(); return true; };
  const fromEditor = () => {
    if (!take('ed')) return;
    if (!marks) measure();
    if (sd.scrollTop + sd.clientHeight >= sd.scrollHeight - 2) { el.scrollTop = el.scrollHeight; return; }
    const L = edLine();
    const [a, b] = between(marks, 'line', L);
    el.scrollTop = a.top + (b.top - a.top) * ((L - a.line) / ((b.line - a.line) || 1));
  };
  const fromPreview = () => {
    if (!take('pv')) return;
    if (!marks) measure();
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 2) { sd.scrollTop = sd.scrollHeight; return; }
    const y = el.scrollTop;
    const [a, b] = between(marks, 'top', y);
    const L = a.line + (b.line - a.line) * ((y - a.top) / ((b.top - a.top) || 1));
    sd.scrollTop = edTopOf(L);
  };
  sd.addEventListener('scroll', fromEditor, { passive: true });
  el.addEventListener('scroll', fromPreview, { passive: true });
  const ro = new ResizeObserver(() => { marks = null; });
  ro.observe(el);
  el.querySelectorAll('img').forEach((i) => i.addEventListener('load', () => { marks = null; }));
  return {
    changed() { marks = null; el.querySelectorAll('img').forEach((i) => i.addEventListener('load', () => { marks = null; })); lead = 'ed'; leadT = 0; fromEditor(); },
    follow: fromEditor,
    stop() { sd.removeEventListener('scroll', fromEditor); el.removeEventListener('scroll', fromPreview); ro.disconnect(); },
  };
}
