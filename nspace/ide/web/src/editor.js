// The editor component of the nspace IDE window: CodeMirror 6 behind a small API the app uses.
// Built with esbuild into dist/ (npm run build); languages are separate chunks, loaded when a file needs them.
// Syntax colors are CSS classes (tok-*), so a color scheme is only CSS variables (app.css).
import { EditorState, Compartment, StateEffect, StateField, EditorSelection, RangeSet, Facet, Annotation } from '@codemirror/state';
import {
  EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter, drawSelection, Decoration,
  WidgetType, gutter, GutterMarker, highlightSpecialChars, rectangularSelection, crosshairCursor, dropCursor, ViewPlugin,
} from '@codemirror/view';
import {
  defaultKeymap, history, historyKeymap, indentWithTab, copyLineDown, deleteLine, moveLineUp, moveLineDown,
  toggleComment, selectParentSyntax, undo, redo,
} from '@codemirror/commands';
import {
  syntaxHighlighting, indentOnInput, bracketMatching, foldGutter, foldKeymap, StreamLanguage, indentUnit, syntaxTree,
} from '@codemirror/language';
import { searchKeymap, highlightSelectionMatches, search, openSearchPanel } from '@codemirror/search';
import { autocompletion, completionKeymap, closeBrackets, closeBracketsKeymap, completeAnyWord, startCompletion } from '@codemirror/autocomplete';
import { setDiagnostics, lintGutter, nextDiagnostic } from '@codemirror/lint';
import { hoverTooltip, showTooltip, layer, RectangleMarker } from '@codemirror/view';

// Ctrl+Q: documentation at the caret in a tooltip that stays until the caret moves or Esc
const setDoc = StateEffect.define();
const docField = StateField.define({
  create: () => null,
  update(v, tr) {
    for (const e of tr.effects) if (e.is(setDoc)) return e.value;
    return tr.docChanged || tr.selection ? null : v;
  },
  provide: (f) => showTooltip.from(f),
});
import { classHighlighter } from '@lezer/highlight';

// ------------------------------------------------------------------------------------------- languages (lazy)
// the name at the caret: its every occurrence lit, as the terminal does. At once its whole words in the visible lines
// (numbers are not names); then, when the editor has a source (occSource: the code service), only that symbol's -
// the language server's, writes in their own colour, else the method it is declared in - so a local of another
// method with the same name stays dark. A selection: its matches (CodeMirror's own).
const occMark = Decoration.mark({ class: 'cm-occ' });
const occWrite = Decoration.mark({ class: 'cm-occ cm-occWrite' });
const occSource = Facet.define({ combine: (v) => v[0] || null });
const occRefresh = StateEffect.define();
const occWordAt = (state) => {
  const r = state.selection.main;
  if (!r.empty) return null;
  const w = state.wordAt(r.head);
  const t = w && state.sliceDoc(w.from, w.to);
  return t && !/^\d/.test(t) && t.length <= 200 ? { from: w.from, to: w.to, text: t } : null;
};
const occPlugin = ViewPlugin.fromClass(class {
  constructor(view) { this.exact = null; this.asked = null; this.timer = 0; this.decorations = this.build(view); }
  update(u) {
    if (u.selectionSet || u.docChanged || u.viewportChanged || u.transactions.some((tr) => tr.effects.some((e) => e.is(occRefresh)))) {
      this.decorations = this.build(u.view);
    }
  }
  destroy() { clearTimeout(this.timer); }
  build(view) {
    const st = view.state, w = occWordAt(st);
    this.word = w && w.text;
    if (!w) return Decoration.none;
    const ex = this.exact;
    if (ex && ex.doc === st.doc && ex.word === w.text && ex.ranges.some((r) => r.from === w.from && r.to === w.to)) {
      return Decoration.set(ex.ranges.map((r) => (r.kind === 'w' ? occWrite : occMark).range(r.from, r.to)), true);
    }
    this.ask(view, w);
    const re = new RegExp(`(?<![\\p{L}\\p{N}_$])${w.text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\p{L}\\p{N}_$])`, 'gu');
    const out = [];
    for (const { from, to } of view.visibleRanges) {
      const text = st.sliceDoc(from, to);
      for (const m of text.matchAll(re)) { out.push(occMark.range(from + m.index, from + m.index + w.text.length)); if (out.length > 2000) break; }
    }
    return Decoration.set(out);
  }
  ask(view, w) {
    const src = view.state.facet(occSource);
    const doc = view.state.doc;
    if (!src || (this.asked && this.asked.doc === doc && this.asked.from === w.from)) return;
    this.asked = { doc, from: w.from };
    clearTimeout(this.timer);
    this.timer = setTimeout(async () => {
      const st = view.state;
      if (st.doc !== doc) return;
      const line = doc.lineAt(w.from);
      let res = null;
      try { res = await src({ line: line.number, col: view.state.selection.main.head - line.from + 1 }); } catch { res = null; }
      if (view.state.doc !== doc || !res || !res.rows || !res.rows.length || res.source === 'none') return;
      const ranges = [];
      for (const [l, c, el, ec, kind] of res.rows) {
        if (l < 1 || el > doc.lines) continue;
        const from = Math.min(doc.line(l).from + c - 1, doc.line(l).to), to = Math.min(doc.line(el).from + ec - 1, doc.line(el).to);
        if (to > from) ranges.push({ from, to, kind });
      }
      ranges.sort((a, b) => a.from - b.from);
      this.exact = { doc, word: w.text, ranges };
      view.dispatch({ effects: occRefresh.of(null) });
    }, 120);
  }
}, { decorations: (v) => v.decorations });
const occurrences = [occPlugin, highlightSelectionMatches({ minSelectionLength: 2 })];
const stream = (p, name) => () => p().then((m) => StreamLanguage.define(m[name]));
const LANGS = {
  java: () => import('@codemirror/lang-java').then((m) => m.java()),
  kotlin: () => import('@codemirror/legacy-modes/mode/clike').then((m) => StreamLanguage.define(m.kotlin)),
  groovy: stream(() => import('@codemirror/legacy-modes/mode/groovy'), 'groovy'),
  javascript: () => import('@codemirror/lang-javascript').then((m) => m.javascript({ jsx: true })),
  typescript: () => import('@codemirror/lang-javascript').then((m) => m.javascript({ typescript: true, jsx: true })),
  python: () => import('@codemirror/lang-python').then((m) => m.python()),
  json: () => import('@codemirror/lang-json').then((m) => m.json()),
  markdown: () => import('@codemirror/lang-markdown').then((m) => m.markdown()),
  xml: () => import('@codemirror/lang-xml').then((m) => m.xml()),
  html: () => import('@codemirror/lang-html').then((m) => m.html()),
  css: () => import('@codemirror/lang-css').then((m) => m.css()),
  sql: () => import('@codemirror/lang-sql').then((m) => m.sql()),
  rust: () => import('@codemirror/lang-rust').then((m) => m.rust()),
  cpp: () => import('@codemirror/lang-cpp').then((m) => m.cpp()),
  go: () => import('@codemirror/lang-go').then((m) => m.go()),
  csharp: () => import('@codemirror/legacy-modes/mode/clike').then((m) => StreamLanguage.define(m.csharp)),
  toml: stream(() => import('@codemirror/legacy-modes/mode/toml'), 'toml'),
  yaml: stream(() => import('@codemirror/legacy-modes/mode/yaml'), 'yaml'),
  shell: stream(() => import('@codemirror/legacy-modes/mode/shell'), 'shell'),
  properties: stream(() => import('@codemirror/legacy-modes/mode/properties'), 'properties'),
  diff: stream(() => import('@codemirror/legacy-modes/mode/diff'), 'diff'),
  tlaplus: stream(() => import('./tla.js'), 'tlaplus'),
};
const langCache = new Map();
export function loadLanguage(name) {
  if (!LANGS[name]) return Promise.resolve([]);
  if (!langCache.has(name)) langCache.set(name, LANGS[name]().catch((e) => { console.error('language', name, e); return []; }));
  return langCache.get(name);
}

// ------------------------------------------------------------------------------------------- highlights (agent, visualizer)
const setHighlight = StateEffect.define();      // {id, from, to, message, kind, whole} | {id, clear: true} | {clearAll: true}

// the agent's note (a walk's step, a highlight's message): a block above its line, as wide as the text area in sight
// and wrapped there - after a line it went past the right edge with a long line, and a long note was cut
class NoteWidget extends WidgetType {
  constructor(text, kind) { super(); this.text = text; this.kind = kind; }
  eq(o) { return o.text === this.text && o.kind === this.kind; }
  toDOM() {
    const w = document.createElement('div');
    w.className = 'cm-note-block';
    const s = document.createElement('div');
    s.className = `cm-note cm-note-${this.kind}`;
    s.textContent = this.text;
    w.appendChild(s);
    return w;
  }
  ignoreEvent() { return false; }
}
// the text area in sight (its width, the gutters' width) for the notes above lines: they stay in it scrolled sideways
const noteFit = ViewPlugin.fromClass(class {
  constructor(v) { this.fit(v); }
  update(u) { if (u.geometryChanged) this.fit(u.view); }
  fit(v) {
    const g = v.dom.querySelector('.cm-gutters')?.offsetWidth || 0;
    v.dom.style.setProperty('--cm-gutter-w', `${g}px`);
    v.dom.style.setProperty('--cm-text-w', `${Math.max(200, v.scrollDOM.clientWidth - g - 24)}px`);
  }
});

const highlightField = StateField.define({
  create() { return { items: new Map(), deco: Decoration.none }; },
  update(value, tr) {
    let items = value.items;
    let changed = false;
    if (tr.docChanged && items.size) {
      items = new Map([...items].map(([id, h]) => [id, { ...h, from: tr.changes.mapPos(h.from), to: tr.changes.mapPos(h.to, 1) }]));
      changed = true;
    }
    for (const e of tr.effects) {
      if (!e.is(setHighlight)) continue;
      if (!changed) { items = new Map(items); changed = true; }
      if (e.value.clearAll) items.clear();
      else if (e.value.clear) items.delete(e.value.id);
      else items.set(e.value.id, e.value);
    }
    if (!changed) return value;
    const ranges = [];
    const doc = tr.state.doc;
    for (const h of items.values()) {
      const l1 = doc.lineAt(Math.min(h.from, doc.length)), l2 = doc.lineAt(Math.min(h.to, doc.length));
      if (h.whole) for (let n = l1.number; n <= l2.number; n++) ranges.push(Decoration.line({ class: `cm-hl cm-hl-${h.kind}` }).range(doc.line(n).from));
      else if (h.to > h.from) ranges.push(Decoration.mark({ class: `cm-hlm cm-hl-${h.kind}` }).range(h.from, h.to));
      if (h.message) ranges.push(Decoration.widget({ widget: new NoteWidget(h.message, h.kind), block: true, side: -1 }).range(l1.from));
    }
    return { items, deco: Decoration.set(ranges, true) };
  },
  provide: (f) => [EditorView.decorations.from(f, (v) => v.deco), noteFit],
});

// ------------------------------------------------------------------------------------------- changes against git (gutter)
// As in IDEA: a bar in the gutter where the text differs from HEAD (blue: modified, green: added, gray triangle:
// deleted), F7 / F6 move between them.
const setChanges = StateEffect.define();
const gutterMenuFacet = Facet.define({ combine: (v) => v[0] || null });
const changesField = StateField.define({
  create: () => [],
  update(v, tr) {
    for (const e of tr.effects) if (e.is(setChanges)) return e.value;
    return v;
  },
});
class ChangeMarker extends GutterMarker {
  constructor(kind) { super(); this.kind = kind; }
  eq(o) { return o.kind === this.kind; }
  toDOM() { const d = document.createElement('div'); d.className = `cm-chg cm-chg-${this.kind}`; return d; }
}
const CHG = { add: new ChangeMarker('add'), mod: new ChangeMarker('mod'), del: new ChangeMarker('del') };
// a code note's button: the strip's whole width and its line's height (a left click opens the note); the line's change
// bar, if any, stays at its left edge
class NoteButton extends GutterMarker {
  constructor(m, kind) { super(); this.m = m; this.kind = kind; }
  eq(o) { return o.kind === this.kind && o.m.count === this.m.count && o.m.status === this.m.status && o.m.draft === this.m.draft && o.m.title === this.m.title; }
  toDOM() {
    const d = document.createElement('div');
    d.className = `cm-note-btn${this.m.status === 'resolved' ? ' resolved' : ''}${this.m.draft ? ' draft' : ''}`;
    d.title = `${this.m.title || 'Code note'}\n\nClick: open the note`;
    if (this.m.count > 1) d.textContent = String(this.m.count);
    if (this.kind) { const c = document.createElement('div'); c.className = `cm-chg cm-chg-${this.kind}`; d.appendChild(c); }
    return d;
  }
}
const markClickFacet = Facet.define({ combine: (v) => v[0] || null });
const markAt = (view, line) => { const n = view.state.doc.lineAt(line.from).number; return view.state.field(marksField).find((m) => m.line === n) && n; };
const changeGutter = gutter({
  class: 'cm-vcs-gutter',
  domEventHandlers: {
    contextmenu(view, line, e) { const f = view.state.facet(gutterMenuFacet); return f ? f(view, line, e) : false; },
    mousedown(view, line, e) {
      const f = view.state.facet(markClickFacet), n = e.button === 0 && f && markAt(view, line);
      if (!n) return false;
      e.preventDefault();
      f(n, e);
      return true;
    },
  },
  markers: (view) => {
    const doc = view.state.doc, kinds = new Map();
    for (const c of view.state.field(changesField)) {
      for (let l = c.from; l <= c.to && l <= doc.lines; l++) if (l >= 1) kinds.set(l, c.kind);
    }
    const notes = new Map();
    for (const m of view.state.field(marksField)) if (m.line >= 1 && m.line <= doc.lines) notes.set(m.line, m);
    const lines = [...new Set([...kinds.keys(), ...notes.keys()])].sort((a, b) => a - b);
    return RangeSet.of(lines.map((l) => (notes.has(l) ? new NoteButton(notes.get(l), kinds.get(l)) : CHG[kinds.get(l)]).range(doc.line(l).from)));
  },
  initialSpacer: () => CHG.mod,
});
let chunkBuild = null;
async function loadChunks() {
  if (!chunkBuild) { const m = await import('@codemirror/merge'); const conf = await diffConfig(); chunkBuild = (a, b) => m.Chunk.build(a, b, conf); }
  return chunkBuild;
}
// the diff by lines (linediff.js) for the change bars and the merge view, not the package's own by characters
let diffConf = null;
async function diffConfig() {
  if (!diffConf) {
    const [{ Change, diff }, { makeDiff }] = await Promise.all([import('@codemirror/merge'), import('./linediff.js')]);
    diffConf = { override: makeDiff(Change, diff) };
  }
  return diffConf;
}
// the changed line ranges of `doc` against `base`: [{from, to, kind}] (1-based lines of doc; del: the line after)
function lineChanges(build, base, doc) {
  const out = [];
  for (const c of build(base, doc)) {
    const insA = c.fromA === c.toA ? 0 : 1, insB = c.fromB === c.toB ? 0 : 1;
    if (!insB) { const l = Math.min(doc.lines, doc.lineAt(Math.min(c.fromB, doc.length)).number); out.push({ from: l, to: l, kind: 'del' }); continue; }
    const from = doc.lineAt(c.fromB).number, to = doc.lineAt(Math.max(c.fromB, Math.min(c.toB, doc.length) - 1)).number;
    out.push({ from, to, kind: insA ? 'mod' : 'add' });
  }
  return out;
}

// ------------------------------------------------------------------------------------------- gutter marks (threads)
const setMarks = StateEffect.define();
const marksField = StateField.define({
  create() { return []; },
  update(v, tr) { for (const e of tr.effects) if (e.is(setMarks)) return e.value; return v; },
});
// a code note under its line: a block between the lines (it moves them apart, it covers none) - {line, dom} | null
const setInline = StateEffect.define();
// The note goes in a wrapper whose padding makes the space around it: CodeMirror measures a block widget by its
// element's height (margins are not counted - the room left between the lines was shorter than the note)
class InlineWidget extends WidgetType {
  constructor(dom) { super(); this.dom = dom; }
  eq(o) { return o.dom === this.dom; }
  toDOM() {
    if (!this.dom._wrap) { const w = document.createElement('div'); w.className = 'cm-inline-note'; w.appendChild(this.dom); this.dom._wrap = w; }
    return this.dom._wrap;
  }
  ignoreEvent() { return true; }              // the note's own keys and clicks stay its own
}
const inlineField = StateField.define({
  create() { return Decoration.none; },
  update(v, tr) {
    for (const e of tr.effects) {
      if (!e.is(setInline)) continue;
      const x = e.value;
      if (!x || x.line < 1 || x.line > tr.state.doc.lines) return Decoration.none;
      return Decoration.set([Decoration.widget({ widget: new InlineWidget(x.dom), block: true, side: 1 }).range(tr.state.doc.line(x.line).to)]);
    }
    return v.map(tr.changes);
  },
  provide: (f) => EditorView.decorations.from(f),
});
// the note is as wide as the editor's visible text area (not its longest line), and showing it never scrolls the text
// sideways: its left edge stays in sight in a narrow editor
function fitInline(view, dom) {
  const g = view.dom.querySelector('.cm-gutters');
  const w = view.scrollDOM.clientWidth - (g ? g.offsetWidth : 0) - 20;
  dom.style.width = `${Math.max(240, Math.min(820, w))}px`;
  dom.style.left = `${view.scrollDOM.scrollLeft}px`;
}
function showInline(view, line, dom) {
  view._inlineRO?.disconnect();
  view._inlineRO = null;
  if (dom) fitInline(view, dom);
  view.dispatch({ effects: setInline.of(dom ? { line, dom } : null) });
  if (!dom) return;
  // the editor resized: the note's width; the note grew or shrank (its messages came, the field was resized): the
  // room between the lines is measured again, so the lines under it move with it and none is covered
  const ro = new ResizeObserver((es) => {
    if (es.some((e) => e.target === view.scrollDOM)) fitInline(view, dom);
    view.requestMeasure();
  });
  ro.observe(view.scrollDOM);
  ro.observe(dom);
  view._inlineRO = ro;
  requestAnimationFrame(() => {
    const x = view.scrollDOM.scrollLeft;
    dom.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    view.scrollDOM.scrollLeft = x;
  });
}

// a diff side's strip of the code notes: the same buttons as the editor's (a left click opens the note)
function threadsGutter(onClick) {
  return gutter({
    class: 'cm-threads-gutter',
    markers: (view) => {
      const doc = view.state.doc;
      const marks = view.state.field(marksField).filter((m) => m.line >= 1 && m.line <= doc.lines).sort((a, c) => a.line - c.line);
      return RangeSet.of(marks.map((m) => new NoteButton(m).range(doc.line(m.line).from)), true);
    },
    domEventHandlers: {
      mousedown(view, line, e) {
        const n = e.button === 0 && onClick && markAt(view, line);
        if (!n) return false;
        e.preventDefault();
        onClick(n, e);
        return true;
      },
    },
  });
}

// ------------------------------------------------------------------------------------------- the selection shows
// The current line's background is drawn over CodeMirror's selection layer: while text is selected the editor drops
// it (as IDEA does), so the selection is always visible.
const selClass = EditorView.updateListener.of((u) => {
  if (u.selectionSet || u.docChanged || u.focusChanged) u.view.dom.classList.toggle('cm-has-sel', u.state.selection.ranges.some((r) => !r.empty));
});

// ------------------------------------------------------------------------------------------- Ctrl+hover: a link
// Holding Ctrl over a name that leads somewhere underlines it and shows the hand cursor, as in IDEA. Whether it leads
// somewhere is asked (opts.linkAt) while the mouse rests; the answer is what Ctrl+click then uses.
const setLink = StateEffect.define();
const linkField = StateField.define({
  create() { return Decoration.none; },
  update(v, tr) {
    for (const e of tr.effects) if (e.is(setLink)) return e.value ? Decoration.set([Decoration.mark({ class: 'cm-ctrl-link' }).range(e.value.from, e.value.to)]) : Decoration.none;
    return tr.docChanged ? Decoration.none : v;
  },
  provide: (f) => EditorView.decorations.from(f),
});

// ------------------------------------------------------------------------------------------- the editor
// ------------------------------------------------------------------------------------------- bookmarks (Ctrl+Shift+digit)
// A digit in the gutter; it moves with its line as the text is edited.
const setBookmarks = StateEffect.define();
class BookmarkMarker extends GutterMarker {
  constructor(digit) { super(); this.digit = digit; }
  eq(o) { return o.digit === this.digit; }
  toDOM() { const d = document.createElement('div'); d.className = 'cm-bm'; d.textContent = this.digit; d.title = `Bookmark ${this.digit} (Ctrl+${this.digit})`; return d; }
}
const bookmarksField = StateField.define({
  create: () => RangeSet.empty,
  update(v, tr) {
    v = v.map(tr.changes);
    for (const e of tr.effects) {
      if (e.is(setBookmarks)) {
        const doc = tr.state.doc;
        v = RangeSet.of(e.value.filter((b) => b.line >= 1 && b.line <= doc.lines)
          .map((b) => new BookmarkMarker(b.digit).range(doc.line(b.line).from)), true);
      }
    }
    return v;
  },
});

// ------------------------------------------------------------------------------------------- blame (annotations)
// Right of the line numbers: a thin strip (the menu: Annotate with Git Blame); annotated, it widens and shows who
// changed each line and when, colored by age (newer: brighter).
const setBlame = StateEffect.define();
const blameField = StateField.define({
  create: () => null,
  update(v, tr) {
    for (const e of tr.effects) if (e.is(setBlame)) return e.value;
    if (v && tr.docChanged) {                 // keep the rows with their lines: inserted lines are "not committed"
      const rows = [];
      const old = v.rows;
      let last = 0;
      tr.changes.iterChangedRanges((fA, tA, fB, tB) => {
        const a1 = tr.startState.doc.lineAt(fA).number, a2 = tr.startState.doc.lineAt(tA).number;
        const b1 = tr.state.doc.lineAt(fB).number, b2 = tr.state.doc.lineAt(tB).number;
        while (last < a1 - 1) rows.push(old[last++]);
        rows.push(old[a1 - 1]);
        for (let i = b1 + 1; i <= b2; i++) rows.push({ hash: null, author: 'Not committed yet', time: 0, summary: '' });
        last = a2;
      });
      while (last < old.length) rows.push(old[last++]);
      return { ...v, rows };
    }
    return v;
  },
});
const fmtDate = (t) => { const d = new Date(t * 1000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
class BlameMarker extends GutterMarker {
  constructor(row, age, first) { super(); this.row = row; this.age = age; this.first = first; }
  eq(o) { return o.row === this.row && o.first === this.first; }
  toDOM() {
    const d = document.createElement('div');
    const r = this.row;
    d.className = `cm-blame${this.first ? ' first' : ''}${r.hash ? '' : ' new'}`;
    d.style.setProperty('--age', String(this.age));
    d.textContent = r.hash ? `${fmtDate(r.time)} ${r.author}` : 'not committed';
    d.title = r.hash ? `${r.hash.slice(0, 10)}  ${r.author}  ${new Date(r.time * 1000).toLocaleString()}\n${r.summary}\n\nClick: the change in that commit` : 'Not committed yet';
    return d;
  }
}

export class Editor {
  /**
   * opts: {doc, language, readOnly, onChange(view), onCursor({line, col, selection}), onCtrlClick({line, col}),
   *        onMarkClick(line), keys: [{key, run}] (editor-local bindings), wrap,
   *        onGutterMenu(line, event, blameOn) (right click right of the line numbers), onBlameClick(row, event): a click; Ctrl+click}
   */
  constructor(parent, opts = {}) {
    this.opts = opts;
    this.lang = new Compartment();
    this.ro = new Compartment();
    this.wrap = new Compartment();
    const self = this;
    const updates = EditorView.updateListener.of((u) => {
      if (u.docChanged && opts.onChange) opts.onChange(u);
      if ((u.selectionSet || u.docChanged) && opts.onCursor) opts.onCursor(self.cursor());
    });
    const clicks = EditorView.domEventHandlers({
      mousedown(e, view) {
        if (!(e.ctrlKey || e.metaKey) || !opts.onCtrlClick) return false;
        const pos = view.posAtCoords({ x: e.clientX, y: e.clientY });
        if (pos == null) return false;
        e.preventDefault();
        self._clearLink();
        view.dispatch({ selection: { anchor: pos } });
        opts.onCtrlClick(self.lineCol(pos), e.timeStamp);
        return true;
      },
      mousemove(e) { self._mouse = { x: e.clientX, y: e.clientY }; if (e.ctrlKey || e.metaKey) self._probe(); else self._clearLink(); },
      mouseleave() { self._mouse = null; self._clearLink(); },
    });
    // Ctrl pressed or released with the mouse resting over the text (the editor need not have the focus)
    this._keys = (e) => {
      if (e.key !== 'Control' && e.key !== 'Meta') return;
      if (e.type === 'keydown' && this._mouse) this._probe(); else this._clearLink();
    };
    this._blur = () => this._clearLink();
    window.addEventListener('keydown', this._keys, true);
    window.addEventListener('keyup', this._keys, true);
    window.addEventListener('blur', this._blur);
    const bookmarkGutter = gutter({
      class: 'cm-bm-gutter',
      markers: (view) => view.state.field(bookmarksField),
    });
    const gutterMenu = (view, line, e) => {
      if (!opts.onGutterMenu) return false;
      e.preventDefault();
      opts.onGutterMenu(view.state.doc.lineAt(line.from).number, e, !!view.state.field(blameField));
      return true;
    };
    const blameGutter = gutter({
      class: 'cm-blame-gutter',
      markers: (view) => {
        const b = view.state.field(blameField);
        if (!b) return RangeSet.empty;
        const doc = view.state.doc, out = [];
        const times = b.rows.filter((r) => r?.hash).map((r) => r.time);
        const lo = Math.min(...times), hi = Math.max(...times);
        for (let i = 0; i < b.rows.length && i < doc.lines; i++) {
          const r = b.rows[i]; if (!r) continue;
          const age = r.hash && hi > lo ? (r.time - lo) / (hi - lo) : 1;
          out.push(new BlameMarker(r, age.toFixed(2), i === 0 || b.rows[i - 1]?.hash !== r.hash).range(doc.line(i + 1).from));
        }
        return RangeSet.of(out);
      },
      initialSpacer: () => null,
      domEventHandlers: {
        contextmenu: gutterMenu,
        mousedown(view, line, e) {
          const b = view.state.field(blameField);
          if (e.button !== 0 || !b || !opts.onBlameClick) return false;
          const r = b.rows[view.state.doc.lineAt(line.from).number - 1];
          if (r?.hash) opts.onBlameClick(r, e);
          return !!r?.hash;
        },
      },
    });
    // completion: the language server (through the core) first, words of the file as well
    // words of the file: only after a typed prefix, never numbers (the list of every token is noise)
    const wordSource = async (cx) => {
      const w = cx.matchBefore(/[A-Za-z_$][\w$]*/);
      if (!w || w.from === w.to) return null;
      const r = await completeAnyWord(cx);
      return r && { ...r, options: r.options.filter((o) => !/^\d/.test(o.label) && o.label !== cx.state.sliceDoc(w.from, w.to)) };
    };
    const lspSource = async (cx) => {
      if (!opts.complete) return null;
      const word = cx.matchBefore(/[\w$]*/);
      const before = cx.state.sliceDoc(Math.max(0, cx.pos - 1), cx.pos);
      const trigger = ['.', ':', '@'].includes(before) ? before : null;
      if (!cx.explicit && !trigger && (!word || word.from === word.to)) return null;
      const { line, col } = self.lineCol(cx.pos);
      let r;
      try { r = await opts.complete({ line, col, explicit: cx.explicit, trigger }); } catch (e) { return null; }
      if (!r || !r.items || !r.items.length || cx.aborted) return null;
      const lineFrom = cx.state.doc.lineAt(cx.pos).from;
      return {
        from: word ? word.from : cx.pos,
        validFor: r.incomplete ? undefined : /^[\w$]*$/,
        options: r.items.map((it, i) => ({
          label: it.label, type: it.kind, detail: it.detail || undefined, boost: -i / 1000,
          info: it.doc ? () => { const d = document.createElement('div'); d.className = 'cm-doc'; d.textContent = it.doc; return d; } : undefined,
          apply: (view, c, from, to) => {
            const f = it.from_col ? lineFrom + it.from_col - 1 : from;
            const changes = [{ from: Math.min(f, from), to: Math.max(to, cx.pos), insert: it.insert || it.label }];
            for (const e of it.edits || []) changes.push({ from: self.pos(e.line, e.col), to: self.pos(e.end_line, e.end_col), insert: e.text });
            view.dispatch({ changes, selection: { anchor: Math.min(f, from) + (it.insert || it.label).length }, userEvent: 'input.complete' });
          },
        })),
      };
    };
    const hover = opts.hover ? hoverTooltip(async (view, pos) => {
      const { line, col } = self.lineCol(pos);
      const md = await opts.hover({ line, col }).catch(() => '');
      if (!md) return null;
      return { pos, above: true, create: () => { const d = document.createElement('div'); d.className = 'cm-doc'; d.innerHTML = renderDoc(md); return { dom: d }; } };
    }, { hoverTime: 500 }) : [];
    const ideKeys = [
      { key: 'Mod-d', run: copyLineDown }, { key: 'Mod-y', run: redo }, { key: 'Mod-/', run: toggleComment },
      { key: 'Alt-Shift-ArrowUp', run: moveLineUp }, { key: 'Alt-Shift-ArrowDown', run: moveLineDown },
      { key: 'Mod-w', run: selectParentSyntax }, { key: 'Mod-Shift-z', run: redo }, { key: 'Mod-z', run: undo },
    ];
    // CodeMirror's Alt-Up/Down move lines; in the IDE Alt-Up/Down jump between methods (app keymap): drop them
    const base = defaultKeymap.filter((b) => !['Alt-ArrowUp', 'Alt-ArrowDown', 'Mod-Alt-ArrowUp', 'Mod-Alt-ArrowDown'].includes(b.key));
    this.view = new EditorView({
      parent,
      state: EditorState.create({
        doc: opts.doc || '',
        extensions: [
          gutterMenuFacet.of(gutterMenu), bookmarksField, blameField, bookmarkGutter, lineNumbers(), blameGutter, changeGutter, markClickFacet.of((line, e) => opts.onMarkClick && opts.onMarkClick(line, e)), foldGutter(), highlightActiveLineGutter(), highlightSpecialChars(), history(),
          drawSelection(), dropCursor(), EditorState.allowMultipleSelections.of(true), indentOnInput(),
          syntaxHighlighting(classHighlighter), bracketMatching(), closeBrackets(),
          autocompletion({ activateOnTyping: true, override: [lspSource, wordSource], maxRenderedOptions: 80 }),
          lintGutter(), hover, docField,
          rectangularSelection(), crosshairCursor(), highlightActiveLine(), selClass, occurrences, opts.highlight ? occSource.of(opts.highlight) : [], search({ top: true }),
          indentUnit.of('    '), EditorState.tabSize.of(4),
          keymap.of([...(opts.keys || []), ...ideKeys, ...closeBracketsKeymap, ...base, ...searchKeymap, ...historyKeymap,
            ...foldKeymap, ...completionKeymap, indentWithTab]),
          this.lang.of(opts.languageExt || []), this.ro.of(EditorState.readOnly.of(!!opts.readOnly)),
          this.wrap.of(opts.wrap ? EditorView.lineWrapping : []),
          highlightField, marksField, inlineField, linkField, updates, clicks, changesField,
          EditorView.updateListener.of((u) => { if (u.docChanged && this._base) this._recalc(); }),
        ],
      }),
    });
    if (opts.languageExt) this.language = opts.language;    // loaded before: the first paint is the final one
    else if (opts.language) this.setLanguage(opts.language);
  }

  async setLanguage(name) {
    this.language = name;
    const ext = await loadLanguage(name);
    if (this.language === name) this.view.dispatch({ effects: this.lang.reconfigure(ext) });
  }
  setReadOnly(ro) { this.view.dispatch({ effects: this.ro.reconfigure(EditorState.readOnly.of(ro)) }); }
  setWrap(w) { this.view.dispatch({ effects: this.wrap.reconfigure(w ? EditorView.lineWrapping : []) }); }
  text() { return this.view.state.doc.toString(); }
  setText(text, keepCursor = true) {
    const sel = this.view.state.selection.main.head;
    this.view.dispatch({ changes: { from: 0, to: this.view.state.doc.length, insert: text },
      selection: keepCursor ? { anchor: Math.min(sel, text.length) } : undefined });
  }
  focus() { this.view.focus(); }
  destroy() {
    window.removeEventListener('keydown', this._keys, true);
    window.removeEventListener('keyup', this._keys, true);
    window.removeEventListener('blur', this._blur);
    clearTimeout(this._probeT);
    this.view.destroy();
  }

  // the name under the mouse with Ctrl down: ask whether it leads somewhere, then underline it
  _probe() {
    const view = this.view;
    if (!this._mouse || !this.opts.linkAt) return;
    view.dom.classList.add('cm-ctrl');
    const pos = view.posAtCoords(this._mouse, false);
    const w = pos == null ? null : view.state.wordAt(pos);
    if (!w) { this._setLink(null); return; }
    const key = `${w.from}:${w.to}`;
    if (this._linkKey === key) return;
    this._linkKey = key;
    this._setLink(null);
    clearTimeout(this._probeT);
    this._probeT = setTimeout(async () => {
      let ok = false;
      try { ok = await this.opts.linkAt(this.lineCol(w.from), this.lineCol(pos)); } catch (e) { ok = false; }
      if (this._linkKey === key && view.dom.classList.contains('cm-ctrl')) this._setLink(ok ? w : null);
    }, 40);
  }
  _setLink(range) {
    const cur = this.view.state.field(linkField, false);
    if (!range && (!cur || cur.size === 0)) return;
    this.view.dispatch({ effects: setLink.of(range) });
  }
  _clearLink() {
    clearTimeout(this._probeT);
    this._linkKey = null;
    this.view.dom.classList.remove('cm-ctrl');
    this._setLink(null);
  }

  // positions: line 1-based, col 1-based (UTF-16, which is what JS strings count)
  pos(line, col = 1) {
    const doc = this.view.state.doc;
    const l = doc.line(Math.max(1, Math.min(doc.lines, line || 1)));
    return Math.min(l.to, l.from + Math.max(0, (col || 1) - 1));
  }
  lineCol(pos) { const l = this.view.state.doc.lineAt(pos); return { line: l.number, col: pos - l.from + 1 }; }
  lineEnd(line) { return this.view.state.doc.line(Math.max(1, Math.min(this.view.state.doc.lines, line))).to; }
  lineText(line) { const d = this.view.state.doc; return line >= 1 && line <= d.lines ? d.line(line).text : ''; }
  lineCount() { return this.view.state.doc.lines; }

  cursor() {
    const s = this.view.state.selection.main;
    const c = this.lineCol(s.head);
    const out = { line: c.line, col: c.col };
    if (!s.empty) {
      const a = this.lineCol(s.from), b = this.lineCol(s.to);
      out.selection = { line: a.line, col: a.col, end_line: b.line, end_col: b.col, text: this.view.state.sliceDoc(s.from, s.to).slice(0, 4000) };
    }
    return out;
  }

  visibleLines() {
    const v = this.view, r = v.viewport;
    const top = v.lineBlockAtHeight(v.scrollDOM.scrollTop - v.documentTop + v.dom.getBoundingClientRect().top);
    const first = v.state.doc.lineAt(Math.max(r.from, top.from)).number;
    const h = v.scrollDOM.clientHeight;
    const bottom = v.lineBlockAtHeight(v.scrollDOM.scrollTop + h - v.documentTop + v.dom.getBoundingClientRect().top);
    return [first, v.state.doc.lineAt(Math.min(r.to, bottom.to)).number];
  }

  // {line, col} of the start of the name at the position (the key of a name, whichever letter of it the mouse is on)
  wordStart(p) {
    const w = this.view.state.wordAt(this.pos(p.line, p.col));
    return w ? this.lineCol(w.from) : p;
  }

  wordAt(line, col) {
    const t = this.lineText(line), i = (col || 1) - 1;
    const re = /[\w$]+/g;
    let m;
    while ((m = re.exec(t))) if (m.index <= i && i <= m.index + m[0].length) return m[0];
    return '';
  }

  /** Scroll to a place; select it or put the caret at its start. */
  reveal({ line, col, end_line, end_col, select = false, center = true }) {
    const from = this.pos(line, col || 1);
    const to = end_line ? (end_col ? this.pos(end_line, end_col) : this.lineEnd(end_line)) : from;
    this.view.dispatch({
      selection: select ? EditorSelection.single(from, to) : EditorSelection.cursor(from),
      effects: EditorView.scrollIntoView(EditorSelection.range(from, to), { y: center ? 'center' : 'nearest' }),
    });
  }

  /** Select a range as a hand with the mouse would: the selection grows from its first character to its last over
   * ms (an agent shows the text it talks about). `text` instead of end_line/end_col: that text, found from the line on. */
  selectAnimated({ line, col, end_line, end_col, text }, ms = 350) {
    const d = this.view.state.doc;
    let from = this.pos(line, col || 1), to;
    if (text) {
      const at = d.sliceString(this.pos(line, 1)).indexOf(text);
      if (at < 0) return false;
      from = this.pos(line, 1) + at; to = from + text.length;
    } else to = end_line ? (end_col ? this.pos(end_line, end_col) : this.lineEnd(end_line)) : (col ? from : this.lineEnd(line));
    if (!col && !text) from = this.pos(line, 1) + (d.line(line).text.length - d.line(line).text.trimStart().length);
    cancelAnimationFrame(this._sel || 0);
    // shown even while the focus is elsewhere (the chat the user clicked in), until the user works in the editor
    const root = this.view.dom;
    root.classList.add('agent-sel');
    const off = () => { root.classList.remove('agent-sel'); root.removeEventListener('mousedown', off, true); root.removeEventListener('keydown', off, true); };
    root.addEventListener('mousedown', off, true); root.addEventListener('keydown', off, true);
    const t0 = performance.now();
    const step = (now) => {
      const k = Math.min(1, (now - t0) / ms);
      this.view.dispatch({ selection: EditorSelection.single(from, Math.round(from + (to - from) * k)) });
      if (k < 1) this._sel = requestAnimationFrame(step);
    };
    this.view.dispatch({ selection: EditorSelection.cursor(from) });
    this._sel = requestAnimationFrame(step);
    return { from: this.lineCol(from), to: this.lineCol(to) };
  }

  /** Scroll smoothly (ms, ease in-out) so that a line comes to the middle: a step of code within the same file. */
  smoothReveal(line, ms = 350) {
    const pos = this.pos(line, 1);
    this.view.dispatch({ selection: EditorSelection.cursor(pos) });
    slide(this.view, pos, ms);
  }

  /** The lines line..end_line in the middle of the view, all of them (a range taller than the view: its start near
   * the top), sliding over ms - where the user looks, not at an edge. */
  showRange({ line, end_line }, ms = 350) {
    slideRange(this.view, this.pos(line, 1), this.lineEnd(end_line || line), ms);
  }

  /** Is the line on screen now (the user sees it without scrolling)? */
  lineVisible(line) { return posVisible(this.view, this.pos(line, 1)); }

  /** The lines of the method (function, constructor) that contains a line, by the syntax tree; null when the language
   * has no tree or the line is outside any. */
  methodAt(line) {
    const st = this.view.state, tree = syntaxTree(st);
    if (!tree || !tree.length) return null;
    const ln = st.doc.line(Math.max(1, Math.min(st.doc.lines, line)));
    const at = ln.from + Math.max(0, ln.text.length - ln.text.trimStart().length);
    for (let n = tree.resolveInner(at, 1); n; n = n.parent) {
      if (/^(Method|Constructor|Function)(Declaration|Definition|Expression)?$|^FunctionDecl|^ArrowFunction$/.test(n.name)) {
        return { line: st.doc.lineAt(n.from).number, end_line: st.doc.lineAt(n.to).number };
      }
    }
    return null;
  }

  /** Highlight lines (whole: true) or a range, with an optional note after the first line. */
  highlight(id, { line, col, end_line, end_col }, message = '', kind = 'focus') {
    const whole = !col;
    const from = this.pos(line, col || 1);
    const to = end_line ? (end_col ? this.pos(end_line, end_col) : this.lineEnd(end_line)) : (whole ? this.lineEnd(line) : from);
    this.view.dispatch({ effects: setHighlight.of({ id, from, to, message, kind, whole }) });
  }
  clearHighlights(id) { this.view.dispatch({ effects: setHighlight.of(id ? { id, clear: true } : { clearAll: true }) }); }

  complete() { this.view.focus(); startCompletion(this.view); }
  /** Menu commands that act on the text (Edit menu). */
  command(name) {
    const v = this.view;
    v.focus();
    const sel = v.state.sliceDoc(v.state.selection.main.from, v.state.selection.main.to);
    const fns = { undo, redo, duplicate: copyLineDown, deleteLine, comment: toggleComment, find: openSearchPanel,
      replace: (view) => { openSearchPanel(view); setTimeout(() => view.dom.querySelector('.cm-search [name=replace]')?.focus(), 0); return true; },
      selectAll: (view) => { view.dispatch({ selection: EditorSelection.single(0, view.state.doc.length) }); return true; },
      expand: selectParentSyntax,
      copy: () => { if (sel) navigator.clipboard?.writeText(sel); return true; },
      cut: (view) => { if (sel) { navigator.clipboard?.writeText(sel); view.dispatch(view.state.replaceSelection('')); } return true; },
      paste: (view) => { navigator.clipboard?.readText().then((t) => view.dispatch(view.state.replaceSelection(t))).catch(() => {}); return true; } };
    return fns[name] ? fns[name](v) : false;
  }
  nextDiagnostic() { nextDiagnostic(this.view); }
  async showHover() {
    if (!this.opts.hover) return;
    const pos = this.view.state.selection.main.head;
    const md = await this.opts.hover(this.lineCol(pos)).catch(() => '');
    if (this.view.state.selection.main.head !== pos) return;
    this.view.dispatch({ effects: setDoc.of({ pos, above: true, create: () => {
      const d = document.createElement('div'); d.className = 'cm-doc'; d.innerHTML = md ? renderDoc(md) : '<p>No documentation</p>'; return { dom: d };
    } }) });
  }
  hideDoc() { if (this.view.state.field(docField)) { this.view.dispatch({ effects: setDoc.of(null) }); return true; } return false; }

  /** Errors and warnings of the language server: [{line, col, end_line, end_col, severity, message, source}] */
  setDiagnostics(items) {
    const doc = this.view.state.doc;
    const list = (items || []).filter((d) => d.line <= doc.lines).map((d) => {
      const from = this.pos(d.line, d.col);
      let to = this.pos(d.end_line, d.end_col);
      if (to <= from) to = Math.min(doc.line(d.line).to, from + 1);
      return { from, to: Math.max(to, from), severity: ['error', 'warning', 'info', 'hint'].includes(d.severity) ? d.severity : 'error',
        message: d.message, source: d.source || undefined };
    });
    this.view.dispatch(setDiagnostics(this.view.state, list));
  }

  /** The text this one is compared with (the file at HEAD), for the change bars; null: none */
  async setBase(text) {
    if (text == null) { this._base = null; this.view.dispatch({ effects: setChanges.of([]) }); return; }
    await loadChunks();
    this._base = EditorState.create({ doc: text }).doc;
    this._recalcNow();
  }
  _recalc() { clearTimeout(this._chgT); this._chgT = setTimeout(() => this._recalcNow(), 250); }
  _recalcNow() {
    if (!this._base || !chunkBuild) return;
    this.view.dispatch({ effects: setChanges.of(lineChanges(chunkBuild, this._base, this.view.state.doc)) });
  }
  /** F7 / F6: the caret to the next / previous change; false when there are none */
  nextChange(dir = 1) {
    const ch = this.view.state.field(changesField);
    if (!ch.length) return false;
    const st = this.view.state, cur = st.doc.lineAt(st.selection.main.head).number;
    let c = dir > 0 ? ch.find((x) => x.from > cur) : [...ch].reverse().find((x) => x.to < cur);
    if (!c) c = dir > 0 ? ch[0] : ch[ch.length - 1];      // wrap around, as IDEA does
    const pos = st.doc.line(Math.min(c.from, st.doc.lines)).from;
    this.view.dispatch({ selection: { anchor: pos }, effects: EditorView.scrollIntoView(pos, { y: 'center' }) });
    this.view.focus();
    return true;
  }
  changeCount() { return this.view.state.field(changesField).length; }

  /** Bookmarks: [{digit, line}] shown in the gutter (they move with their lines); bookmarks() reads them back */
  setBookmarks(list) { this.view.dispatch({ effects: setBookmarks.of(list || []) }); }
  bookmarks() {
    const out = [], doc = this.view.state.doc;
    this.view.state.field(bookmarksField).between(0, doc.length, (from, _to, m) => { out.push({ digit: m.digit, line: doc.lineAt(from).number }); });
    return out;
  }
  /** Blame annotations: rows (one per line: {hash, author, time, summary}) or null to close them */
  setBlame(rows) { this.view.dispatch({ effects: setBlame.of(rows ? { rows } : null) }); }
  blameOn() { return !!this.view.state.field(blameField); }

  /** Marks in the gutter (discussion threads): [{line, count, status, draft, title}] */
  setMarks(marks) { this.view.dispatch({ effects: setMarks.of(marks) }); }
  /** A DOM block under a line (a code note), moving the lines apart; null removes it */
  showInline(line, dom) { showInline(this.view, line, dom); }

  scroll() { return this.view.scrollDOM.scrollTop; }
  setScroll(top) { requestAnimationFrame(() => { this.view.scrollDOM.scrollTop = top; }); }
}

// markdown from a language server, minimally: code fences and inline code; the rest is text
export function renderDoc(md) {
  const esc = (s) => s.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  return md.split(/```[\w-]*\n?/).map((part, i) => i % 2 ? `<pre>${esc(part.trim())}</pre>`
    : `<p>${esc(part.trim()).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\n\n+/g, '</p><p>').replace(/ {2}\n|\n/g, '<br>')}</p>`).join('');
}

// ------------------------------------------------------------------------------------------- diff (lazy)
// IDEA colors the lines of a chunk by its kind: modified (blue on both sides), inserted (green, right), deleted (gray, left)
function chunkKinds(getChunks, side) {
  const mark = { mod: Decoration.line({ class: 'cm-ch-mod' }), add: Decoration.line({ class: 'cm-ch-add' }), del: Decoration.line({ class: 'cm-ch-del' }) };
  const build = (state) => {
    const r = getChunks(state);
    if (!r) return Decoration.none;
    const b = [], doc = state.doc;
    for (const c of r.chunks) {
      const kind = c.fromA === c.toA ? 'add' : c.fromB === c.toB ? 'del' : 'mod';
      const from = side === 'a' ? c.fromA : c.fromB, to = side === 'a' ? c.toA : c.toB;
      if (to <= from) continue;
      const l1 = doc.lineAt(Math.min(from, doc.length)).number, l2 = doc.lineAt(Math.max(from, Math.min(to, doc.length) - 1)).number;
      for (let l = l1; l <= l2; l++) b.push(mark[kind].range(doc.line(l).from));
    }
    return Decoration.set(b, true);
  };
  return StateField.define({
    create: build,
    update: (v, tr) => build(tr.state),
    provide: (f) => EditorView.decorations.from(f),
  });
}

// the changes' colors drawn in a layer under the text, as IDEA's: the selection's layer lies over it (the lines' own
// backgrounds covered the selection - nothing showed selected on a changed line). Each changed line full width, the
// changed words of a modified block brighter.
function changeLayer(getChunks, side) {
  return layer({
    above: false,
    class: 'cm-diffLayer',
    update: (u) => u.docChanged || u.viewportChanged || u.geometryChanged || getChunks(u.state) !== getChunks(u.startState),
    markers(view) {
      const r = getChunks(view.state);
      if (!r) return [];
      const doc = view.state.doc, out = [];
      const sr = view.scrollDOM.getBoundingClientRect(), cr = view.contentDOM.getBoundingClientRect();
      const sx = view.scaleX || 1, sy = view.scaleY || 1;
      const left = (cr.left - sr.left) / sx + view.scrollDOM.scrollLeft, width = cr.width / sx;
      const top0 = (view.documentTop - sr.top) / sy + view.scrollDOM.scrollTop;
      const { from: vf, to: vt } = view.viewport;
      for (const c of r.chunks) {
        const kind = c.fromA === c.toA ? 'add' : c.fromB === c.toB ? 'del' : 'mod';
        const from = side === 'a' ? c.fromA : c.fromB, to = side === 'a' ? c.toA : c.toB;
        if (to <= from || to < vf || from > vt) continue;
        const l1 = doc.lineAt(Math.min(from, doc.length)).number, l2 = doc.lineAt(Math.max(from, Math.min(to, doc.length) - 1)).number;
        for (let l = l1; l <= l2; l++) {
          const b = view.lineBlockAt(doc.line(l).from);
          out.push(new RectangleMarker(`cm-dl cm-dl-${kind}`, left, top0 + b.top, width, b.height));
        }
        if (kind !== 'mod') continue;
        const base = side === 'a' ? c.fromA : c.fromB;
        for (const ch of c.changes) {
          const f = base + (side === 'a' ? ch.fromA : ch.fromB), t = base + (side === 'a' ? ch.toA : ch.toB);
          if (t > f) out.push(...RectangleMarker.forRange(view, 'cm-dl cm-dl-word', EditorSelection.range(f, Math.min(t, doc.length))));
        }
      }
      return out;
    },
  });
}

// the element that scrolls a view: its own scroller, or (a merge view: both sides scroll together) an ancestor
function scrollerOf(v) {
  for (let e = v.scrollDOM; e && e !== document.body; e = e.parentElement) {
    if (e.scrollHeight > e.clientHeight + 1 && /(auto|scroll)/.test(getComputedStyle(e).overflowY)) return e;
  }
  return v.scrollDOM;
}
function posVisible(v, pos) {
  const c = v.coordsAtPos(pos);
  if (!c) return false;
  const r = scrollerOf(v).getBoundingClientRect();
  return c.top >= r.top - 1 && c.bottom <= r.bottom + 1;
}
// slide the view so that from..to comes to the middle (from near the top when it is taller than the view); the
// heights of lines not drawn yet are estimates: once there, it is set right again
function slideRange(v, from, to, ms = 350, again = true) {
  const sc = scrollerOf(v);
  const off = v.documentTop - sc.getBoundingClientRect().top + sc.scrollTop;     // the document's top in the scroller
  const a = v.lineBlockAt(from), b = v.lineBlockAt(to), h = sc.clientHeight;
  const tall = b.bottom - a.top > h * 0.8;
  const want = tall ? off + a.top - a.height * 2 : off + (a.top + b.bottom) / 2 - h / 2;
  const target = Math.max(0, Math.min(sc.scrollHeight - h, want));
  const start = sc.scrollTop, t0 = performance.now();
  cancelAnimationFrame(sc._slide || 0);
  const fix = () => { if (again) requestAnimationFrame(() => slideRange(v, from, to, 0, false)); };
  if (!ms || Math.abs(target - start) < 2) { sc.scrollTop = target; fix(); return; }
  const step = (now) => {
    const k = Math.min(1, (now - t0) / ms), e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
    sc.scrollTop = start + (target - start) * e;
    if (k < 1) sc._slide = requestAnimationFrame(step); else fix();
  };
  sc._slide = requestAnimationFrame(step);
}
// slide the view (ms, ease in-out) so that pos comes to the middle
function slide(v, pos, ms = 350) {
  const sc = scrollerOf(v);
  const c = v.coordsAtPos(pos), r = sc.getBoundingClientRect();
  const block = v.lineBlockAt(pos);
  const y = c ? c.top - r.top + sc.scrollTop : block.top + (v.documentTop - sc.getBoundingClientRect().top + sc.scrollTop);
  const to = Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, y + block.height / 2 - sc.clientHeight / 2));
  const from = sc.scrollTop, t0 = performance.now();
  cancelAnimationFrame(sc._slide || 0);
  if (!ms || Math.abs(to - from) < 2) { sc.scrollTop = to; return; }
  const step = (now) => {
    const k = Math.min(1, (now - t0) / ms), e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
    sc.scrollTop = from + (to - from) * e;
    if (k < 1) sc._slide = requestAnimationFrame(step);
  };
  sc._slide = requestAnimationFrame(step);
}

// a diff's texts replaced from the disk (setTexts): not the user's edit
const fromDisk = Annotation.define();
export async function createMerge(parent, { left, right, language, editable = false, onChange, onMarkClick }) {
  const { MergeView, goToNextChunk, goToPreviousChunk, getChunks } = await import('@codemirror/merge');
  const diffConf = await diffConfig();
  const ext = await loadLanguage(language);
  // the side the caret was in last: Find, Go to Line, the structure and Alt+Up/Down act on it (focus may be in its search bar)
  let last = 'b';
  const focusOf = (name) => EditorView.focusChangeEffect.of((_s, on) => { if (on) last = name; return null; });
  // as in the editor: Alt-Up/Down are the app's (previous / next method), not CodeMirror's move line
  const keys = defaultKeymap.filter((k) => !['Alt-ArrowUp', 'Alt-ArrowDown', 'Mod-Alt-ArrowUp', 'Mod-Alt-ArrowDown'].includes(k.key));
  const common = [lineNumbers(), highlightSpecialChars(), drawSelection(), syntaxHighlighting(classHighlighter), ext, highlightActiveLine(), selClass,
    occurrences, search({ top: true }), highlightField, marksField, inlineField];
  const mv = new MergeView({
    diffConfig: diffConf,
    parent,
    a: { doc: left, extensions: [...common, threadsGutter((l, e) => onMarkClick && onMarkClick('a', l, e)), focusOf('a'), chunkKinds(getChunks, 'a'), changeLayer(getChunks, 'a'), EditorState.readOnly.of(true), keymap.of([...searchKeymap, ...keys])] },
    b: { doc: right, extensions: [...common, threadsGutter((l, e) => onMarkClick && onMarkClick('b', l, e)), focusOf('b'), chunkKinds(getChunks, 'b'), changeLayer(getChunks, 'b'), EditorState.readOnly.of(!editable), history(),
      keymap.of([...searchKeymap, ...keys, ...historyKeymap]),
      EditorView.updateListener.of((u) => { if (u.docChanged && onChange && !u.transactions.some((tr) => tr.annotation(fromDisk))) onChange(u.state.doc.toString()); })] },
    highlightChanges: true, gutter: true,          // unchanged lines stay expanded, as in IDEA
  });
  const hbars = stickyHBars(parent, mv);
  const ruler = changeRuler(parent, mv, getChunks);
  const side = () => (last === 'a' ? mv.a : mv.b);
  const cursor = () => {
    const v = side(), head = v.state.selection.main.head, l = v.state.doc.lineAt(head);
    const w = v.state.wordAt(head);
    const out = { side: last, line: l.number, col: head - l.from + 1, word: w ? v.state.sliceDoc(w.from, w.to) : '' };
    const s = v.state.selection.main;
    if (!s.empty) {
      const a = v.state.doc.lineAt(s.from), b = v.state.doc.lineAt(s.to);
      out.selection = { line: a.number, col: s.from - a.from + 1, end_line: b.number, end_col: s.to - b.from + 1, text: v.state.sliceDoc(s.from, s.to).slice(0, 4000) };
    }
    return out;
  };
  const reveal = ({ line, col = 1 }) => {
    const v = side(), doc = v.state.doc, l = doc.line(Math.max(1, Math.min(line, doc.lines)));
    const p = Math.min(l.from + Math.max(0, col - 1), l.to);
    v.dispatch({ selection: { anchor: p }, effects: EditorView.scrollIntoView(p, { y: 'center' }) });
    v.focus();
  };
  // F7 / F6: the next / previous chunk; past the last one: around to the first (goToNextChunk stops there)
  const go = (dir) => {
    const v = mv.b, r = getChunks(v.state);
    if (!r || !r.chunks.length) return false;
    const head = v.state.selection.main.head;
    const c = dir > 0 ? r.chunks.find((x) => x.fromB > head) : [...r.chunks].reverse().find((x) => x.fromB < head && !(head >= x.fromB && head <= x.toB));
    if (!c) return false;                 // past the last (first) change: the caller goes to the next file or wraps
    goTo(c);
    return true;
  };
  const goTo = (c) => {
    const v = mv.b, p = Math.min(c.fromB, v.state.doc.length);
    v.dispatch({ selection: { anchor: p }, effects: EditorView.scrollIntoView(p, { y: 'center' }) });
    v.focus();
  };
  const edge = (last) => { const r = getChunks(mv.b.state); if (r && r.chunks.length) goTo(last ? r.chunks[r.chunks.length - 1] : r.chunks[0]); };
  // highlights on one side (the visualizer walks the code of a change: the lines of a step, the call it goes through)
  const viewOf = (s) => (s === 'a' ? mv.a : mv.b);
  const posOf = (v, line, col) => { const d = v.state.doc, l = d.line(Math.max(1, Math.min(line, d.lines))); return Math.min(l.from + Math.max(0, (col || 1) - 1), l.to); };
  const mark = (s, id, { line, end_line, col, end_col }, kind = 'focus') => {
    const v = viewOf(s), whole = !col;
    const from = posOf(v, line, col || 1);
    const to = whole ? v.state.doc.line(Math.max(1, Math.min(end_line || line, v.state.doc.lines))).to : posOf(v, end_line || line, end_col);
    v.dispatch({ effects: setHighlight.of({ id, from, to, message: '', kind, whole }) });
  };
  const unmark = (id) => { for (const v of [mv.a, mv.b]) v.dispatch({ effects: setHighlight.of(id ? { id, clear: true } : { clearAll: true }) }); };
  // ms: slide there (the next step of the same file), else at once
  const show = (s, line, ms = 0) => {
    const v = viewOf(s);
    if (ms) slide(v, posOf(v, line, 1), ms);
    else v.dispatch({ effects: EditorView.scrollIntoView(posOf(v, line, 1), { y: 'center' }) });
  };
  const visible = (s, line) => posVisible(viewOf(s), posOf(viewOf(s), line, 1));
  return {
    view: mv,
    mark, unmark, show, visible,
    next: () => go(1),
    prev: () => go(-1),
    first: () => edge(false),
    last: () => edge(true),
    count: () => getChunks(mv.b.state)?.chunks.length || 0,
    rightText: () => mv.b.state.doc.toString(),
    /** New texts (the file changed, a commit, a checkout): each side replaced only where it differs, the view stays */
    setTexts: (left, right) => {
      for (const [v, text] of [[mv.a, left], [mv.b, right]]) {
        const cur = v.state.doc.toString();
        if (text == null || cur === text) continue;
        let p = 0;                          // the common start and end: only the middle changes (the view keeps its place)
        while (p < cur.length && p < text.length && cur[p] === text[p]) p++;
        let e = 0;
        while (e < cur.length - p && e < text.length - p && cur[cur.length - 1 - e] === text[text.length - 1 - e]) e++;
        v.dispatch({ changes: { from: p, to: cur.length - e, insert: text.slice(p, text.length - e) }, annotations: fromDisk.of(true) });
      }
    },
    /** Code notes in the gutter of a side ('a' / 'b'): [{line, count, status, draft, title}] */
    setMarks: (s, marks) => viewOf(s).dispatch({ effects: setMarks.of(marks || []) }),
    /** A DOM block under a line of a side (a code note); null removes it */
    showInline: (s, line, dom) => { for (const x of ['a', 'b']) if (x !== s || !dom) showInline(viewOf(x), 0, null); if (dom) showInline(viewOf(s), line, dom); },
    /** The side a DOM node is in (a right click) and that side's position at a point */
    sideOf: (node) => (mv.a.dom.contains(node) ? 'a' : mv.b.dom.contains(node) ? 'b' : null),
    setSide: (s) => { last = s; },
    side: () => last,
    sideText: () => side().state.doc.toString(),
    lines: () => side().state.doc.lines,
    cursor,
    reveal,
    find: (replace) => { const v = side(); v.focus(); openSearchPanel(v);
      if (replace) setTimeout(() => v.dom.querySelector('.cm-search [name=replace]')?.focus(), 0); },
    focus: () => side().focus(),
    destroy: () => { hbars.destroy(); ruler.destroy(); mv.destroy(); },
  };
}

// The merge view is as tall as its text and the pane scrolls it, so each side's own horizontal scrollbar is under its
// last line, out of sight: a bar of each side always at the bottom of the pane, in step with that side's text.
// the changes on the vertical scrollbar, as IDEA's: a mark per change at its place in the file (changed blue, added
// green, deleted grey - the colors of the editor's change bars). Over the track, the clicks go through to it.
function changeRuler(parent, mv, getChunks) {
  if (getComputedStyle(parent).position === 'static') parent.style.position = 'relative';
  const el = document.createElement('div');
  el.className = 'mv-ruler';
  parent.appendChild(el);
  const sc = mv.dom;                                  // the merge view scrolls up and down as one
  const draw = () => {
    const r = getChunks(mv.b.state);
    const track = sc.offsetWidth - sc.clientWidth;
    const pr = parent.getBoundingClientRect(), sr = sc.getBoundingClientRect();
    if (!r || !r.chunks.length || sc.scrollHeight <= 0) { el.style.display = 'none'; return; }
    el.style.display = '';
    el.style.top = `${sr.top - pr.top}px`;
    el.style.left = `${sr.right - pr.left - Math.max(track, 8)}px`;
    el.style.width = `${Math.max(track, 8)}px`;
    el.style.height = `${sc.clientHeight}px`;
    const v = mv.b, doc = v.state.doc, top0 = v.documentTop - sr.top + sc.scrollTop;   // the document's top in the scrolled content
    const k = sc.clientHeight / Math.max(sc.scrollHeight, 1);
    el.innerHTML = r.chunks.map((c) => {
      const kind = c.fromA === c.toA ? 'add' : c.fromB === c.toB ? 'del' : 'mod';
      const from = Math.min(c.fromB, doc.length), to = Math.max(from, Math.min(c.toB, doc.length) - 1);
      const a = v.lineBlockAt(from), b = kind === 'del' ? a : v.lineBlockAt(to);
      const y = (top0 + a.top) * k, h = Math.max(3, (b.bottom - a.top) * k);
      return `<i class="mv-r-${kind}" style="top:${y.toFixed(1)}px;height:${(kind === 'del' ? 3 : h).toFixed(1)}px"></i>`;
    }).join('');
  };
  let raf = 0;
  const later = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(draw); };
  const ro = new ResizeObserver(later);
  ro.observe(parent); ro.observe(sc);
  for (const v of [mv.a, mv.b]) ro.observe(v.contentDOM);
  const mo = new MutationObserver(later);            // an edit on the right side: the changes move
  mo.observe(mv.b.contentDOM, { childList: true, subtree: true, characterData: true });
  later();
  return { destroy: () => { ro.disconnect(); mo.disconnect(); cancelAnimationFrame(raf); el.remove(); } };
}

function stickyHBars(parent, mv) {
  if (getComputedStyle(parent).position === 'static') parent.style.position = 'relative';
  const bars = [mv.a, mv.b].map((v) => {
    const bar = document.createElement('div');
    bar.className = 'mv-hbar';
    const inner = document.createElement('div');
    bar.appendChild(inner);
    parent.appendChild(bar);
    return { v, bar, inner, sc: v.scrollDOM };
  });
  // both halves go sideways together, as in IDEA: a bar or either side's text scrolled, the other three follow (a
  // shorter side stops at its end). What we set comes back as a scroll event: known by its value, not passed on.
  const all = bars.flatMap(({ bar, sc }) => [bar, sc]);
  const want = new Map();
  const follow = (from) => {
    if (want.has(from)) {
      const w = want.get(from); want.delete(from);
      if (Math.abs(from.scrollLeft - w) < 1) return;
    }
    const x = from.scrollLeft;
    for (const el of all) {
      if (el === from || Math.abs(el.scrollLeft - x) < 1) continue;
      const was = el.scrollLeft;
      el.scrollLeft = x;
      if (el.scrollLeft !== was) want.set(el, el.scrollLeft);   // a shorter side already at its end: no event comes
    }
  };
  for (const el of all) el.addEventListener('scroll', () => follow(el), { passive: true });
  const place = () => {
    const pr = parent.getBoundingClientRect();
    for (const { bar, inner, sc } of bars) {
      const over = sc.scrollWidth > sc.clientWidth + 1;
      bar.style.display = over ? '' : 'none';
      if (!over) continue;
      const r = sc.getBoundingClientRect();
      bar.style.left = `${r.left - pr.left}px`;
      bar.style.width = `${sc.clientWidth}px`;
      inner.style.width = `${sc.scrollWidth}px`;
      const was = bar.scrollLeft;
      bar.scrollLeft = sc.scrollLeft;
      if (bar.scrollLeft !== was) want.set(bar, bar.scrollLeft);
    }
  };
  let raf = 0;
  const later = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(place); };
  const ro = new ResizeObserver(later);
  ro.observe(parent);
  for (const { sc } of bars) { ro.observe(sc); if (sc.firstElementChild) ro.observe(sc.firstElementChild); }
  const mo = new MutationObserver(later);           // a longer line typed, folded text: the width changes
  for (const { v } of bars) mo.observe(v.contentDOM, { childList: true, subtree: true, characterData: true });
  later();
  return { destroy: () => { ro.disconnect(); mo.disconnect(); cancelAnimationFrame(raf); for (const { bar } of bars) bar.remove(); } };
}

// ------------------------------------------------------------------------------------------- read-only preview (search results)
export function createPreview(parent) {
  return new Editor(parent, { readOnly: true });
}
