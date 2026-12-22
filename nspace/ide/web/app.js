// nspace IDE window. Talks to the core over one WebSocket; draws with plain DOM and CodeMirror 6.
// Startup: nothing but the active tab is read; the tree lists the root of the active project; everything else on demand.
import { Editor, createMerge, createPreview, loadLanguage } from './dist/editor.js';
import { Dock, PluginHost, Screens } from './host.js';
import { BigView } from './bigview.js';
import { renderMarkdown, syncScroll } from './md.js';
import { initNotes } from './notes.js';

const T0 = performance.timeOrigin ? 0 : performance.now();
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const base = (p) => p.split(/[\\/]/).pop();
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
// scroll only the list that holds the element (scrollIntoView would also move the page by a few pixels)
function ensureVisible(el) {
  if (!el) return;
  // a tab: the tab strip scrolls sideways to it (it has no scrolling parent upwards: this came after a return)
  if (el.closest('#tabs')) {
    const t = $('#tabs'), er = el.getBoundingClientRect(), tr = t.getBoundingClientRect();
    if (er.left < tr.left) t.scrollLeft -= tr.left - er.left + 24; else if (er.right > tr.right) t.scrollLeft += er.right - tr.right + 24;
    return;
  }
  let p = el.parentElement;
  while (p && !(p.scrollHeight > p.clientHeight && /(auto|scroll)/.test(getComputedStyle(p).overflowY))) p = p.parentElement;
  if (!p) return;
  const r = el.getBoundingClientRect(), pr = p.getBoundingClientRect();
  if (r.top < pr.top) p.scrollTop -= pr.top - r.top;
  else if (r.bottom > pr.bottom) p.scrollTop += r.bottom - pr.bottom;
}
// file icons, as in IDEA: a folder; a colored letter badge by file type (java orange, kotlin violet, build files green...)
const FTYPE = {
  java: ['J', 'java'], kt: ['K', 'kt'], kts: ['K', 'kt'], py: ['P', 'py'], js: ['JS', 'js'], mjs: ['JS', 'js'], ts: ['TS', 'ts'], tsx: ['TS', 'ts'],
  md: ['M', 'md'], json: ['{}', 'json'], xml: ['<>', 'xml'], html: ['<>', 'xml'], gradle: ['G', 'gradle'], properties: ['≡', 'conf'],
  yaml: ['Y', 'conf'], yml: ['Y', 'conf'], toml: ['T', 'conf'], txt: ['≡', 'txt'], log: ['≡', 'txt'], bat: ['>', 'sh'], sh: ['>', 'sh'],
  ps1: ['>', 'sh'], css: ['#', 'css'], sql: ['S', 'sql'], c: ['C', 'c'], h: ['H', 'c'], cpp: ['C', 'c'], go: ['Go', 'go'], rs: ['R', 'rs'],
  tla: ['T+', 'tla'], cfg: ['≡', 'conf'],
};
const FOLDER_SVG = '<svg viewBox="0 0 16 16" width="15" height="15"><path d="M1.5 3.5h4.2l1.5 1.5h7.3v8.5H1.5z" fill="var(--ic-folder)" stroke="var(--ic-folder-line)" stroke-width="1"/></svg>';
function ficon(name, dir) {
  if (dir) return `<span class="ic dir">${FOLDER_SVG}</span>`;
  const ext = (name || '').includes('.') ? name.split('.').pop().toLowerCase() : '';
  const [l, k] = FTYPE[ext] || [name && /^(license|notice|readme|gradlew)/i.test(name) ? '≡' : '·', 'txt'];
  return `<span class="ic ft ft-${k}">${esc(l)}</span>`;
}
const icon = (name, dir) => dir ? '▸' : ({ java: 'J', kt: 'K', kts: 'K', py: 'P', js: 'J', ts: 'T', md: 'M', json: '{', xml: '<', gradle: 'G' }[name.split('.').pop()] || '·');

// ------------------------------------------------------------------------------------------- RPC
const token = new URLSearchParams(location.search).get('token') || '';
let ws, seq = 0, opened = false;
const pending = new Map();
const queue = [];
const on = {};
function connect() {
  ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(token)}`);
  ws.onopen = () => { opened = true; while (queue.length) ws.send(queue.shift()); };
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id != null && pending.has(msg.id)) {
      const p = pending.get(msg.id); pending.delete(msg.id);
      msg.error ? p.rej(new Error(msg.error)) : p.res(msg.result);
    } else if (msg.event && on[msg.event]) {
      try { on[msg.event](msg.data); } catch (e) { console.error(msg.event, e); }
    }
  };
  ws.onclose = () => { opened = false; status('Disconnected from the core', true); setTimeout(() => location.reload(), 1500); };
}
function call(method, params = {}) {
  return new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, { res, rej });
    const s = JSON.stringify({ id, method, params });
    opened ? ws.send(s) : queue.push(s);
  });
}

// ------------------------------------------------------------------------------------------- state
const S = {
  snap: null, project: null, tabs: new Map(), order: [], active: null, leftMode: 'project',
  diags: new Map(),            // path -> diagnostics of the language server
  trees: new Map(),            // project id -> {children: Map(rel -> rows), expanded: Set, sel: rel, status}
  viewer: false, svc: { state: 'off' }, ctrlTab: null,
};
const app = $('#app');

function status(msg, sticky) {
  $('#st-msg').textContent = msg || '';
  clearTimeout(status.t);
  if (msg && !sticky) status.t = setTimeout(() => { $('#st-msg').textContent = ''; }, 6000);
}
function toast(msg) {
  const d = document.createElement('div');
  d.className = 'toast';
  d.textContent = msg;
  document.body.appendChild(d);
  setTimeout(() => d.remove(), Math.min(15000, 3500 + msg.length * 40));   // long messages (with a fix to copy) stay longer
}
const fail = (e) => { console.error(e); toast(e.message || String(e)); };

// ------------------------------------------------------------------------------------------- plugins: the dock and the host
// Built-in panels and plugin windows are views in the dock (left / right / bottom / floating); plugin ui.js modules get
// the `ide` object from the host (host.js; reference: nspace/plugin_api.md).
const EXTRA_KEYS = new Map();             // keys bound by plugins to commands: "Ctrl+Alt+G" -> command id
function rebuildKeys() {
  KEYMAP.clear();
  for (const a of ACTIONS) for (const k of a.keys) KEYMAP.set(k, a);
  for (const [k, id] of EXTRA_KEYS) { const a = ACTIONS.find((x) => x.id === id); if (a) KEYMAP.set(k, a); }
}
const actionsApi = {
  add(a) {
    const i = ACTIONS.findIndex((x) => x.id === a.id);
    if (i >= 0) { a.replaced = ACTIONS[i]; ACTIONS[i] = a; } else ACTIONS.push(a);
    rebuildKeys();
  },
  remove(id, owner) {
    const i = ACTIONS.findIndex((x) => x.id === id && (x.owner || 'ide') === owner);
    if (i < 0) return;
    const a = ACTIONS[i];
    if (a.replaced) ACTIONS[i] = a.replaced; else ACTIONS.splice(i, 1);
    rebuildKeys();
  },
  has: (id) => ACTIONS.some((a) => a.id === id),
  async run(id, args) {
    const a = ACTIONS.find((x) => x.id === id);
    if (!a) throw new Error(`no command ${id}`);
    return a.run(args || {});
  },
  list: () => ACTIONS.map((a) => ({ id: a.id, title: a.title, keys: a.keys, owner: a.owner || 'ide', description: a.description || '' })),
  bind(keys, id) { EXTRA_KEYS.set(keys, id); rebuildKeys(); },
  unbind(keys, id) { if (EXTRA_KEYS.get(keys) === id) EXTRA_KEYS.delete(keys); rebuildKeys(); },
};
const pluginMenus = new Set();
const menusApi = {
  add(menu, id) {
    let m = MENUS.find(([n]) => n.toLowerCase() === menu.toLowerCase());
    if (!m) { m = [menu, []]; MENUS.splice(MENUS.length - 1, 0, m); pluginMenus.add(m); renderMenubar(); }
    if (!m[1].includes(id)) { if (!pluginMenus.has(m) && !m[1].includes('-plugins')) m[1].push('-', '-plugins'); m[1].push(id); }
  },
  remove(menu, id) {
    const m = MENUS.find(([n]) => n.toLowerCase() === menu.toLowerCase());
    if (!m) return;
    const i = m[1].lastIndexOf(id);
    if (i >= 0) m[1].splice(i, 1);
    if (pluginMenus.has(m) && !m[1].length) { MENUS.splice(MENUS.indexOf(m), 1); pluginMenus.delete(m); renderMenubar(); }
    if (m[1][m[1].length - 1] === '-plugins') m[1].splice(m[1].length - 2, 2);
  },
};
// a menu at a place: the item under the mouse lit, Up / Down / Enter choose, Esc or a click elsewhere closes it;
// opts.title: a line on top that says what is chosen (e.g. "3 notes on line 12")
function contextMenu(items, anchor, opts = {}) {
  closeMenu();
  const el = document.createElement('div');
  el.className = 'menu ctx';
  el.innerHTML = (opts.title ? `<div class="mh">${esc(opts.title)}</div>` : '') + items.map((it, i) => it === '-' ? '<div class="sep"></div>'
    : `<div class="mi" data-i="${i}"><span class="ck">${it.check ? '✓' : ''}</span><span class="nm">${esc(it.title)}</span><span class="ky">${esc(it.keys || '')}</span></div>`).join('');
  const r = anchor?.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: anchor?.x || 100, bottom: anchor?.y || 100 };
  el.style.left = `${Math.min(r.left, innerWidth - 220)}px`; el.style.top = `${r.bottom}px`;
  document.body.appendChild(el);
  const rows = [...el.querySelectorAll('.mi')];
  let cur = -1;
  const lit = (i) => { cur = i; rows.forEach((x, k) => x.classList.toggle('sel', k === i)); rows[i]?.scrollIntoView({ block: 'nearest' }); };
  const close = () => { el.remove(); removeEventListener('mousedown', out, true); removeEventListener('keydown', key, true); };
  const take = (row) => { close(); try { const x = items[+row.dataset.i].run(); if (x?.catch) x.catch(fail); } catch (err) { fail(err); } };
  const out = (e) => { if (!el.contains(e.target)) close(); };
  const key = (e) => {
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') lit((cur + (e.key === 'ArrowDown' ? 1 : rows.length - 1) + (cur < 0 && e.key === 'ArrowUp' ? 1 : 0)) % rows.length);
    else if (e.key === 'Enter' && rows[cur]) take(rows[cur]);
    else return;
    e.preventDefault(); e.stopPropagation();
  };
  el.onmousedown = (e) => e.preventDefault();
  el.onmousemove = (e) => { const row = e.target.closest('.mi'); if (row) lit(rows.indexOf(row)); };
  el.onclick = (e) => { const row = e.target.closest('.mi'); if (row) take(row); };
  setTimeout(() => { addEventListener('mousedown', out, true); addEventListener('keydown', key, true); }, 0);
}
let notes = null;                 // code notes (notes.js): made once the helpers it uses are defined
const dock = new Dock({
  app, $, contextMenu,
  saveLayout: (layout) => call('settings', { layout }).catch(() => {}),
  onAreas: (st) => renderStripes(st),
  onError: (owner, e) => (owner && owner !== 'ide' ? host.report(owner, e) : console.error(e)),
  leftViews(views, active) {
    const head = $('#left .panel-head');
    head.querySelectorAll('.tb[data-mode^="view:"]').forEach((b) => b.remove());
    const anchor = head.querySelector('.tb[data-mode=commit]');
    for (const v of [...views].reverse()) anchor.insertAdjacentHTML('afterend', `<button class="tb" data-mode="view:${esc(v.id)}" title="${esc(v.spec.description || v.title)}">${esc(v.title)}</button>`);
    const box = $('#left-views');
    for (const v of views) if (v.el && v.el.parentElement !== box) box.appendChild(v.el);
    if (active && S.leftMode !== `view:${active}`) { S.leftMode = `view:${active}`; if (dock.isCollapsed('left')) dock.collapse('left', false); }
    if (S.leftMode.startsWith('view:') && !views.some((v) => `view:${v.id}` === S.leftMode)) S.leftMode = 'project';
    renderLeft();
  },
});
// another view of the whole window from a plugin (the Tickets board): it covers the panels and the editors
const screens = new Screens({
  app, el: $('#screen'),
  onError: (owner, e) => (owner ? host.report(owner, e) : console.error(e)),
  onChange: (id) => { if (!id) S.tabs.get(S.active)?.editor?.focus?.(); },
  onList: () => renderScreens(),
});
// the status line: after the panel buttons, a button per screen (the IDE itself first); a click switches to it
function renderScreens() {
  const box = $('#st-screens');
  const list = screens.list();
  box.hidden = !list.length;
  if (!list.length) return;
  const cur = screens.current();
  box.innerHTML = [{ id: '', title: 'Code', icon: '⌨', keys: '' }, ...list].map((x) => {
    const on = (x.id || null) === cur;
    return `<span class="scr ${on ? 'on' : ''}" data-screen="${esc(x.id)}" title="${esc(x.title)}${x.keys ? ` · ${esc(x.keys)}` : ''}">${x.icon ? `<span class="ic">${esc(x.icon)}</span>` : ''}${esc(x.title)}</span>`;
  }).join('');
}
$('#st-screens').onclick = (e) => {
  const t = e.target.closest('.scr');
  if (!t) return;
  if (t.dataset.screen) screens.show(t.dataset.screen); else screens.hide();
};
const host = new PluginHost({
  call, dock, screens, actions: actionsApi, menus: menusApi,
  point: (what) => pointing.mark(what),
  undeliverable: (why) => { cue.stop(); if (why) status(why); },
  appearance: { get: () => appearance.get(), set: (p) => appearance.set(p), themes: () => THEMES.slice() },
  ui: {
    toast, status, contextMenu,
    confirm: (text, yes, no) => confirmDialog(text, yes, no),
    input: (title, value, placeholder) => prompt_(title, value, placeholder),
    pick: (o) => new Promise((resolve) => {
      let done = false;
      const items = o.items;
      picker({
        title: o.title || 'Choose', placeholder: o.placeholder || '', allowEmpty: true, preview: o.preview,
        source: async (q) => {
          const rows = typeof items === 'function' ? await items(q) : items;
          const lc = q.toLowerCase();
          return typeof items === 'function' ? rows : rows.filter((r) => !q || `${r.title ?? r.label ?? r}`.toLowerCase().includes(lc));
        },
        render: (r, q) => o.render ? o.render(r, q) : `<span class="nm">${hl(String(r.title ?? r.label ?? r), q)}</span><span class="ex">${esc(r.detail || '')}</span>`,
        accept: (r) => { done = true; resolve(r); },
      });
      const prev = popupClose;
      // the picker closes the popup before it calls accept: wait a tick, else every pick resolved null (a plugin's
      // picker never got the choice)
      popupClose = () => { prev && prev(); setTimeout(() => { if (!done) resolve(null); }, 0); };
    }),
  },
  editor: {
    // at: {line, col, end_line, end_col, select, highlight (an id), message, kind, smooth (a line further in the file
    // that is open: scrolled to over 350 ms, or the ms given), method (an id: the method around the line lit too)}
    async open(path, at = {}) {
      const p = curProject();
      const abs = /^([a-zA-Z]:)?[\\/]/.test(path) || !p ? path : `${p.root}/${path}`.replace(/\\/g, '/');
      const low = abs.replace(/\\/g, '/').toLowerCase();
      const tabOf = () => [...S.tabs.values()].find((x) => x.path.replace(/\\/g, '/').toLowerCase() === low);
      const open = tabOf();
      if (at.smooth && at.line && open?.editor && S.active === open.path) {
        open.editor.smoothReveal(at.line, typeof at.smooth === 'number' ? at.smooth : 350);
      } else {
        await openFile(abs, { line: at.line, col: at.col, end_line: at.end_line, end_col: at.end_col, select: at.select });
        // the tab comes with the tab.open event: resolve once its editor is there (plugins highlight right after)
        for (let i = 0; i < 100; i++) {
          const t = tabOf();
          if (t?.editor && S.active === t.path) break;
          await new Promise((r) => setTimeout(r, 30));
        }
      }
      if (at.highlight) host.d.editor.highlight(at.highlight, { ...at, path: abs }, at.message || '', at.kind || 'focus');
      const t = tabOf();
      if (at.method && at.line && t?.editor) {
        t.editor.clearHighlights(at.method);
        const m = t.editor.methodAt(at.line);
        if (m) t.editor.highlight(at.method, m, '', at.methodKind || 'info');
      }
      return { path: abs };
    },
    active: () => ({ project: curProject()?.root || null, ...viewContext() }),
    highlight(id, range, message = '', kind = 'info') {
      const t = range.path ? tabOfPath(range.path) : S.tabs.get(S.active);
      if (t?.editor) t.editor.highlight(id, range, message, kind);
      return !!t?.editor;
    },
    clear(id) { for (const t of S.tabs.values()) t.editor?.clearHighlights(id); },
    // a diff of two texts in a tab of its own (the visualizer walks the code of a change: before / after)
    async diff({ key, path, title, left, right }) {
      const k = `xdiff:${key}`;
      let t = S.tabs.get(k);
      if (!t) {
        t = ensureTab({ path: k, name: base(path || key), kind: 'diff', project: (path && S.snap?.projects?.find((p) => slash(path).startsWith(`${slash(p.root)}/`))?.id) || S.project });
        t.title = title || path || key;
        t.source = { path: null, rel: path || null };
        t.diff = await createMerge(t.pane, { left: left || '', right: right || '', language: langOfPath(path || ''), editable: false });
      }
      if (S.active !== k) await showTab(k);
      return k;
    },
    diffMark(key, side, id, range, kind = 'focus') { const t = S.tabs.get(`xdiff:${key}`); if (t?.diff) t.diff.mark(side === 'before' || side === 'a' ? 'a' : 'b', id, range, kind); return !!t; },
    diffUnmark(key, id) { const t = key ? S.tabs.get(`xdiff:${key}`) : null; for (const x of t ? [t] : S.tabs.values()) x.diff?.unmark?.(id); },
    diffShow(key, side, line, ms = 0) { const t = S.tabs.get(`xdiff:${key}`); if (t?.diff) t.diff.show(side === 'before' || side === 'a' ? 'a' : 'b', line, ms); },
    // is the line on screen in that diff tab now (the tab in front)?
    diffVisible(key, side, line) { const t = S.tabs.get(`xdiff:${key}`); return !!(t?.diff && S.active === `xdiff:${key}` && t.diff.visible(side === 'before' || side === 'a' ? 'a' : 'b', line)); },
    hasDiff: (key) => S.tabs.has(`xdiff:${key}`),
    // a tab blinks (the visualizer: the code goes on in that file)
    blinkTab(key, ms = 700) {
      const el = tabEl(key);
      if (!el) return false;
      ensureVisible(el);
      el.style.setProperty('--blink-ms', `${Math.round(ms / 2)}ms`);
      el.classList.remove('blink'); void el.offsetWidth; el.classList.add('blink');
      setTimeout(() => el.classList.remove('blink'), ms);
      return true;
    },
    // the visualizer walks the code as its own code panel does: the eye drawn to the tab the code goes on in (a
    // bright frame, much larger, shrinks onto it), the call that leads there blinking
    ringTab(key, ms = 500) {
      const el = tabEl(key);
      if (!el) return false;
      ensureVisible(el);
      const r = el.getBoundingClientRect();
      if (!r.width) return false;
      const w0 = Math.max(r.width * 3, 160), h0 = Math.max(r.height * 4, 64);
      const x0 = Math.max(2, Math.min(innerWidth - w0 - 2, r.left + r.width / 2 - w0 / 2)), y0 = Math.max(2, r.top + r.height / 2 - h0 / 2);
      const d = document.createElement('div');
      d.className = 'tab-ring';
      Object.assign(d.style, { left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
      document.body.appendChild(d);
      d.animate?.([{ transform: `translate(${x0 - r.left}px, ${y0 - r.top}px) scale(${w0 / r.width}, ${h0 / r.height})`, opacity: 0.7, borderWidth: '1px' },
        { transform: 'none', opacity: 1, borderWidth: '2px' }], { duration: ms, easing: 'cubic-bezier(.2,.7,.3,1)', fill: 'forwards' });
      setTimeout(() => d.remove(), ms + 60);
      return true;
    },
    // a file's tab without leaving the one in front (to draw the eye to it before the code moves there)
    async openBackground(path) {
      const low = path.replace(/\\/g, '/').toLowerCase();
      const find = () => [...S.tabs.values()].find((x) => x.path.replace(/\\/g, '/').toLowerCase() === low);
      if (find()) return find().path;
      await call('open_tab', { path, record: false, background: true });
      for (let i = 0; i < 50 && !find(); i++) await new Promise((r) => setTimeout(r, 20));
      return find()?.path || null;
    },
    // the call on a line (its text; none: the whole line) blinks and stays lit until cleared
    // only where the user looks: the file in front, the line on screen (never scrolls); false when it is not
    blinkCall(id, path, line, text) {
      const t = tabOfPath(path);
      const ed = t?.editor;
      if (!ed || S.tabs.get(S.active) !== t || !ed.lineVisible(line)) return false;
      ed.clearHighlights(id);
      const lt = ed.lineText ? ed.lineText(line) : null;
      const at = text && lt != null ? lt.indexOf(text) : -1;
      if (at >= 0) ed.highlight(id, { line, col: at + 1, end_line: line, end_col: at + 1 + text.length }, '', 'call');
      else ed.highlight(id, { line }, '', 'callline');
      return true;
    },
    activePath: () => S.active,
    show: (step) => showStep(step || {}),
    // select text in a file's editor as a hand would (first character to last, ms): {line, col?, end_line?, end_col?, text?}
    selectText(path, range, ms = 350) {
      const t = tabOfPath(path);
      return t?.editor ? t.editor.selectAnimated(range, ms) : false;
    },
  },
  project: () => { const p = curProject(); return p ? { id: p.id, name: p.name, root: p.root } : null; },
  projects: () => (S.snap?.projects || []).map((p) => ({ id: p.id, name: p.name, root: p.root })),
});
// the language of a file by its extension (tabs whose text does not come from the core: a visualizer's diff)
const EXT_LANG = { java: 'java', kt: 'kotlin', kts: 'kotlin', groovy: 'groovy', gradle: 'groovy', js: 'javascript', mjs: 'javascript',
  jsx: 'javascript', ts: 'typescript', tsx: 'typescript', py: 'python', json: 'json', md: 'markdown', xml: 'xml', html: 'html',
  css: 'css', sql: 'sql', yaml: 'yaml', yml: 'yaml', sh: 'shell', rs: 'rust', go: 'go', c: 'cpp', h: 'cpp', cpp: 'cpp', hpp: 'cpp', tla: 'tlaplus' };
const langOfPath = (p) => EXT_LANG[String(p).split('.').pop().toLowerCase()] || 'text';
function chooseView() {
  picker({
    title: 'Windows', allowEmpty: true,
    source: (q) => dock.list().filter((v) => v.id !== 'results' || v.open).filter((v) => !q || `${v.title} ${v.owner}`.toLowerCase().includes(q.toLowerCase())),
    render: (v, q) => `<span class="nm">${hl(v.title, q)}</span><span class="ex">${esc(v.owner)} · ${esc(v.area)}${v.open ? ' · open' : ''}</span>`,
    accept: (v) => dock.show(v.id),
  });
}
async function pluginsDialog() {
  const rows = [...host.plugins.values()];
  picker({
    title: 'Plugins (window parts)', allowEmpty: true, footer: 'Enter: reload · Esc close',
    source: (q) => rows.filter((p) => !q || p.name.includes(q.toLowerCase())),
    render: (p, q) => `<span class="nm">${hl(p.name, q)}</span><span class="ex">${p.error ? `⛔ ${esc(p.error)}` : `${p.registered.commands.length} commands · ${p.registered.views.length} views`}${p.errors.length && !p.error ? ` · ⚠ ${esc(p.errors[p.errors.length - 1])}` : ''}</span>`,
    accept: (p) => call('tool_call', { name: 'plugin_check', args: { name: p.name } }).then((r) => status(`${p.name}: ${r.ui?.loaded === false ? r.ui.error : 'reloaded'}`)).catch(fail),
  });
}

// ------------------------------------------------------------------------------------------- projects
function renderProjects() {
  const ps = S.snap.projects;
  $('#projects').innerHTML = ps.map((p) => `<div class="proj ${p.id === S.project ? 'on' : ''}" data-id="${p.id}" title="${esc(p.root)}">${esc(p.name)}</div>`).join('')
    || '<span class="mut">No project: File → Open Folder (Ctrl+Shift+O)</span>';
  for (const el of document.querySelectorAll('.proj')) el.onclick = () => switchProject(el.dataset.id);
}
// the active project changes: its panels come back, the old one's are put away (Dock.switchProject), and what the
// switcher brings back (Ctrl+Tab 3 Find Usages, 9 history) is the project's own
function setProject(id, fire = true) {
  const old = S.project;
  if (old === id) return;
  S.perProject = S.perProject || new Map();
  if (old != null) S.perProject.set(old, { lastUsages: S.lastUsages, lastHistory: S.lastHistory });
  const mine = S.perProject.get(id) || {};
  S.lastUsages = mine.lastUsages || null; S.lastHistory = mine.lastHistory || null;
  S.project = id;
  dock.switchProject(id);
  if (fire) host.fire('project', host.d.project());
}
async function switchProject(id) {
  S.snap = await call('set_active_project', { pid: id });
  setProject(id, false);
  notes?.reload();
  host.fire('project', host.d.project());
  renderProjects();
  renderLeft();
  updateBranch();
  // every project has its own tabs: show the one it had
  if (S.snap.active_tab && S.tabs.has(S.snap.active_tab)) await showTab(S.snap.active_tab, null, true);
  else { S.active = null; for (const x of S.tabs.values()) x.pane.classList.remove('on'); renderTabs(); }
}
// the tab bar shows the tabs of the active project, and loose files (outside every project)
const slash = (x) => String(x || '').replace(/\\/g, '/').toLowerCase();
const visibleTab = (t) => !t.project || !S.project || t.project === S.project || !S.snap.projects.some((p) => p.id === t.project);
async function updateBranch() {
  if (!S.project) { $('#branch').textContent = ''; return; }
  const b = await call('git_branch', { pid: S.project }).catch(() => null);
  const wt = S.snap.projects.find((p) => p.id === S.project)?.worktree;
  $('#branch').innerHTML = b ? `⎇ ${esc(b)}${wt ? ` <span class="br-wt" title="${esc(wt)}">⧉ ${esc(base(wt))}</span>` : ''}` : '';
  if (b !== S.noteBranch) { S.noteBranch = b; notes?.reload(); }     // another branch: its notes
}
on['notes.changed'] = () => notes?.reload();
on.note_dictated = (d) => notes?.dictated(d);
// ------------------------------------------------------------------------------------------- branches
// One switcher for branches and worktrees (Ctrl+Shift+`, or a click on the branch in the top bar): git does not check
// out a branch that another worktree has, so such a branch shows that worktree in the same project.
// a branch of another worktree: the project shows that worktree (still the same project - its panels, its name); the
// open files move to the same files there (one the other tree does not have closes)
async function openWorktree(path) {
  await autosaveAll();
  const pid = S.project;
  const r = await call('switch_worktree', { pid, path });
  S.snap = { ...S.snap, ...r };
  const reopen = [];
  for (const [old, now] of Object.entries(r.moved || {})) {
    const t = S.tabs.get(old);
    if (!t) continue;
    const at = t.editor?.cursor?.();
    dropTab(old);
    if (now) reopen.push([now, at]);
  }
  for (const [now, at] of reopen) await openFile(now, at ? { line: at.line, col: at.col, center: true } : {}, false).catch(() => {});
  if (S.snap.active_tab && S.tabs.has(S.snap.active_tab)) await showTab(S.snap.active_tab, null, true);
  else { S.active = null; for (const x of S.tabs.values()) x.pane.classList.remove('on'); }
  S.trees.delete(pid);
  renderProjects(); renderLeft(); renderTabs(); updateBranch();
  const p = S.snap.projects.find((x) => x.id === pid);
  status(p?.worktree ? `Worktree ${p.worktree}` : `Main checkout ${p?.root || ''}`);
}
async function checkoutBranch(name, opts = {}) {
  const pid = S.project;
  let r = await call('git_checkout', { pid, branch: name, ...opts });
  if (!r.ok && r.worktree) {
    if (await confirmDialog(`${name} is checked out in another worktree:\n${r.worktree}\n\nOpen that worktree?`, 'Open worktree')) return openWorktree(r.worktree);
    return;
  }
  if (!r.ok && r.dirty) {
    // local changes stand in the way: a worktree of its own for the branch (nothing moves here), or a smart checkout
    const how = await choiceDialog(`Local changes would be overwritten by ${name}.`, [
      ['worktree', 'Open in a new worktree', 'nothing is stashed: this folder stays as it is'],
      ['stash', 'Smart checkout', 'stash the changes, switch here, put them back'],
    ]);
    if (!how) return;
    if (how === 'worktree') {
      const w = await call('git_worktree_new', { pid, branch: name });
      if (!w.ok) return toast(`New worktree for ${name}: ${w.error}`);
      status(`${name} in a new worktree: ${w.path}`);
      return openWorktree(w.path);
    }
    r = await call('git_checkout', { pid, branch: name, ...opts, stash: true });
  }
  if (!r.ok) return toast(`Checkout ${name}: ${r.error}`);
  status(`Switched to ${r.branch}`);
  if (r.stash_conflict) toast(`Switched to ${r.branch}; putting the local changes back conflicted - they are kept in git stash. ${r.stash_conflict}`);
  updateBranch();
  checkDisk().catch(() => {});
  if (S.leftMode === 'commit') renderCommit();
}
// thousands of branches: the newest SHOWN_BRANCHES of them, then "… N more" (a click shows them all); the filter
// always looks through all of them - the usual way to a branch is its name
const SHOWN_BRANCHES = 50;
// q: a name typed - every branch that matches it (the best first), not only the newest fifty
function shownBranches(rows, all, q = '') {
  if (q) return rows.length > 1000 ? [...rows.slice(0, 1000), { kind: 'more', stay: false, more: rows.length - 1000 }] : rows;
  if (all || rows.length <= SHOWN_BRANCHES) return rows;
  return [...rows.slice(0, SHOWN_BRANCHES), { kind: 'more', stay: true, more: rows.length - SHOWN_BRANCHES }];
}
// a name typed: the exact one, then the ones it starts, then the rest (a name's last part counts: origin/IGNITE-1)
function rankBranches(q, rows) {
  const p = q.toLowerCase(), last = (n) => n.toLowerCase().split('/').pop();
  const k = (r) => { const n = String(r.name).toLowerCase(); return n === p || last(n) === p ? 0 : n.startsWith(p) || last(n).startsWith(p) ? 1 : n.includes(p) ? 2 : 3; };
  return rows.map((r, i) => [k(r), i, r]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
}
// main and master always among the first: the local one, then a remote's (origin/main); the rest as they were
const mainRank = (n) => (/^(main|master)$/.test(n) ? 0 : /^[^/]+\/(main|master)$/.test(n) ? 1 : 2);
const mainFirst = (rows) => rows.map((r, i) => [mainRank(r.name), i, r]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
// a branch's row: the whole name, the worktree that holds it (its folder) and the agent session there, then the rest
function branchRowHtml(r, q, mark = '') {
  const wt = r.worktree ? `<span class="br-wt" title="${esc(r.worktree)}">⧉ worktree ${esc(base(r.worktree))}</span>` : '';
  const ses = r.session ? `<span class="br-ses" title="the agent session in that worktree">✦ ${esc(r.session)}</span>` : '';
  const where = r.kind === 'remote' ? 'remote' : (r.upstream ? `→ ${r.upstream}` : '');
  const ex = [where, r.time ? branchAgo(r.time) : '', r.subject || ''].filter(Boolean).map(esc).join(' · ');
  return `<span class="nm br-name br-${r.kind}${r.current ? ' br-cur' : ''}" title="${esc(r.name)}">${mark}${hl(r.name, q)}</span>${wt}${ses}<span class="ex">${ex}</span>`;
}
const branchAgo = (t) => { const d = Date.now() / 1000 - t; return d < 3600 ? `${Math.max(1, Math.floor(d / 60))}m` : d < 86400 ? `${Math.floor(d / 3600)}h` : `${Math.floor(d / 86400)}d`; };
const moreRow = (r) => `<span class="nm mut">… ${r.more} more branches</span><span class="ex">Enter or a click: show them all · or type a name</span>`;
// Ctrl+Q, D: this branch (or worktree) against another, as a pull request into it - the branch chosen in the same
// list as the branch switcher's; the diff in the history panel: the commits since they parted, the files, their count
async function diffWithBranch() {
  if (!S.project) return toast('No project');
  const pid = S.project;
  let data;
  try { data = await call('git_branches', { pid }); } catch (e) { return toast(String(e.message || e)); }
  const main = await call('git_default_branch', { pid }).catch(() => null);
  let all = false;
  picker({
    title: `Diff ${data.current || 'HEAD'} with…`, placeholder: 'the branch it would be merged into', allowEmpty: true, delay: 0,
    footer: 'Enter: the diff, as a pull request · Esc close',
    source: async (q) => {
      const has = (n) => !q || !!camelMatch(q, n) || n.toLowerCase().includes(q.toLowerCase());
      // main and master first (the local one, then origin's), the default branch if it is another name
      let rows = mainFirst([...data.local.filter((b) => b.name !== data.current).map((b) => ({ kind: 'local', ...b })),
        ...data.remote.map((b) => ({ kind: 'remote', ...b }))].filter((b) => has(b.name)));
      const dflt = main && mainRank(main.replace(/^origin\//, '')) === 2 ? main : null;
      if (dflt) rows.sort((a, b) => (b.name === dflt) - (a.name === dflt));
      if (q) rows = rankBranches(q, rows);
      return shownBranches(rows, all, q);
    },
    render: (r, q) => (r.kind === 'more' ? moreRow(r) : branchRowHtml(r, q, r.kind === 'remote' ? '☁ ' : '')),
    accept: (r) => { if (r.kind === 'more') all = true; else branchDiff(pid, r.name).catch(fail); },
  });
}
// the diff with a branch in the left panel, as the Commit view: the files as a tree, how many, a click selects, a
// double click or Enter opens the file's diff (the pull request's: merge-base..HEAD); the agent sees what is chosen
// (nsContext) and the diff opened in its tab. Also "Commits" opens the branch's commits in the history.
const BD = { pid: null, other: null, base: null, cur: null, files: [], rows: [], sel: 0, collapsed: new Set(), el: null };
async function branchDiff(pid, other) {
  const mb = await call('git_merge_base', { pid, a: other, b: 'HEAD' }).catch(() => null);
  if (!mb) return toast(`${other} and this branch have no common history`);
  const files = await call('git_commit_files', { pid, commit: 'HEAD', base: mb });
  const cur = await call('git_branch', { pid }).catch(() => null);
  Object.assign(BD, { pid, other, base: mb, cur: cur || 'HEAD', files, sel: 0, collapsed: new Set() });
  dock.show('git.diff');
  drawBranchDiff();
  BD.el?.querySelector('.bd-tree')?.focus();
}
function drawBranchDiff() {
  const el = BD.el; if (!el) return;
  if (!BD.other) { el.innerHTML = '<div class="empty mut" style="padding:10px">No diff yet: Ctrl+Q, D - choose a branch</div>'; return; }
  const had = el.contains(document.activeElement);       // redrawn: the keys stay in the tree (they went to nowhere)
  const top = el.querySelector('.bd-tree')?.scrollTop || 0;
  BD.rows = flatTree(compactTree(pathTree(BD.files)), BD.collapsed);
  BD.sel = Math.max(0, Math.min(BD.sel, BD.rows.length - 1));
  const by = (st) => BD.files.filter((f) => f.status === st).length;
  el.innerHTML = `<div class="bd-head"><div><b>${esc(BD.cur)}</b> → <b>${esc(BD.other)}</b></div>
      <div class="mut">${BD.files.length} file${BD.files.length === 1 ? '' : 's'} changed · <span class="st-added">${by('added')} added</span>, ${by('modified')} modified, <span class="st-deleted">${by('deleted')} deleted</span></div>
      <div class="mut" title="what a pull request into ${esc(BD.other)} would bring: the changes since they parted">as a pull request, from ${esc(BD.base.slice(0, 8))}
        · <a href="#" data-a="commits">commits</a> · <a href="#" data-a="other">another branch…</a> · <a href="#" data-a="reload">⟳</a></div></div>
    <div class="tree bd-tree" tabindex="0">${BD.rows.map((f, i) => `<div class="row ${f.dir ? '' : `st-${f.status}`} ${i === BD.sel ? 'cur sel' : ''}" data-i="${i}" style="padding-left:${4 + f.depth * 14}px">`
      + (f.dir ? `<span class="tw">${BD.collapsed.has(f.rel) ? '▸' : '▾'}</span><span class="nm">${esc(f.name)}</span>` : `${ficon(f.name)}<span class="nm">${esc(f.name)}</span>`) + '</div>').join('')
      || '<div class="empty mut" style="padding:10px">No changes: nothing to merge</div>'}</div>`;
  const tree = el.querySelector('.bd-tree');
  tree.scrollTop = top;
  if (had) tree.focus({ preventScroll: true });
  ensureVisible(el.querySelector('.row.sel'));
}
// the row of a file in a tree of folders that fold: its folders unfolded (collapsed: the folded ones' rel)
function unfoldTo(collapsed, rel) {
  for (const d of [...collapsed]) if (rel.startsWith(`${d}/`)) collapsed.delete(d);
}
function bdShow(rel) {
  unfoldTo(BD.collapsed, rel);
  BD.rows = flatTree(compactTree(pathTree(BD.files)), BD.collapsed);
  const i = BD.rows.findIndex((x) => !x.dir && x.rel === rel);
  if (i >= 0) { BD.sel = i; drawBranchDiff(); }
}
function bdOpen(i) {
  const f = BD.rows[i]; if (!f) return;
  BD.sel = i;
  if (f.dir) { BD.collapsed.has(f.rel) ? BD.collapsed.delete(f.rel) : BD.collapsed.add(f.rel); drawBranchDiff(); return; }
  drawBranchDiff();
  openDiff(f, 'HEAD', { list: BD.rows.filter((x) => !x.dir), pid: BD.pid, base: BD.base, onFile: bdShow }).catch(fail);
}
dock.register('git.diff', {
  title: 'Diff', area: 'left', description: 'the diff of this branch with another, as a pull request (Ctrl+Q, D)',
  create(el) {
    BD.el = el;
    el.classList.add('bd');
    el.nsContext = () => {                 // for the agent: the comparison and the file chosen
      const f = BD.rows[BD.sel];
      return { panel: 'Diff with a branch', comparison: `${BD.cur} → ${BD.other} as a pull request (${BD.base}..HEAD)`,
        files_changed: BD.files.length, ...(f && !f.dir ? { selected_file: f.rel, status: f.status } : {}) };
    };
    el.addEventListener('click', (e) => {
      const a = e.target.closest('[data-a]');
      if (a) {
        e.preventDefault();
        if (a.dataset.a === 'commits') gitHistory(null, { compare: BD.other }).catch(fail);
        else if (a.dataset.a === 'other') diffWithBranch();
        else branchDiff(BD.pid, BD.other).catch(fail);
        return;
      }
      const r = e.target.closest('.row'); if (!r) return;
      // the list is redrawn on a click: the click count says a double click
      if (e.detail >= 2 || BD.rows[+r.dataset.i]?.dir) bdOpen(+r.dataset.i);
      else {
        BD.sel = +r.dataset.i; drawBranchDiff();
        diffFollow(BD.rows[BD.sel], 'HEAD', { list: BD.rows.filter((x) => !x.dir), pid: BD.pid, base: BD.base, onFile: bdShow });
      }
    });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { BD.sel = Math.max(0, Math.min(BD.rows.length - 1, BD.sel + (e.key === 'ArrowDown' ? 1 : -1))); drawBranchDiff(); }
      else if (e.key === 'Enter') bdOpen(BD.sel);
      else return;
      e.preventDefault(); e.stopPropagation();
    });
    drawBranchDiff();
    return { focus: () => el.querySelector('.bd-tree')?.focus(), dispose: () => { BD.el = null; } };
  },
}, null);
async function branchSwitcher() {
  if (!S.project) return toast('No project');
  let data;
  try { data = await call('git_branches', { pid: S.project }); } catch (e) { return toast(String(e.message || e)); }
  const others = data.worktrees.filter((w) => !w.here);
  let all = false;
  picker({
    title: `Branches · ${data.current || ''}`, placeholder: 'filter, or a name for a new branch', allowEmpty: true, delay: 0,
    footer: 'Enter: check out (a branch of another worktree opens it) · Esc close',
    source: async (q) => {
      const has = (n) => !q || !!camelMatch(q, n) || n.toLowerCase().includes(q.toLowerCase());
      let rows = [];
      const exact = [...data.local, ...data.remote].some((b) => b.name === q);
      // the current first, then main and master (the local ones before origin's)
      const locals = mainFirst(data.local).sort((a, b) => (b.name === data.current) - (a.name === data.current));
      for (const b of locals) if (has(b.name)) rows.push({ kind: 'local', ...b, current: b.name === data.current });
      for (const w of others) if (!w.branch && has(w.path)) rows.push({ kind: 'wt', name: base(w.path), worktree: w.path });
      for (const b of mainFirst(data.remote)) if (has(b.name)) rows.push({ kind: 'remote', ...b });
      if (q) rows = rankBranches(q, rows);
      return [{ kind: 'new', name: q && !exact ? q : '' }, ...shownBranches(rows, all, q)];
    },
    render: (r, q) => {
      if (r.kind === 'more') return moreRow(r);
      if (r.kind === 'new') return `<span class="nm">+ ${r.name ? `New branch <b>${esc(r.name)}</b>` : 'New branch'}</span><span class="ex">from ${esc(data.current || 'HEAD')}</span>`;
      return branchRowHtml(r, q, r.current ? '✓ ' : r.kind === 'remote' ? '☁ ' : '');
    },
    accept: async (r) => {
      if (r.kind === 'more') { all = true; return; }
      try {
        if (r.kind === 'new') {
          const name = r.name || await prompt_('New branch', '', `from ${data.current || 'HEAD'}`);
          if (name) await checkoutBranch(name.trim(), { create: true });
        } else if (r.current) status(`Already on ${r.name}`);
        else if (r.worktree) await openWorktree(r.worktree);
        else await checkoutBranch(r.name);
      } catch (e) { fail(e); }
    },
  });
}
function curProject() { return S.snap.projects.find((p) => p.id === S.project); }

// ------------------------------------------------------------------------------------------- tabs and editors
function tabFor(path) { return S.tabs.get(path); }
function ensureTab(info) {
  let t = S.tabs.get(info.path);
  if (!t) {
    t = { path: info.path, name: info.name || base(info.path), language: info.language || 'text', kind: info.kind || 'file',
      project: info.project, pane: document.createElement('div'), editor: null, loaded: false, dirty: false };
    t.pane.className = 'pane';
    $('#editors').appendChild(t.pane);
    S.tabs.set(t.path, t);
    S.order.push(t.path);
  }
  return t;
}
// the git status of a tab's file (the tree's status of its project): the tab's name is colored as in the tree
function tabStatus(t) {
  if (t.kind !== 'file') return null;
  const norm = (x) => x.replace(/\\/g, '/').toLowerCase();
  const fp = norm(t.path);
  const p = (S.snap?.projects || []).find((x) => x.id === t.project) || (S.snap?.projects || []).find((x) => fp.startsWith(`${norm(x.root)}/`));
  if (!p) return null;
  const ts = treeState(p.id);
  if (!ts.status) {
    if (!ts.statusLoading) {
      ts.statusLoading = call('tree_status', { pid: p.id }).then((r) => { ts.status = r.status; renderTabs(); if (S.project === p.id && S.leftMode === 'project') drawTree(); })
        .catch(() => { ts.status = {}; }).finally(() => { ts.statusLoading = null; });   // not git: ask once
    }
    return null;
  }
  return ts.status[t.path.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1)] || null;
}
function renderTabs() {
  const strip = $('#tabs');
  if (!strip._wheel) {             // the mouse wheel scrolls the tab strip sideways: the tabs past its edges come into view
    strip._wheel = true;
    strip.addEventListener('wheel', (e) => {
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      strip.scrollLeft += e.deltaY; e.preventDefault();
    }, { passive: false });
  }
  $('#tabs').innerHTML = S.order.filter((p) => visibleTab(S.tabs.get(p))).map((p) => {
    const t = S.tabs.get(p);
    const st = tabStatus(t);
    return `<div class="tab ${p === S.active ? 'on' : ''} ${t.dirty ? 'dirty' : ''} ${st ? `st-${st}` : ''}" data-p="${esc(p)}" title="${esc(t.kind === 'diff' ? t.title : p)}">
      <span class="nm">${esc(t.name)}</span>${t.kind === 'diff' ? '<span class="badge">diff</span>' : ''}<span class="x">✕</span></div>`;
  }).join('');
  for (const el of document.querySelectorAll('.tab')) {
    el.onmousedown = (e) => { if (e.button === 1) { e.preventDefault(); closeTab(el.dataset.p); } };
    el.onclick = (e) => { if (e.target.classList.contains('x')) closeTab(el.dataset.p); else showTab(el.dataset.p); };
    el.oncontextmenu = (e) => { e.preventDefault(); tabMenu(el.dataset.p, e); };
  }
  $('#welcome').classList.toggle('hidden', !!S.active);
  const on = $('.tab.on');
  if (on) ensureVisible(on);
}

async function loadTab(t) {
  if (t.loaded || t.loading) return t.loading;
  t.loading = (async () => {
    loadLanguage(langOfPath(t.path));          // its grammar meanwhile: drawn with it at once, no lines resized under the user
    const f = await call('read_file', { path: t.path });
    const languageExt = f.text != null ? await Promise.race([loadLanguage(f.language), new Promise((r) => setTimeout(() => r(null), 300))]) : null;
    t.version = f.version; t.eol = f.eol || '\n'; t.language = f.language; t.readonly = f.readonly; t.project = f.project;
    if (f.big) {                  // gigabytes, or lines of megabytes: read in parts, read-only (bigview.js)
      t.pane.innerHTML = '';
      t.big = new BigView(t.pane, { path: t.path, call, on: bigOn });
      t.loaded = true; return;
    }
    if (f.binary || f.too_large) { t.pane.innerHTML = `<div class="msg">${f.binary ? 'Binary file' : `Too large (${f.too_large} bytes)`}</div>`; t.loaded = true; return; }
    t.editor = new Editor(t.pane, {
      doc: f.text, language: f.language, languageExt, readOnly: !!f.readonly, wrap: isMarkdown(t),     // Markdown: wrapped
      onChange: () => { t.md?.update(); t.edits = (t.edits || 0) + 1; if (!t.dirty) { t.dirty = true; renderTabs(); } t.sendBuffer(); t.autosave(); },
      onCursor: (c) => { if (S.active === t.path) { showPos(c); reportView(); } },
      onCtrlClick: (pos, t0) => codeJump('definition', pos, t0),
      linkAt: async (word, pos) => !!((await definitionAt(t, pos, word)).rows || []).some((r) => r.path || r.abs_path),
      complete: (p) => (S.svc?.state === 'connected' ? call('complete', { file: t.path, ...p }) : null),
      hover: async (p) => (S.svc?.state === 'connected' ? (await call('hover', { file: t.path, ...p })).markdown : ''),
      highlight: (p) => (S.svc?.state === 'connected' ? call('highlight', { file: t.path, ...p, text: t.dirty ? t.editor.text() : undefined }) : null),
      onGutterMenu: (line, e, on) => contextMenu([
        on ? { title: 'Close Annotations', run: () => t.editor.setBlame(null) }
           : { title: 'Annotate with Git Blame', run: () => blame(t) },
        { title: `Toggle Bookmark on line ${line}`, run: () => toggleBookmark(t, line) },
      ], { x: e.clientX, y: e.clientY }),
      onBlameClick: (row, e) => blameCommit(t, row, e),
      onMarkClick: (line, e) => notes?.onMarkClick(t.path, line, e),
    });
    t.pane.addEventListener('contextmenu', (e) => { if (e.target.closest('.cm-content')) notes?.textMenu(t, e); });
    // unsaved text goes to the language server, so errors follow the typing
    // autosave, as in IDEA: a file of an open project that exists on disk is saved a moment after the typing stops
    t.autosave = debounce(() => autosave(t), 1000);
    t.sendBuffer = debounce(() => { if (t.dirty && t.editor && S.svc?.state === 'connected') call('buffer', { path: t.path, text: t.editor.text() }).catch(() => {}); }, 400);
    refreshBase(t);
    applyBookmarks(t);
    notes?.apply(t);
    if (S.diags.has(t.path)) t.editor.setDiagnostics(S.diags.get(t.path));
    else if (S.svc?.state === 'connected') call('diagnostics', { file: t.path }).then((d) => { if (d?.length) t.editor.setDiagnostics(d); }).catch(() => {});
    t.loaded = true;
  })();
  await t.loading;
  t.loading = null;
}

// ---------------------------------------------------------------- Markdown preview (Ctrl+P): the text rendered beside
// the editor, the two scrolled together; a click on a link to a file of the project opens it
const isMarkdown = (t) => t && (t.language === 'markdown' || /\.(md|markdown|mdx)$/i.test(t.path));
const dirOf = (p) => p.replace(/[\\/][^\\/]*$/, '');
function resolveRel(from, href) {
  const parts = dirOf(from).replace(/\\/g, '/').split('/');
  for (const x of decodeURIComponent(href).split('/')) { if (x === '..') parts.pop(); else if (x && x !== '.') parts.push(x); }
  return parts.join('/');
}
async function togglePreview(t = S.tabs.get(S.active)) {
  if (!t || t.kind !== 'file') return;
  if (t.md) { t.md.close(); return; }
  if (!isMarkdown(t)) return toast('Preview: a Markdown file (.md)');
  await loadTab(t);
  if (!t.editor) return;
  const el = document.createElement('div');
  el.className = 'md-preview';
  el.tabIndex = 0;
  t.pane.classList.add('md-split');
  t.pane.appendChild(el);
  const draw = () => {
    el.innerHTML = `<div class="md-body">${renderMarkdown(t.editor.text())}</div>`;
    el.querySelectorAll('img[src]').forEach((i) => {
      const s = i.getAttribute('src');
      if (!/^(https?:|data:)/i.test(s)) i.src = `/api/image?token=${encodeURIComponent(token)}&path=${encodeURIComponent(resolveRel(t.path, s.split('#')[0]))}`;
    });
  };
  draw();
  const sync = syncScroll(t.editor, el);
  el.onclick = (e) => {
    const a = e.target.closest('a[href]'); if (!a) return;
    e.preventDefault();
    const h = a.getAttribute('href');
    if (h.startsWith('#')) {                                   // a heading of this file
      const id = h.slice(1).toLowerCase();
      const hd = [...el.querySelectorAll('h1,h2,h3,h4,h5,h6')].find((x) => x.textContent.trim().toLowerCase().replace(/[^\p{L}\p{N}\s-]/gu, '').replace(/\s+/g, '-') === id);
      if (hd) el.scrollTop += hd.getBoundingClientRect().top - el.getBoundingClientRect().top;
    } else if (/^[a-z]+:/i.test(h)) window.open(h, '_blank');
    else openFile(resolveRel(t.path, h.split('#')[0]));
  };
  const upd = debounce(() => { const y = el.scrollTop; draw(); el.scrollTop = y; sync.changed(); }, 150);
  t.md = {
    el, update: upd,
    close() { sync.stop(); el.remove(); t.pane.classList.remove('md-split'); t.md = null; t.editor?.focus(); },
  };
  requestAnimationFrame(() => sync.follow());
}

async function showTab(path, reveal, quiet) {
  const t = S.tabs.get(path);
  if (!t) return;
  const prev = S.tabs.get(S.active);
  if (prev && prev !== t && prev.editor) prev.scrollTop = prev.editor.scroll();
  if (prev && prev !== t && prev.dirty) autosave(prev);
  S.active = path;
  S.mru = [path, ...(S.mru || []).filter((x) => x !== path)];   // the tabs as they were last shown: Ctrl+Tab, Ctrl+E
  screens.hide();                     // a file is opened: back from a screen to the editors
  host.fire('tab', { path });
  for (const x of S.tabs.values()) x.pane.classList.toggle('on', x === t);
  renderTabs();
  if (t.kind === 'file') {
    await loadTab(t);
    if (reveal && reveal.line && t.big) t.big.reveal(reveal);
    if (reveal && reveal.line && t.editor) t.editor.reveal(reveal);
    else if (t.scrollTop != null && t.editor) t.editor.setScroll(t.scrollTop);
    t.editor?.focus(); t.big?.focus();
    $('#st-lang').textContent = t.language;
    if (t.editor) showPos(t.editor.cursor());
    if (!reveal && !quiet) call('activate_tab', { path }).catch(() => {});
    if (t.project && t.project !== S.project && S.snap.projects.some((p) => p.id === t.project)) {
      setProject(t.project); renderProjects(); renderLeft(); updateBranch(); renderTabs();
    }
  } else if (t.diff) {
    t.diff.focus();
  }
  showDiagCount(S.diags.get(path));
  reportView();
}

async function openFile(path, reveal = {}, record = true) {
  // the core records the jump in the navigation history and remembers the tab; the tab.open event shows it
  const r = await call('open_tab', { path, line: reveal.line || null, col: reveal.col || null, end_line: reveal.end_line || null,
    end_col: reveal.end_col || null, select: !!reveal.select, record });
  return r;
}
on['tab.open'] = async (ev) => {
  const j = S.jumpPerf; S.jumpPerf = null;
  if (j) { j.to = performance.now(); j.ts = j.to; }
  S.snap = { ...S.snap, ...ev };
  const info = ev.tabs.find((x) => x.path === ev.path) || { path: ev.path };
  ensureTab(info);
  if (ev.background) { renderTabs(); return; }          // a tab of its own; the one in front stays
  await showTab(ev.path, ev.line ? { line: ev.line, col: ev.col, end_line: ev.end_line, end_col: ev.end_col, select: ev.select } : null);
  // a list that showed a place without leaving (a click in Find Usages): the focus goes back to it
  const keep = S.keepFocus; S.keepFocus = null;
  if (keep && performance.now() - keep.t < 3000 && keep.el.isConnected) keep.el.focus();
  if (j) perfDone(j);
};
on['tab.closed'] = (ev) => dropTab(ev.path);
// events of big files go to every open big view
const bigSubs = new Map();
function bigOn(event, fn) {
  if (!bigSubs.has(event)) { bigSubs.set(event, new Set()); on[event] = (d) => { for (const f of bigSubs.get(event)) f(d); }; }
  bigSubs.get(event).add(fn);
  return () => bigSubs.get(event).delete(fn);
}

function dropTab(path) {
  const t = S.tabs.get(path);
  if (!t) return;
  t.editor?.destroy(); t.diff?.destroy(); t.big?.destroy(); t.pane.remove();
  S.tabs.delete(path);
  S.order = S.order.filter((p) => p !== path);
}
async function closeTab(path) {
  path = path || S.active;
  const t = S.tabs.get(path);
  if (!t) return;
  if (t.dirty && autosaves(t)) await autosave(t);
  if (t.dirty && !(await confirmDialog(`${t.name} has unsaved changes. Close without saving?`, 'Close', 'Cancel'))) return;
  if (t.kind === 'file') await call('close_tab', { path });
  const i = S.order.indexOf(path);
  dropTab(path);
  if (S.active === path) {
    S.active = null;
    const order = S.order.filter((p) => visibleTab(S.tabs.get(p)));
    const next = order[Math.min(Math.max(0, i - 1), order.length - 1)];
    if (next) showTab(next); else renderTabs();
  } else renderTabs();
}

async function saveTab(t = S.tabs.get(S.active), force = false) {
  if (!t) return;
  if (t.kind === 'diff' && t.diffPath) {
    const ft = S.tabs.get(t.diffPath);
    const text = t.diff.rightText();
    const r = await call('save_file', { path: t.diffPath, text, base_version: ft?.version || null, force: true });
    if (ft && ft.editor) { ft.editor.setText(text); ft.version = r.version; ft.dirty = false; }
    t.dirty = false; renderTabs(); status('Saved'); return;
  }
  if (!t.editor || !t.dirty) return;
  const r = await call('save_file', { path: t.path, text: t.editor.text(), base_version: t.version, eol: t.eol, force });
  if (r.conflict) {
    const ok = await confirmDialog(`${t.name} was changed on disk by another program. Overwrite it?`, 'Overwrite', 'Keep editing');
    if (ok) return saveTab(t, true);
    return;
  }
  t.version = r.version; t.dirty = false; t.conflict = false;
  renderTabs();
  status(`Saved ${t.name}`);
  host.fire('save', { path: t.path });
}
async function saveAll() { for (const t of S.tabs.values()) if (t.dirty) await saveTab(t); }

// Autosave: no "save or not?" for files of an open project (a folder) that exist on disk. Other files (outside
// every project, not yet on disk) keep the explicit Ctrl+S. A file changed on disk by another program is not
// overwritten silently: its autosave stops and Ctrl+S asks.
function autosaves(t) { return !!t && t.kind === 'file' && !!t.project && t.version != null && !t.readonly && !t.conflict; }
async function autosave(t) {
  if (!autosaves(t) || !t.dirty || !t.editor) return;
  if (t.saving) { t.autosave(); return; }
  t.saving = true;
  try {
    const r = await call('save_file', { path: t.path, text: t.editor.text(), base_version: t.version, eol: t.eol, force: false });
    if (r.conflict) { t.conflict = true; status(`${t.name} was changed by another program: not saved automatically (Ctrl+S to choose)`, true); return; }
    t.version = r.version; t.dirty = false; renderTabs();
  } catch (e) { status(`${t.name}: autosave failed: ${e.message || e}`, true); } finally { t.saving = false; }
}
async function autosaveAll() { await Promise.all([...S.tabs.values()].filter((t) => t.dirty && autosaves(t)).map(autosave)); }

// files changed by other programs: reload clean tabs when the window gets the focus back
async function checkDisk() {
  for (const t of S.tabs.values()) if (t.kind === 'diff') refreshDiff(t);
  const loaded = [...S.tabs.values()].filter((t) => t.kind === 'file' && t.loaded && t.editor);
  if (!loaded.length) return;
  const st = await call('stat', { paths: loaded.map((t) => t.path) });
  for (const t of loaded) {
    if (st[t.path] && st[t.path] !== t.version) {
      if (t.dirty) { status(`${t.name} changed on disk; saving will ask before overwriting`, true); continue; }
      const f = await call('read_file', { path: t.path });
      t.editor.setText(f.text); t.version = f.version; t.dirty = false;
    }
  }
  renderTabs();
}

function showPos(c) {
  $('#st-pos').textContent = c ? `${c.line}:${c.col}${c.selection ? ` (${c.selection.text.length} chars)` : ''}` : '';
}
const reportView = debounce(() => {
  const t = S.tabs.get(S.active);
  if (!t || !t.editor) return;
  const c = t.editor.cursor();
  call('view_state', { file: t.path, language: t.language, line: c.line, col: c.col, selection: c.selection || null,
    visible: t.editor.visibleLines(), dirty: t.dirty, open_files: S.order.filter((p) => S.tabs.get(p).kind === 'file') }).catch(() => {});
  host.fire('cursor', { path: t.path, line: c.line, col: c.col, selection: c.selection || null });
}, 300);

// ------------------------------------------------------------------------------------------- left panel: project tree / commit
function treeState(pid) {
  if (!S.trees.has(pid)) {
    let saved = {};
    const root = (S.snap?.projects || []).find((x) => x.id === pid)?.root || curProject()?.root;
    try { saved = JSON.parse(localStorage.getItem(`nspace-tree:${root}`) || '{}'); } catch (e) { /* */ }
    const expanded = new Set(saved.expanded || []);
    if (!saved.root) expanded.add('');          // the root row (the project) is open unless the user closed it
    S.trees.set(pid, { children: new Map(), expanded, sel: saved.sel ?? null, status: null });
  }
  return S.trees.get(pid);
}
const saveTree = debounce((pid) => {
  const ts = S.trees.get(pid), p = S.snap.projects.find((x) => x.id === pid);
  if (ts && p) try { localStorage.setItem(`nspace-tree:${p.root}`, JSON.stringify({ expanded: [...ts.expanded], sel: ts.sel, root: 1 })); } catch (e) { /* */ }
}, 500);

async function children(pid, rel) {
  const ts = treeState(pid);
  if (!ts.children.has(rel)) ts.children.set(rel, await call('list_dir', { pid, rel }));
  return ts.children.get(rel);
}

// the tree: the project itself is its root row (rel ''), so it can be selected (its git history: Ctrl+Alt+H)
function visibleRows(pid) {
  const ts = treeState(pid), out = [];
  const p = (S.snap?.projects || []).find((x) => x.id === pid);
  out.push({ name: p?.name || 'project', rel: '', dir: true, root: true, depth: 0, path: p?.root });
  const walk = (rel, depth) => {
    for (const r of ts.children.get(rel) || []) {
      out.push({ ...r, depth, status: r.status || statusOf(ts, r) });
      if (r.dir && ts.expanded.has(r.rel)) walk(r.rel, depth + 1);
    }
  };
  if (ts.expanded.has('')) walk('', 1);
  return out;
}
function statusOf(ts, r) {
  if (!ts.status) return null;
  if (!r.dir) return ts.status[r.rel] || null;
  const pre = r.rel + '/';
  for (const k in ts.status) if (k.startsWith(pre)) return ts.status[k];
  return null;
}

async function renderLeft() {
  document.querySelectorAll('#left .tb').forEach((b) => b.classList.toggle('on', b.dataset.mode === S.leftMode));
  const viewMode = S.leftMode.startsWith('view:');
  $('#left-body').classList.toggle('hidden', viewMode);
  $('#left-views').classList.toggle('hidden', !viewMode);
  if (viewMode) {
    const id = S.leftMode.slice(5);
    const box = $('#left-views');
    for (const c of box.children) c.classList.toggle('hidden', c.dataset.view !== id);
    $('#left-title').textContent = dock.views.get(id)?.title || '';
    return;
  }
  $('#left-title').textContent = curProject()?.name || 'Project';
  if (!S.project) { $('#left-body').innerHTML = ''; return; }
  $('#left-body').classList.toggle('commit', S.leftMode === 'commit');
  if (S.leftMode === 'commit') return renderCommit();
  const pid = S.project, ts = treeState(pid);
  await children(pid, '');
  for (const rel of [...ts.expanded]) { try { await children(pid, rel); } catch (e) { ts.expanded.delete(rel); } }
  drawTree();
  if (!ts.status) call('tree_status', { pid }).then((r) => { ts.status = r.status; if (S.project === pid && S.leftMode === 'project') drawTree(); }).catch(() => {});
}
function drawTree() {
  const pid = S.project, ts = treeState(pid);
  const rows = visibleRows(pid);
  S.treeRows = rows;
  $('#left-body').innerHTML = `<div class="tree">${rows.map((r, i) => `
    <div class="row ${r.rel === ts.sel ? 'sel' : ''} ${r.status ? 'st-' + r.status : ''}" data-i="${i}" style="padding-left:${4 + r.depth * 14}px">
      <span class="tw">${r.dir ? (ts.expanded.has(r.rel) ? '⌄' : '›') : ''}</span>${ficon(r.name, r.dir)}<span class="nm${r.root ? ' root' : ''}">${esc(r.name)}</span>${r.root ? `<span class="ex">${esc(r.path || '')}</span>` : ''}</div>`).join('')}</div>`;
  for (const el of document.querySelectorAll('#left-body .row')) {
    el.onclick = (e) => {
      const i = +el.dataset.i, r = S.treeRows[i];
      treeSelect(i);
      if (r?.dir && e.target.closest('.tw')) treeToggle(r);     // the arrow left of a folder opens / closes it
    };
    el.ondblclick = () => treeActivate(+el.dataset.i);
  }
  ensureVisible($('#left-body .row.sel'));
}
function treeSelect(i) {
  const r = S.treeRows[i];
  if (!r) return;
  treeState(S.project).sel = r.rel;
  saveTree(S.project);
  document.querySelectorAll('#left-body .row').forEach((el) => el.classList.toggle('sel', +el.dataset.i === i));
  ensureVisible($('#left-body .row.sel'));
}
async function treeToggle(r, open) {
  const ts = treeState(S.project);
  const want = open ?? !ts.expanded.has(r.rel);
  if (want) { await children(S.project, r.rel); ts.expanded.add(r.rel); } else ts.expanded.delete(r.rel);
  saveTree(S.project);
  drawTree();
}
async function treeActivate(i) {
  const r = S.treeRows[i];
  if (!r) return;
  if (r.dir) return treeToggle(r);
  await openFile(`${curProject().root}/${r.rel}`.replace(/[\\/]+/g, '/'));
}
$('#left-body').addEventListener('keydown', async (e) => {
  if (S.leftMode === 'commit') return commitKeys(e);
  const rows = S.treeRows || [], ts = treeState(S.project);
  let i = rows.findIndex((r) => r.rel === ts.sel);
  const r = rows[i];
  if (e.key === 'ArrowDown') { treeSelect(Math.min(rows.length - 1, i + 1)); }
  else if (e.key === 'ArrowUp') { treeSelect(Math.max(0, i - 1)); }
  // Home / End (with Ctrl too, as in an editor): the first / last row; Page Up / Down: a page of rows
  else if (e.key === 'Home' && rows.length) { treeSelect(0); }
  else if (e.key === 'End' && rows.length) { treeSelect(rows.length - 1); }
  else if ((e.key === 'PageDown' || e.key === 'PageUp') && rows.length) {
    const page = Math.max(1, Math.floor($('#left-body').clientHeight / ($('#left-body .row')?.offsetHeight || 22)) - 1);
    treeSelect(e.key === 'PageDown' ? Math.min(rows.length - 1, Math.max(0, i) + page) : Math.max(0, i - page));
  }
  else if (e.key === 'ArrowRight' && r) {
    if (r.dir && !ts.expanded.has(r.rel)) await treeToggle(r, true); else if (r.dir) treeSelect(i + 1);
  } else if (e.key === 'ArrowLeft' && r) {
    if (r.dir && ts.expanded.has(r.rel)) await treeToggle(r, false);
    else { const parent = r.rel.split('/').slice(0, -1).join('/'); const pi = rows.findIndex((x) => x.rel === parent); if (pi >= 0) treeSelect(pi); }
  } else if (e.key === 'Enter') { await treeActivate(i); }
  else if (e.key === 'Tab') { e.preventDefault(); S.tabs.get(S.active)?.editor?.focus(); return; }
  else return;
  e.preventDefault();
});
on['tree.changed'] = (ev) => {
  const ts = S.trees.get(ev.project);
  if (!ts) return;
  ts.status = null; ts.children = new Map();
  if (ev.project === S.project) renderLeft();
  renderTabs();
  for (const t of S.tabs.values()) if (t.kind === 'file' && t.editor && t.project === ev.project) refreshBase(t);
  for (const t of S.tabs.values()) if (t.kind === 'diff' && t.diffPid === ev.project) refreshDiff(t);
};

// a tab's menu: its file in the project tree, its path or name to the clipboard, its folder in the system's file
// manager (the file selected), closing tabs
function tabMenu(key, e) {
  const t = S.tabs.get(key);
  if (!t) return;
  const file = t.kind === 'file' ? t.path : t.diffPath || null;
  const copy = (text, what) => navigator.clipboard.writeText(text).then(() => status(`Copied ${what}: ${text}`), fail);
  const p = curProject();
  const rel = file && p && file.replace(/\\/g, '/').toLowerCase().startsWith(p.root.replace(/\\/g, '/').toLowerCase() + '/')
    ? file.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1) : null;
  const others = S.order.filter((k) => k !== key && visibleTab(S.tabs.get(k)));
  contextMenu([
    ...(file ? [
      { title: 'Select in Project View', keys: 'Alt+F1', run: async () => { await showTab(key); revealInTree(file); } },
      '-',
      { title: 'Copy Path', run: () => copy(file, 'the path') },
      ...(rel ? [{ title: 'Copy Path From Project Root', run: () => copy(rel, 'the path') }] : []),
      { title: 'Copy File Name', run: () => copy(base(file), 'the name') },
      '-',
      { title: 'Show in Explorer', run: () => call('show_in_folder', { path: file }).catch(fail) },
      '-',
    ] : []),
    { title: 'Close', run: () => closeTab(key) },
    ...(others.length ? [{ title: 'Close Other Tabs', run: async () => { for (const k of others) await closeTab(k); } }] : []),
  ], { x: e.clientX, y: e.clientY });
}

// One step of an agent's walk through the code (editor_show; again from the button of that step in the chat): the
// file opens (in the same file the view slides, 350 ms), the place is lit with the step's note, the text is selected
// as a hand would (first character to last, 350 ms), and in the visualization the parts named are ringed.
async function showStep(a) {
  if (a.clear) for (const x of S.tabs.values()) x.editor?.clearHighlights(a.clear);   // the previous step may be in another file
  host.fire('viz.point', a.viz || { ids: [] });                 // each step points at its own parts (none: no rings)
  if (!a.file && !a.line) return { viz: a.viz || null };
  let t = a.file ? null : S.tabs.get(S.active);
  if (a.file) {
    const r = await host.d.editor.open(a.file, { line: a.line || 1, smooth: 350 });
    t = tabOfPath(r.path);
  }
  await (t && loadTab(t));
  const ed = t?.editor;
  if (!ed) return { error: `could not open ${a.file || 'the editor'}` };
  const range = { line: a.line || 1, col: a.col, end_line: a.end_line, end_col: a.end_col };
  // the whole place in the middle of the view, once the editor is laid out (a file just opened is not yet)
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  ed.showRange(range, 350);
  if (a.highlight) {
    const id = a.id || `agent-${Date.now()}`;
    ed.highlight(id, range, a.message || '', a.kind || 'focus');
    if (a.duration_s) setTimeout(() => ed.clearHighlights(id), a.duration_s * 1000);
  }
  if (a.select || a.text) ed.selectAnimated({ ...range, text: a.text }, a.select_ms || 350);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));   // painted
  return { file: t.path, line: a.line, end_line: a.end_line || a.line, ...(a.viz ? { viz: a.viz } : {}) };
}

// the tab of a file, however its path is spelled (slashes, letter case)
function tabOfPath(path) {
  const low = String(path).replace(/\\/g, '/').toLowerCase();
  return [...S.tabs.values()].find((x) => x.path.replace(/\\/g, '/').toLowerCase() === low);
}
// a tab's element: by its key (a diff tab: xdiff:<key>) or its file's path, any letter case
function tabEl(key) {
  const k = S.tabs.has(`xdiff:${key}`) ? `xdiff:${key}` : key;
  const low = String(k).replace(/\\/g, '/').toLowerCase();
  return [...document.querySelectorAll('#tabs .tab')].find((x) => x.dataset.p === k || x.dataset.p.replace(/\\/g, '/').toLowerCase() === low);
}

async function revealInTree(path) {
  const t = path ? { path } : S.tabs.get(S.active), p = curProject();
  if (!t || !p) return;
  const rel = t.path.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1);
  if (!rel || rel.startsWith('..')) return;
  setLeftMode('project');
  if (dock.isCollapsed('left')) dock.collapse('left', false);
  const ts = treeState(S.project), parts = rel.split('/');
  ts.expanded.add('');
  for (let k = 1; k < parts.length; k++) { const d = parts.slice(0, k).join('/'); await children(S.project, d); ts.expanded.add(d); }
  ts.sel = rel;
  await renderLeft();
  $('#left-body').focus();
}

// commit mode: changed files with their folders, expanded; stage / unstage; message; commit
// changed files as a tree of folders (the Commit panel, a commit in the history). Folders with one folder inside are
// shown as one row (modules/table/src/main/java/...), as IDEA's "compact middle packages".
function pathTree(files) {
  const root = { children: new Map() };
  for (const f of files) {
    const parts = f.rel.split('/');
    let node = root;
    for (let i = 0; i < parts.length - 1; i++) {
      let c = node.children.get(parts[i]);
      if (!c) { c = { name: parts[i], rel: parts.slice(0, i + 1).join('/'), dir: true, status: f.status, children: new Map() }; node.children.set(parts[i], c); }
      node = c;
    }
    node.children.set(parts[parts.length - 1], { ...f, name: parts[parts.length - 1], dir: false });
  }
  const arr = (n) => [...n.children.values()].sort((a, b) => (b.dir - a.dir) || a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }))
    .map((c) => (c.dir ? { ...c, children: arr(c) } : c));
  return arr(root);
}
function compactTree(nodes) {
  return nodes.map((n) => {
    if (!n.dir) return n;
    let c = n, name = n.name;
    while (c.children?.length === 1 && c.children[0].dir) { c = c.children[0]; name += `/${c.name}`; }
    return { ...c, name, children: compactTree(c.children || []) };
  });
}
function flatTree(nodes, collapsed = new Set(), d = 0, out = []) {
  for (const n of nodes) { out.push({ ...n, depth: d }); if (n.dir && !collapsed.has(n.rel)) flatTree(n.children || [], collapsed, d + 1, out); }
  return out;
}

async function renderCommit() {
  const pid = S.project;
  const seq = (renderCommit.seq = (renderCommit.seq || 0) + 1);
  if (S.commitPid !== pid) {                      // another project: never leave the last one's changes on screen
    S.commitPid = pid; S.commitSel = 0; S.commitRows = []; S.commitPick = new Set();
    $('#left-body').innerHTML = '<div class="empty mut" style="padding:10px">git status…</div>';
  }
  let r;
  try { r = await call('commit_tree', { pid }); } catch (e) {
    if (seq === renderCommit.seq && S.project === pid && S.leftMode === 'commit')
      $('#left-body').innerHTML = `<div class="empty mut" style="padding:10px;white-space:pre-wrap">${esc(String(e.message || e))}</div>`;
    return;
  }
  // a later call (or another project) has the panel now
  if (seq !== renderCommit.seq || S.project !== pid || S.leftMode !== 'commit') return;
  S.commit = r;
  const staged = new Set(r.staged);
  const rows = [];
  rows.push(...flatTree(compactTree(r.tree)));
  S.commitRows = rows;
  const sel = Math.min(S.commitSel ?? 0, Math.max(0, rows.length - 1));
  S.commitSel = sel;
  // the selection: rows by their path, so a refresh keeps it (Ctrl+click adds one, Shift+click a range)
  const keep = new Set(rows.map((n) => n.rel));
  S.commitPick = new Set([...(S.commitPick || [])].filter((r) => keep.has(r)));
  const msg = $('#commit-msg')?.value || '';           // a refresh keeps what is typed
  $('#left-body').innerHTML = `<div class="tree">${rows.map((n, i) => `
    <div class="row ${S.commitPick.has(n.rel) ? 'sel' : ''} ${i === sel ? 'cur' : ''} ${n.dir ? '' : `st-${n.status}`}" data-i="${i}" style="padding-left:${4 + n.depth * 14}px">
      ${n.dir ? '<span class="tw">▾</span>' : `<input type="checkbox" class="chk" ${staged.has(n.rel) ? 'checked' : ''} data-rel="${esc(n.rel)}">`}
      <span class="nm">${esc(n.name)}</span></div>`).join('') || '<div class="empty mut" style="padding:10px">No changes</div>'}</div>
    <div class="commit-box"><textarea id="commit-msg" placeholder="Commit message (Ctrl+Enter)"></textarea>
    <div class="mut" id="commit-info" data-counts="${r.count} changed, ${r.staged.length} staged">${r.count} changed, ${r.staged.length} staged</div>
    <div class="commit-bar"><button class="btn" id="commit-rollback" title="Rollback the selected files to HEAD (Ctrl+Alt+Z)">Rollback selected</button><span class="grow"></span><button class="btn pri" id="commit-go">Commit</button></div></div>`;
  $('#commit-msg').value = msg;
  for (const el of document.querySelectorAll('#left-body .row')) {
    el.onclick = (e) => {
      if (e.target.tagName === 'INPUT') return;
      const how = e.ctrlKey || e.metaKey ? 'toggle' : e.shiftKey ? 'range' : 'one';
      commitPick(+el.dataset.i, how);
      if (how === 'one' && e.detail < 2) diffFollow(rows[+el.dataset.i], null, { list: rows.filter((x) => !x.dir) });
    };
    el.ondblclick = () => openDiff(rows[+el.dataset.i], null, { list: rows.filter((x) => !x.dir) });
  }
  for (const c of document.querySelectorAll('#left-body .chk')) c.onchange = () => stage([c.dataset.rel], c.checked);
  $('#commit-go').onclick = doCommit;
  $('#commit-rollback').onclick = () => commitButton();
  renderCommitSel();
  $('#commit-msg').onkeydown = (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doCommit(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); $('#left-body').focus(); }
  };
}
function renderCommitSel() {
  const rows = S.commitRows || [];
  document.querySelectorAll('#left-body .row').forEach((el) => {
    const i = +el.dataset.i;
    el.classList.toggle('sel', S.commitPick?.has(rows[i]?.rel));
    el.classList.toggle('cur', i === S.commitSel);
  });
  const n = pickedFiles().length, b = $('#commit-rollback'), info = $('#commit-info');
  const add = adding();
  if (b) {
    b.classList.toggle('none', !n);
    b.textContent = add ? 'Add selected' : 'Rollback selected';
    b.title = add ? 'Add the selected new files to git' : 'Rollback the selected files to HEAD (Ctrl+Alt+Z)';
  }
  if (info) info.textContent = info.dataset.counts + (n ? `, ${n} selected` : '');
}
// one: only this row; toggle: Ctrl+click; range: Shift+click / Shift+arrows, from the anchor
function commitPick(i, how) {
  const rows = S.commitRows || [];
  if (!rows[i]) return;
  if (how === 'toggle') {
    const r = rows[i].rel;
    S.commitPick.has(r) ? S.commitPick.delete(r) : S.commitPick.add(r);
    S.commitAnchor = i;
  } else if (how === 'range') {
    const a = S.commitAnchor ?? S.commitSel ?? i;
    S.commitPick = new Set(rows.slice(Math.min(a, i), Math.max(a, i) + 1).map((x) => x.rel));
  } else { S.commitPick = new Set([rows[i].rel]); S.commitAnchor = i; }
  S.commitSel = i;
  renderCommitSel();
}
// only new files (red: not in git) selected: the button adds them; anything changed or staged among them: Rollback
function adding() {
  const files = pickedFiles(), st = Object.fromEntries((S.commitRows || []).filter((x) => !x.dir).map((x) => [x.rel, x.status]));
  return files.length > 0 && files.every((r) => st[r] === 'untracked');
}
async function commitButton() {
  if (!adding()) return rollbackPicked();
  const files = pickedFiles();
  try { await call('git_stage', { pid: S.project, rels: files, stage: true }); status(`Added ${files.length} file${files.length > 1 ? 's' : ''} to git`); renderCommit(); } catch (e) { fail(e); }
}
// the selected files: a selected folder means its changed files
function pickedFiles() {
  const rows = S.commitRows || [], out = new Set();
  for (const r of S.commitPick || []) {
    const n = rows.find((x) => x.rel === r);
    if (!n) continue;
    if (!n.dir) out.add(n.rel);
    else rows.filter((x) => !x.dir && x.rel.startsWith(`${n.rel}/`)).forEach((x) => out.add(x.rel));
  }
  return [...out].sort();
}
// Rollback selected: a window lists the files (new ones apart: only unversioned, or deleted when ticked), then git
async function rollbackPicked() {
  const files = pickedFiles();
  if (!files.length) return toast('Select files to roll back');
  const st = Object.fromEntries((S.commitRows || []).filter((x) => !x.dir).map((x) => [x.rel, x.status]));
  const isNew = (r) => st[r] === 'added' || st[r] === 'untracked';
  const nNew = files.filter(isNew).length;
  const ok = await new Promise((res) => {
    const el = document.createElement('div');
    el.className = 'popup';
    el.innerHTML = `<div class="dialog rollback"><div><b>Rollback ${files.length} file${files.length > 1 ? 's' : ''}?</b>
      <span class="mut">Their changes are lost: they go back to HEAD.</span></div>
      <div class="rb-list">${files.map((r) => `<div class="st-${esc(st[r] || '')}">${esc(r)}${isNew(r) ? ' <span class="mut">(new)</span>' : ''}</div>`).join('')}</div>
      ${nNew ? `<label><input type="checkbox" id="rb-del"> Delete the new files (${nNew}); else they only leave git</label>` : ''}
      <div class="btns"><button class="btn">Cancel</button><button class="btn pri">Rollback</button></div></div>`;
    let done = false;
    overlay(el, () => { if (!done) res(null); });
    const [no, yes] = el.querySelectorAll('.btns button');
    no.onclick = () => { done = true; closePopup(); res(null); };
    yes.onclick = () => { const del = !!el.querySelector('#rb-del')?.checked; done = true; closePopup(); res({ del }); };
    yes.focus();
    el.onkeydown = (e) => { if (e.key === 'Escape') { done = true; closePopup(); res(null); } };
  });
  if (!ok) return;
  try {
    const r = await call('git_rollback', { pid: S.project, rels: files, delete_new: ok.del });
    for (const p of [...r.restored, ...r.deleted]) {          // the open editors show the files as they are now
      const t = S.tabs.get(p);
      if (!t?.editor) continue;
      if (r.deleted.includes(p)) { closeTab(p); continue; }
      const f = await call('read_file', { path: p });
      t.editor.setText(f.text); t.version = f.version; t.dirty = false;
    }
    S.commitPick = new Set();
    status(`Rolled back ${files.length} file${files.length > 1 ? 's' : ''}`);
    renderTabs(); renderCommit();
  } catch (e) { fail(e); }
}
async function stage(rels, on_) { await call('git_stage', { pid: S.project, rels, stage: on_ }); renderCommit(); }
async function doCommit() {
  const msg = $('#commit-msg').value;
  if (!msg.trim()) return toast('Write a commit message');
  try { await call('git_commit', { pid: S.project, message: msg }); status('Committed'); renderCommit(); updateBranch(); } catch (e) { fail(e); }
}
function commitKeys(e) {
  const rows = S.commitRows || [];
  if (e.target.tagName === 'TEXTAREA') return;
  let i = S.commitSel ?? 0;
  if (e.key === 'z' && e.ctrlKey && e.altKey || e.code === 'KeyZ' && e.ctrlKey && e.altKey) { e.preventDefault(); rollbackPicked(); return; }
  if (e.code === 'KeyA' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); S.commitPick = new Set(rows.map((x) => x.rel)); renderCommitSel(); return; }
  if (e.key === 'ArrowDown') i = Math.min(rows.length - 1, i + 1);
  else if (e.key === 'ArrowUp') i = Math.max(0, i - 1);
  else if (e.key === 'Home') i = 0;
  else if (e.key === 'End') i = Math.max(0, rows.length - 1);
  else if (e.key === 'Enter' && rows[i]) { openDiff(rows[i], null, { list: rows.filter((x) => !x.dir) }); e.preventDefault(); return; }
  else if ((e.key === ' ' || e.code === 'KeyS' || e.code === 'KeyU') && rows[i] && !rows[i].dir) {
    stage([rows[i].rel], e.code === 'KeyU' ? false : e.code === 'KeyS' ? true : !S.commit.staged.includes(rows[i].rel)); e.preventDefault(); return;
  } else return;
  e.preventDefault();
  commitPick(i, e.shiftKey ? 'range' : 'one');
}

// ------------------------------------------------------------------------------------------- diff tabs
// list: the files of the change list the diff was opened from (Commit panel, a commit in the history): F7 past the
// last difference goes on to the next file of it, F6 before the first to the previous one, as in IDEA; onFile(rel): the
// list's panel is told which file is shown then, its selection follows (the branch diff, a commit's files)
async function openDiff(node, commit, { list = null, at = 'first', replace = null, pid = null, base: baseRev = null, onFile = null } = {}) {
  pid = pid || S.project;             // a history's diffs are of the history's project, whichever is active now
  if (!node || node.dir) return;
  const key = `diff:${baseRev ? `${baseRev}..` : ''}${commit || 'work'}:${node.rel}`;
  const existing = S.tabs.get(key);
  if (existing) {
    if (list) existing.diffList = list;
    if (onFile) existing.diffOnFile = onFile;
    await showTab(key);
    await refreshDiff(existing);         // open again: what the file is now (it was the diff of when it first opened)
    if (replace && replace !== key) closeTab(replace);
    if (at === 'last') existing.diff.last(); else if (replace) existing.diff.first();
    return;
  }
  const d = await call('git_diff', { pid, rel: node.rel, commit: commit || null, base: baseRev || null });
  const t = ensureTab({ path: key, name: base(node.rel), kind: 'diff', project: pid });   // a tab of that project only
  t.title = `${node.rel}: ${d.left_title} ↔ ${d.right_title}`;
  t.diffPath = !commit && d.editable ? d.path : null;
  t.diff = await createMerge(t.pane, { left: d.left, right: d.right, language: d.language, editable: !!t.diffPath,
    onChange: () => { if (!t.dirty) { t.dirty = true; renderTabs(); } },
    onMarkClick: (side, line, e) => notes?.onMarkClick(notes.diffPath(t), line, e, side) });
  t.source = { path: d.path || null, rel: node.rel };
  t.diffList = list; t.diffCommit = commit || null; t.diffPid = pid; t.diffBase = baseRev || null; t.diffOnFile = onFile;
  t.pane.addEventListener('contextmenu', (e) => { if (e.target.closest('.cm-content')) notes?.textMenu(t, e); });
  notes?.apply(t);
  if (replace) {                       // the same place in the tab bar as the diff it replaces
    const i = S.order.indexOf(replace);
    if (i >= 0) { S.order.splice(S.order.indexOf(key), 1); S.order.splice(i + 1, 0, key); }
  }
  await showTab(key);
  if (replace) closeTab(replace);
  setTimeout(() => (at === 'last' ? t.diff.last() : t.diff.first()), 50);
}
// a diff of the working tree (its file against HEAD or a branch) shown again as the file is now: after a save, a commit,
// a checkout (tree.changed), a change by another program (the window's focus back) or opening it again. A diff of a
// commit does not change; one being edited (its right side) is left as it is.
async function refreshDiff(t) {
  if (!t?.diff || t.diffCommit || t.dirty || !t.source?.rel || t.refreshing) return;
  t.refreshing = true;
  try {
    const d = await call('git_diff', { pid: t.diffPid, rel: t.source.rel, commit: null, base: t.diffBase || null });
    if (S.tabs.get(t.path) === t && !t.dirty) t.diff.setTexts(d.left, d.right);
  } catch (e) { console.warn('diff refresh', e); } finally { t.refreshing = false; }
}
// the change bars of an editor: its file at HEAD (again after a commit, a checkout: tree.changed)
// ------------------------------------------------------------------------------------------- blame
// Right click right of the line numbers: Annotate with Git Blame / Close Annotations; a click on an annotation shows
// that commit's change of the file
async function blame(t) {
  if (!t?.editor) return;
  try {
    const r = await call('git_blame', { path: t.path, text: t.dirty ? t.editor.text() : null });
    t.editor.setBlame(r.lines);
  } catch (e) { toast(`Blame: ${e.message || e}`); }
}
// a click on an annotation: the git history with its commit selected; Ctrl+click: the commit's change of the file
function blameCommit(t, row, e = {}) {
  const p = S.snap.projects.find((x) => x.id === t.project) || curProject();
  if (!p) return;
  if (!(e.ctrlKey || e.metaKey)) { gitHistory(null, { select: row.hash }).catch(fail); return; }
  const rel = t.path.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1);
  openDiff({ rel, name: base(t.path) }, row.hash, { pid: p.id }).catch(fail);
}

// ------------------------------------------------------------------------------------------- bookmarks
// Ctrl+Shift+digit: a bookmark on the caret's line (again on the same line: removed); Ctrl+digit: go there. Every
// project has its own; they move with their lines as the text is edited and are kept in the settings.
const bmKey = () => curProject()?.root || '*';
function bmStore() { S.bookmarks = S.bookmarks || {}; return (S.bookmarks[bmKey()] = S.bookmarks[bmKey()] || {}); }
const samePath = (a, b) => a.replace(/\\/g, '/').toLowerCase() === b.replace(/\\/g, '/').toLowerCase();
function applyBookmarks(t) {
  if (!t?.editor) return;
  const all = S.bookmarks || {};
  const list = [];
  for (const store of Object.values(all)) for (const [d, b] of Object.entries(store)) if (samePath(b.path, t.path)) list.push({ digit: d, line: b.line });
  t.editor.setBookmarks(list);
}
function syncBookmarks() {          // the lines as the editors moved them
  for (const store of Object.values(S.bookmarks || {})) {
    for (const t of S.tabs.values()) {
      if (!t.editor || t.kind !== 'file') continue;
      for (const m of t.editor.bookmarks()) if (store[m.digit] && samePath(store[m.digit].path, t.path)) store[m.digit].line = m.line;
    }
  }
}
const saveBookmarks = debounce(() => { syncBookmarks(); call('settings', { bookmarks: S.bookmarks }).catch(() => {}); }, 500);
function toggleBookmark(t, line, digit) {
  if (!t?.editor) return;
  syncBookmarks();
  const store = bmStore();
  const here = Object.entries(store).find(([, b]) => samePath(b.path, t.path) && b.line === line);
  if (here) delete store[here[0]];
  if (digit && !(here && here[0] === digit)) {
    store[digit] = { path: t.path, line };
    status(`Bookmark ${digit}: ${base(t.path)}:${line} (Ctrl+${digit} goes there)`);
  } else if (!digit && !here) {          // the gutter menu: the first free digit
    const d = ['1', '2', '3', '4', '5', '6', '7', '8', '9'].find((x) => !store[x]);
    if (!d) return toast('All nine bookmarks are set');
    store[d] = { path: t.path, line };
    status(`Bookmark ${d}: ${base(t.path)}:${line}`);
  } else status(`Bookmark ${here[0]} removed`);
  for (const x of S.tabs.values()) applyBookmarks(x);
  saveBookmarks();
}
function setBookmarkHere(digit) {
  const t = S.tabs.get(S.active);
  if (!t?.editor) return toast('Bookmarks are set in an editor');
  toggleBookmark(t, t.editor.cursor().line, digit);
}
async function gotoBookmark(digit) {
  syncBookmarks();
  const b = bmStore()[digit];
  if (!b) return toast(`No bookmark ${digit} (Ctrl+Shift+${digit} sets it)`);
  await openFile(b.path, { line: b.line, col: 1 });
}

function refreshBase(t) {
  if (t.editor?.blameOn()) blame(t);        // the annotations follow a commit, a checkout
  if (!t.editor?.setBase || t.kind !== 'file') return;
  call('git_base', { path: t.path }).then((r) => t.editor?.setBase(r.text)).catch(() => {});
}
// F7 / F6 in a diff: the next / previous difference; at the end of the file, as in IDEA, the first press says where the
// next one goes and the second one goes there (the next file of the change list, or around to the start of this one)
// a click on a file in a list of changes while a diff from that list is shown: the diff shows that file (as F7 does)
function diffFollow(node, commit, { list = null, pid = null, base: baseRev = null, onFile = null } = {}) {
  const t = S.tabs.get(S.active);
  if (!node || node.dir || t?.kind !== 'diff' || !t.diff) return false;
  if ((t.diffCommit || null) !== (commit || null) || (t.diffBase || null) !== (baseRev || null) || t.diffPid !== (pid || S.project)) return false;
  if (t.source?.rel === node.rel) return true;
  const back = document.activeElement;           // the focus stays in the list: the next click, the arrows
  openDiff(node, commit, { list, replace: t.dirty ? null : t.path, pid: t.diffPid, base: baseRev, onFile })
    .then(() => setTimeout(() => { if (back?.isConnected) back.focus({ preventScroll: true }); }, 60)).catch(fail);
  return true;
}
function diffStep(dir) {
  const t = S.tabs.get(S.active);
  if (t?.kind === 'file' && t.editor?.nextChange) {
    if (!t.editor.nextChange(dir)) status('No changes against HEAD in this file');
    return;
  }
  if (t?.kind !== 'diff' || !t.diff) return;
  if (dir > 0 ? t.diff.next() : t.diff.prev()) { S.diffEdge = null; return; }
  const list = t.diffList || [];
  const i = list.findIndex((x) => x.rel === t.source?.rel);
  const nb = i >= 0 ? list[i + dir] : null;
  const where = nb ? `${dir > 0 ? 'next' : 'previous'} file: ${nb.rel}` : (dir > 0 ? 'the first difference' : 'the last difference');
  const k = `${t.path}:${dir}`;
  if (S.diffEdge !== k) {
    S.diffEdge = k;
    status(`${dir > 0 ? 'Last' : 'First'} difference. Press ${dir > 0 ? 'F7' : 'F6'} again to go to ${nb ? 'the ' : ''}${where}`);
    return;
  }
  S.diffEdge = null;
  if (!nb) { if (dir > 0) t.diff.first(); else t.diff.last(); return; }
  if (!t.diffCommit) {                 // keep the Commit panel's selection on the file shown
    const ci = (S.commitRows || []).findIndex((x) => x.rel === nb.rel);
    if (ci >= 0) { try { commitPick(ci, 'one'); } catch (e) { /* the panel is not shown */ } }
  }
  try { t.diffOnFile?.(nb.rel); } catch (e) { console.error('diff list', e); }     // the list's selection follows
  status(nb.rel);
  return openDiff(nb, t.diffCommit, { list, at: dir > 0 ? 'first' : 'last', replace: t.dirty ? null : t.path, pid: t.diffPid, base: t.diffBase, onFile: t.diffOnFile });
}

// ------------------------------------------------------------------------------------------- bottom panel
function showBottom(title, el) {
  dock.showResults(title, el);
}
// Shift+Esc: hide the panel the focus is in (or the bottom one)
function hideBottom() {
  const v = document.activeElement?.closest?.('.view');
  const a = v ? dock.views.get(v.dataset.view) : null;
  if (a && a.area !== 'left') dock.close(a.id);
  else { const b = dock.areas.bottom; if (b.active) dock.close(b.active); }
  S.tabs.get(S.active)?.editor?.focus();
}

// a keyboard-driven tree in the bottom panel (usages, search results)
function listTree(nodes, onOpen, preview) {
  // nodes: [{label, html?, depth, group?, row?}]; preview(row) -> {path, line, col, end_col}: the code of the selected
  // row beside the list (Find Usages, as in IDEA)
  const el = document.createElement('div');
  el.className = 'tree';
  el.tabIndex = 0;
  let wrap = el, prevEl = null, prevEd = null, prevPath = null;
  if (preview) {
    wrap = document.createElement('div');
    wrap.className = 'tree-split';
    prevEl = document.createElement('div');
    prevEl.className = 'tree-preview';
    wrap.append(el, prevEl);
  }
  const showPreview = debounce(async () => {
    const n = nodes[sel];
    if (!preview || !n?.row) return;
    const p = preview(n.row);
    if (!p?.path) return;
    if (!prevEd) prevEd = createPreview(prevEl);
    if (prevPath !== p.path) {
      const f = await call('read_file', { path: p.path });
      if (nodes[sel] !== n) return;
      prevEd.setText(f.text || '', false);
      prevEd.setLanguage(f.language);
      prevPath = p.path;
    }
    prevEd.clearHighlights();
    prevEd.reveal({ line: p.line || 1, col: p.col || 1 });
    if (p.line) prevEd.highlight('hit', { line: p.line, col: p.col, end_line: p.line, end_col: p.end_col }, '', 'focus');
  }, 60);
  // the groups start collapsed: the categories show with their counts. A double click / Enter / → opens one in two
  // steps at most: first down to the last groups (the methods, or the classes for what is not in a method), then all
  // of it to the rows; again (Enter, a double click): closed
  const collapsed = new Set(nodes.map((n, i) => (n.group ? i : -1)).filter((i) => i >= 0));
  let sel = 0;
  const under = (i) => { const out = []; for (let j = i + 1; j < nodes.length && nodes[j].depth > nodes[i].depth; j++) out.push(j); return out; };
  const kidsOf = (i) => under(i).filter((j) => nodes[j].depth === nodes[i].depth + 1);
  const step = (i, close = true) => {
    const gs = [i, ...under(i)].filter((j) => nodes[j].group);
    if (collapsed.has(i)) {                     // first: down to the groups whose children are the rows
      for (const j of gs) if (j === i || kidsOf(j).some((k) => nodes[k].group)) collapsed.delete(j);
      collapsed.delete(i);
    } else if (gs.some((j) => collapsed.has(j))) gs.forEach((j) => collapsed.delete(j));      // then: all of it
    else if (close) collapsed.add(i);
  };
  const draw = () => {
    const vis = [];
    let hideDepth = Infinity;
    nodes.forEach((n, i) => {
      if (n.depth > hideDepth) return;
      hideDepth = collapsed.has(i) ? n.depth : Infinity;
      vis.push(i);
    });
    el.innerHTML = vis.map((i) => {
      const n = nodes[i];
      return `<div class="row ${n.group ? 'grp' : ''} ${i === sel ? 'sel' : ''}" data-i="${i}" style="padding-left:${6 + n.depth * 16}px">
        <span class="tw">${n.group ? (collapsed.has(i) ? '▸' : '▾') : ''}</span>${n.html || esc(n.label)}</div>`;
    }).join('');
    el._vis = vis;
    ensureVisible(el.querySelector('.row.sel'));
    showPreview();
  };
  // a click chooses (the code beside shows it); a double click opens a group (two steps) or goes to the row's place;
  // the ▸ itself opens and closes at a click
  el.onclick = (e) => {
    const r = e.target.closest('.row'); if (!r) return; sel = +r.dataset.i;
    if (e.detail >= 2 && nodes[sel].row) { onOpen(nodes[sel].row, true); return; }   // the rows are redrawn: no dblclick
    if (nodes[sel].group && (e.detail >= 2 || e.target.closest('.tw'))) step(sel);
    draw(); el.focus();
  };
  el.onkeydown = (e) => {
    const vis = el._vis, k = vis.indexOf(sel);
    if (e.key === 'ArrowDown') sel = vis[Math.min(vis.length - 1, k + 1)];
    else if (e.key === 'ArrowUp') sel = vis[Math.max(0, k - 1)];
    else if (e.key === 'ArrowRight' && nodes[sel].group) step(sel, false);
    else if (e.key === 'ArrowLeft' && nodes[sel].group && !collapsed.has(sel)) collapsed.add(sel);
    else if (e.key === 'ArrowLeft') { for (let j = sel - 1; j >= 0; j--) if (nodes[j].depth < nodes[sel].depth) { sel = j; break; } }
    else if (e.key === 'Enter' && nodes[sel].row) { onOpen(nodes[sel].row, true); e.preventDefault(); return; }
    else if (e.key === 'Enter' && nodes[sel].group) step(sel);
    else return;
    e.preventDefault();
    draw();
    if (nodes[sel].row) onOpen(nodes[sel].row, false);
  };
  draw();
  setTimeout(() => el.focus(), 0);
  return wrap;
}

// ------------------------------------------------------------------------------------------- popups
let popupClose = null;
function closePopup() { if (popupClose) { const f = popupClose; popupClose = null; f(); } }
function overlay(el, onClose) {
  closePopup();
  const ov = $('#overlay');
  ov.innerHTML = '';
  ov.appendChild(el);
  ov.classList.remove('hidden');
  ov.onmousedown = (e) => { if (e.target === ov) closePopup(); };
  popupClose = () => { ov.classList.add('hidden'); ov.innerHTML = ''; onClose && onClose(); S.tabs.get(S.active)?.editor?.focus(); };
}

/**
 * A searchable list with an optional code preview.
 * opts: {title, placeholder, value, source(query) -> rows | Promise, render(row, q) -> html, accept(row, e),
 *        preview(row) -> {path, line, col, end_col} , options: [{label, key, on}], wide, initial, footer}
 */
function picker(opts) {
  const el = document.createElement('div');
  el.className = `popup ${opts.preview ? 'wide' : ''}`;
  el.innerHTML = `<div class="head"><span class="title">${esc(opts.title)}</span><input placeholder="${esc(opts.placeholder || '')}">
    ${opts.field ? `<span class="field-box"><input class="field" ${opts.field.history ? 'data-own-keys="Alt+Down"' : ''} placeholder="${esc(opts.field.placeholder || '')}" title="${esc(opts.field.title || '')}" style="width:${opts.field.width || 160}px">${opts.field.history ? '<button class="field-hist" tabindex="-1" title="The masks used before (Alt+↓)">▾</button>' : ''}</span>` : ''}
    ${(opts.options || []).map((o, i) => `<span class="opt ${o.on ? 'on' : ''}" data-o="${i}" title="${esc(o.key || '')}">${esc(o.label)}</span>`).join('')}</div>
    <div class="body ${opts.side ? 'with-side' : ''}">${opts.side ? `<div class="side">${opts.side}</div>` : ''}<div class="list"></div>${opts.preview ? '<div class="preview"></div>' : ''}</div>
    <div class="foot"><span class="info grow"></span><span>${esc(opts.footer || '↑↓ select · Enter open · Esc close')}</span></div>`;
  const input = $('input', el), list = $('.list', el), info = $('.info', el);
  let rows = [], sel = opts.initial || 0, gen = 0, prevEd = null;
  input.value = opts.value || '';
  const draw = () => {
    list.innerHTML = rows.length ? rows.map((r, i) => `<div class="row ${i === sel ? 'sel' : ''}" data-i="${i}">${opts.render(r, input.value)}</div>`).join('')
      : `<div class="empty">${input.value || opts.allowEmpty ? 'Nothing found' : esc(opts.hint || 'Type to search')}</div>`;
    ensureVisible(list.querySelector('.row.sel'));
    showPreview();
  };
  const showPreview = debounce(async () => {
    if (!opts.preview || !rows[sel]) return;
    const p = opts.preview(rows[sel]);
    if (!p || !p.path) return;
    const f = await call('read_file', { path: p.path });
    if (!prevEd) prevEd = createPreview($('.preview', el));
    prevEd.setText(f.text, false);
    prevEd.setLanguage(f.language);
    prevEd.clearHighlights();
    prevEd.reveal({ line: p.line || 1, col: p.col || 1 });
    if (p.line) prevEd.highlight('hit', { line: p.line, col: p.col, end_line: p.line, end_col: p.end_col }, '', 'focus');
  }, 60);
  const load = debounce(async () => {
    const my = ++gen;
    const t0 = performance.now();
    try {
      const res = await opts.source(input.value);
      if (my !== gen) return;
      rows = res.rows || res;
      sel = Math.min(sel, Math.max(0, rows.length - 1));
      info.textContent = res.info || (rows.length ? `${rows.length}${res.limited ? '+' : ''} · ${Math.round(performance.now() - t0)} ms` : '');
      draw();
    } catch (e) { info.textContent = e.message; }
    if (my === gen) { stale = false; const q = queued.splice(0); for (const k of q) input.onkeydown({ key: k, preventDefault() {}, stopPropagation() {} }); }
  }, opts.delay ?? 90);
  // a row with stay (… N more: show all) acts in place - the list loads again, the picker stays; any other closes it
  const take = (r, e) => {
    if (!r) return;
    if (r.stay) { opts.accept(r, e); stale = true; load(); input.focus(); return; }
    closePopup();
    opts.accept(r, e);
  };
  // keys typed before the list caught up with the filter act on the new list, not on the old one
  let stale = false;
  const queued = [];
  input.oninput = () => { sel = 0; stale = true; load(); };
  if (opts.noInput) input.classList.add('no-input');     // a switcher: its keys, nothing to type
  input.onkeydown = (e) => {
    if (opts.onKey && opts.onKey(e)) { e.preventDefault(); e.stopPropagation(); return; }
    if (stale && ['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Enter'].includes(e.key)) { queued.push(e.key); e.preventDefault(); e.stopPropagation(); return; }
    if (e.key === 'ArrowDown') { sel = Math.min(rows.length - 1, sel + 1); draw(); }
    else if (e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); draw(); }
    else if (e.key === 'PageDown') { sel = Math.min(rows.length - 1, sel + 15); draw(); }
    else if (e.key === 'PageUp') { sel = Math.max(0, sel - 15); draw(); }
    else if (e.key === 'Enter') { if (rows[sel]) take(rows[sel], e); }
    else if (e.key === 'Escape') closePopup();
    else return;
    e.preventDefault();
    e.stopPropagation();
  };
  // a click redraws the rows, so the second click of a double click lands on a new element and the browser sends no
  // dblclick: the click count (e.detail) tells it instead
  list.onclick = (e) => {
    const r = e.target.closest('.row');
    if (!r) return;
    sel = +r.dataset.i;
    if (rows[sel]?.stay || e.detail >= 2) { take(rows[sel], e); return; }
    draw();
  };
  // a second input next to the query (Find in Files' file mask): typing in it reloads, the list keys work from it too
  const field = $('input.field', el);
  if (field) {
    field.value = opts.field.value || '';
    field.oninput = () => { opts.field.value = field.value; opts.field.onchange?.(field.value); sel = 0; stale = true; load(); };
    // the masks used before, in a list under the field (as IDEA's): a pick puts it in the field, which stays editable
    const hist = () => {
      const past = opts.field.history?.() || [];
      if (!past.length) return toast('No masks used before');
      contextMenu(past.map((m) => ({ title: m, check: m === field.value, run: () => { field.value = m; field.oninput(); field.focus(); } })), field);
    };
    $('.field-hist', el)?.addEventListener('click', () => hist());
    field.onkeydown = (e) => {
      if (e.key === 'ArrowDown' && e.altKey && opts.field.history) { e.preventDefault(); hist(); return; }
      if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Enter', 'Escape'].includes(e.key)) input.onkeydown(e);
    };
  }
  el.querySelectorAll('.opt').forEach((o) => { o.onclick = () => { const op = opts.options[+o.dataset.o]; op.on = !op.on; o.classList.toggle('on', op.on); load(); input.focus(); }; });
  overlay(el, () => { prevEd?.destroy(); opts.field?.remember?.(); });
  input.focus();
  input.select();
  if (input.value || opts.allowEmpty) load(); else draw();
  return { el, input, move: (d) => { sel = (sel + d + rows.length) % Math.max(1, rows.length); draw(); }, accept: () => { if (rows[sel]) { const r = rows[sel]; closePopup(); opts.accept(r, {}); } } };
}

// ------------------------------------------------------------------------------------------- secrets
// A plugin declares the secrets it needs (an API token); on its first start the service asks for the missing ones
// and this dialog takes them: the value goes straight to the service's encrypted store (nspace/secrets.py) and is
// never shown again, here or anywhere. Later: asked again when a plugin needs it.
function askSecrets(list, reason = '') {
  list = list.filter((x) => !S.secretAsked?.has(x.name));
  if (!list.length || $('.popup.secrets')) return;
  (S.secretAsked ||= new Set());
  const el = document.createElement('div');
  el.className = 'popup secrets';
  el.innerHTML = `<div class="dialog"><div class="sec-head"><b>Secrets for plugins</b>${reason ? ` <span class="mut">· ${esc(reason)}</span>` : ''}</div>
    <div class="mut sec-note">Stored encrypted by the OS for your user only (${navigator.platform.startsWith('Win') ? 'Windows DPAPI' : 'the system keyring'}); plugins read their own when they need them. Nobody sees them again, the agent neither.</div>
    ${list.map((x, i) => `<div class="sec-row" data-i="${i}">
      <div><b>${esc(x.title || x.name)}</b> <span class="mut mono">${esc(x.name)}</span>${x.plugins?.length ? ` <span class="mut">· for ${esc(x.plugins.join(', '))}</span>` : ''}</div>
      ${x.help ? `<div class="mut">${esc(x.help)}</div>` : ''}${x.url ? `<div><a href="#" class="sec-url">${esc(x.url)}</a></div>` : ''}
      <div class="sec-in"><input type="password" autocomplete="off" spellcheck="false" placeholder="paste the value"><button class="btn pri">Save</button><span class="sec-ok mut"></span></div>
    </div>`).join('')}
    <div class="btns"><button class="btn later">Later</button></div></div>`;
  overlay(el, () => { for (const x of list) S.secretAsked.add(x.name); });
  el.querySelectorAll('.sec-row').forEach((row) => {
    const x = list[+row.dataset.i], input = $('input', row), ok = $('.sec-ok', row);
    const save = async () => {
      const v = input.value;
      if (!v) return;
      input.value = '';                                  // not left in the page
      try {
        const r = await call('secret_set', { name: x.name, value: v });
        if (!r.ok) throw new Error(r.error || 'not saved');
        ok.textContent = '✓ saved'; input.disabled = true; $('button', row).disabled = true;
        S.secretAsked.add(x.name);
        if ([...el.querySelectorAll('.sec-row input')].every((i) => i.disabled)) setTimeout(closePopup, 500);
        else el.querySelector('.sec-row input:not(:disabled)')?.focus();
      } catch (e) { ok.textContent = `⚠ ${e.message || e}`; }
    };
    $('button', row).onclick = save;
    input.onkeydown = (e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') closePopup(); };
    const a = $('.sec-url', row);
    if (a) a.onclick = (e) => { e.preventDefault(); call('open_url', { url: x.url }).catch(() => window.open(x.url)); };
  });
  $('.later', el).onclick = () => closePopup();
  el.querySelector('.sec-row input')?.focus();
}
function confirmDialog(text, yes = 'OK', no = 'Cancel') {
  return new Promise((res) => {
    const el = document.createElement('div');
    el.className = 'popup';
    el.innerHTML = `<div class="dialog"><div>${esc(text)}</div><div class="btns"><button class="btn">${esc(no)}</button><button class="btn pri">${esc(yes)}</button></div></div>`;
    let done = false;
    overlay(el, () => { if (!done) res(false); });
    const [b1, b2] = el.querySelectorAll('button');
    b1.onclick = () => { done = true; closePopup(); res(false); };
    b2.onclick = () => { done = true; closePopup(); res(true); };
    b2.focus();
    el.onkeydown = (e) => { if (e.key === 'Escape') { done = true; closePopup(); res(false); } };
  });
}
// a question with several answers: [[value, title, note]]; Esc or a click outside: null. The first is the default.
function choiceDialog(text, choices) {
  return new Promise((res) => {
    const el = document.createElement('div');
    el.className = 'popup';
    el.innerHTML = `<div class="dialog choice"><div>${esc(text)}</div><div class="choices">${choices.map(([v, t, note], i) =>
      `<button class="btn${i ? '' : ' pri'}" data-v="${esc(v)}">${esc(t)}${note ? `<span class="mut"> — ${esc(note)}</span>` : ''}</button>`).join('')}</div>
      <div class="btns"><button class="btn" data-v="">Cancel</button></div></div>`;
    let done = false;
    const end = (v) => { if (done) return; done = true; closePopup(); res(v || null); };
    overlay(el, () => { if (!done) { done = true; res(null); } });
    el.onclick = (e) => { const b = e.target.closest('button[data-v]'); if (b) end(b.dataset.v); };
    el.onkeydown = (e) => { if (e.key === 'Escape') end(null); };
    el.querySelector('.choices button')?.focus();
  });
}
function prompt_(title, value = '', placeholder = '') {
  return new Promise((res) => {
    const el = document.createElement('div');
    el.className = 'popup';
    el.innerHTML = `<div class="head"><span class="title">${esc(title)}</span><input placeholder="${esc(placeholder)}"></div>`;
    let done = false;
    overlay(el, () => { if (!done) res(null); });
    const input = $('input', el);
    input.value = value;
    input.onkeydown = (e) => {
      if (e.key === 'Enter') { done = true; closePopup(); res(input.value); }
      if (e.key === 'Escape') { done = true; closePopup(); res(null); }
    };
    input.focus(); input.select();
  });
}

// Names matched as IDEA does (CamelHumps; the same rules as nspace/code/camel.py): the pattern's letters go to the
// starts of the name's words - RMana: Raft*Mana*ger, CMGM: Cluster*Management*Group*Manager; a lowercase letter may
// also continue the word; * or a space before a letter: anywhere.
const SEP = new Set([...'_.-$/\\ :<>()']);
const isUp = (c) => c !== c.toLowerCase() && c === c.toUpperCase();
const isLow = (c) => c !== c.toUpperCase() && c === c.toLowerCase();
const isDig = (c) => c >= '0' && c <= '9';
function wordStarts(name) {
  const out = [];
  for (let i = 0; i < name.length; i++) {
    const c = name[i], p = name[i - 1];
    out.push(i === 0 || SEP.has(p) || (isUp(c) && (isLow(p) || isDig(p))) || (isUp(c) && isUp(p) && i + 1 < name.length && isLow(name[i + 1]))
      || (isDig(c) && !isDig(p)) || ((isUp(c) || isLow(c)) && isDig(p)));
  }
  return out;
}
function camelMatch(pattern, name) {
  const pat = [];
  let anywhere = false;
  for (const ch of pattern) { if (ch === '*' || ch === ' ') { anywhere = true; continue; } pat.push([ch, anywhere || !/[\p{L}\p{N}]/u.test(ch)]); anywhere = false; }
  if (!pat.length) return { score: 0, pos: [] };
  name = String(name ?? '');
  if (pat.length > name.length) return null;
  const starts = wordStarts(name), low = name.toLowerCase(), n = name.length, memo = new Map();
  const best = (pi, prev) => {
    if (pi === pat.length) return { score: 0, pos: [] };
    const key = pi * 100000 + prev + 1;
    if (memo.has(key)) return memo.get(key);
    const [c, any] = pat[pi], cl = c.toLowerCase(), up = isUp(c);
    let top = null;
    for (let j = prev + 1; j <= n - (pat.length - pi); j++) {
      if (low[j] !== cl) continue;
      const cont = pi > 0 && j === prev + 1;
      if (up && !(starts[j] || name[j] === c)) continue;
      if (!(cont || starts[j] || any)) continue;
      const rest = best(pi + 1, j);
      if (!rest) continue;
      const sc = 1 + (starts[j] ? 4 : 0) + (name[j] === c ? 1 : 0) + (cont ? 3 : 0) + (j === 0 ? 12 : 0) + rest.score;
      if (!top || sc > top.score) top = { score: sc, pos: [j, ...rest.pos] };
    }
    memo.set(key, top);
    return top;
  };
  return best(0, -1);
}
// the items whose name matches, best first (rank: false keeps their order, as a file's structure)
function camelFilter(q, items, key, rank = true) {
  if (!q) return items;
  const p = q.replace(/^[* ]+|[* ]+$/g, '').toLowerCase();
  const out = [];
  for (const it of items) {
    const name = String(key(it) ?? ''), m = camelMatch(q, name);
    if (m) out.push({ it, k: [name.toLowerCase() === p ? 0 : 1, name.toLowerCase().startsWith(p) ? 0 : 1, -m.score, name.length] });
  }
  if (rank) out.sort((a, b) => { for (let i = 0; i < 4; i++) if (a.k[i] !== b.k[i]) return a.k[i] - b.k[i]; return 0; });
  return out.map((x) => x.it);
}
const hl = (s, q) => {
  if (!q) return esc(s);
  s = String(s ?? '');
  const m = camelMatch(q, s);
  if (m && m.pos.length) {                 // the matched letters
    const at = new Set(m.pos);
    let out = '', open = false;
    for (let i = 0; i < s.length; i++) {
      if (at.has(i) && !open) { out += '<mark>'; open = true; }
      if (!at.has(i) && open) { out += '</mark>'; open = false; }
      out += esc(s[i]);
    }
    return out + (open ? '</mark>' : '');
  }
  const i = s.toLowerCase().indexOf(q.toLowerCase());
  return i < 0 ? esc(s) : esc(s.slice(0, i)) + '<mark>' + esc(s.slice(i, i + q.length)) + '</mark>' + esc(s.slice(i + q.length));
};
const rowPath = (r) => r.abs_path || r.path;
const relOf = (r) => r.path && !r.external ? r.path : (r.abs_path || r.path || r.uri || '');

// ------------------------------------------------------------------------------------------- code navigation
// a diff: the side the caret is in. Only the working copy (the right side of a diff of uncommitted changes) is the file
// on disk, so only there code navigation (Ctrl+B, Alt+F7...) works; the structure and Alt+Up/Down take any side's text
// (anySide) and stay in the diff
function diffHere(t, anySide) {
  if (!t?.diff?.cursor) return null;
  const c = t.diff.cursor();
  const live = c.side === 'b' && !!t.diffPath;
  if (!live && !anySide) return null;
  const p = S.snap.projects.find((x) => x.id === t.diffPid) || curProject();
  const file = t.diffPath || t.source?.path || (p && t.source?.rel ? `${p.root}/${t.source.rel}`.replace(/[\\/]+/g, '/') : null);
  if (!file) return null;
  return { file, line: c.line, col: c.col, word: c.word, project: t.diffPid || S.project, diff: true, live,
           text: live ? undefined : t.diff.sideText() };
}
function here(anySide = false) {
  const t = S.tabs.get(S.active);
  if (t?.kind === 'diff') return diffHere(t, anySide);
  if (!t || !t.editor) return null;
  const c = t.editor.cursor();
  return { file: t.path, line: c.line, col: c.col, word: t.editor.wordAt(c.line, c.col), project: t.project || S.project };
}
async function code(params) {
  const r = await call('code', params);
  if (r.error && !(r.rows || []).length) { status(r.error, true); if (r.error !== S.lastErr) toast(r.error); S.lastErr = r.error; }
  return r;
}
function sourceTag(r) { return r.source ? `${r.source}${r.ready === false && r.source === 'index' ? ' (indexing)' : ''}` : ''; }

// how long a jump takes, by stage (the click to the painted target): the status line shows it, S.perf keeps the last
// ones (tests and `ide_state` read them)
S.perf = [];
window.nspacePerf = S.perf;          // for the responsiveness test
function perfDone(j, extra = {}) {
  if (!j || j.done) return;
  j.done = true;
  requestAnimationFrame(() => {
    const now = performance.now();
    const rec = { kind: j.kind, total: Math.round(now - j.t0), query: Math.round(j.tq - j.t0), service: j.service,
                  open: j.to ? Math.round(j.to - j.tq) : null, paint: j.ts ? Math.round(now - j.ts) : null, source: j.source,
                  timing: j.timing, ...extra };
    S.perf.push(rec); if (S.perf.length > 50) S.perf.shift();
    status(`${j.kind} · ${j.source || ''} · ${rec.total} ms (service ${j.service ?? '?'} ms)`);
    if (rec.total > 400) console.info('slow jump', rec);
  });
}
// definitions asked on Ctrl+hover, kept for the click: per tab, word start and the text's edit count
const DEF_TTL = 15000;
function definitionAt(t, pos, word) {
  if (!S.svc || S.svc.state !== 'connected') return Promise.resolve({ rows: [] });
  const w = word || (t.editor ? t.editor.wordStart?.(pos) : null) || pos;
  const key = `${t.path}|${w.line}:${w.col}|${t.edits || 0}`;
  const c = S.defCache?.get(key);
  if (c && performance.now() - c.at < DEF_TTL) return c.p;
  S.defCache = S.defCache || new Map();
  if (S.defCache.size > 200) S.defCache.clear();
  const p = call('code', { kind: 'definition', file: t.path, line: pos.line, col: pos.col, project: t.project || S.project })
    .catch((e) => ({ rows: [], error: String(e.message || e) }));
  S.defCache.set(key, { at: performance.now(), p });
  return p;
}
async function codeJump(kind, pos, t0) {
  const h = here();
  if (!h) return;
  const p = pos ? { ...h, ...pos } : h;
  const j = { kind, t0: t0 ?? performance.now() };
  status(`${kind}…`, true);
  const t = S.tabs.get(S.active);
  const r = kind === 'definition' && t?.editor ? await definitionAt(t, p) : await code({ kind, file: p.file, line: p.line, col: p.col, project: p.project });
  if (r.error && !(r.rows || []).length) status(r.error, true);
  Object.assign(j, { tq: performance.now(), service: r.ms, source: sourceTag(r), timing: r.timing });
  status(`${kind}: ${(r.rows || []).length} · ${sourceTag(r)} · ${r.ms ?? ''} ms`);
  const rows = (r.rows || []).filter((x) => x.path || x.abs_path);
  if (!rows.length) { perfDone(j, { found: 0 }); return toast(`No ${kind} for “${r.query || p.word}”`); }
  // Ctrl+B on the declaration itself, as in IDEA: the usages in a popup instead of a jump to where the caret already is
  if (kind === 'definition' && rows.length === 1 && atItself(rows[0], p)) { perfDone(j, { note: 'usages' }); return usagesPopup(p); }
  if (rows.length === 1) { S.jumpPerf = j; await gotoRow(rows[0]); setTimeout(() => perfDone(j, { note: 'no tab.open' }), 5000); return; }
  perfDone(j, { found: rows.length });
  chooseLocation(`${kind[0].toUpperCase() + kind.slice(1)} of ${r.query || p.word}`, rows);
}
function atItself(r, p) {
  const norm = (x) => (x || '').replace(/\\/g, '/').toLowerCase();
  if (norm(rowPath(r)) !== norm(p.file) || r.line !== p.line) return false;
  const len = (r.name || p.word || '').length || 1;
  return p.col >= r.col && p.col <= r.col + len;
}
// the usages of the symbol at p in a popup (Ctrl+B on a declaration): one usage: straight there
async function usagesPopup(p) {
  status('usages…', true);
  const r = await code({ kind: 'usages', file: p.file, line: p.line, col: p.col, project: p.project });
  // the resolved ones only: a reference whose receiver's type is not known stays in Find Usages (Alt+F7)
  const rows = (r.rows || []).filter((x) => (x.path || x.abs_path) && x.category !== 'Declaration' && !atItself(x, p)
    && !(x.category || '').startsWith('Not resolved'));
  status(`usages: ${rows.length} · ${sourceTag(r)} · ${r.ms ?? ''} ms`);
  if (!rows.length) return toast(`No usages of “${r.query || p.word}”`);
  if (rows.length === 1) return gotoRow(rows[0]);
  picker({
    title: `Usages of ${r.query || p.word} (${rows.length})`, allowEmpty: true, preview: (x) => ({ path: rowPath(x), line: x.line, col: x.col }),
    source: (q) => rows.filter((x) => !q || `${relOf(x)} ${x.container || ''} ${x.text || ''}`.toLowerCase().includes(q.toLowerCase())),
    render: (x) => `${ficon(base(relOf(x)))}<span class="nm mono">${esc((x.text || '').trim())}</span><span class="ex">${esc(x.container || '')} ${esc(base(relOf(x)))}:${x.line}</span>`,
    accept: (x) => gotoRow(x),
  });
}
function gotoRow(r, keepFocus) {
  return openFile(rowPath(r), { line: r.line, col: r.col });
}
function chooseLocation(title, rows) {
  picker({
    title, allowEmpty: true, preview: (r) => ({ path: rowPath(r), line: r.line, col: r.col }),
    source: (q) => rows.filter((r) => !q || `${r.name || ''} ${relOf(r)} ${r.text || ''}`.toLowerCase().includes(q.toLowerCase())),
    render: (r) => `<span class="ic">${r.direction === 'Children' ? '↓' : r.direction === 'Parents' ? '↑' : ''}</span><span class="nm">${esc(r.name || r.text || '')}</span><span class="ex">${esc(relOf(r))}:${r.line}</span>`,
    accept: (r) => gotoRow(r),
  });
}

async function findUsages() {
  const h = here();
  if (!h) return;
  status('Find usages…', true);
  const r = await code({ kind: 'usages', file: h.file, line: h.line, col: h.col, project: h.project });
  const all = r.groups || [];
  // the quick filter, as IDEA's scope: the whole project, its production code, its tests (the service tells which
  // files are tests); kept for the next time
  const SCOPES = [['all', 'All'], ['prod', 'Production'], ['test', 'Tests']];
  const inScope = (sc, f) => sc === 'all' || (sc === 'test') === !!f.test;
  const groupsOf = (sc) => all.map((g) => {
    const files = g.files.filter((f) => inScope(sc, f));
    return { ...g, files, count: files.reduce((n, f) => n + f.containers.reduce((m, c) => m + c.rows.length, 0), 0) };
  }).filter((g) => g.count);
  const countOf = (sc) => groupsOf(sc).filter((g) => g.category !== 'Declaration').reduce((n, g) => n + g.count, 0);
  const box = document.createElement('div');
  box.className = 'usages';
  const bar = document.createElement('div');
  bar.className = 'usages-scope';
  box.appendChild(bar);
  let scope = S.snap.settings?.usages_scope || 'all';
  const show = () => {
    bar.innerHTML = SCOPES.map(([k, t]) => `<button class="opt ${k === scope ? 'on' : ''}" data-sc="${k}">${t} <span class="mut">${countOf(k)}</span></button>`).join('');
    const groups = groupsOf(scope);
    const nodes = [];
    for (const g of groups) {
      nodes.push({ group: true, depth: 0, html: `<span class="nm">${esc(g.category)}</span><span class="cnt">${g.count}</span>` });
      for (const f of g.files) {
        nodes.push({ group: true, depth: 1, html: `${ficon(base(f.path))}<span class="nm">${esc(base(f.path))}</span><span class="ex">${esc(f.path)}</span>` });
        for (const c of f.containers) {
          const d = c.container ? 3 : 2;
          if (c.container) nodes.push({ group: true, depth: 2, html: `<span class="nm">${esc(c.container)}</span>` });
          for (const row of c.rows) nodes.push({ depth: d, row, html: `<span class="ln" style="margin:0 8px 0 0">${row.line}</span><span class="nm mono">${esc(row.text || '')}</span>` });
        }
      }
    }
    const tree = nodes.length ? listTree(nodes, (row, open) => {
      if (open === true) return gotoRow(row);                               // Enter, a double click: there
    }, (row) => ({ path: rowPath(row), line: row.line, col: row.col, end_col: row.end_col }))
      : Object.assign(document.createElement('div'), { className: 'empty mut', textContent: scope === 'all' ? 'No usages' : `No usages in ${scope === 'test' ? 'tests' : 'production code'}`, style: 'padding:10px' });
    box.querySelector(':scope > :not(.usages-scope)')?.remove();
    box.appendChild(tree);
  };
  bar.onclick = (e) => {
    const b = e.target.closest('[data-sc]');
    if (!b || b.dataset.sc === scope) return;
    scope = b.dataset.sc;
    (S.snap.settings ||= {}).usages_scope = scope;
    call('settings', { usages_scope: scope }).catch(() => {});
    show();
    box.querySelector('.tree')?.focus();
  };
  show();
  const total = all.reduce((n, g) => n + g.count, 0);
  const utitle = `Usages of ${r.query || h.word} — ${total} · ${sourceTag(r)}`;
  S.lastUsages = { title: utitle, el: box };                       // Ctrl+Tab, 3 brings it back
  showBottom(utitle, box);
  status('');
}

async function hierarchy(kind) {
  const h = here();
  if (!h) return;
  const r = await code({ kind, file: h.file, line: h.line, col: h.col, project: h.project });
  const rows = r.rows || [];
  if (!rows.length) return r.error ? null : toast(`No ${kind === 'parent' ? 'super' : kind} for ${r.query || h.word}`);
  if (kind === 'parent' && rows.length === 1) return gotoRow(rows[0]);
  const ordered = [...rows.filter((x) => x.direction === 'Parents').sort((a, b) => b.depth - a.depth),
    { self: true, name: r.query, depth: 0 }, ...rows.filter((x) => x.direction === 'Children').sort((a, b) => a.depth - b.depth)];
  picker({
    title: kind === 'calls' ? `Calls of ${r.query}` : `Hierarchy of ${r.query}`, allowEmpty: true,
    preview: (x) => x.self ? null : { path: rowPath(x), line: x.line, col: x.col },
    source: (q) => camelFilter(q, kind === 'calls' ? rows : ordered, (x) => x.name || '', false),
    render: (x) => x.self ? `<span class="nm"><b>${esc(x.name)}</b></span>`
      : `<span style="width:${(x.depth || 0) * 14}px"></span><span class="ic">${x.direction === 'Parents' || x.direction === 'Incoming' ? '↑' : '↓'}</span><span class="nm">${esc(x.name || '')}</span><span class="ex">${esc(relOf(x))}:${x.line}</span>`,
    accept: (x) => { if (!x.self) gotoRow(x); },
  });
}

// File Structure, as in IDEA: the kind of a member (a colored badge: c class, I interface, E enum, m method, f field)
// and its visibility (a red lock: private, a yellow key: protected, a gray package: package-private, a green circle:
// public); a small s: static
const VIS_SVG = {
  private: '<svg viewBox="0 0 12 12" width="12" height="12"><rect x="2.5" y="5.5" width="7" height="5" rx="1" fill="#d9534f"/><path d="M4 5.5V4a2 2 0 0 1 4 0v1.5" fill="none" stroke="#d9534f" stroke-width="1.4"/></svg>',
  protected: '<svg viewBox="0 0 12 12" width="12" height="12"><circle cx="4" cy="6" r="2.6" fill="none" stroke="#e0a43a" stroke-width="1.5"/><path d="M6.5 6h4.5M9.5 6v2M11 6v1.5" stroke="#e0a43a" stroke-width="1.4"/></svg>',
  package: '<svg viewBox="0 0 12 12" width="12" height="12"><path d="M1.5 4l4.5-2.5L10.5 4v5L6 11.5 1.5 9z" fill="none" stroke="#9aa3ad" stroke-width="1.3"/><path d="M1.5 4L6 6.5 10.5 4M6 6.5v5" stroke="#9aa3ad" stroke-width="1.1"/></svg>',
  internal: '<svg viewBox="0 0 12 12" width="12" height="12"><path d="M1.5 4l4.5-2.5L10.5 4v5L6 11.5 1.5 9z" fill="#6a8fbf" stroke="#9ab8e0" stroke-width="1"/></svg>',
  public: '<svg viewBox="0 0 12 12" width="12" height="12"><circle cx="6" cy="6" r="3.6" fill="none" stroke="#5fb85f" stroke-width="1.6"/></svg>',
};
function memberIcon(x) {
  const sub = x.sub || x.kind;
  const [l, k] = { class: ['c', 'class'], type: ['c', 'class'], interface: ['I', 'iface'], enum: ['E', 'enum'], record: ['R', 'class'],
    annotation: ['@', 'iface'], object: ['O', 'class'], method: ['m', 'method'], constructor: ['m', 'method'], field: ['f', 'field'],
    heading: ['#', 'other'] }[sub] || ['·', 'other'];
  const mods = x.mods || [];
  return `<span class="mi-kind mk-${k}${mods.includes('abstract') ? ' abstract' : ''}">${esc(l)}${mods.includes('static') ? '<i>s</i>' : ''}</span>`
    + `<span class="mi-vis" title="${esc([x.vis, ...mods.filter((m) => m !== x.vis)].filter(Boolean).join(' '))}">${VIS_SVG[x.vis] || ''}</span>`;
}
async function structure() {
  const h = here(true);
  if (!h) return;
  const t = S.tabs.get(S.active);
  const r = await code({ kind: 'structure', file: h.file, project: h.project, text: h.text });
  const rows = (r.rows || []).filter((x) => x.kind !== 'other');
  const near = rows.reduce((best, x, i) => (x.line <= h.line ? i : best), 0);
  picker({
    title: `Structure of ${base(h.file)}`, allowEmpty: true, initial: near, placeholder: 'filter',
    source: (q) => camelFilter(q, rows, (x) => x.name, false),        // F12: the file's order, filtered as IDEA
    render: (x, q) => `<span style="width:${(x.depth || 0) * 14}px;flex:none"></span>${memberIcon(x)}<span class="nm">${hl(x.name, q)}</span>${x.detail ? `<span class="ex">${esc(x.detail)}</span>` : ''}<span class="ln">${x.line}</span>`,
    accept: (x) => (h.diff ? t.diff.reveal({ line: x.line, col: x.col }) : openFile(h.file, { line: x.line, col: x.col })),
  });
}

async function adjacent(kind) {
  const h = here(true);
  if (!h) return;
  const t = S.tabs.get(S.active);
  const r = await code({ kind, file: h.file, line: h.line, project: h.project, text: h.text });
  const x = (r.rows || [])[0];
  if (!x || S.tabs.get(S.active) !== t) return;
  if (h.diff) t.diff.reveal({ line: x.line, col: x.col });
  else t.editor.reveal({ line: x.line, col: x.col, center: false });
}

function searchClasses(kind = 'classes', title = 'Class') {
  const h = here();
  const mask = maskField('goto_mask');           // Ctrl+N / Ctrl+Shift+N: one mask, as IDEA's file mask filter
  picker({
    title, placeholder: kind === 'files' ? 'file name' : 'name (CamelCase parts work too)', value: S.lastQuery?.[kind] || '',
    field: kind === 'symbols' ? undefined : mask,
    preview: (r) => ({ path: rowPath(r), line: r.line || 1, col: r.col || 1 }),
    source: async (q) => {
      if (!q) return [];
      (S.lastQuery ||= {})[kind] = q;
      const r = await code({ kind, query: q, project: S.project, limit: 200, mask: (kind !== 'symbols' && mask.value.trim()) || undefined });
      return { rows: r.rows || [], info: `${(r.rows || []).length} · ${sourceTag(r)}`, limited: r.limited };
    },
    render: (r, q) => kind === 'files' || !r.name
      ? `${ficon(base(r.path || ''))}<span class="nm">${hl(base(r.path || ''), q)}</span><span class="ex">${esc(r.path)}</span>`
      : `<span class="ic">${{ type: 'C', method: 'm', field: 'f' }[r.kind] || '·'}</span><span class="nm">${hl(r.name, q)}</span><span class="ex">${esc(r.container || '')} — ${esc(r.path)}</span>`,
    accept: (r) => gotoRow(r),
  });
}

// a file mask, as IDEA's: `*.java, !*Test.java`; remembered (the settings, under key) until changed, and the masks
// used before in a list under it (key_history, the last first)
function maskField(key) {
  const st = () => (S.snap.settings ||= {});
  const f = { value: st()[key] || '', placeholder: 'file mask: *.java, !*Test*', width: 190,
    title: 'File mask: globs split by commas, ! excludes (*.java, !*Test.java); a glob with / is the path\'s (src/**). Alt+↓: the masks used before',
    onchange: (v) => { st()[key] = v; clearTimeout(S.maskSave); S.maskSave = setTimeout(() => call('settings', { [key]: v }).catch(() => {}), 400); },
    history: () => st()[`${key}_history`] || [],
    remember: () => {
      const v = f.value.trim();
      if (!v) return;
      const h = [v, ...f.history().filter((x) => x !== v)].slice(0, 20);
      st()[`${key}_history`] = h;
      call('settings', { [`${key}_history`]: h }).catch(() => {});
    } };
  return f;
}

function findInFiles() {
  const opts = [{ label: 'Aa', key: 'match case', on: false }];
  const mask = maskField('find_mask');
  const sel = S.tabs.get(S.active)?.editor?.cursor().selection?.text;
  picker({
    title: 'Find in Files', placeholder: 'text', options: opts, field: mask, value: (sel && !sel.includes('\n') ? sel : S.lastFind) || '',
    preview: (r) => ({ path: rowPath(r), line: r.line, col: r.col, end_col: r.end_col }), delay: 140,
    source: async (q) => {
      if (!q) return [];
      S.lastFind = q;
      const r = await code({ kind: 'text', query: q, case_sensitive: opts[0].on, mask: mask.value.trim() || undefined, project: S.project, limit: 1000 });
      return { rows: r.rows || [], info: `${(r.rows || []).length}${r.limited ? '+' : ''} matches · ${sourceTag(r)}`, limited: r.limited };
    },
    render: (r, q) => `<span class="nm mono">${hl(r.text || '', q)}</span><span class="ln">${esc(base(r.path))}:${r.line}</span>`,
    accept: (r) => openFile(rowPath(r), { line: r.line, col: r.col, end_line: r.line, end_col: r.end_col, select: true }),
    footer: 'Enter open · Tab: the file mask · Alt+C match case · Esc close',
  });
}

// the panels of the switcher (Ctrl+Tab, then a digit with Ctrl held), as IDEA's tool windows
const PANELS = [
  { digit: 1, title: 'Project', open: () => { setLeftMode('project'); dock.collapse('left', false); renderLeft(); $('#left-body').focus(); } },
  { digit: 3, title: 'Find Usages', has: () => !!S.lastUsages, open: () => {
    if (!S.lastUsages) return toast('No Find Usages yet (Alt+F7)');
    showBottom(S.lastUsages.title, S.lastUsages.el); S.lastUsages.el.querySelector('.tree')?.focus();
  } },
  { digit: 9, title: 'Git history', open: () => {
    if (!S.lastHistory) return gitHistory();
    showBottom(S.lastHistory.title, S.lastHistory.el); S.lastHistory.el.querySelector('.commits')?.focus();
  } },
];
// with the views of plugins that ask for a key of the switcher (views.register spec `switcher: 'T'`)
function switcherPanels() {
  const extra = [...dock.views.values()].filter((v) => v.spec?.switcher)
    .map((v) => ({ digit: String(v.spec.switcher).toUpperCase(), title: v.title, open: () => dock.show(v.id) }));
  const order = (d) => (/\d/.test(d) ? `0${d}` : `1${d}`);         // digits first, then letters
  return [...PANELS.map((x) => ({ ...x, digit: String(x.digit) })), ...extra].sort((a, b) => order(a.digit).localeCompare(order(b.digit)));
}
function openPanel(d) {
  const x = switcherPanels().find((y) => y.digit === String(d).toUpperCase());
  if (x) { x.open(); return true; }
  return false;
}
// Ctrl+2: the agent sessions (Claude Code with the nspace hooks): which one voice and ide_* commands go to
async function recentFiles(switcher = false) {
  // this project's tabs (files, loose ones, diffs), most recent first - only the open ones: a closed tab is gone from
  // here. The order: as they were shown in this window, then (after a restart) the files as the IDE remembers them
  const tabs = [...S.tabs.values()].filter((t) => (t.kind === 'file' || t.kind === 'diff') && visibleTab(t));
  const known = await call('recent', { pid: S.project || null });
  const mru = S.mru || [];
  const rank = (t) => {
    const i = mru.indexOf(t.path); if (i >= 0) return i;
    const j = known.findIndex((r) => samePath(r.path, t.path)); return j >= 0 ? 1e4 + j : 1e6;
  };
  const rowOf = (t) => (t.kind === 'diff'
    ? { path: t.path, name: t.name, rel: t.title || t.path, diff: true }
    : known.find((r) => samePath(r.path, t.path)) || { path: t.path, name: base(t.path), rel: t.path });
  const list = tabs.sort((a, b) => (a.path === S.active ? -1 : b.path === S.active ? 1 : rank(a) - rank(b))).map(rowOf);
  const p = picker({
    title: 'Switcher · recent files and panels', allowEmpty: true, initial: switcher && list.length > 1 ? 1 : 0, placeholder: 'filter',
    // a switcher between the panels and the recent files: no field to type in - a digit (or a panel's letter) opens
    // that panel, the arrows and Enter the files
    noInput: true,
    onKey: (e) => {
      if (e.ctrlKey || e.altKey || e.metaKey || e.key.length !== 1) return false;
      if (switcherPanels().some((x) => x.digit === e.key.toUpperCase())) { S.ctrlTab = null; closePopup(); openPanel(e.key); }
      return true;                                       // any other character: nothing (there is no filter)
    },
    source: (q) => camelFilter(q, list, (r) => r.name || base(r.rel), false),
    render: (r, q) => `${ficon(r.name)}<span class="nm">${hl(r.name, q)}${r.diff ? ' <span class="mut">diff</span>' : ''}</span><span class="ex">${esc(r.project ? `${r.project} — ${r.rel}` : r.rel)}</span>`,
    accept: (r) => (r.diff ? showTab(r.path) : openFile(r.path)),
    footer: switcher ? 'Tab next · Shift+Tab previous · a digit: that panel · release Ctrl to open' : '↑↓ Enter: a file · a digit: that panel · Esc close',
    side: true ? switcherPanels().map((x) => `<div class="pn ${x.has && !x.has() ? 'off' : ''}" data-d="${x.digit}"><b>${x.digit}</b>${esc(x.title)}</div>`).join('') : '',
  });
  document.querySelector('#overlay .popup')?.classList.add('switcher');   // Ctrl+digit works while it is open
  {
    document.querySelectorAll('.popup .side .pn').forEach((d) => { d.onclick = () => { S.ctrlTab = null; closePopup(); openPanel(d.dataset.d); }; });
  }
  return p;
}

function gotoLine() {
  const t = S.tabs.get(S.active);
  if (t?.big) {
    prompt_(`Go to Line (1–${t.big.lines.toLocaleString()})`, String(t.big.cur.line)).then((v) => {
      const n = parseInt(v, 10);
      if (n > 0) t.big.reveal({ line: Math.min(n, t.big.lines) });
      t.big.focus();
    });
    return;
  }
  if (t?.diff?.cursor) {
    const c = t.diff.cursor();
    prompt_(`Go to Line[:Column] (${c.side === 'a' ? 'left' : 'right'} side, 1–${t.diff.lines()})`, `${c.line}:${c.col}`).then((v) => {
      const m = /^(\d+)(?::(\d+))?/.exec((v || '').trim());
      if (m) t.diff.reveal({ line: +m[1], col: +(m[2] || 1) }); else t.diff.focus();
    });
    return;
  }
  if (!t?.editor) return;
  const c = t.editor.cursor();
  prompt_('Go to Line[:Column]', `${c.line}:${c.col}`).then((v) => {
    const m = /^(\d+)(?::(\d+))?/.exec((v || '').trim());
    if (m) openFile(t.path, { line: +m[1], col: +(m[2] || 1) });
  });
}

// ------------------------------------------------------------------------------------------- git history
// Ctrl+Alt+H, as in IDEA: the history of what is selected. In the project tree: the file or the folder (the root row:
// the whole project); elsewhere the whole project.
function historyHere() {
  const a = document.activeElement;
  if ($('#left-body').contains(a) && S.leftMode === 'project') {
    const rel = treeState(S.project)?.sel;
    const p = curProject();
    if (rel && p) return gitHistory(`${p.root}/${rel}`.replace(/[\\/]+/g, '/'));
  }
  return gitHistory();
}
async function gitHistory(path, opts = {}) {
  if (!S.project) return;
  const pid = S.project;               // the panel stays this project's (it is put away when another one is active)
  const wrap = document.createElement('div');
  wrap.style.cssText = 'display:flex;flex-direction:column;height:100%';
  wrap.innerHTML = `<div class="log-search hidden"><input placeholder="search: message, author, e-mail, hash (Esc: close)"></div>
    <div class="log"><div class="commits" tabindex="0"></div><div class="files-wrap"><div class="range hidden"></div><div class="files" tabindex="0"></div></div></div>`;
  // opts.compare: a branch - what this one would bring into it, as a pull request shows it: the commits since they
  // parted and every file they change (merge-base(branch, HEAD)..HEAD), not the difference of the two tips
  let cmp = null;
  if (opts.compare) {
    const mb = await call('git_merge_base', { pid, a: opts.compare, b: 'HEAD' }).catch(() => null);
    if (!mb) return toast(`${opts.compare} and this branch have no common history`);
    const cur = await call('git_branch', { pid }).catch(() => null) || 'HEAD';
    cmp = { other: opts.compare, base: mb, head: 'HEAD', cur,
      label: `${cur} → ${opts.compare}, as a pull request (from ${mb.slice(0, 8)})` };
  }
  const htitle = cmp ? `Diff: ${cmp.cur} → ${cmp.other}` : path ? `History of ${base(path)}` : 'Git history';
  S.lastHistory = { title: htitle, el: wrap };                     // Ctrl+Tab, 9 brings it back
  showBottom(htitle, wrap);
  const input = $('input', wrap), list = $('.commits', wrap), files = $('.files', wrap);
  let rows = [], sel = 0, frows = [], fsel = 0, gen = 0, ftree = [], fcollapsed = new Set();
  let want = opts.select || null;
  // several commits (Ctrl+click, Shift+click, Shift+arrows): the files show what changed across them - from the
  // oldest one's parent to the newest (`fromParent`), or between the oldest and the newest ("between them")
  let msel = new Set([0]), anchor = 0, fromParent = true, range = null;
  // a comparison from the commit's context menu (with main, with a branch): stays until another commit is picked
  let pinned = cmp;
  const rangeEl = $('.range', wrap);
  // what the user looks at here, for the agent (voice): the selected commits, the range, the selected file
  wrap.nsContext = () => {
    const picked = [...msel].filter((i) => rows[i]).sort((x, y) => x - y).map((i) => rows[i]);
    const iso = (t) => new Date(t * 1000).toISOString().slice(0, 16).replace('T', ' ');
    const out = { panel: htitle + (path ? ` (${path})` : ''), project: S.snap?.projects?.find((x) => x.id === pid)?.root,
      commits: picked.slice(0, 20).map((c) => `${c.hash} ${c.subject} (${c.author}, ${iso(c.time)})${c.refs ? ` [${c.refs}]` : ''}`) };
    if (range) out.range = `${range.base}..${range.head}`;
    if (pinned) out.comparison = pinned.title || JSON.stringify(pinned);
    const f = frows[fsel];
    if (f && files.contains(document.activeElement)) out.selected_file = f.path || f.name;
    if (input.value) out.search = input.value;
    return out;
  };
  const fmt = (t) => new Date(t * 1000).toLocaleString(undefined, { year: '2-digit', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  const draw = () => {
    list.innerHTML = rows.map((c, i) => `<div class="crow ${msel.has(i) ? 'sel' : ''}${i === sel && msel.size > 1 ? ' cur' : ''}" data-i="${i}" title="${esc(c.subject + '\n\n' + c.body)}">
      <span>${c.refs ? c.refs.split(', ').filter(Boolean).map((r) => `<span class="ref">${esc(r)}</span>`).join('') : ''}${hl(c.subject, input.value)}</span>
      <span class="mut">${hl(c.author, input.value)}</span><span class="mut">${fmt(c.time)}</span><span class="mut mono">${hl(c.short, input.value)}</span></div>`).join('') || '<div class="empty mut" style="padding:10px">No commits</div>';
    ensureVisible(list.querySelector('.sel'));
  };
  const loadFiles = debounce(async () => {
    const c = rows[sel];
    if (!c) { files.innerHTML = ''; rangeEl.classList.add('hidden'); return; }
    const picked = [...msel].filter((i) => rows[i]).sort((x, y) => x - y);
    range = null;
    if (pinned) {
      range = pinned;
      rangeEl.innerHTML = `<span>${esc(pinned.label)} · <b class="cnt">…</b></span><a href="#" class="range-off">✕</a>`;
      $('.range-off', rangeEl).onclick = (ev) => { ev.preventDefault(); pinned = null; loadFiles(); };
      rangeEl.classList.remove('hidden');
    } else if (cmp && picked.length === 1) {             // one commit of the branch: and back to all of its changes
      rangeEl.innerHTML = `<span>${esc(c.short)} alone · <b class="cnt">…</b></span><a href="#" class="range-all">all the changes → ${esc(cmp.other)}</a>`;
      $('.range-all', rangeEl).onclick = (ev) => { ev.preventDefault(); pinned = cmp; draw(); loadFiles(); };
      rangeEl.classList.remove('hidden');
    } else if (picked.length > 1) {                      // the list is newest first: the last picked is the oldest
      const newest = rows[picked[0]], oldest = rows[picked[picked.length - 1]];
      range = { head: newest.hash, base: fromParent ? `${oldest.hash}^` : oldest.hash, n: picked.length,
        newest, oldest };
      rangeEl.innerHTML = `<span>${picked.length} commits: <b>${esc(fromParent ? `${oldest.short}^` : oldest.short)}</b> → <b>${esc(newest.short)}</b></span>
        <label title="off: the changes of the oldest selected commit itself are left out (the difference between the two)"><input type="checkbox" ${fromParent ? 'checked' : ''}> with the oldest one's changes</label>`;
      $('input', rangeEl).onchange = (e) => { fromParent = e.target.checked; loadFiles(); };
      rangeEl.classList.remove('hidden');
    } else rangeEl.classList.add('hidden');
    const key = range ? `${range.base}..${range.head}` : c.hash;
    const list_ = await call('git_commit_files', range ? { pid, commit: range.head, base: range.base } : { pid, commit: c.hash });
    if ((range ? `${range.base}..${range.head}` : rows[sel]?.hash) !== key) return;
    const cnt = $('.cnt', rangeEl);                      // how many files it changes (a pull request's "Files changed")
    if (cnt) {
      const by = (st) => list_.filter((f) => f.status === st).length;
      cnt.textContent = `${list_.length} file${list_.length === 1 ? '' : 's'} changed`;
      cnt.title = `${by('added')} added, ${by('modified')} modified, ${by('deleted')} deleted`;
    }
    ftree = compactTree(pathTree(list_)); fcollapsed = new Set(); fsel = 0;
    drawFiles();
  }, 120);
  // F7 / F6 went on to another file of the commit: it is chosen here too
  const fshow = (rel) => {
    if (!files.isConnected) return;
    unfoldTo(fcollapsed, rel);
    frows = flatTree(ftree, fcollapsed);
    const i = frows.findIndex((x) => !x.dir && x.rel === rel);
    if (i >= 0) { fsel = i; drawFiles(true); }
  };
  // the files of the commit: folders as in the Commit panel; a folder row folds, a file row opens its diff
  const drawFiles = (focusSel) => {
    frows = flatTree(ftree, fcollapsed);
    fsel = Math.max(0, Math.min(fsel, frows.length - 1));
    const on = files.contains(document.activeElement) || focusSel;
    files.innerHTML = `<div class="tree">${frows.map((f, i) => `<div class="row ${f.dir ? '' : `st-${f.status}`} ${on && i === fsel ? 'sel' : ''}" data-i="${i}" style="padding-left:${4 + f.depth * 14}px">`
      + (f.dir ? `<span class="tw">${fcollapsed.has(f.rel) ? '▸' : '▾'}</span><span class="nm">${esc(f.name)}</span>`
        : `${ficon(f.name)}<span class="nm">${esc(f.name)}</span>`) + '</div>').join('')}</div>`;
    files.querySelectorAll('.row').forEach((el) => {
      el.onclick = (e) => {
        fsel = +el.dataset.i; const f = frows[fsel];
        // the list is redrawn on a click, so the browser sends no dblclick: the click count says it
        if (e.detail >= 2 && !f.dir) { openDiff(f, range ? range.head : rows[sel].hash, { list: frows.filter((x) => !x.dir), pid, base: range?.base, onFile: fshow }); return; }
        if (f.dir) { fcollapsed.has(f.rel) ? fcollapsed.delete(f.rel) : fcollapsed.add(f.rel); }
        drawFiles(true);
        if (!f.dir) diffFollow(f, range ? range.head : rows[sel].hash, { list: frows.filter((x) => !x.dir), pid, base: range?.base, onFile: fshow });
      };
    });
    if (on) ensureVisible(files.querySelector('.row.sel'));
  };
  const load = debounce(async () => {
    const my = ++gen;
    const r = await call('git_log', { pid, query: input.value, path: path || null, limit: 500, ...(cmp ? { ref: `${cmp.base}..HEAD` } : {}) });
    if (my !== gen) return;
    rows = r; sel = 0;
    if (want) {          // a commit to show (a click on a blame annotation): selected; not among the latest, searched for
      const i = rows.findIndex((c) => c.hash.startsWith(want) || want.startsWith(c.hash));
      if (i < 0 && !input.value) {
        input.value = want; $('.log-search', wrap).classList.remove('hidden'); want = null; load(); return;
      }
      sel = Math.max(0, i); want = null;
      list.focus();
    }
    msel = new Set([sel]); anchor = sel; draw(); loadFiles();
  }, 150);
  input.oninput = load;
  // the selection: a click picks one; Ctrl+click adds / removes one; Shift+click (or Shift+arrows) a range from the anchor
  const pick = (i, e = {}) => {
    pinned = null;
    if (e.shiftKey) { msel = new Set(); for (let k = Math.min(anchor, i); k <= Math.max(anchor, i); k++) msel.add(k); }
    else if (e.ctrlKey || e.metaKey) {
      if (msel.has(i) && msel.size > 1) msel.delete(i); else msel.add(i);
      anchor = i;
    } else { msel = new Set([i]); anchor = i; }
    sel = i; draw(); loadFiles();
  };
  list.onclick = (e) => { const r = e.target.closest('.crow'); if (r) pick(+r.dataset.i, e); };
  // the commit's context menu: compare it with main / any branch - the difference, or what its line changed since
  // they parted (as a pull request shows it)
  const compare = async (c, other, sinceFork) => {
    let base = other;
    if (sinceFork) {
      base = await call('git_merge_base', { pid, a: other, b: c.hash });
      if (!base) return toast(`${other} and ${c.short} have no common history`);
    }
    pinned = { head: c.hash, base, label: sinceFork ? `${c.short}: changes since ${other} (from ${base.slice(0, 8)}, as a pull request)` : `${other} ↔ ${c.short}` };
    loadFiles();
  };
  const pickBranch = (title, then) => call('git_branches', { pid }).then((data) => {
    let all = false;
    picker({
      title, placeholder: 'branch', allowEmpty: true, delay: 0,
      source: (q) => shownBranches(q ? rankBranches(q, camelFilter(q, [...data.local, ...data.remote], (b) => b.name, false)) : [...data.local, ...data.remote], all, q),
      render: (b, q) => (b.kind === 'more' ? moreRow(b) : `<span class="nm">${hl(b.name, q)}</span><span class="ex">${b.subject ? esc(b.subject) : ''}</span>`),
      accept: (b) => { if (b.kind === 'more') all = true; else then(b.name); },
    });
  });
  list.oncontextmenu = async (e) => {
    const r = e.target.closest('.crow');
    if (!r) return;
    e.preventDefault();
    const i = +r.dataset.i, c = rows[i];
    if (!msel.has(i)) pick(i);
    const main = await call('git_default_branch', { pid }).catch(() => null);
    contextMenu([
      ...(main ? [{ title: `Compare with ${main}`, run: () => compare(c, main, false) },
        { title: `Changes since ${main} (as a pull request)`, run: () => compare(c, main, true) }, '-'] : []),
      { title: 'Compare with Branch…', run: () => pickBranch(`Compare ${c.short} with`, (b) => compare(c, b, false)) },
      { title: 'Changes Since Branch…', run: () => pickBranch(`Changes of ${c.short} since`, (b) => compare(c, b, true)) },
      '-',
      { title: 'Copy Hash', run: () => navigator.clipboard.writeText(c.hash).then(() => status(`Copied ${c.short}`)) },
    ], { x: e.clientX, y: e.clientY });
  };
  const keys = (e) => {
    if (e.key === 'ArrowDown') pick(Math.min(rows.length - 1, sel + 1), { shiftKey: e.shiftKey });
    else if (e.key === 'ArrowUp') pick(Math.max(0, sel - 1), { shiftKey: e.shiftKey });
    else if (e.key === 'Enter' || e.key === 'ArrowRight') { files.focus(); fsel = Math.max(0, frows.findIndex((f) => !f.dir)); drawFiles(true); }
    else return;
    e.preventDefault();
  };
  input.onkeydown = keys;
  list.onkeydown = keys;
  // on the container: a click redraws the rows, so the second click of a double click lands on a new row
  files.onkeydown = (e) => {
    const f = frows[fsel];
    if (e.key === 'ArrowDown') fsel = Math.min(frows.length - 1, fsel + 1);
    else if (e.key === 'ArrowUp') fsel = Math.max(0, fsel - 1);
    else if (e.key === 'Enter' && f && !f.dir) { openDiff(f, range ? range.head : rows[sel].hash, { list: frows.filter((x) => !x.dir), pid, base: range?.base, onFile: fshow }); e.preventDefault(); return; }
    else if ((e.key === 'Enter' || e.key === 'ArrowRight') && f?.dir && fcollapsed.has(f.rel)) fcollapsed.delete(f.rel);
    else if ((e.key === 'Enter' || e.key === 'ArrowLeft') && f?.dir && !fcollapsed.has(f.rel)) fcollapsed.add(f.rel);
    else if (e.key === 'ArrowLeft') {
      const up = frows.slice(0, fsel).map((x, i) => [x, i]).reverse().find(([x]) => x.dir && x.depth < (f?.depth ?? 0));
      if (up) fsel = up[1]; else { list.focus(); e.preventDefault(); return; }
    } else return;
    e.preventDefault();
    drawFiles(true);
  };
  // the search field shows on Ctrl+F in the panel (a key of its own, see panelKeys), Esc hides it and drops the filter
  const bar = $('.log-search', wrap);
  wrap._keys = {
    'Ctrl+F': () => { bar.classList.remove('hidden'); input.focus(); input.select(); },
    Escape: () => {
      if (document.activeElement !== input) return hideBottom();
      bar.classList.add('hidden');
      if (input.value) { input.value = ''; load(); }
      list.focus();
    },
  };
  load();
  list.focus();
}

// ------------------------------------------------------------------------------------------- agent: editor commands
on['agent.command'] = async (d) => {
  let result = null;
  if (d.command.startsWith('ide.')) {
    try { result = await host.agentCommand(d.command, d.args || {}); } catch (e) { result = { error: e.message }; }
    call('view_result', { cid: d.id, result }).catch(() => {});
    return;
  }
  try {
    const a = d.args || {};
    if (d.command === 'editor.show') {
      result = await showStep(a);
    } else if (d.command === 'editor.clear') {
      for (const t of S.tabs.values()) t.editor?.clearHighlights(d.args?.id);
      result = { cleared: true };
    }
  } catch (e) { result = { error: e.message }; }
  call('view_result', { cid: d.id, result }).catch(() => {});
};
on.focus = () => window.focus();
on.projects = (snap) => {
  // a project opened elsewhere (the Open dialog, `nspace ide <folder>` again) becomes the active one: follow it
  const prevActive = S.snap?.active_project;
  S.snap = { ...S.snap, ...snap };
  const follow = snap.active_project && snap.active_project !== prevActive && snap.active_project !== S.project;
  if (follow || !S.project || !snap.projects.some((p) => p.id === S.project)) {
    setProject(snap.active_project, false);
    host.fire('project', host.d.project());
  }
  renderProjects(); renderLeft(); updateBranch();
};
on.service = (s) => {
  showService(s);
  notes?.reload();
  if (s.state === 'connected') {
    host.loadAll().catch(fail);
    checkSecrets();
  }
  refreshProblems();
};
// secrets the plugins declared and nobody has set yet (a new plugin, a fresh machine): ask now
function checkSecrets() {
  call('secrets_list').then((r) => askSecrets(r.secrets.filter((x) => !x.set && !x.optional))).catch(() => {});
}
on['plugin.event'] = (ev) => host.onServiceEvent(ev).catch(fail);
$('#st-problems').onclick = () => problemsList();
on['service.event'] = (ev) => {
  if (ev.topic === 'secrets.needed') askSecrets(ev.data.secrets || [], ev.data.reason || '');
  if (ev.topic === 'code.index.idle') $('#st-index').textContent = '';
  if (ev.topic === 'problems.changed') refreshProblems();
  if (ev.topic === 'scheduler.run' && tasksView) tasksView.refresh(ev.data || {});
  if (ev.topic === 'code.lsp.status') $('#st-index').textContent = `${ev.data.server}: ${ev.data.state}`;
};
on.diagnostics = (d) => {
  S.diags.set(d.path, d.items);
  const t = S.tabs.get(d.path);
  if (t?.editor) t.editor.setDiagnostics(d.items);
  if (S.active === d.path) showDiagCount(d.items);
};
function showDiagCount(items) {
  const e = (items || []).filter((d) => d.severity === 'error').length, w = (items || []).filter((d) => d.severity === 'warning').length;
  $('#st-diag').textContent = e || w ? `${e ? `⛔ ${e}` : ''} ${w ? `⚠ ${w}` : ''}`.trim() : '';
}

// ------------------------------------------------------------------------------------------- voice: a toggle, not a held key
on.voice = (v) => showVoice(v);
on.speech = (s) => { if (s.state === 'speaking') cue.stop(); $('#st-voice').classList.toggle('speaking', s.state === 'speaking'); $('#st-speak-x').hidden = s.state !== 'speaking'; host.fire('speech', s); if (s.state === 'speaking' && S.voice?.state !== 'recording') $('#st-voice').textContent = '🔊'; else if (S.voice?.state !== 'recording') showVoice(S.voice || { state: 'idle' }); };
// Voice cues: two notes when the microphone turns on, two short beeps when the recording goes to the agent, and two
// slower beeps every 3 s while the user waits for the answer (until the agent speaks, a new recording, a cancel, an
// empty transcript or 3 minutes).
const cue = {
  audio: {},
  play(name) {
    try {
      const a = this.audio[name] || (this.audio[name] = new Audio(`/assets/sounds/${name}.ogg`));
      a.currentTime = 0; a.play().catch(() => {});
    } catch (e) { /* no audio: silent */ }
  },
  wait() {
    this.stop();
    const t0 = Date.now();
    this.timer = setInterval(() => { if (Date.now() - t0 > 180000) this.stop(); else this.play('waiting'); }, 3000);
  },
  stop() { clearInterval(this.timer); this.timer = null; },
};
// While the user speaks, what they point at: each click, selection and move in a list, with its time; the speech
// service puts [1], [2]... into the words said at that moment and describes each one under the message.
const pointing = {
  marks: [], on: false, last: '',
  start() {
    this.marks = []; this.last = ''; this.on = true;
  },
  stop() { this.on = false; const m = this.marks; this.marks = []; return m; },
  // a plugin's view says what the user clicked in it (the visualizer: a block, a link, a message of the scene),
  // while they speak: it goes to the agent with their words, as an editor click does
  mark(what) {
    if (!this.on || !what) return false;
    this.marks.push({ at: Date.now() / 1000, context: { ...viewContext(), ...what } });
    if (this.marks.length > 30) this.marks.shift();
    return true;
  },
  note(e) {
    if (!this.on) return;
    const at = Date.now() / 1000;
    setTimeout(() => {            // after the click has done its work (the selection moved, the tab opened)
      if (!this.on) return;
      const context = viewContext();
      const target = e?.target;
      const words = target && !target.closest?.('.cm-editor') ? (target.innerText || target.textContent || '').trim().replace(/\s+/g, ' ') : '';
      if (words && words.length <= 160) context.clicked = words;
      const key = JSON.stringify(context);
      if (key === this.last) return;                  // the same place again: one mark
      this.last = key;
      this.marks.push({ at, context });
      if (this.marks.length > 30) this.marks.shift();
    }, 60);
  },
};
document.addEventListener('pointerup', (e) => { if (!$('#status')?.contains?.(e.target)) pointing.note(e); }, true);
document.addEventListener('keyup', (e) => {
  if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End'].includes(e.key) || (e.shiftKey && e.key.startsWith('Arrow'))) pointing.note(null);
}, true);
function voiceCues(prev, v) {
  if (prev?.state !== 'recording' && v.state === 'recording') pointing.start();
  else if (prev?.state === 'recording' && v.state !== 'recording') pointing.stop();
  if (!prev) return;                                  // the first state, at the start: no sound
  const was = prev.state, now = v.state;
  if (now === 'recording' && was !== 'recording') { cue.stop(); cue.play('mic-on'); }
  else if ((now === 'sending' || now === 'transcribing') && was === 'recording') { cue.play('sent'); if (!v.dictation) cue.wait(); }
  else if (now === 'idle' && was === 'recording') cue.stop();                          // cancelled
  else if (now === 'idle' && (was === 'sending' || was === 'transcribing') && !v.heard) {     // nothing heard
    cue.stop();
    status(v.skipped === 'too short' ? 'The recording was too short: nothing was sent' : 'No speech recognized: nothing was sent');
  }
}
function showVoice(v) {
  voiceCues(S.voice, v);
  S.voice = v;
  host.fire('voice', v);            // plugins: the Agents chat shows the message as it is being recognized
  const el = $('#st-voice');
  $('#st-voice-x').hidden = v.state !== 'recording';
  clearInterval(S.voiceTimer);
  el.classList.toggle('rec', v.state === 'recording');
  if (v.state === 'recording') {
    const t0 = Date.now() - (v.seconds || 0) * 1000;
    const draw = () => { const s = Math.floor((Date.now() - t0) / 1000); el.textContent = `● REC ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} → ${v.session?.name || ''}`; };
    draw(); S.voiceTimer = setInterval(draw, 500);
    el.title = 'Ctrl+R: send to the agent · Ctrl+Shift+R or Esc: cancel';
  } else if (v.state === 'sending' || v.state === 'transcribing') {
    el.textContent = '… recognizing'; el.title = '';
  } else {
    el.textContent = v.heard ? `🎤 “${v.heard.length > 40 ? v.heard.slice(0, 40) + '…' : v.heard}”` : '🎤';
    el.title = 'Ctrl+R: talk to the agent (also Ctrl+Alt+Space) · Alt+Shift+A: choose the session';
    if (v.heard) setTimeout(() => { if (S.voice === v) { v.heard = ''; showVoice(v); } }, 8000);
  }
}
// Where the user is looking, for the agent (voice): the open editor's place, and the window that has the focus when it
// is not the editor - a panel, a tool or plugin window, a diff. A window describes itself with `el.nsContext()` (any
// element: the nearest one above the focus answers); a plugin view without it is named by its title.
function viewContext() {
  const t = S.tabs.get(S.active);
  const out = {};
  if (t?.editor) {
    const c = t.editor.cursor();
    Object.assign(out, { file: t.path, line: c.line, col: c.col, selection: c.selection || null, visible: t.editor.visibleLines() });
  }
  const focus = focusContext(t);
  if (focus) out.focus = focus;
  return out;
}
function focusContext(t) {
  const a = document.activeElement;
  for (let el = a; el && el !== document.body; el = el.parentElement) {
    if (typeof el.nsContext === 'function') {
      try { const c = el.nsContext(); if (c) return c; } catch (e) { console.error('nsContext', e); }
    }
    if (el.matches?.('.view[data-view]')) {
      const v = host?.dock?.views?.get?.(el.dataset.view);
      const sel = String(window.getSelection?.() || '').trim();
      return { panel: v?.title || el.dataset.view, ...(sel ? { selected_text: sel.slice(0, 2000) } : {}) };
    }
  }
  if (t?.diff?.cursor) {                                  // a diff tab: which change, which side, where
    const c = t.diff.cursor();
    return { panel: `diff ${t.title || ''}`, file: t.source?.rel || t.path,
      compares: t.diffCommit ? `${t.diffBase || `${t.diffCommit}^`}..${t.diffCommit}` : 'uncommitted changes (HEAD..working copy)',
      side: c.side === 'a' ? 'left (before)' : 'right (after)', line: c.line, ...(c.word ? { word: c.word } : {}) };
  }
  return null;
}
function voiceCancel() {
  if (S.voice?.state !== 'recording') return;
  call('voice_cancel').then(showVoice).catch(fail);
  status('Recording cancelled: nothing was sent');
}
// the agent's speech only: stop it, start nothing
function speechStop() { $('#st-speak-x').hidden = true; return call('speech_stop').catch(fail); }
async function voiceToggle() {
  if (notes?.winVoice(S.voice?.state === 'recording')) return;    // a note's window shown: into that note
  const marks = S.voice?.state === 'recording' ? pointing.stop() : undefined;
  try { showVoice(await call('voice_toggle', { context: viewContext(), ...(marks ? { marks } : {}) })); } catch (e) {
    const m = e.message || '';
    if (/no agent session/.test(m)) { status(m, true); chooseSession(); } else if (/speech-missing/.test(m)) {
      speechInstallDialog(m.replace(/^.*speech-missing:\s*/, ''));
    } else if (/speech-installing/.test(m)) status(m.replace(/^.*speech-installing:\s*/, 'Voice: '), true);
    else fail(e);
  }
}
// voice on a machine without its packages: one question, then the service installs them and the models (a few
// minutes, about 1 GB the first time) and turns voice on; the status line shows how it goes
function speechInstallDialog(missing) {
  const el = document.createElement('div');
  el.className = 'popup';
  el.innerHTML = `<div class="dialog"><div><b>Voice is not installed here</b><br>
    <span class="mut">Missing: ${esc(missing || 'the speech packages')}. nspace installs them into its Python and downloads
    the speech recognition and voice models: a few minutes and about 1 GB the first time. Voice turns on by itself when done.</span></div>
    <div class="btns"><button class="btn" data-a="no">Cancel</button><button class="btn pri" data-a="yes">Install</button></div></div>`;
  overlay(el);
  $('[data-a=no]', el).onclick = () => closePopup();
  $('[data-a=yes]', el).onclick = () => {
    closePopup();
    status('Voice: installing…', true);
    call('speech_install').catch(fail);
  };
  $('[data-a=yes]', el).focus();
}
on.speech_install = (d) => {
  if (d.line) status(`Voice: installing… ${d.line.length > 90 ? `${d.line.slice(0, 90)}…` : d.line}`, true);
  if (d.done) {
    if (d.ok) { status('Voice is installed: the models are loading. Ctrl+R to talk'); toast('Voice is installed'); }
    else { status(`Voice: ${d.error || 'the installation failed'}`, true); toast(`Voice: ${d.error || 'the installation failed'}`); }
  }
};
async function chooseSession() {
  const rows = await call('agent_sessions');
  picker({
    title: 'Agent session for voice', allowEmpty: true, hint: 'no sessions: start Claude Code with the nspace hooks',
    source: (q) => rows.filter((r) => !q || `${r.name || ''} ${r.id} ${r.cwd || ''}`.toLowerCase().includes(q.toLowerCase())),
    render: (r, q) => `<span class="nm">${hl(r.name || r.id.slice(0, 8), q)}</span><span class="ex">${esc(r.cwd || '')} · ${esc(r.status || '')}${r.in_project ? ' · this project' : ''}</span>`,
    accept: (r) => call('set_agent_session', { session_id: r.id }).then((v) => status(`Voice goes to ${r.name || r.id.slice(0, 8)}`)),
  });
}

function showService(s) {
  S.svc = s;
  $('#service').textContent = s.state === 'connected' ? '● nspace' : s.state === 'starting' ? '◌ nspace starting' : '○ nspace offline';
  $('#service').title = s.state === 'connected' ? `connected: ${s.url}` : `code navigation needs the nspace service (${s.error || ''}); text and file search work locally`;
}

// ------------------------------------------------------------------------------------------- actions and keys
const THEMES = ['darcula', 'dark-plus', 'monokai', 'nord', 'light'];
function setTheme(name) {
  if (!THEMES.includes(name)) throw new Error(`no color scheme ${name} (${THEMES.join(', ')})`);
  document.documentElement.dataset.theme = name;
  try { localStorage.setItem('nspace-theme', name); } catch (e) { /* */ }
  call('settings', { theme: name }).catch(() => {});
  host?.fire('appearance', appearance.get());
}

// ------------------------------------------------------------------------------------------- appearance: fonts
// Two sizes: the text windows (editors, diffs: --ed-*) and the rest (tree, git, panels, menus: --ui-*). CSS variables on
// <html>, kept in the settings and in localStorage (index.html applies them before the first paint).
const MONO_FONTS = ['JetBrains Mono', 'Cascadia Code', 'Cascadia Mono', 'Fira Code', 'Source Code Pro', 'Hack', 'Iosevka',
  'IBM Plex Mono', 'Ubuntu Mono', 'Roboto Mono', 'DejaVu Sans Mono', 'Consolas', 'Lucida Console', 'Courier New', 'Menlo'];
const UI_FONTS = ['Segoe UI', 'Segoe UI Variable Text', 'Inter', 'Roboto', 'Noto Sans', 'Open Sans', 'Ubuntu', 'Arial', 'Tahoma',
  'Verdana', 'Calibri', 'JetBrains Mono', 'Consolas'];
const APPEARANCE_DEFAULT = { editorFont: 'JetBrains Mono', editorSize: 13.5, lineHeight: 1.55, uiFont: 'Segoe UI', uiSize: 13 };
const fontStack = (name, mono) => `${name ? `"${String(name).replace(/["\\;{}]/g, '')}", ` : ''}${mono ? 'Consolas, "Cascadia Mono", Menlo, monospace' : '-apple-system, "Segoe UI", system-ui, sans-serif'}`;
// installed or not: a font that is missing renders with the fallback, so the widths match it
function fontInstalled(name) {
  const c = fontInstalled.c || (fontInstalled.c = document.createElement('canvas').getContext('2d'));
  const text = 'mmmmmmmmmlli10OO@#';
  return ['monospace', 'serif', 'sans-serif'].some((f) => {
    c.font = `40px ${f}`; const w0 = c.measureText(text).width;
    c.font = `40px "${name}", ${f}`; return c.measureText(text).width !== w0;
  });
}
const appearance = {
  cur: { ...APPEARANCE_DEFAULT },
  get() { return { ...this.cur, theme: document.documentElement.dataset.theme }; },
  themes: () => THEMES.slice(),
  fonts: (mono) => (mono ? MONO_FONTS : UI_FONTS).filter(fontInstalled),
  apply(a) {
    const num = (v, lo, hi, d) => { const n = +v; return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d; };
    const c = this.cur = {
      editorFont: String(a.editorFont ?? APPEARANCE_DEFAULT.editorFont).slice(0, 80),
      editorSize: num(a.editorSize, 8, 40, APPEARANCE_DEFAULT.editorSize),
      lineHeight: num(a.lineHeight, 1, 2.5, APPEARANCE_DEFAULT.lineHeight),
      uiFont: String(a.uiFont ?? APPEARANCE_DEFAULT.uiFont).slice(0, 80),
      uiSize: num(a.uiSize, 9, 28, APPEARANCE_DEFAULT.uiSize),
      // a plugin's window (view id -> px): its own font size; none: the interface's (text in it: the editor's)
      views: Object.fromEntries(Object.entries(a.views || {}).filter(([k, v]) => k && Number.isFinite(+v))
        .map(([k, v]) => [String(k).slice(0, 80), Math.min(40, Math.max(8, +v))])),
    };
    const st = document.documentElement.style;
    st.setProperty('--ed-font', fontStack(c.editorFont, true));
    st.setProperty('--ed-size', `${c.editorSize}px`);
    st.setProperty('--ed-lh', String(c.lineHeight));
    st.setProperty('--ui-font', fontStack(c.uiFont, false));
    st.setProperty('--ui-size', `${c.uiSize}px`);
    let vs = document.getElementById('view-fonts');
    if (!vs) { vs = document.createElement('style'); vs.id = 'view-fonts'; document.head.appendChild(vs); }
    // a screen (another view of the whole window) is 'screen:<id>'
    vs.textContent = Object.entries(c.views).map(([id, px]) => (id.startsWith('screen:')
      ? `#screen > .screen[data-screen="${CSS.escape(id.slice(7))}"] { font-size: ${px}px; }`
      : `.view[data-view="${CSS.escape(id)}"] { font-size: ${px}px; --ed-size: ${px}px; }`)).join('\n');
    try { localStorage.setItem('nspace-appearance', JSON.stringify(c)); } catch (e) { /* */ }
    // CodeMirror measures lines once; a new font means a new measure
    for (const t of S.tabs.values()) { try { t.editor?.view?.requestMeasure(); } catch (e) { /* */ } }
    return c;
  },
  set(patch = {}) {
    const p = { ...patch };
    if (p.theme) { setTheme(p.theme); delete p.theme; }
    if ('reset' in p) { delete p.reset; Object.assign(p, APPEARANCE_DEFAULT, { views: {} }); }
    if (!Object.keys(p).length) return this.get();
    const c = this.apply({ ...this.cur, ...p });
    call('settings', { appearance: c }).catch(() => {});
    host?.fire('appearance', this.get());
    return this.get();
  },
};
try { const a = JSON.parse(localStorage.getItem('nspace-appearance') || 'null'); if (a) appearance.apply(a); } catch (e) { /* */ }
// a plugin window's font: Ctrl+wheel over it, Settings -> Appearance; d 0: back to the interface's size
function viewFontSize(id, d, el) {
  const views = { ...appearance.cur.views };
  if (d === 0) delete views[id];
  else {
    const now = views[id] ?? parseFloat(getComputedStyle(el || document.body).fontSize) ?? appearance.cur.uiSize;
    views[id] = Math.min(40, Math.max(8, Math.round((now + d * 0.5) * 2) / 2));
  }
  appearance.set({ views });
  const v = id.startsWith('screen:') ? screens.list().find((x) => `screen:${x.id}` === id) : dock.views.get(id);
  status(`${v?.title || id}: font ${views[id] ? `${views[id]}px` : v?.fontSize ? `${v.fontSize}px (the plugin's)` : 'as the interface'}`);
}
function fontSize(which, d) {
  const k = which === 'ui' ? 'uiSize' : 'editorSize';
  const v = d === 0 ? APPEARANCE_DEFAULT[k] : Math.round((appearance.cur[k] + d * 0.5) * 2) / 2;
  appearance.set({ [k]: v });
  status(`${which === 'ui' ? 'Interface' : 'Editor'} font ${appearance.cur[k]}px`);
}
function appearanceSection(el) {
  const a = appearance.get();
  const opts = (list, cur) => [...new Set([cur, ...list])].map((f) => `<option${f === cur ? ' selected' : ''}>${esc(f)}</option>`).join('');
  el.innerHTML = `<div class="set-page">
    <div class="set-grid">
      <label>Color scheme</label><select data-k="theme">${THEMES.map((t) => `<option${t === a.theme ? ' selected' : ''}>${t}</option>`).join('')}</select>
      <div class="set-sec">Text windows (editors, diffs)</div>
      <label>Font</label><span><select data-k="editorFont">${opts(appearance.fonts(true), a.editorFont)}</select>
        <input data-k="editorFont" data-custom placeholder="or type a font name" value=""></span>
      <label>Size</label><span><input data-k="editorSize" type="number" min="8" max="40" step="0.5" value="${a.editorSize}"> px
        <span class="mut">Ctrl+wheel in the editor, Ctrl+Alt+= / Ctrl+Alt+-</span></span>
      <label>Line height</label><input data-k="lineHeight" type="number" min="1" max="2.5" step="0.05" value="${a.lineHeight}">
      <div class="set-sec">Tool windows (project tree, git, panels, menus)</div>
      <label>Font</label><span><select data-k="uiFont">${opts(appearance.fonts(false), a.uiFont)}</select>
        <input data-k="uiFont" data-custom placeholder="or type a font name" value=""></span>
      <label>Size</label><span><input data-k="uiSize" type="number" min="9" max="28" step="0.5" value="${a.uiSize}"> px
        <span class="mut">Ctrl+Alt+Shift+= / Ctrl+Alt+Shift+-</span></span>
    </div>
    <div class="set-grid set-views">
      <div class="set-sec">Plugin windows <span class="mut">(empty: as the tool windows; Ctrl+wheel over a window)</span></div>
      ${[...dock.views.values()].sort((x, y) => String(x.title).localeCompare(String(y.title))).map((v) =>
        `<label>${esc(v.title || v.id)}</label><span><input data-view="${esc(v.id)}" type="number" min="8" max="40" step="0.5"
          placeholder="${a.uiSize}" value="${a.views?.[v.id] ?? ''}"> px</span>`).join('')}
      ${screens.list().length ? `<div class="set-sec">Screens <span class="mut">(empty: the plugin's size; Ctrl+wheel over a screen)</span></div>` : ''}
      ${screens.list().map((v) => `<label>${esc(v.title || v.id)}</label><span><input data-view="screen:${esc(v.id)}" type="number"
          min="8" max="40" step="0.5" placeholder="${v.fontSize || a.uiSize}" value="${a.views?.[`screen:${v.id}`] ?? ''}"> px</span>`).join('')}
    </div>
    <div class="set-prev"><div class="mut">Preview</div><pre class="set-code">public CompletableFuture&lt;Reply&gt; onPing(Ping m) {
    return CompletableFuture.supplyAsync(() -&gt; handle(m), pool); // 0O 1lI {}[]
}</pre></div>
    <div class="btns"><button class="btn" data-a="reset">Reset fonts</button></div></div>`;
  const preview = () => { const pre = $('.set-code', el); pre.style.fontFamily = 'var(--ed-font)'; pre.style.fontSize = 'var(--ed-size)'; pre.style.lineHeight = 'var(--ed-lh)'; };
  preview();
  el.addEventListener('input', (e) => {
    const t = e.target, k = t.dataset?.k;
    if (t.dataset?.view) {
      const views = { ...appearance.cur.views };
      if (t.value === '') delete views[t.dataset.view]; else if (+t.value >= 8 && +t.value <= 40) views[t.dataset.view] = +t.value; else return;
      appearance.set({ views });
      return;
    }
    if (!k) return;
    if (t.dataset.custom !== undefined && !t.value.trim()) return;
    appearance.set({ [k]: t.type === 'number' ? +t.value : t.value.trim() });
  });
  el.addEventListener('change', (e) => { if (e.target.tagName === 'SELECT') { const c = el.querySelector(`input[data-custom][data-k="${e.target.dataset.k}"]`); if (c) c.value = ''; } });
  $('[data-a=reset]', el).onclick = () => { appearance.set({ reset: true }); appearanceSection(el); };
}
// Settings -> Languages: which plugin's language server serves a language (two Java servers, a custom one), and the
// custom servers (a command to run: no plugin to write; lang_custom registers them)
async function languagesSection(el) {
  if (S.svc?.state !== 'connected') { el.innerHTML = '<div class="mut">Languages need the nspace service (not connected)</div>'; return; }
  let data = await call('languages');
  el.classList.add('langs');
  const custom = () => (data.custom || []).map((c, i) => `<div class="lc-row" data-i="${i}">
      <input data-f="id" placeholder="id" value="${esc(c.id || '')}">
      <input data-f="language" placeholder="language (java)" value="${esc(c.language || '')}">
      <input data-f="title" placeholder="title" value="${esc(c.title || '')}">
      <input data-f="extensions" placeholder=".java .jav" value="${esc((c.extensions || []).join(' '))}">
      <input data-f="command" class="wide" placeholder="command and arguments: {root}, {data}" value="${esc((c.command || []).map((a) => (/\s/.test(a) ? `"${a}"` : a)).join(' '))}">
      <button class="btn" data-a="rm" title="Remove">✕</button></div>`).join('');
  // the provider a language gets with no choice: the plugin registered last, before a custom one
  const defOf = (l) => ([...l.providers].reverse().find((p) => !p.owner.startsWith('custom:')) || l.providers[0])?.owner || '';
  const draw = () => {
    el.innerHTML = `<div class="set-page">
    <div class="set-grid">${data.languages.map((l) => `<label>${esc(l.name)}</label><span>
        <select data-lang="${esc(l.name)}" data-def="${esc(defOf(l))}">
        ${l.providers.map((p) => `<option value="${esc(p.owner)}" ${l.active === p.owner ? 'selected' : ''}>${esc(p.title)}${p.owner === defOf(l) ? ' (default)' : ''}${p.lsp ? '' : ' (no server: index only)'}</option>`).join('')}</select>
        <span class="mut">${esc(l.providers.find((p) => p.owner === l.active)?.extensions.join(' ') || '')}</span></span>`).join('')}
      <div class="set-sec">Custom language servers</div>
    </div>
    <div class="lc">${custom()}</div>
    <div class="mut">A server for any language: the command speaks LSP on stdin/stdout. Then pick it above for its language.</div>
    <div class="btns"><button class="btn" data-a="add">Add server</button><span class="grow"></span>
      <button class="btn" data-a="save">Save servers</button></div></div>`;
    el.querySelectorAll('select[data-lang]').forEach((sel) => {
      sel.onchange = async () => {
        const r = await call('language_choose', { language: sel.dataset.lang, provider: sel.value === sel.dataset.def ? null : sel.value });
        data.languages = r.languages;
        status(`${sel.dataset.lang}: ${sel.selectedOptions[0].textContent.trim()} (its servers restart)`);
      };
    });
    $('[data-a=add]', el).onclick = () => { read(); data.custom = [...(data.custom || []), { id: '', language: '', command: [] }]; draw(); };
    el.querySelectorAll('[data-a=rm]').forEach((b) => { b.onclick = () => { read(); data.custom.splice(+b.closest('.lc-row').dataset.i, 1); draw(); }; });
    $('[data-a=save]', el).onclick = async () => {
      read();
      const servers = data.custom.filter((c) => c.id && c.language && c.command.length);
      const r = await call('language_custom', { servers });
      data = { languages: r.languages, custom: r.custom };
      draw(); status('Custom language servers saved');
    };
  };
  // a command line into argv: spaces split, quotes keep spaces
  const argv = (s) => (s.match(/"[^"]*"|\S+/g) || []).map((a) => a.replace(/^"|"$/g, ''));
  const read = () => {
    el.querySelectorAll('.lc-row').forEach((row) => {
      const c = data.custom[+row.dataset.i], f = (k) => $(`[data-f=${k}]`, row).value.trim();
      Object.assign(c, { id: f('id'), language: f('language').toLowerCase(), title: f('title') || undefined,
        extensions: f('extensions').split(/[\s,]+/).filter(Boolean).map((x) => (x.startsWith('.') ? x : `.${x}`)),
        command: argv(f('command')) });
    });
  };
  draw();
}

// Settings -> Secrets: the plugins' API tokens - names and state only, a value is typed in (never shown)
async function secretsSection(el) {
  let data;
  try { data = await call('secrets_list'); } catch (e) { el.innerHTML = `<div class="mut">${esc(e.message || e)}</div>`; return; }
  const fmt = (t) => (t ? new Date(t * 1000).toLocaleString() : '');
  el.innerHTML = `<div class="set-page">
    ${data.secrets.length ? '' : '<div class="mut">No plugin declares a secret yet.</div>'}
    <div class="sec-list">${data.secrets.map((x, i) => `<div class="sec-item" data-i="${i}">
      <span class="nm">${x.set ? '🔒' : '○'} ${esc(x.name)}</span>
      <span class="mut">${esc(x.title !== x.name ? x.title : '')}${x.plugins.length ? ` · ${esc(x.plugins.join(', '))}` : ''} · ${x.set ? `set ${esc(fmt(x.updated))}` : (x.optional ? 'not set (optional)' : 'missing')}</span>
      <button class="btn" data-a="set">${x.set ? 'Replace…' : 'Set…'}</button>${x.set ? '<button class="btn" data-a="rm">Remove</button>' : ''}</div>`).join('')}</div>
    <div class="mut">Encrypted in ${esc(data.dir)}: by Windows for your login, elsewhere with a key in the OS keyring.</div></div>`;
  el.querySelectorAll('.sec-item').forEach((row) => {
    const x = data.secrets[+row.dataset.i];
    $('[data-a=set]', row).onclick = () => { S.secretAsked?.delete(x.name); askSecrets([x]); };
    const rm = $('[data-a=rm]', row);
    if (rm) rm.onclick = async () => {
      if (!(await confirmDialog(`Remove the secret ${x.name}? Plugins that use it will ask for it again.`, 'Remove'))) return settingsDialog('secrets');
      await call('secret_delete', { name: x.name }); status(`Removed ${x.name}`); settingsDialog('secrets');
    };
  });
}

// ------------------------------------------------------------------------------------------- scheduled tasks
// File -> Scheduled Tasks: the service's schedules (each plugin's), their runs and what each handler said; a failed
// run's error and traceback. The red light in the status line's corner: problems (failed / unhandled / overdue tasks).
const fmtT = (t) => (t ? new Date(t * 1000).toLocaleString(undefined, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
const dur = (r) => (r.finished_at && r.started_at ? `${Math.max(0, r.finished_at - r.started_at).toFixed(r.finished_at - r.started_at < 10 ? 2 : 0)} s` : '');
const runBadge = (st) => `<span class="run-st ${esc(st || '')}">${esc(st || 'never')}</span>`;
let tasksView = null;      // the open dialog: {refresh(run)}
async function scheduledTasks(select = {}) {
  const el = document.createElement('div');
  el.className = 'popup wide tasks';
  el.innerHTML = `<div class="head"><span class="title">Scheduled Tasks</span><span class="grow"></span>
      <button class="btn" data-a="close">Close</button></div>
    <div class="tk-wrap"><div class="tk-list" tabindex="0"></div><div class="tk-main"></div></div>`;
  overlay(el, () => { tasksView = null; });
  $('[data-a=close]', el).onclick = () => closePopup();
  const list = $('.tk-list', el), main = $('.tk-main', el);
  let rows = [], cur = select.schedule || null, run = select.run || null;
  const drawList = () => {
    list.innerHTML = rows.length ? rows.map((r) => `<div class="tk-row${r.name === cur ? ' sel' : ''}${r.active ? '' : ' off'}" data-n="${esc(r.name)}">
        <div class="tk-name">${runBadge(r.running ? 'running' : r.last_status)} ${esc(r.name)}</div>
        <div class="mut">${esc(r.spec || '')}${r.enabled ? '' : ' · off'}${r.active ? '' : ' · its plugin is not loaded'}</div></div>`).join('')
      : '<div class="mut" style="padding:10px">No scheduled tasks: plugins declare them (ctx.schedule)</div>';
    list.querySelectorAll('.tk-row').forEach((x) => { x.onclick = () => { cur = x.dataset.n; run = null; drawList(); drawMain().catch(fail); }; });
  };
  const drawMain = async () => {
    const r = rows.find((x) => x.name === cur);
    if (!r) { main.innerHTML = '<div class="mut" style="padding:10px">Choose a task</div>'; return; }
    let runs = [], runsErr = '';
    try { runs = await call('schedule_runs', { name: r.name, limit: 100 }); } catch (e) { runsErr = e.message || String(e); }
    if (!run && runs[0] && ['error', 'interrupted', 'no-handlers'].includes(runs[0].status)) run = runs[0].id;
    main.innerHTML = `<div class="tk-head"><div class="tk-title">${esc(r.name)}</div>
        <div class="tk-props">
          <span>Schedule</span><b>${esc(r.spec || '')}</b>
          <span>Declared by</span><b>${esc(r.owner || '')}</b>
          <span>Handlers</span><b>${r.handlers?.length ? esc(r.handlers.join(', ')) : '<span class="err">none: nothing runs</span>'}</b>
          <span>Last run</span><b>${fmtT(r.last_run)} ${r.last_status ? runBadge(r.last_status) : ''}</b>
          <span>Next run</span><b>${r.enabled ? fmtT(r.next_run) : 'off'}</b>
          <span>Runs</span><b>${r.runs || 0}</b>
          ${r.last_error ? `<span>Last error</span><b class="err tk-lasterr">${esc(r.last_error)}</b>` : ''}</div>
        <div class="btns"><button class="btn pri" data-a="run" ${r.active ? '' : 'disabled'}>Run Now</button>
          <button class="btn" data-a="toggle">${r.enabled ? 'Turn Off' : 'Turn On'}</button></div></div>
      <div class="tk-runs">${runs.length ? runs.map((x) => `<div class="tk-run${x.id === run ? ' sel' : ''}" data-id="${x.id}">
          ${runBadge(x.status)}<span>${fmtT(x.started_at)}</span><span class="mut">${dur(x)}</span>
          <span class="mut">${x.manual ? 'by hand' : x.missed ? 'missed, run at start' : ''}</span>
          <span class="mut grow ell">${esc((x.error || '').split('\n').filter(Boolean).pop() || '')}</span></div>`).join('')
        : runsErr ? `<div class="err" style="padding:8px">The runs could not be read: ${esc(runsErr)} (an older service: restart it)</div>`
        : '<div class="mut" style="padding:8px">No runs yet</div>'}</div>
      <div class="tk-detail"></div>`;
    $('[data-a=run]', main).onclick = () => call('schedule_run_now', { name: r.name }).then(() => status(`${r.name}: started`)).catch(fail);
    $('[data-a=toggle]', main).onclick = () => call('schedule_enable', { name: r.name, enabled: !r.enabled }).then(() => refresh()).catch(fail);
    main.querySelectorAll('.tk-run').forEach((x) => { x.onclick = () => { run = +x.dataset.id; main.querySelectorAll('.tk-run').forEach((y) => y.classList.toggle('sel', y === x)); drawRun().catch(fail); }; });
    await drawRun();
  };
  const drawRun = async () => {
    const box = $('.tk-detail', main);
    if (!box) return;
    if (!run) { box.innerHTML = '<div class="mut">Choose a run: what each handler said, the error</div>'; return; }
    let x;
    try { x = await call('schedule_run_get', { id: run }); } catch (e) { box.innerHTML = `<div class="err">Run #${run} could not be read: ${esc(e.message || String(e))}</div>`; return; }
    const outs = Array.isArray(x.outcomes) ? x.outcomes : [];
    box.innerHTML = `<div class="tk-dhead">${runBadge(x.status)} run #${x.id} · ${fmtT(x.started_at)} → ${fmtT(x.finished_at)} · ${dur(x)}
        ${['error', 'interrupted', 'no-handlers'].includes(x.status) && !x.seen ? '<button class="btn" data-a="seen">Dismiss the Problem</button>' : ''}</div>
      ${x.status === 'no-handlers' ? '<div class="err">Nobody handles this task: its plugin is off or failed to load (Plugins in the log).</div>' : ''}
      ${outs.map((o) => `<div class="tk-out"><div>${o.ok ? '<span class="run-st ok">ok</span>' : '<span class="run-st error">error</span>'} <b>${esc(o.owner || '')}</b> <span class="mut">${o.ms ?? ''} ms</span></div>
        ${o.ok ? (o.result && o.result !== 'null' ? `<pre>${esc(o.result)}</pre>` : '') : `<div class="err">${esc(o.error || '')}</div>${o.traceback ? `<pre class="tb">${esc(o.traceback)}</pre>` : ''}`}</div>`).join('')}
      ${!outs.length && x.error ? `<pre class="tb">${esc(x.error)}</pre>` : ''}
      ${!outs.length && !x.error && x.status !== 'no-handlers' ? `<div class="mut">${x.status === 'interrupted' ? 'Interrupted: the service stopped while it ran; no handler finished.' : x.status === 'running' ? 'Still running…' : 'Nothing was recorded for this run.'}</div>` : ''}`;
    const seen = $('[data-a=seen]', box);
    if (seen) seen.onclick = async () => {
      const yes = await askDismiss(x.name, x.id);
      if (yes) await call('problem_dismiss', { id: `run:${x.id}` }).catch(fail);
      scheduledTasks({ schedule: x.name, run: x.id }).catch(fail);
    };
  };
  const refresh = async (ev) => {
    rows = await call('schedules');
    if (!cur && rows.length) cur = (rows.find((r) => ['error', 'no-handlers', 'interrupted'].includes(r.last_status)) || rows[0]).name;
    drawList();
    if (!ev || ev.name === cur) await drawMain();
  };
  tasksView = { refresh: (ev) => refresh(ev).catch(() => {}) };
  await refresh();
}

// a problem is dismissed only when the user says so (the dialog closes what was open: it comes back after)
const dismissText = (name, run) => `Dismiss the problem: the failed run #${run} of ${name}? The red light stops showing it; the run stays in the task's history, and the next failure is a problem again.`;
async function askDismiss(name, run) {
  return confirmDialog(dismissText(name, run), 'Dismiss', 'Keep');
}
let problemsNow = [];
async function refreshProblems() {
  try { problemsNow = await call('problems'); } catch { problemsNow = []; }
  const st = $('#st-problems');
  st.hidden = !problemsNow.length;
  $('b', st).textContent = problemsNow.length > 1 ? String(problemsNow.length) : '';
  st.title = problemsNow.length ? `${problemsNow.length} problem(s): ${problemsNow[0].title} (click: the list)` : '';
  if ($('.popup.problems')) problemsList();
}
function problemsList() {
  const el = document.createElement('div');
  el.className = 'popup problems';
  el.innerHTML = `<div class="head"><span class="title">Problems</span><span class="grow"></span>
      <button class="btn" data-a="tasks">Scheduled Tasks…</button><button class="btn" data-a="close">Close</button></div>
    <div class="pr-list">${problemsNow.length ? problemsNow.map((p, i) => `<div class="pr-row" data-i="${i}" title="Double click: open it">
        <i class="led on"></i><div class="pr-text"><div class="pr-title">${esc(p.title)}</div>
        ${p.detail ? `<div class="pr-detail mut">${esc(p.detail)}</div>` : ''}<div class="mut">${fmtT(p.at)}${p.run ? ` · run #${p.run}` : ''}</div></div>
        <div class="pr-btns"><button class="btn" data-a="open">Open</button>${p.dismiss ? '<button class="btn" data-a="dismiss" title="Seen: not a problem any more (the next failure is)">Dismiss…</button>' : ''}</div></div>`).join('')
      : '<div class="mut" style="padding:12px">No problems</div>'}</div>`;
  overlay(el);
  $('[data-a=close]', el).onclick = () => closePopup();
  $('[data-a=tasks]', el).onclick = () => scheduledTasks().catch(fail);
  el.querySelectorAll('.pr-row').forEach((row) => {
    const p = problemsNow[+row.dataset.i];
    const open = () => {
      if (p.open) { closePopup(); Promise.resolve(runAction(p.open.command, p.open.args)).catch(fail); }   // a plugin's: its window
      else scheduledTasks({ schedule: p.schedule, run: p.run }).catch(fail);
    };
    $('[data-a=open]', row).onclick = open;
    row.ondblclick = (e) => { if (!e.target.closest('button')) open(); };
    const d = $('[data-a=dismiss]', row);
    if (d) d.onclick = async () => {
      const yes = p.dismiss_text ? await confirmDialog(p.dismiss_text, 'Dismiss', 'Keep') : await askDismiss(p.schedule, p.run);
      if (yes) await call('problem_dismiss', { id: p.id }).catch(fail);
      await refreshProblems();
      problemsList();
    };
  });
}

// File -> Settings (Ctrl+Alt+S): one dialog, its sections on the left; plugins may add their own later
const SETTINGS = [
  { id: 'appearance', title: 'Appearance', render: appearanceSection },
  { id: 'languages', title: 'Languages & Servers', render: languagesSection },
  { id: 'secrets', title: 'Secrets', render: secretsSection },
];
function settingsDialog(section) {
  section = SETTINGS.find((x) => x.id === section) ? section : (S.settingsSection || 'appearance');
  const el = document.createElement('div');
  el.className = 'popup settings';
  el.innerHTML = `<div class="dialog">
    <div class="title">Settings</div>
    <div class="set-wrap"><div class="set-nav">${SETTINGS.map((x) => `<div class="set-tab" data-id="${x.id}">${esc(x.title)}</div>`).join('')}</div>
      <div class="set-body"></div></div>
    <div class="btns"><span class="grow"></span><button class="btn pri" data-a="ok">Close</button></div></div>`;
  overlay(el);
  const body = $('.set-body', el);
  const show = (id) => {
    S.settingsSection = id;
    el.querySelectorAll('.set-tab').forEach((t) => t.classList.toggle('sel', t.dataset.id === id));
    body.className = 'set-body'; body.innerHTML = '';
    Promise.resolve(SETTINGS.find((x) => x.id === id).render(body)).catch(fail);
  };
  el.querySelectorAll('.set-tab').forEach((t) => { t.onclick = () => show(t.dataset.id); });
  $('[data-a=ok]', el).onclick = () => closePopup();
  show(section);
}
const ACTIONS = [
  { id: 'find-action', title: 'Find Action', keys: ['Ctrl+Shift+A'], run: () => findAction() },
  { id: 'md-preview', title: 'Markdown Preview (beside the editor, scrolled together)', keys: ['Ctrl+P'], run: () => togglePreview() },
  { id: 'class', title: 'Go to Class', keys: ['Ctrl+N'], run: () => searchClasses('classes', 'Class') },
  { id: 'file', title: 'Go to File', keys: ['Ctrl+Shift+N'], run: () => searchClasses('files', 'File') },
  { id: 'symbol', title: 'Go to Symbol', keys: ['Ctrl+Alt+Shift+N'], run: () => searchClasses('symbols', 'Symbol') },
  { id: 'find', title: 'Find in Files', keys: ['Ctrl+Shift+F'], run: findInFiles },
  { id: 'recent', title: 'Recent Files', keys: ['Ctrl+E'], run: () => recentFiles(false) },
  { id: 'definition', title: 'Go to Declaration', keys: ['Ctrl+B'], run: () => codeJump('definition') },
  { id: 'implementation', title: 'Go to Implementation(s)', keys: ['Ctrl+Alt+B'], run: () => codeJump('implementation') },
  { id: 'super', title: 'Go to Super Method / Class', keys: ['Ctrl+U'], run: () => hierarchy('parent') },
  { id: 'hierarchy', title: 'Type Hierarchy', keys: ['Ctrl+H'], run: () => hierarchy('hierarchy') },
  { id: 'calls', title: 'Call Hierarchy', keys: ['Ctrl+Alt+Shift+H'], run: () => hierarchy('calls') },
  { id: 'usages', title: 'Find Usages', keys: ['Alt+F7'], run: findUsages },
  { id: 'structure', title: 'File Structure', keys: ['Ctrl+F12'], run: structure },
  { id: 'prev-method', title: 'Previous Method', keys: ['Alt+Up'], run: () => adjacent('previous') },
  { id: 'next-method', title: 'Next Method', keys: ['Alt+Down'], run: () => adjacent('next') },
  { id: 'back', title: 'Back', keys: ['Alt+Left', 'Ctrl+Alt+Left'], run: () => call('navigate', { direction: -1 }) },
  { id: 'forward', title: 'Forward', keys: ['Alt+Right', 'Ctrl+Alt+Right'], run: () => call('navigate', { direction: 1 }) },
  { id: 'line', title: 'Go to Line', keys: ['Ctrl+G'], run: gotoLine },
  { id: 'reveal', title: 'Select in Project View', keys: ['Alt+F1'], run: () => revealInTree() },
  { id: 'project-view', title: 'Project View', keys: ['Alt+1'], run: () => toggleLeft('project') },
  { id: 'commit', title: 'Commit', keys: ['Ctrl+K', 'Alt+0'], run: () => toggleLeft('commit') },
  { id: 'git-branches', title: 'Branches and Worktrees…', keys: ['Ctrl+Shift+`'], run: () => branchSwitcher() },
  { id: 'git-diff-branch', title: 'Diff with Branch… (as a pull request)', keys: [], run: () => diffWithBranch() },
  { id: 'note-add', title: 'Add Code Note… (the caret\'s line or the selection; Ctrl+Q, W)', keys: [], run: () => notes?.addNote() },
  { id: 'code-notes', title: 'Code Notes (pending, notes, review; Ctrl+E, 5)', keys: [], run: () => notes?.show() },
  { id: 'git-log', title: 'Git History (of the selected file or folder in the tree; the root: the whole project)', keys: ['Ctrl+Alt+H'], run: () => historyHere() },
  { id: 'file-history', title: 'Git History of the Current File', keys: [], run: () => gitHistory(S.tabs.get(S.active)?.path) },
  { id: 'diff-file', title: 'Compare with HEAD', keys: [], run: () => diffCurrent() },
  { id: 'show-diff', title: 'Show Diff (commit list, tree, history; Duplicate Line in the text)', keys: ['Ctrl+D'], run: () => showDiff() },
  { id: 'next-change', title: 'Next Difference', keys: ['F7'], run: () => diffStep(1) },
  ...['1', '2', '3', '4', '5', '6', '7', '8', '9'].flatMap((d) => [
    { id: `bookmark-set-${d}`, title: `Toggle Bookmark ${d}`, keys: [`Ctrl+Shift+${d}`], run: () => setBookmarkHere(d) },
    { id: `bookmark-go-${d}`, title: `Go to Bookmark ${d}`, keys: [`Ctrl+${d}`], run: () => gotoBookmark(d) },
  ]),
  { id: 'blame', title: 'Annotate with Git Blame (on / off)', keys: [], run: () => { const t = S.tabs.get(S.active); t?.editor?.blameOn() ? t.editor.setBlame(null) : blame(t); } },
  { id: 'next-error', title: 'Next Highlighted Error', keys: ['F2'], run: () => S.tabs.get(S.active)?.editor?.nextDiagnostic() },
  { id: 'prev-change', title: 'Previous Difference', keys: ['F6', 'Shift+F7'], run: () => diffStep(-1) },
  { id: 'jump-source', title: 'Jump to Source', keys: ['F4'], run: () => jumpToSource() },
  { id: 'save', title: 'Save', keys: ['Ctrl+S'], run: () => saveTab().catch(fail) },
  { id: 'save-all', title: 'Save All', keys: ['Ctrl+Shift+S'], run: () => saveAll().catch(fail) },
  { id: 'close-tab', title: 'Close Tab', keys: ['Ctrl+F4'], run: () => closeTab() },
  { id: 'next-tab', title: 'Next Tab', keys: ['Alt+Shift+Right', 'Ctrl+PageDown'], run: () => cycleTab(1) },
  { id: 'prev-tab', title: 'Previous Tab', keys: ['Alt+Shift+Left', 'Ctrl+PageUp'], run: () => cycleTab(-1) },
  { id: 'projects', title: 'Switch Project', keys: ['Alt+Shift+P'], run: () => projectSwitcher() },
  { id: 'next-project', title: 'Next Project', keys: ['Ctrl+Alt+]'], run: () => cycleProject(1) },
  { id: 'prev-project', title: 'Previous Project', keys: ['Ctrl+Alt+['], run: () => cycleProject(-1) },
  { id: 'open-folder', title: 'Open Folder…', keys: ['Ctrl+Shift+O'], run: () => openDialog('folder') },
  { id: 'open-file', title: 'Open File…', keys: ['Ctrl+O'], run: () => openDialog('file') },
  { id: 'open', title: 'Open by Path…', keys: [], run: openPath },
  { id: 'open-recent', title: 'Open Recent Project…', keys: [], run: recentProjects },
  { id: 'exit', title: 'Exit', keys: [], run: () => call('window', { cmd: 'close' }).then((r) => { if (!r.native) window.close(); }) },
  { id: 'secrets', title: 'Settings: Secrets (plugins\' API tokens)', keys: [], run: () => settingsDialog('secrets') },
  { id: 'key-log', title: 'Show Pressed Keys (what reaches the window)', keys: [], run: () => keyLog() },
  { id: 'exit-stop', title: 'Exit and Stop Service', keys: [], run: async () => {
    await autosaveAll();
    const r = await call('stop_service').catch((e) => ({ stopped: false, why: e.message }));
    if (!r.stopped && r.why !== 'no service') toast(`The service was not stopped: ${r.why}`);
    const w = await call('window', { cmd: 'close' }); if (!w.native) window.close();
  } },
  { id: 'undo', title: 'Undo', keys: [], run: () => edCmd('undo') },
  { id: 'redo', title: 'Redo', keys: ['Ctrl+Y'], run: () => edCmd('redo') },
  { id: 'cut', title: 'Cut', keys: [], run: () => edCmd('cut') },
  { id: 'copy', title: 'Copy', keys: [], run: () => edCmd('copy') },
  { id: 'paste', title: 'Paste', keys: [], run: () => edCmd('paste') },
  { id: 'select-all', title: 'Select All', keys: [], run: () => edCmd('selectAll') },
  { id: 'find-in-file', title: 'Find…', keys: [], run: () => edCmd('find') },
  { id: 'replace-in-file', title: 'Replace…', keys: [], run: () => edCmd('replace') },     // Ctrl+R is the voice; replace: in the Ctrl+F bar
  { id: 'duplicate', title: 'Duplicate Line', keys: [], run: () => edCmd('duplicate') },
  { id: 'delete-line', title: 'Delete Line', keys: [], run: () => edCmd('deleteLine') },
  { id: 'comment', title: 'Comment with Line Comment', keys: [], run: () => edCmd('comment') },
  { id: 'expand-sel', title: 'Extend Selection', keys: [], run: () => edCmd('expand') },
  { id: 'zoom-in', title: 'Zoom In', keys: ['Ctrl+='], run: () => zoom(1) },
  { id: 'zoom-out', title: 'Zoom Out', keys: ['Ctrl+-'], run: () => zoom(-1) },
  { id: 'zoom-reset', title: 'Reset Zoom', keys: ['Ctrl+0'], run: () => zoom(0) },
  { id: 'fullscreen', title: 'Full Screen', keys: ['F11'], run: toggleFullscreen },
  { id: 'about', title: 'About nspace', keys: [], run: about },
  { id: 'close-project', title: 'Close Project', keys: [], run: () => S.project && call('close_project', { pid: S.project }) },
  { id: 'voice.stop', title: 'Stop the Agent Speaking', keys: ['Ctrl+Shift+.'], run: speechStop },
  { id: 'voice', title: 'Talk to the Agent (press again to send)', keys: ['Ctrl+R', 'Ctrl+Alt+Space', 'Ctrl+Shift+Space'], run: voiceToggle },
  { id: 'voice-cancel', title: 'Cancel the Recording (nothing is sent)', keys: ['Ctrl+Shift+R'], run: voiceCancel },
  { id: 'voice-session', title: 'Choose the Agent Session for Voice', keys: ['Alt+Shift+A'], run: chooseSession },
  { id: 'hover', title: 'Quick Documentation', keys: [], run: () => S.tabs.get(S.active)?.editor?.showHover() },
  { id: 'leader', title: 'Ctrl+Q: one more key (a window lists them)', keys: ['Ctrl+Q'], run: () => leader() },
  { id: 'help', title: 'Help: the Main Keys', keys: ['F1'], run: () => keysHelp() },
  { id: 'open-cwd', title: 'Open the Current Folder as a Project', keys: ['Ctrl+\\', 'Ctrl+Shift+\\'], run: () => openPaths(['.']) },
  { id: 'complete', title: 'Basic Completion', keys: ['Ctrl+Space'], run: () => S.tabs.get(S.active)?.editor?.complete() },
  { id: 'hide-panels', title: 'Hide Active Panel', keys: ['Shift+Escape'], run: hideBottom },
  { id: 'views', title: 'Windows…', keys: ['Alt+Shift+W'], run: () => chooseView() },
  { id: 'plugins', title: 'Plugins…', keys: [], run: () => pluginsDialog() },
  { id: 'wrap', title: 'Toggle Soft Wrap', keys: [], run: () => { const ed = S.tabs.get(S.active)?.editor; if (ed) { ed._wrap = !ed._wrap; ed.setWrap(ed._wrap); } } },
  ...THEMES.map((t) => ({ id: `theme-${t}`, title: `Color Scheme: ${t}`, keys: [], run: () => setTheme(t) })),
  { id: 'settings', title: 'Settings…', keys: ['Ctrl+Alt+S'], run: () => settingsDialog() },
  { id: 'scheduled-tasks', title: 'Scheduled Tasks…', keys: [], run: () => scheduledTasks().catch(fail) },
  { id: 'problems', title: 'Problems (failed scheduled tasks, auto-fix…)', keys: [], run: () => problemsList() },
  { id: 'settings-appearance', title: 'Settings: Color Scheme and Fonts', keys: [], run: () => settingsDialog('appearance') },
  { id: 'languages', title: 'Settings: Languages and Language Servers', keys: [], run: () => settingsDialog('languages') },
  { id: 'appearance', title: 'Set Appearance (args: theme, editorFont, editorSize, lineHeight, uiFont, uiSize)', keys: [],
    description: 'the agent sets fonts and the color scheme: ide_command appearance {editorSize: 15}', run: (args) => appearance.set(args || {}) },
  { id: 'editor-font-bigger', title: 'Editor Font: Bigger', keys: ['Ctrl+Alt+='], run: () => fontSize('editor', 1) },
  { id: 'editor-font-smaller', title: 'Editor Font: Smaller', keys: ['Ctrl+Alt+-'], run: () => fontSize('editor', -1) },
  { id: 'editor-font-reset', title: 'Editor Font: Reset Size', keys: ['Ctrl+Alt+0'], run: () => fontSize('editor', 0) },
  { id: 'ui-font-bigger', title: 'Interface Font: Bigger', keys: ['Ctrl+Alt+Shift+='], run: () => fontSize('ui', 1) },
  { id: 'ui-font-smaller', title: 'Interface Font: Smaller', keys: ['Ctrl+Alt+Shift+-'], run: () => fontSize('ui', -1) },
  { id: 'ui-font-reset', title: 'Interface Font: Reset Size', keys: ['Ctrl+Alt+Shift+0'], run: () => fontSize('ui', 0) },
  { id: 'toggle-left', title: 'Collapse / Expand Left Panel', keys: ['Ctrl+Alt+Shift+Left'], run: () => dock.toggleArea('left') },
  { id: 'toggle-bottom', title: 'Collapse / Expand Bottom Panel', keys: ['Ctrl+Alt+Shift+Down'], run: () => dock.toggleArea('bottom') },
  { id: 'toggle-ebottom', title: 'Collapse / Expand Editor Bottom Panel', keys: ['Ctrl+Alt+Shift+Up'], run: () => (dock.areaState().editor.empty ? chooseViewFor('editor') : dock.toggleArea('editor')) },
  { id: 'toggle-right', title: 'Collapse / Expand Right Panel', keys: ['Ctrl+Alt+Shift+Right'], run: () => dock.toggleArea('right') },
  { id: 'hide-all', title: 'Hide All Panels (again: bring them back)', keys: ['Ctrl+Shift+F12'], run: () => { dock.hideAll(); S.tabs.get(S.active)?.editor?.focus(); } },
];
const KEYMAP = new Map();
for (const a of ACTIONS) for (const k of a.keys) KEYMAP.set(k, a);

// keys by their physical position (e.code): the same shortcuts in any keyboard layout (Russian included)

// Ctrl+Q, then one key: a window lists them; that key (or Esc) closes it and runs its action. The key is taken by its
// place on the keyboard (e.code), so any layout (Russian, Greek...) and Caps Lock give the same.
const LEADER = [
  ['1…9', 'Go to bookmark', null],
  ['B', 'Set a bookmark (then a digit)', () => bookmarkAsk()],
  ['H', 'Git history of the project', () => gitHistory()],
  ['J', 'Git history of the file (editor) or of the selected folder (project tree)', () => historyHereOrFile()],
  ['F', 'Find in files', () => runAction('find')],
  ['G', 'Find usages', () => runAction('usages')],
  ['N', 'Go to file', () => runAction('file')],
  ['S', 'File structure', () => runAction('structure')],
  ['T', 'Terminal', () => runAction('terminal.show')],
  ['V', 'Visualizer', () => runAction('viz')],
  ['C', 'Branches and worktrees', () => runAction('git-branches')],
  ['L', 'Git blame of the file: on / off', () => runAction('blame')],
  ['D', 'Diff of this branch with another, as a pull request (choose the branch)', () => runAction('git-diff-branch')],
  ['W', 'Add a code note: the caret\'s line or the selection (it waits in Code Notes until sent)', () => runAction('note-add')],
  ['Q', 'Quick documentation', () => runAction('hover')],
  ['A', 'Find action', () => runAction('find-action')],
  [']', 'Next project (again: the one after)', () => pickProject(1)],
  ['[', 'Previous project (again: the one before)', () => pickProject(-1)],
  ['=', 'Next view of the window: Code, Tickets… (again: the one after)', () => pickView(1)],
  ['-', 'Previous view of the window (again: the one before)', () => pickView(-1)],
  ['X', 'Exit', () => runAction('exit')],
  ['\\', 'Exit and stop the service', () => runAction('exit-stop')],
];
function runAction(id, args) { return actionsApi.run(id, args); }
function historyHereOrFile() {
  const a = document.activeElement;
  if ($('#left-body').contains(a) && S.leftMode === 'project') return historyHere();
  const t = S.tabs.get(S.active);
  return t?.kind === 'file' ? gitHistory(t.path) : gitHistory();
}
function leaderKey(e) {
  const c = e.code || '';
  if (/^(Digit|Numpad)[1-9]$/.test(c)) return c.slice(-1);
  return c.startsWith('Key') ? c.slice(3) : ({ BracketLeft: '[', BracketRight: ']', Backslash: '\\', IntlBackslash: '\\',
    Minus: '-', NumpadSubtract: '-', Equal: '=', NumpadAdd: '=' }[c] || null);
}
// Ctrl+Q, ] [ (projects) and = - (the window's views): a list with the next one marked. The same key again moves the
// mark on; 500 ms after the last press the marked one is taken (Enter: at once, Esc: none, a click: that one; with the
// mouse over the list it waits for Enter or a click).
const PICK_MS = 500;
function cycler(title, items, cur, d, keys, take) {
  const n = items.length;
  if (n < 2) return;
  let i = ((cur < 0 ? 0 : cur) + d + n) % n, timer = 0;
  const el = document.createElement('div');
  el.className = 'popup leader cycler';
  el.innerHTML = `<div class="head"><span class="title">${esc(title)}</span><span class="mut">${esc(keys.hint)} · Enter · Esc</span></div>
    <div class="cyc-rows">${items.map((x, k) => `<div class="cyc ${k === cur ? 'cur' : ''}" data-i="${k}">${x.icon ? `<span class="ic">${esc(x.icon)}</span>` : ''}<span>${esc(x.title)}</span>${x.sub ? `<span class="mut">${esc(x.sub)}</span>` : ''}</div>`).join('')}</div>`;
  const draw = () => el.querySelectorAll('.cyc').forEach((r, k) => r.classList.toggle('on', k === i));
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => done(true), PICK_MS); };
  const done = (ok) => {
    clearTimeout(timer);
    S.leader = null;
    closePopup();
    if (ok && i !== cur) { try { const r = take(items[i], i); if (r?.catch) r.catch(fail); } catch (err) { fail(err); } }
  };
  overlay(el, () => { clearTimeout(timer); S.leader = null; });
  el.onmouseenter = () => clearTimeout(timer);
  el.onclick = (e) => { const r = e.target.closest('.cyc'); if (r) { i = +r.dataset.i; done(true); } };
  S.leader = (e) => {
    if (/^(Control|Shift|Alt|Meta|CapsLock)/.test(e.key) || /^(Control|Shift|Alt|Meta|CapsLock)/.test(e.code)) return;
    e.preventDefault(); e.stopPropagation();
    const step = keys[e.code] ?? { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) { i = (i + step + n) % n; draw(); arm(); return; }
    done(e.key !== 'Escape');
  };
  draw(); arm();
}
function pickProject(d) {
  const ps = S.snap.projects;
  cycler('Projects', ps.map((p) => ({ title: p.name, sub: p.root })), ps.findIndex((p) => p.id === S.project), d,
    { BracketRight: 1, BracketLeft: -1, hint: '] [' }, (p, k) => switchProject(ps[k].id));
}
function pickView(d) {
  const vs = [{ id: '', title: 'Code', icon: '⌨' }, ...screens.list()];
  cycler('Views of the window', vs, Math.max(0, vs.findIndex((v) => (v.id || null) === screens.current())), d,
    { Equal: 1, NumpadAdd: 1, Minus: -1, NumpadSubtract: -1, hint: '= -' }, (v) => (v.id ? screens.show(v.id) : screens.hide()));
}
/** A small window that takes the next key (whatever the layout): run(key) gets 'A'..'Z', '1'..'9', '[' ']' '\\'. */
function keyWindow(title, rows, run) {
  const el = document.createElement('div');
  el.className = 'popup leader';
  el.innerHTML = `<div class="head"><span class="title">${esc(title)}</span><span class="mut">Esc: nothing</span></div>
    <div class="leader-rows">${rows.map(([k, t]) => `<div><b>${esc(k)}</b><span>${esc(t)}</span></div>`).join('')}</div>`;
  overlay(el, () => { S.leader = null; });
  S.leader = (e) => {
    if (/^(Control|Shift|Alt|Meta|CapsLock)/.test(e.key) || /^(Control|Shift|Alt|Meta|CapsLock)/.test(e.code)) return;
    e.preventDefault(); e.stopPropagation();
    S.leader = null;
    closePopup();
    if (e.key === 'Escape') return;
    const k = leaderKey(e);
    if (k) { try { const r = run(k); if (r?.catch) r.catch(fail); } catch (err) { fail(err); } }
  };
}
function leader() {
  // the shown screen (Tickets…) may give keys of its own: they come first and win over the same keys of the IDE
  const own = screens.leader().map(([k, t, f]) => [String(k).toUpperCase(), t, f]);
  const rows = [...own, ...LEADER.filter(([k]) => !own.some(([o]) => o === k))];
  keyWindow(own.length ? `Ctrl+Q · ${screens.list().find((x) => x.open)?.title || ''}` : 'Ctrl+Q', rows.map(([k, t]) => [k, t]), (k) => {
    const row = rows.find(([key]) => key === k);
    if (row?.[2]) return row[2]();
    if (/^[1-9]$/.test(k)) return gotoBookmark(k);
    return null;
  });
}
function bookmarkAsk() {
  keyWindow('Set a bookmark: press its digit', [['1…9', 'the bookmark on the caret\'s line (the same digit again: removed)']],
    (k) => (/^[1-9]$/.test(k) ? setBookmarkHere(k) : null));
}
function keysHelp() {
  const pick = ['find-action', 'recent', 'class', 'file', 'find', 'usages', 'structure', 'definition', 'back', 'forward', 'line',
    'project-view', 'commit', 'git-log', 'git-branches', 'save', 'close-tab', 'next-tab', 'projects', 'open-cwd', 'voice', 'redo', 'settings'];
  const rows = pick.map((id) => ACTIONS.find((a) => a.id === id)).filter((a) => a && a.keys.length)
    .map((a) => [a.keys.slice(0, 2).join(', '), a.title.split(' (')[0]]);
  const el = document.createElement('div');
  el.className = 'popup leader help';
  el.innerHTML = `<div class="head"><span class="title">Keys</span><span class="mut">Esc close · Ctrl+Shift+A every action</span></div>
    <div class="leader-rows">${rows.map(([k, t]) => `<div><b>${esc(k)}</b><span>${esc(t)}</span></div>`).join('')}
    <div class="sec">Ctrl+Q, then:</div>${LEADER.map(([k, t]) => `<div><b>${esc(k)}</b><span>${esc(t)}</span></div>`).join('')}
    <div class="sec">Editor</div>${[['Ctrl+Z / Ctrl+Y', 'Undo / Redo'], ['Ctrl+A', 'Select all'], ['Ctrl+F', 'Find and replace in the file'],
      ['Ctrl+D', 'Duplicate line'], ['Ctrl+/', 'Comment'], ['Ctrl+Space', 'Completion'], ['Alt+Up / Alt+Down', 'Previous / next method'],
      ['Ctrl+Shift+1…9, Ctrl+1…9', 'Set / go to a bookmark']].map(([k, t]) => `<div><b>${esc(k)}</b><span>${esc(t)}</span></div>`).join('')}</div>`;
  overlay(el);
}
// Help -> Show Pressed Keys: every key the window gets, and the action it runs. A shortcut that does not show up here
// is taken before the window (another program's global hotkey, a keyboard tool).
function keyLog() {
  let box = $('#keylog');
  if (box) { box.remove(); removeEventListener('keydown', box._h, true); return; }
  box = document.createElement('div');
  box.id = 'keylog';
  box.innerHTML = '<div class="kl-head">Pressed keys <span class="mut">(Help → Show Pressed Keys again to close)</span></div><div class="kl-rows"></div>';
  document.body.append(box);
  box._h = (e) => {
    const k = keyName(e);
    if (!k) return;
    const a = KEYMAP.get(k);
    const row = document.createElement('div');
    row.innerHTML = `<b>${esc(k)}</b> <span class="mut">key ${esc(JSON.stringify(e.key))} code ${esc(e.code || '-')}</span> → ${a ? esc(a.title.split(' (')[0]) : '<span class="mut">no action</span>'}`;
    const rows = $('.kl-rows', box);
    rows.prepend(row);
    while (rows.children.length > 12) rows.lastChild.remove();
  };
  addEventListener('keydown', box._h, true);
}
function keyName(e) {
  const c = e.code;
  let k = c.startsWith('Key') ? c.slice(3) : c.startsWith('Digit') ? c.slice(5) : c.startsWith('Arrow') ? c.slice(5)
    : ({ BracketLeft: '[', BracketRight: ']', Slash: '/', Backslash: '\\', Comma: ',', Period: '.', Minus: '-', Equal: '=', Semicolon: ';', Quote: "'", Backquote: '`' }[c] || c);
  if (/^(Control|Shift|Alt|Meta)(Left|Right)?$/.test(c)) return null;
  return `${e.ctrlKey || e.metaKey ? 'Ctrl+' : ''}${e.altKey ? 'Alt+' : ''}${e.shiftKey ? 'Shift+' : ''}${k}`;
}

// keys of a panel: an element on the way from the focus up that has _keys {name: handler} takes those keys (only
// those) while the focus is in it, before the global keymap. A plugin view gives them as `keys` of its spec.
function panelKeys(e, k) {
  for (let el = document.activeElement; el && el !== document.body; el = el.parentElement) {
    const f = el._keys?.[k];
    if (f) {
      e.preventDefault(); e.stopPropagation();
      try { const r = f(e); if (r?.catch) r.catch(fail); } catch (err) { fail(err); }
      return true;
    }
  }
  return false;
}
window.addEventListener('keydown', (e) => {
  if (S.leader) { S.leader(e); return; }
  const k = keyName(e);
  if (!k) return;
  // Ctrl+Tab: the switcher. Hold Ctrl, press Tab to move, release Ctrl to open.
  if (S.menu) { if (menuKey(e)) { e.preventDefault(); e.stopPropagation(); return; } }
  if ($('#overlay').classList.contains('hidden') && panelKeys(e, k)) return;
  // Alt+letter opens a menu (File, Edit, View, Navigate, Git, Tools, Help) unless the letter is an action of its own
  if (/^Alt\+[A-Z]$/.test(k) && !KEYMAP.has(k) && $('#overlay').classList.contains('hidden')) {
    const i = MENUS.findIndex(([n]) => n[0] === k.slice(-1));
    if (i >= 0) { openMenu(i, true); e.preventDefault(); e.stopPropagation(); return; }
  }
  // the switcher open (Ctrl+Tab held, or Ctrl+E, which stays until Esc): Ctrl+digit opens that panel
  if (/^Ctrl\+[1-9A-Z]$/.test(k) && (S.ctrlTab || document.querySelector('#overlay:not(.hidden) .popup.switcher'))
      && switcherPanels().some((x) => x.digit === k.slice(-1))) {
    e.preventDefault(); e.stopPropagation();
    S.ctrlTab = null; closePopup(); openPanel(k.slice(-1));
    return;
  }
  if (k === 'Ctrl+Tab' || k === 'Ctrl+Shift+Tab') {
    e.preventDefault(); e.stopPropagation();
    if (S.ctrlTab) S.ctrlTab.move(k === 'Ctrl+Tab' ? 1 : -1);
    else recentFiles(true).then((p) => { S.ctrlTab = p; });
    return;
  }
  if (k === 'Escape' && S.tabs.get(S.active)?.editor?.hideDoc()) { e.preventDefault(); return; }
  if (k === 'Escape' && S.voice?.state === 'recording') { voiceCancel(); e.preventDefault(); return; }
  if (k === 'Escape' && !$('#overlay').classList.contains('hidden')) { closePopup(); e.preventDefault(); return; }
  if (k === 'Escape' && document.activeElement?.closest?.('#bottom .view.results')) { hideBottom(); e.preventDefault(); return; }
  if (k === 'Alt+C' && $('.popup .opt')) { $('.popup .opt').click(); e.preventDefault(); return; }
  const a = KEYMAP.get(k);
  if (!a) return;
  // an element that takes the key itself (the file mask's Alt+↓: its history), not the action of the key
  if (document.activeElement?.dataset?.ownKeys?.split(' ').includes(k)) return;
  if (!$('#overlay').classList.contains('hidden') && !['find-action'].includes(a.id) && $('#overlay').contains(document.activeElement) && !e.ctrlKey && !e.altKey) return;
  e.preventDefault(); e.stopPropagation();
  try { const r = a.run(); if (r && r.catch) r.catch(fail); } catch (err) { fail(err); }
}, true);
window.addEventListener('keyup', (e) => {
  if ((e.key === 'Control' || e.key === 'Meta') && S.ctrlTab) { const p = S.ctrlTab; S.ctrlTab = null; p.accept(); }
}, true);
window.addEventListener('focus', () => { checkDisk().catch(() => {}); call('focus', { focused: true }).catch(() => {}); });
window.addEventListener('blur', () => { autosaveAll(); call('focus', { focused: false }).catch(() => {}); });
document.addEventListener('visibilitychange', () => { if (document.hidden) autosaveAll(); });
window.addEventListener('beforeunload', (e) => {
  autosaveAll();
  if ([...S.tabs.values()].some((t) => t.dirty && !autosaves(t))) { e.preventDefault(); e.returnValue = ''; }
});

function findAction() {
  picker({
    title: 'Find Action', allowEmpty: true, placeholder: 'action name',
    source: (q) => camelFilter(q, ACTIONS.filter((a) => a.id !== 'find-action'), (a) => a.title),
    render: (a, q) => `<span class="nm">${hl(a.title, q)}</span><span class="ln">${esc(a.keys.join(', '))}</span>`,
    accept: (a) => { const r = a.run(); if (r && r.catch) r.catch(fail); },
  });
}
// The left panel's choice is the user's: the dock's remembered view (the one open at the last close) is set with it,
// so a later render of the dock (a plugin's view registered after the start) does not switch the panel back to it.
function setLeftMode(mode) {
  S.leftMode = mode;
  dock.leftActivate(mode.startsWith('view:') ? mode.slice(5) : null);
}
function toggleLeft(mode) {
  if (S.leftMode === mode && !app.classList.contains('no-left') && $('#left').contains(document.activeElement)) {
    dock.collapse('left', true); S.tabs.get(S.active)?.editor?.focus(); return;
  }
  if (dock.isCollapsed('left')) dock.collapse('left', false);
  setLeftMode(mode);
  // the Commit view: straight to the message (Esc: the files)
  renderLeft().then(() => (mode.startsWith('view:') ? $(`#left-views [data-view="${CSS.escape(mode.slice(5))}"]`)
    : mode === 'commit' ? $('#commit-msg') : $('#left-body'))?.focus());
}
$('#left .panel-head').addEventListener('click', (e) => { const b = e.target.closest('.tb[data-mode]'); if (b) toggleLeft(b.dataset.mode); });
$('#left-min').onclick = () => { dock.collapse('left', true); S.tabs.get(S.active)?.editor?.focus(); };
function cycleTab(d) {
  const order = S.order.filter((p) => visibleTab(S.tabs.get(p)));
  if (!order.length) return;
  const i = order.indexOf(S.active);
  showTab(order[(i + d + order.length) % order.length]);
}
function cycleProject(d) {
  const ps = S.snap.projects;
  if (ps.length < 2) return;
  const i = ps.findIndex((p) => p.id === S.project);
  switchProject(ps[(i + d + ps.length) % ps.length].id);
}
function projectSwitcher() {
  picker({
    title: 'Projects', allowEmpty: true, initial: Math.max(0, S.snap.projects.findIndex((p) => p.id === S.project)),
    source: (q) => S.snap.projects.filter((p) => !q || `${p.name} ${p.root}`.toLowerCase().includes(q.toLowerCase())),
    render: (p, q) => `<span class="nm">${hl(p.name, q)}</span><span class="ex">${esc(p.root)}</span>`,
    accept: (p) => switchProject(p.id),
  });
}
// ------------------------------------------------------------------------------------------- main menu
const MENUS = [
  ['File', ['open-folder', 'open-file', { sub: 'Open Recent', items: () => recentMenu() }, 'open', '-', 'projects', 'close-project', '-',
    'save', 'save-all', 'close-tab', '-', 'settings', 'scheduled-tasks', '-', 'exit', 'exit-stop']],
  ['Edit', ['undo', 'redo', '-', 'cut', 'copy', 'paste', 'select-all', '-', 'find-in-file', 'replace-in-file', 'find', '-',
    'duplicate', 'delete-line', 'comment', 'expand-sel', '-', 'complete']],
  ['View', ['project-view', 'commit', 'hide-panels', '-', 'hover', 'structure', 'viz', '-', 'wrap',
    { sub: 'Color Scheme', items: () => THEMES.map((t) => ({ id: `theme-${t}`, check: (document.documentElement.dataset.theme === t) })) },
    'settings', 'editor-font-bigger', 'editor-font-smaller', 'ui-font-bigger', 'ui-font-smaller', '-',
    { sub: 'Panels', items: () => ['toggle-left', 'toggle-bottom', 'toggle-right', 'hide-all'].map((id) => ({ id, check: id === 'hide-all' ? undefined : !dock.isCollapsed(id.slice(7)) && !dock.isEmpty(id.slice(7)) })) },
    'zoom-in', 'zoom-out', 'zoom-reset', 'fullscreen']],
  ['Navigate', ['class', 'file', 'symbol', '-', 'recent', 'line', 'back', 'forward', '-', 'definition', 'implementation', 'super',
    'usages', 'hierarchy', 'calls', '-', 'prev-method', 'next-method', 'next-error', '-', 'reveal', 'next-tab', 'prev-tab', 'next-project', 'prev-project']],
  ['Git', ['commit', 'git-branches', 'git-log', 'file-history', 'show-diff', 'diff-file', '-', 'next-change', 'prev-change', 'diff-source']],
  ['Tools', ['voice', 'voice-cancel', 'voice-session', '-', 'viz', 'find-action']],
  ['Help', ['find-action', 'key-log', 'about']],
];
function menuItem(id) { return ACTIONS.find((a) => a.id === id); }
function renderMenubar() {
  const bar = $('#menubar');
  bar.innerHTML = MENUS.map(([name], i) => `<span class="menu-title" data-m="${i}"><u>${name[0]}</u>${name.slice(1)}</span>`).join('');
  bar.onmousedown = (e) => {
    const t = e.target.closest('.menu-title');
    if (!t) return;
    e.preventDefault();
    if (S.menu && S.menu.i === +t.dataset.m) closeMenu(); else openMenu(+t.dataset.m);
  };
  bar.onmouseover = (e) => { const t = e.target.closest('.menu-title'); if (t && S.menu && S.menu.i !== +t.dataset.m) openMenu(+t.dataset.m); };
}
function buildMenu(items, cls = 'menu') {
  const el = document.createElement('div');
  el.className = cls;
  const rows = [];
  for (const it of items) {
    if (it === '-') { el.insertAdjacentHTML('beforeend', '<div class="sep"></div>'); continue; }
    const spec = typeof it === 'string' ? { id: it } : it;
    const a = spec.id ? menuItem(spec.id) : null;
    if (spec.id && !a) continue;
    const row = document.createElement('div');
    row.className = `mi ${spec.sub ? 'has-sub' : ''} ${spec.disabled ? 'off' : ''}`;
    row.innerHTML = `<span class="ck">${spec.check ? '✓' : ''}</span><span class="nm">${esc(spec.title || spec.sub || a.title)}</span>`
      + `<span class="ky">${spec.sub ? '▸' : esc((a?.keys || [])[0] || '')}</span>`;
    row._spec = spec; row._action = a;
    el.appendChild(row);
    rows.push(row);
  }
  el._rows = rows;
  return el;
}
function openMenu(i, keyboard) {
  closeMenu();
  const [, items] = MENUS[i];
  const t = $(`#menubar .menu-title[data-m="${i}"]`);
  const el = buildMenu(items);
  const r = t.getBoundingClientRect();
  el.style.left = `${r.left}px`; el.style.top = `${r.bottom}px`;
  document.body.appendChild(el);
  t.classList.add('on');
  S.menu = { i, el, sel: keyboard ? 0 : -1, sub: null };
  wireMenu(el, S.menu);
  if (keyboard) markMenu(S.menu);
}
function wireMenu(el, m) {
  el.onmousemove = (e) => {
    const row = e.target.closest('.mi');
    if (!row || row.parentElement !== el) return;
    m.sel = el._rows.indexOf(row);
    markMenu(m);
    if (row._spec.sub) openSub(m, row); else closeSub(m);
  };
  el.onmousedown = (e) => e.preventDefault();
  el.onclick = (e) => { const row = e.target.closest('.mi'); if (row && row.parentElement === el) activate(m, row); };
}
function markMenu(m) { m.el._rows.forEach((r, k) => r.classList.toggle('sel', k === m.sel)); }
function openSub(m, row) {
  if (m.sub && m.sub.row === row) return;
  closeSub(m);
  const items = row._spec.items();
  const el = buildMenu(items.length ? items : [{ title: 'Nothing yet', disabled: true, id: null, run: null }]);
  const r = row.getBoundingClientRect();
  el.style.left = `${r.right - 2}px`; el.style.top = `${r.top - 4}px`;
  document.body.appendChild(el);
  m.sub = { row, el, sel: -1 };
  m.sub.i = m.i;
  wireMenu(el, m.sub);
}
function closeSub(m) { if (m.sub) { m.sub.el.remove(); m.sub = null; } }
function closeMenu() {
  if (!S.menu) return;
  closeSub(S.menu);
  S.menu.el.remove();
  document.querySelectorAll('#menubar .menu-title.on').forEach((t) => t.classList.remove('on'));
  S.menu = null;
}
function activate(m, row) {
  if (!row || row.classList.contains('off')) return;
  if (row._spec.sub) { openSub(m, row); return; }
  closeMenu();
  const run = row._spec.run || row._action?.run;
  if (run) { try { const r = run(); if (r && r.catch) r.catch(fail); } catch (e) { fail(e); } }
}
function menuKey(e) {
  const m = S.menu;
  const cur = m.sub && m.sub.sel >= 0 ? m.sub : m;
  const n = cur.el._rows.length;
  if (e.key === 'Escape') { if (cur === m.sub) { m.sub.sel = -1; closeSub(m); } else closeMenu(); }
  else if (e.key === 'ArrowDown') { cur.sel = (cur.sel + 1) % n; markMenu(cur); }
  else if (e.key === 'ArrowUp') { cur.sel = (cur.sel - 1 + n) % n; markMenu(cur); }
  else if (e.key === 'ArrowRight') {
    const row = m.el._rows[m.sel];
    if (cur === m && row?._spec.sub) { openSub(m, row); m.sub.sel = 0; markMenu(m.sub); } else openMenu((m.i + 1) % MENUS.length, true);
  } else if (e.key === 'ArrowLeft') { if (cur === m.sub) closeSub(m); else openMenu((m.i - 1 + MENUS.length) % MENUS.length, true); }
  else if (e.key === 'Enter') activate(cur, cur.el._rows[cur.sel]);
  else return false;
  return true;
}
document.addEventListener('mousedown', (e) => { if (S.menu && !e.target.closest('.menu') && !e.target.closest('#menubar')) closeMenu(); });
window.addEventListener('blur', () => closeMenu());
function recentMenu() {
  return (S.recentProjects || []).map((p) => ({ title: `${p.name}  —  ${p.root}`, check: p.open, run: () => openPaths([p.root]) }))
    .concat(S.recentProjects?.length ? ['-', { title: 'Clear Recent Projects', run: () => call('forget_recent', {}).then((r) => { S.recentProjects = r; renderWelcomeRecent(); }) }] : []);
}
async function loadRecentProjects() {
  try { S.recentProjects = await call('recent_projects'); } catch (e) { S.recentProjects = []; }
  renderWelcomeRecent();
}
function renderWelcomeRecent() {
  const el = $('#welcome-recent');
  if (!el) return;
  const rows = (S.recentProjects || []).filter((p) => !p.open).slice(0, 10);
  el.innerHTML = rows.length ? `<div class="mut">Recent projects</div>${rows.map((p, i) => `<div class="wr" data-i="${i}"><b>${esc(p.name)}</b> <span class="mut">${esc(p.root)}</span></div>`).join('')}` : '';
  el.onclick = (e) => { const r = e.target.closest('.wr'); if (r) openPaths([rows[+r.dataset.i].root]); };
}
function recentProjects() {
  picker({
    title: 'Recent Projects', allowEmpty: true,
    source: async (q) => (await call('recent_projects')).filter((p) => !q || `${p.name} ${p.root}`.toLowerCase().includes(q.toLowerCase())),
    render: (p, q) => `<span class="nm">${hl(p.name, q)}</span><span class="ex">${esc(p.root)}${p.open ? ' · open' : ''}</span>`,
    accept: (p) => openPaths([p.root]),
  });
}
function edCmd(name) {
  const big = S.tabs.get(S.active)?.big;
  if (big && name === 'find') return big.find();
  const diff = S.tabs.get(S.active)?.diff;
  if (diff?.find && (name === 'find' || name === 'replace')) return diff.find(name === 'replace');
  const ed = S.tabs.get(S.active)?.editor;
  if (ed) ed.command(name);
}
function zoom(d) {
  const z = d === 0 ? 1 : Math.min(2, Math.max(0.6, Math.round(((S.zoom || 1) + d * 0.1) * 10) / 10));
  S.zoom = z;
  document.documentElement.style.zoom = String(z);
  call('settings', { zoom: z }).catch(() => {});
  status(`Zoom ${Math.round(z * 100)}%`);
}
async function toggleFullscreen() {
  const r = await call('window', { cmd: 'fullscreen' });
  if (!r.native) { if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen?.(); }
}
function about() {
  const el = document.createElement('div');
  el.className = 'popup';
  el.innerHTML = `<div class="dialog about"><img src="/assets/icon.png" width="64" height="64"><div><b>nspace IDE</b><br>
    <span class="mut">Projects, code navigation (LSP and the shared index), git, the visualizer and voice with Claude Code sessions.</span><br>
    <span class="mut">Service: ${esc(S.svc?.state || 'off')}${S.svc?.url ? ` · ${esc(S.svc.url)}` : ''}</span><br>
    <span class="ver">IDE …</span></div>
    <div class="btns"><button class="btn pri">OK</button></div></div>`;
  overlay(el);
  // the version: which commit this IDE and the service run (a bug report says it)
  call('version').then((v) => {
    const e = $('.ver', el); if (!e) return;
    e.innerHTML = `IDE ${esc(v.ide.text)}${v.service ? `<br>Service ${esc(v.service.text)}` : ''}`;
    e.title = `build ${v.ide.build}${v.service?.build ? ` · service build ${v.service.build}` : ''}`;
  }).catch(() => {});
  const b = $('button', el);
  b.onclick = () => closePopup();
  b.focus();
}
function openPaths(paths) {
  return call('open_paths', { paths }).then((s) => { S.snap = { ...S.snap, ...s }; setProject(s.active_project); renderProjects(); renderLeft(); updateBranch(); loadRecentProjects(); }).catch(fail);
}

// ------------------------------------------------------------------------------------------- Open dialog
// The window's own (native) dialog when it has one (pywebview); in a browser window, a folder browser here.
async function openDialog(kind) {
  const start = curProject()?.root || (S.recentProjects || [])[0]?.root || '';
  try {
    const r = await call('pick_path', { kind, start });
    if (r.native) {
      if (r.paths?.length) { const s = await call('hello'); S.snap = s; setProject(s.active_project); renderProjects(); renderLeft(); updateBranch(); loadRecentProjects(); }
      return;
    }
  } catch (e) { /* fall through to the browser */ }
  browseDialog(kind, start);
}
function browseDialog(kind, start) {
  const el = document.createElement('div');
  el.className = 'popup browse';
  el.innerHTML = `<div class="head"><span class="title">${kind === 'folder' ? 'Open Folder' : 'Open File'}</span><input spellcheck="false"></div>
    <div class="roots"></div><div class="body"><div class="list"></div></div>
    <div class="foot"><span class="info grow mut"></span><button class="btn">Cancel</button><button class="btn pri">${kind === 'folder' ? 'Open This Folder' : 'Open'}</button></div>`;
  const input = $('input', el), list = $('.list', el), info = $('.info', el), roots = $('.roots', el);
  const [bCancel, bOpen] = el.querySelectorAll('.foot button');
  let cur = null, rows = [], sel = 0, gen = 0;
  const sep = (p) => (p.includes('\\') ? '\\' : '/');
  const draw = () => {
    const q = filterOf();
    const shown = rows.filter((r) => !q || r.name.toLowerCase().startsWith(q.toLowerCase()));
    sel = Math.min(sel, Math.max(0, shown.length - 1));
    list.innerHTML = (cur?.parent ? '<div class="row up" data-i="-1"><span class="ic">↰</span><span class="nm">..</span></div>' : '')
      + shown.map((r, i) => `<div class="row ${i === sel ? 'sel' : ''} ${r.dir ? 'dir' : 'file'}" data-i="${i}"><span class="ic">${r.dir ? (r.git ? '⎇' : '▸') : esc(icon(r.name))}</span><span class="nm">${hl(r.name, q)}</span></div>`).join('')
      + (shown.length ? '' : `<div class="empty">${cur?.error ? esc(cur.error) : 'Empty'}</div>`);
    list._shown = shown;
    ensureVisible(list.querySelector('.row.sel'));
    info.textContent = cur ? `${cur.path}${cur.git ? '  · git repository' : ''}` : '';
  };
  const dirOf = (v) => { const i = Math.max(v.lastIndexOf('/'), v.lastIndexOf('\\')); return i >= 0 ? v.slice(0, i + 1) : v; };
  const filterOf = () => { const v = input.value; return v.slice(dirOf(v).length); };
  const load = async (path) => {
    const my = ++gen;
    const r = await call('browse', { path });
    if (my !== gen) return;
    cur = r; rows = r.rows; sel = 0;
    if (!input.value || !/^([A-Za-z]:|[\\/~])/.test(input.value)) input.value = r.path.replace(/[\\/]+$/, '') + sep(r.path) + (input.value && !/^([A-Za-z]:|[\\/~])/.test(input.value) ? input.value : '');
    roots.innerHTML = [r.home, ...r.roots].filter(Boolean).map((p) => `<span class="chip" data-p="${esc(p)}">${esc(p === r.home ? '~ home' : p)}</span>`).join('')
      + (S.recentProjects || []).slice(0, 6).map((p) => `<span class="chip rec" data-p="${esc(p.root)}" title="${esc(p.root)}">${esc(p.name)}</span>`).join('');
    draw();
  };
  const go = (path) => { const s = sep(path); input.value = path.endsWith(s) ? path : path + s; load(path); };
  const choose = (r) => {
    if (!r) return;
    if (r.dir) go(r.path);
    else { closePopup(); openPaths([r.path]); }
  };
  const openCurrent = () => {
    const shown = list._shown || [];
    if (kind === 'file') { const r = shown[sel]; if (r && !r.dir) { closePopup(); openPaths([r.path]); } else if (r) go(r.path); return; }
    const r = filterOf() && shown[sel]?.dir ? shown[sel] : null;      // typed a name: that folder, else the current one
    closePopup();
    openPaths([r ? r.path : cur.path]);
  };
  input.oninput = () => {
    const d = dirOf(input.value);
    if (cur && d.replace(/[\\/]+$/, '') !== cur.path.replace(/[\\/]+$/, '') && d) load(d); else draw();
  };
  input.onkeydown = (e) => {
    const shown = list._shown || [];
    if (e.key === 'ArrowDown') sel = Math.min(shown.length - 1, sel + 1);
    else if (e.key === 'ArrowUp') sel = Math.max(0, sel - 1);
    else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { openCurrent(); e.preventDefault(); return; }
    else if (e.key === 'Enter') { if (shown[sel]?.dir || kind === 'file') choose(shown[sel]); else openCurrent(); e.preventDefault(); return; }
    else if (e.key === 'Tab') { if (shown[sel]?.dir) go(shown[sel].path); e.preventDefault(); return; }
    else if (e.key === 'Backspace' && !filterOf() && cur?.parent) { go(cur.parent); e.preventDefault(); return; }
    else if (e.key === 'Escape') { closePopup(); e.preventDefault(); return; }
    else return;
    e.preventDefault();
    draw();
  };
  list.onclick = (e) => {
    const r = e.target.closest('.row'); if (!r) return;
    if (r.dataset.i === '-1') { go(cur.parent); return; }
    sel = +r.dataset.i;
    if (e.detail >= 2) { choose(list._shown[sel]); return; }      // the rows are redrawn: no dblclick
    draw(); input.focus();
  };
  roots.onclick = (e) => { const c = e.target.closest('.chip'); if (c) { go(c.dataset.p); input.focus(); } };
  bCancel.onclick = () => closePopup();
  bOpen.onclick = () => openCurrent();
  overlay(el);
  input.focus();
  if (start) go(start); else load('');
}

async function openPath() {
  const v = await prompt_('Open folder or file', curProject()?.root || '', 'absolute path');
  if (v) call('open_paths', { paths: [v] }).then((s) => { S.snap = { ...S.snap, ...s }; setProject(s.active_project); renderProjects(); renderLeft(); }).catch(fail);
}
function diffCurrent() {
  const t = S.tabs.get(S.active), p = curProject();
  if (!t || t.kind !== 'file' || !p) return;
  const rel = t.path.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1);
  openDiff({ rel, name: base(rel) });
}
// F4, as in IDEA: the source of whatever is focused. Editor: the declaration under the caret; diff: the file at the
// caret's line; Commit list: the changed file itself (Enter opens its diff); tree and result lists: what Enter opens.
function jumpToSource() {
  const t = S.tabs.get(S.active);
  const a = document.activeElement;
  const inEditors = !a || a === document.body || $('#editors').contains(a);
  if (inEditors && t?.kind === 'diff') return diffSource();
  if (inEditors && t?.editor) return codeJump('definition');
  if ($('#left-body').contains(a) && S.leftMode === 'commit') {
    const r = (S.commitRows || [])[S.commitSel ?? 0];
    const p = curProject();
    if (r && !r.dir && p) return openFile(`${p.root}/${r.rel}`);
    return;
  }
  a.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true, cancelable: true }));
}
// Ctrl+D, as in IDEA: Show Diff of whatever is focused. Commit list: the selected change; project tree: the selected
// file against HEAD; git history: the selected file of the commit; an editor tab without the caret in the text: its
// file against HEAD. In the text itself Ctrl+D stays Duplicate Line.
function showDiff() {
  const a = document.activeElement;
  const t = S.tabs.get(S.active);
  if (a?.closest?.('.cm-editor') && t?.editor && $('#editors').contains(a)) return edCmd('duplicate');
  if (BD.el?.contains(a)) {                // the diff with a branch: the file, on a folder its first file
    const i = BD.rows.findIndex((r, j) => j >= BD.sel && !r.dir);
    return i >= 0 ? bdOpen(i) : undefined;
  }
  if ($('#left-body').contains(a) && S.leftMode === 'commit') return openDiff((S.commitRows || [])[S.commitSel ?? 0], null, { list: (S.commitRows || []).filter((x) => !x.dir) });
  if ($('#left-body').contains(a) && S.leftMode === 'project') {
    const rel = treeState(S.project)?.sel;
    if (rel) return openDiff({ rel, name: base(rel) });
    return;
  }
  const log = a?.closest?.('.log');
  if (log) {
    const files = log.querySelector('.files');
    if (a === files || files.contains(a)) return a.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true, cancelable: true }));
    const first = files.querySelector('.row');
    if (first) return first.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
    return;
  }
  if (t?.kind === 'file') return diffCurrent();
  if (t?.kind === 'diff') return;
  status('Show Diff: select a change, a file or a commit');
}
// F4 in a diff: the file itself at the caret's line (a diff of a commit: the file as it is now in the project)
function diffSource() {
  const t = S.tabs.get(S.active);
  if (!t || t.kind !== 'diff') return;
  const p = curProject();
  const path = t.source?.path || (p && t.source?.rel ? `${p.root}/${t.source.rel}`.replace(/[\\/]+/g, '/') : null);
  if (!path) { status('Jump to Source: no file for this diff'); return; }
  const side = t.diff.view.a.hasFocus ? t.diff.view.a : t.diff.view.b;
  const line = side.state.doc.lineAt(side.state.selection.main.head).number;
  openFile(path, { line }).catch(() => status(`Jump to Source: ${t.source.rel} is not in the working copy`));
}

// splitters: the grab zone is wider than the line (CSS), the size starts from the panel as it is on the screen (a
// size kept as 34vh / 42vw is not a number of pixels: read as one, the panel jumped), the pointer is captured (an
// iframe under the mouse - a plugin's panel - does not swallow the drag), the panel stays inside the window
function drag(el, varName, axis, min, sign = 1) {
  const panel = () => $(({ '--left-w': '#left', '--right-w': '#right', '--ebottom-h': '#ebottom' })[varName] || '#bottom');
  el.onpointerdown = (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    el.setPointerCapture(e.pointerId);
    const start = axis === 'x' ? e.clientX : e.clientY;
    const p = panel();
    const cur = axis === 'x' ? p.getBoundingClientRect().width : p.getBoundingClientRect().height;
    const max = () => (axis === 'x' ? innerWidth - 240 : innerHeight - 160);
    document.body.classList.add('dragging', axis === 'x' ? 'drag-x' : 'drag-y');
    el.classList.add('active');
    const move = (m) => {
      const d = ((axis === 'x' ? m.clientX : m.clientY) - start) * sign;
      app.style.setProperty(varName, `${Math.round(Math.min(max(), Math.max(min, cur + d)))}px`);
    };
    const up = () => {
      el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up);
      document.body.classList.remove('dragging', 'drag-x', 'drag-y'); el.classList.remove('active');
      dock.save();
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
    el.addEventListener('pointercancel', up);
  };
}
// the panel stripes in the status bar: collapse / expand the left, bottom and right panels
function renderStripes(st) {
  const box = $('#st-areas');
  if (!box) return;
  const icon = { left: '◧', bottom: '⬓', right: '◨', editor: '⊟' };
  const key = { left: 'Ctrl+Alt+Shift+Left', bottom: 'Ctrl+Alt+Shift+Down', right: 'Ctrl+Alt+Shift+Right', editor: 'Ctrl+Alt+Shift+Up' };
  box.innerHTML = ['left', 'bottom', 'right', 'editor'].map((a) => {
    const x = st[a], n = x.views.length;
    // the editor's bottom panel: always a button of its own; empty, it offers the windows to put there
    const pick = a === 'editor' && x.empty;
    const what = pick ? 'empty: click to choose a window to show there' : x.empty ? 'empty: open a window there first'
      : x.collapsed ? 'collapsed: click to expand' : 'click to collapse';
    const name = a === 'editor' ? 'editor bottom' : a;
    return `<span class="stripe ${x.collapsed || x.empty ? '' : 'on'} ${x.empty && !pick ? 'empty' : ''} ${pick ? 'pick' : ''}" data-area="${a}" title="${name} panel${n ? ` (${n})` : ''}, ${what} · ${key[a]}">${icon[a]}</span>`;
  }).join('');
}
$('#st-areas').onclick = (e) => {
  const t = e.target.closest('.stripe');
  if (!t || t.classList.contains('empty')) return;
  if (t.classList.contains('pick')) { chooseViewFor('editor'); return; }
  dock.toggleArea(t.dataset.area);
};
// a window to show in an area (the editor's bottom panel when it is empty)
function chooseViewFor(area) {
  picker({
    title: 'Show in the Editor Bottom Panel', allowEmpty: true,
    source: (q) => dock.list().filter((v) => v.id !== 'results').filter((v) => !q || `${v.title} ${v.owner}`.toLowerCase().includes(q.toLowerCase())),
    render: (v, q) => `<span class="nm">${hl(v.title, q)}</span><span class="ex">${esc(v.owner)} · ${esc(v.area)}${v.open ? ' · open' : ''}</span>`,
    accept: (v) => dock.show(v.id, { area }),
  });
}
renderStripes(dock.areaState());
// Ctrl+wheel over a text window: its font size (the whole window is Ctrl+= / Ctrl+-)
// Ctrl+wheel over a plugin's window: that window's font
window.addEventListener('wheel', (e) => {
  if (!(e.ctrlKey || e.metaKey)) return;
  const view = e.target.closest?.('.view[data-view]');
  if (view && !view.classList.contains('results')) { e.preventDefault(); viewFontSize(view.dataset.view, e.deltaY < 0 ? 1 : -1, view); return; }
  const scr = e.target.closest?.('#screen > .screen[data-screen]');
  if (scr) { e.preventDefault(); viewFontSize(`screen:${scr.dataset.screen}`, e.deltaY < 0 ? 1 : -1, scr); return; }
  if (!e.target.closest?.('.cm-editor')) return;
  e.preventDefault();
  fontSize('editor', e.deltaY < 0 ? 1 : -1);
}, { passive: false });
drag($('#split-left'), '--left-w', 'x', 120);
drag($('#split-right'), '--right-w', 'x', 200, -1);
drag($('#split-bottom'), '--bottom-h', 'y', 80, -1);
drag($('#split-ebottom'), '--ebottom-h', 'y', 80, -1);

// ------------------------------------------------------------------------------------------- start
async function start() {
  connect();
  const snap = await call('hello');
  S.snap = snap;
  S.viewer = snap.viewer;
  S.project = snap.active_project;
  dock.project = S.project;           // before the layout: the panels open are this project's
  S.bookmarks = snap.settings?.bookmarks || {};
  if (snap.settings?.theme && snap.settings.theme !== document.documentElement.dataset.theme && THEMES.includes(snap.settings.theme)) setTheme(snap.settings.theme);
  if (snap.settings?.appearance) appearance.apply(snap.settings.appearance);
  notes = notes || initNotes({ call, S, dock, esc, base, toast, fail, confirmDialog, openFile, contextMenu, samePath, runAction, status });
  dock.restore(snap.settings?.layout);
  showService(snap.service || { state: 'off' });
  if (snap.service?.state === 'connected') checkSecrets();
  const plugins0 = host.loadAll().catch(fail).finally(() => dock.settle());   // also while the service starts: the plugins' parts from the last start, in place at once
  if (snap.service?.state === 'connected') refreshProblems();         // the light: what is wrong already
  $('#st-voice').onclick = () => voiceToggle();
  $('#st-voice-x').onclick = (e) => { e.stopPropagation(); voiceCancel(); };
  $('#st-speak-x').onclick = (e) => { e.stopPropagation(); speechStop(); };
  $('#branch').onclick = () => branchSwitcher();
  $('#branch').title = 'Branches and worktrees (Ctrl+Shift+`)';
  renderMenubar();
  document.querySelectorAll('#welcome [data-act]').forEach((b) => { b.onclick = () => menuItem(b.dataset.act).run(); });
  if (snap.settings?.zoom && snap.settings.zoom !== 1) { S.zoom = snap.settings.zoom; document.documentElement.style.zoom = String(S.zoom); }
  if (snap.voice) showVoice(snap.voice); else showVoice({ state: 'idle' });
  renderProjects();
  for (const t of snap.tabs) ensureTab(t);
  renderTabs();
  if (snap.active_tab && S.tabs.has(snap.active_tab)) await showTab(snap.active_tab);
  // the window is usable now; the tree and the branch come right after
  document.body.dataset.ready = '1';
  // shown when its plugins' parts (menus, tabs, panels) are in from the last start: the first frame is the final layout
  Promise.race([plugins0, new Promise((r) => setTimeout(r, 250))]).then(() => document.documentElement.classList.remove('starting'));
  setTimeout(loadRecentProjects, 0);
  window.__ideReady = performance.now() - T0;
  performance.mark('nspace-ready');
  renderLeft().then(() => { document.body.dataset.tree = '1'; }).catch(fail);
  updateBranch();
}
start().catch(fail);

// the pane the keys go to now (the focus: the editor, a panel, a float window, the visualization's frame) has a thin
// frame, so the user sees where typing lands
const PANES = '#left, #editors, #ebottom, #right, #bottom, .float-win';
document.addEventListener('focusin', (e) => {
  const pane = e.target?.closest?.(PANES);
  document.querySelectorAll('.pane-focus').forEach((x) => { if (x !== pane) x.classList.remove('pane-focus'); });
  pane?.classList.add('pane-focus');
});
