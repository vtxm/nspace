// The editor component of the nspace IDE window: CodeMirror 6 behind a small API the app uses.
// Built with esbuild into dist/ (npm run build); languages are separate chunks, loaded when a file needs them.
// Syntax colors are CSS classes (tok-*), so a color scheme is only CSS variables (app.css).
import { EditorState, Compartment, StateEffect, StateField, EditorSelection, RangeSet } from '@codemirror/state';
import {
  EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter, drawSelection, Decoration,
  WidgetType, gutter, GutterMarker, highlightSpecialChars, rectangularSelection, crosshairCursor, dropCursor,
} from '@codemirror/view';
import {
  defaultKeymap, history, historyKeymap, indentWithTab, copyLineDown, deleteLine, moveLineUp, moveLineDown,
  toggleComment, selectParentSyntax, undo, redo,
} from '@codemirror/commands';
import {
  syntaxHighlighting, indentOnInput, bracketMatching, foldGutter, foldKeymap, StreamLanguage, indentUnit,
} from '@codemirror/language';
import { searchKeymap, highlightSelectionMatches, search, openSearchPanel } from '@codemirror/search';
import { autocompletion, completionKeymap, closeBrackets, closeBracketsKeymap, completeAnyWord, startCompletion } from '@codemirror/autocomplete';
import { setDiagnostics, lintGutter, nextDiagnostic } from '@codemirror/lint';
import { hoverTooltip, showTooltip } from '@codemirror/view';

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
};
const langCache = new Map();
export function loadLanguage(name) {
  if (!LANGS[name]) return Promise.resolve([]);
  if (!langCache.has(name)) langCache.set(name, LANGS[name]().catch((e) => { console.error('language', name, e); return []; }));
  return langCache.get(name);
}

// ------------------------------------------------------------------------------------------- highlights (agent, visualizer)
const setHighlight = StateEffect.define();      // {id, from, to, message, kind, whole} | {id, clear: true} | {clearAll: true}

class NoteWidget extends WidgetType {
  constructor(text, kind) { super(); this.text = text; this.kind = kind; }
  eq(o) { return o.text === this.text && o.kind === this.kind; }
  toDOM() {
    const s = document.createElement('span');
    s.className = `cm-note cm-note-${this.kind}`;
    s.textContent = `◀ ${this.text}`;
    s.title = this.text;
    return s;
  }
  ignoreEvent() { return false; }
}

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
      if (h.message) ranges.push(Decoration.widget({ widget: new NoteWidget(h.message, h.kind), side: 1 }).range(l1.to));
    }
    return { items, deco: Decoration.set(ranges, true) };
  },
  provide: (f) => EditorView.decorations.from(f, (v) => v.deco),
});

// ------------------------------------------------------------------------------------------- gutter marks (threads)
const setMarks = StateEffect.define();
class MarkWidget extends GutterMarker {
  constructor(m) { super(); this.m = m; }
  eq(o) { return o.m.count === this.m.count && o.m.status === this.m.status && o.m.draft === this.m.draft; }
  toDOM() {
    const s = document.createElement('span');
    s.className = `cm-thread-mark ${this.m.status === 'resolved' ? 'resolved' : ''} ${this.m.draft ? 'draft' : ''}`;
    s.textContent = this.m.count > 1 ? String(this.m.count) : '●';
    s.title = this.m.title || 'discussion';
    return s;
  }
}
const marksField = StateField.define({
  create() { return []; },
  update(v, tr) { for (const e of tr.effects) if (e.is(setMarks)) return e.value; return v; },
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
export class Editor {
  /**
   * opts: {doc, language, readOnly, onChange(view), onCursor({line, col, selection}), onCtrlClick({line, col}),
   *        onMarkClick(line), keys: [{key, run}] (editor-local bindings), wrap}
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
    const marksGutter = gutter({
      class: 'cm-threads-gutter',
      markers: (view) => {
        const b = [];
        const marks = [...view.state.field(marksField)].sort((a, c) => a.line - c.line);
        for (const m of marks) if (m.line >= 1 && m.line <= view.state.doc.lines) b.push(new MarkWidget(m).range(view.state.doc.line(m.line).from));
        return RangeSet.of(b);
      },
      domEventHandlers: {
        mousedown(view, line) { if (opts.onMarkClick) opts.onMarkClick(view.state.doc.lineAt(line.from).number); return !!opts.onMarkClick; },
      },
      initialSpacer: () => new MarkWidget({ count: 1 }),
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
      { key: 'Mod-d', run: copyLineDown }, { key: 'Mod-y', run: deleteLine }, { key: 'Mod-/', run: toggleComment },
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
          lineNumbers(), marksGutter, foldGutter(), highlightActiveLineGutter(), highlightSpecialChars(), history(),
          drawSelection(), dropCursor(), EditorState.allowMultipleSelections.of(true), indentOnInput(),
          syntaxHighlighting(classHighlighter), bracketMatching(), closeBrackets(),
          autocompletion({ activateOnTyping: true, override: [lspSource, wordSource], maxRenderedOptions: 80 }),
          lintGutter(), hover, docField,
          rectangularSelection(), crosshairCursor(), highlightActiveLine(), highlightSelectionMatches(), search({ top: true }),
          indentUnit.of('    '), EditorState.tabSize.of(4),
          keymap.of([...(opts.keys || []), ...ideKeys, ...closeBracketsKeymap, ...base, ...searchKeymap, ...historyKeymap,
            ...foldKeymap, ...completionKeymap, indentWithTab]),
          this.lang.of([]), this.ro.of(EditorState.readOnly.of(!!opts.readOnly)),
          this.wrap.of(opts.wrap ? EditorView.lineWrapping : []),
          highlightField, marksField, linkField, updates, clicks,
        ],
      }),
    });
    if (opts.language) this.setLanguage(opts.language);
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

  /** Marks in the gutter (discussion threads): [{line, count, status, draft, title}] */
  setMarks(marks) { this.view.dispatch({ effects: setMarks.of(marks) }); }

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
export async function createMerge(parent, { left, right, language, editable = false, onChange }) {
  const { MergeView, goToNextChunk, goToPreviousChunk } = await import('@codemirror/merge');
  const ext = await loadLanguage(language);
  const common = [lineNumbers(), highlightSpecialChars(), drawSelection(), syntaxHighlighting(classHighlighter), ext, highlightActiveLine()];
  const mv = new MergeView({
    parent,
    a: { doc: left, extensions: [...common, EditorState.readOnly.of(true)] },
    b: { doc: right, extensions: [...common, EditorState.readOnly.of(!editable), history(), keymap.of([...defaultKeymap, ...historyKeymap]),
      EditorView.updateListener.of((u) => { if (u.docChanged && onChange) onChange(u.state.doc.toString()); })] },
    highlightChanges: true, gutter: true, collapseUnchanged: { margin: 4, minSize: 8 },
  });
  return {
    view: mv,
    next: () => goToNextChunk(mv.b),
    prev: () => goToPreviousChunk(mv.b),
    rightText: () => mv.b.state.doc.toString(),
    focus: () => mv.b.focus(),
    destroy: () => mv.destroy(),
  };
}

// ------------------------------------------------------------------------------------------- read-only preview (search results)
export function createPreview(parent) {
  return new Editor(parent, { readOnly: true });
}
