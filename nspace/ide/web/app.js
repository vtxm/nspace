// nspace IDE window. Talks to the core over one WebSocket; draws with plain DOM and CodeMirror 6.
// Startup: nothing but the active tab is read; the tree lists the root of the active project; everything else on demand.
import { Editor, createMerge, createPreview } from './dist/editor.js';
import { Dock, PluginHost } from './host.js';

const T0 = performance.timeOrigin ? 0 : performance.now();
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const base = (p) => p.split(/[\\/]/).pop();
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
// scroll only the list that holds the element (scrollIntoView would also move the page by a few pixels)
function ensureVisible(el) {
  if (!el) return;
  let p = el.parentElement;
  while (p && !(p.scrollHeight > p.clientHeight && /(auto|scroll)/.test(getComputedStyle(p).overflowY))) p = p.parentElement;
  if (!p) return;
  const r = el.getBoundingClientRect(), pr = p.getBoundingClientRect();
  if (r.top < pr.top) p.scrollTop -= pr.top - r.top;
  else if (r.bottom > pr.bottom) p.scrollTop += r.bottom - pr.bottom;
  if (el.closest('#tabs')) { const t = $('#tabs'); const er = el.getBoundingClientRect(), tr = t.getBoundingClientRect();
    if (er.left < tr.left) t.scrollLeft -= tr.left - er.left; else if (er.right > tr.right) t.scrollLeft += er.right - tr.right; }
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
function contextMenu(items, anchor) {
  closeMenu();
  const el = document.createElement('div');
  el.className = 'menu';
  el.innerHTML = items.map((it, i) => it === '-' ? '<div class="sep"></div>'
    : `<div class="mi" data-i="${i}"><span class="ck">${it.check ? '✓' : ''}</span><span class="nm">${esc(it.title)}</span><span class="ky">${esc(it.keys || '')}</span></div>`).join('');
  const r = anchor?.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: anchor?.x || 100, bottom: anchor?.y || 100 };
  el.style.left = `${Math.min(r.left, innerWidth - 220)}px`; el.style.top = `${r.bottom}px`;
  document.body.appendChild(el);
  const close = () => { el.remove(); removeEventListener('mousedown', out, true); removeEventListener('keydown', key, true); };
  const out = (e) => { if (!el.contains(e.target)) close(); };
  const key = (e) => { if (e.key === 'Escape') { close(); e.preventDefault(); e.stopPropagation(); } };
  el.onmousedown = (e) => e.preventDefault();
  el.onclick = (e) => { const row = e.target.closest('.mi'); if (!row) return; close(); try { const x = items[+row.dataset.i].run(); if (x?.catch) x.catch(fail); } catch (err) { fail(err); } };
  setTimeout(() => { addEventListener('mousedown', out, true); addEventListener('keydown', key, true); }, 0);
}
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
const host = new PluginHost({
  call, dock, actions: actionsApi, menus: menusApi,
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
      popupClose = () => { prev && prev(); if (!done) resolve(null); };
    }),
  },
  editor: {
    async open(path, at = {}) {
      const p = curProject();
      const abs = /^([a-zA-Z]:)?[\\/]/.test(path) || !p ? path : `${p.root}/${path}`.replace(/\\/g, '/');
      await openFile(abs, { line: at.line, col: at.col, end_line: at.end_line, end_col: at.end_col, select: at.select });
      // the tab comes with the tab.open event: resolve once its editor is there (plugins highlight right after)
      const low = abs.replace(/\\/g, '/').toLowerCase();
      for (let i = 0; i < 100; i++) {
        const t = [...S.tabs.values()].find((x) => x.path.replace(/\\/g, '/').toLowerCase() === low);
        if (t?.editor && S.active === t.path) break;
        await new Promise((r) => setTimeout(r, 30));
      }
      if (at.highlight) host.d.editor.highlight(at.highlight, { ...at, path: abs }, at.message || '', at.kind || 'focus');
      return { path: abs };
    },
    active: () => ({ project: curProject()?.root || null, ...viewContext() }),
    highlight(id, range, message = '', kind = 'info') {
      const t = range.path ? [...S.tabs.values()].find((x) => x.path === range.path || x.path.toLowerCase() === String(range.path).toLowerCase()) : S.tabs.get(S.active);
      if (t?.editor) t.editor.highlight(id, range, message, kind);
      return !!t?.editor;
    },
    clear(id) { for (const t of S.tabs.values()) t.editor?.clearHighlights(id); },
  },
  project: () => { const p = curProject(); return p ? { id: p.id, name: p.name, root: p.root } : null; },
  projects: () => (S.snap?.projects || []).map((p) => ({ id: p.id, name: p.name, root: p.root })),
});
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
async function switchProject(id) {
  S.snap = await call('set_active_project', { pid: id });
  S.project = id;
  host.fire('project', host.d.project());
  renderProjects();
  renderLeft();
  updateBranch();
  // every project has its own tabs: show the one it had
  if (S.snap.active_tab && S.tabs.has(S.snap.active_tab)) await showTab(S.snap.active_tab, null, true);
  else { S.active = null; for (const x of S.tabs.values()) x.pane.classList.remove('on'); renderTabs(); }
}
// the tab bar shows the tabs of the active project, and loose files (outside every project)
const visibleTab = (t) => !t.project || !S.project || t.project === S.project || !S.snap.projects.some((p) => p.id === t.project);
async function updateBranch() {
  if (!S.project) { $('#branch').textContent = ''; return; }
  const b = await call('git_branch', { pid: S.project }).catch(() => null);
  $('#branch').textContent = b ? `⎇ ${b}` : '';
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
function renderTabs() {
  $('#tabs').innerHTML = S.order.filter((p) => visibleTab(S.tabs.get(p))).map((p) => {
    const t = S.tabs.get(p);
    return `<div class="tab ${p === S.active ? 'on' : ''} ${t.dirty ? 'dirty' : ''}" data-p="${esc(p)}" title="${esc(t.kind === 'diff' ? t.title : p)}">
      <span class="nm">${esc(t.name)}</span>${t.kind === 'diff' ? '<span class="badge">diff</span>' : ''}<span class="x">✕</span></div>`;
  }).join('');
  for (const el of document.querySelectorAll('.tab')) {
    el.onmousedown = (e) => { if (e.button === 1) { e.preventDefault(); closeTab(el.dataset.p); } };
    el.onclick = (e) => { if (e.target.classList.contains('x')) closeTab(el.dataset.p); else showTab(el.dataset.p); };
  }
  $('#welcome').classList.toggle('hidden', !!S.active);
  const on = $('.tab.on');
  if (on) ensureVisible(on);
}

async function loadTab(t) {
  if (t.loaded || t.loading) return t.loading;
  t.loading = (async () => {
    const f = await call('read_file', { path: t.path });
    t.version = f.version; t.eol = f.eol || '\n'; t.language = f.language; t.readonly = f.readonly; t.project = f.project;
    if (f.binary || f.too_large) { t.pane.innerHTML = `<div class="msg">${f.binary ? 'Binary file' : `Too large (${f.too_large} bytes)`}</div>`; t.loaded = true; return; }
    t.editor = new Editor(t.pane, {
      doc: f.text, language: f.language, readOnly: !!f.readonly,
      onChange: () => { t.edits = (t.edits || 0) + 1; if (!t.dirty) { t.dirty = true; renderTabs(); } t.sendBuffer(); t.autosave(); },
      onCursor: (c) => { if (S.active === t.path) { showPos(c); reportView(); } },
      onCtrlClick: (pos, t0) => codeJump('definition', pos, t0),
      linkAt: async (word, pos) => !!((await definitionAt(t, pos, word)).rows || []).some((r) => r.path || r.abs_path),
      complete: (p) => (S.svc?.state === 'connected' ? call('complete', { file: t.path, ...p }) : null),
      hover: async (p) => (S.svc?.state === 'connected' ? (await call('hover', { file: t.path, ...p })).markdown : ''),
    });
    // unsaved text goes to the language server, so errors follow the typing
    // autosave, as in IDEA: a file of an open project that exists on disk is saved a moment after the typing stops
    t.autosave = debounce(() => autosave(t), 1000);
    t.sendBuffer = debounce(() => { if (t.dirty && t.editor && S.svc?.state === 'connected') call('buffer', { path: t.path, text: t.editor.text() }).catch(() => {}); }, 400);
    if (S.diags.has(t.path)) t.editor.setDiagnostics(S.diags.get(t.path));
    else if (S.svc?.state === 'connected') call('diagnostics', { file: t.path }).then((d) => { if (d?.length) t.editor.setDiagnostics(d); }).catch(() => {});
    t.loaded = true;
  })();
  await t.loading;
  t.loading = null;
}

async function showTab(path, reveal, quiet) {
  const t = S.tabs.get(path);
  if (!t) return;
  const prev = S.tabs.get(S.active);
  if (prev && prev !== t && prev.editor) prev.scrollTop = prev.editor.scroll();
  if (prev && prev !== t && prev.dirty) autosave(prev);
  S.active = path;
  host.fire('tab', { path });
  for (const x of S.tabs.values()) x.pane.classList.toggle('on', x === t);
  renderTabs();
  if (t.kind === 'file') {
    await loadTab(t);
    if (reveal && reveal.line && t.editor) t.editor.reveal(reveal);
    else if (t.scrollTop != null && t.editor) t.editor.setScroll(t.scrollTop);
    t.editor?.focus();
    $('#st-lang').textContent = t.language;
    if (t.editor) showPos(t.editor.cursor());
    if (!reveal && !quiet) call('activate_tab', { path }).catch(() => {});
    if (t.project && t.project !== S.project && S.snap.projects.some((p) => p.id === t.project)) {
      S.project = t.project; renderProjects(); renderLeft(); updateBranch(); renderTabs();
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
  await showTab(ev.path, ev.line ? { line: ev.line, col: ev.col, end_line: ev.end_line, end_col: ev.end_col, select: ev.select } : null);
  if (j) perfDone(j);
};
on['tab.closed'] = (ev) => dropTab(ev.path);

function dropTab(path) {
  const t = S.tabs.get(path);
  if (!t) return;
  t.editor?.destroy(); t.diff?.destroy(); t.pane.remove();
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
    try { saved = JSON.parse(localStorage.getItem(`nspace-tree:${curProject()?.root}`) || '{}'); } catch (e) { /* */ }
    S.trees.set(pid, { children: new Map(), expanded: new Set(saved.expanded || []), sel: saved.sel || null, status: null });
  }
  return S.trees.get(pid);
}
const saveTree = debounce((pid) => {
  const ts = S.trees.get(pid), p = S.snap.projects.find((x) => x.id === pid);
  if (ts && p) try { localStorage.setItem(`nspace-tree:${p.root}`, JSON.stringify({ expanded: [...ts.expanded], sel: ts.sel })); } catch (e) { /* */ }
}, 500);

async function children(pid, rel) {
  const ts = treeState(pid);
  if (!ts.children.has(rel)) ts.children.set(rel, await call('list_dir', { pid, rel }));
  return ts.children.get(rel);
}

function visibleRows(pid) {
  const ts = treeState(pid), out = [];
  const walk = (rel, depth) => {
    for (const r of ts.children.get(rel) || []) {
      out.push({ ...r, depth, status: r.status || statusOf(ts, r) });
      if (r.dir && ts.expanded.has(r.rel)) walk(r.rel, depth + 1);
    }
  };
  walk('', 0);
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
      <span class="tw">${r.dir ? (ts.expanded.has(r.rel) ? '▾' : '▸') : ''}</span><span class="ic">${r.dir ? '' : esc(icon(r.name))}</span><span class="nm">${esc(r.name)}</span></div>`).join('')}</div>`;
  for (const el of document.querySelectorAll('#left-body .row')) {
    el.onclick = () => treeSelect(+el.dataset.i);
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
};

async function revealInTree() {
  const t = S.tabs.get(S.active), p = curProject();
  if (!t || !p) return;
  const rel = t.path.replace(/\\/g, '/').slice(p.root.replace(/\\/g, '/').length + 1);
  if (!rel || rel.startsWith('..')) return;
  S.leftMode = 'project';
  if (dock.isCollapsed('left')) dock.collapse('left', false);
  const ts = treeState(S.project), parts = rel.split('/');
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
    S.commitPid = pid; S.commitSel = 0; S.commitRows = [];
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
  const sel = S.commitSel ?? 0;
  $('#left-body').innerHTML = `<div class="tree">${rows.map((n, i) => `
    <div class="row ${i === sel ? 'sel' : ''} st-${n.status}" data-i="${i}" style="padding-left:${4 + n.depth * 14}px">
      ${n.dir ? '<span class="tw">▾</span>' : `<input type="checkbox" class="chk" ${staged.has(n.rel) ? 'checked' : ''} data-rel="${esc(n.rel)}">`}
      <span class="nm">${esc(n.name)}</span></div>`).join('') || '<div class="empty mut" style="padding:10px">No changes</div>'}</div>
    <div class="commit-box"><textarea id="commit-msg" placeholder="Commit message (Ctrl+Enter)"></textarea>
    <div style="display:flex;gap:6px"><span class="mut grow">${r.count} changed, ${r.staged.length} staged</span><button class="btn pri" id="commit-go">Commit</button></div></div>`;
  for (const el of document.querySelectorAll('#left-body .row')) {
    el.onclick = (e) => { if (e.target.tagName !== 'INPUT') { S.commitSel = +el.dataset.i; renderCommitSel(); } };
    el.ondblclick = () => openDiff(rows[+el.dataset.i]);
  }
  for (const c of document.querySelectorAll('#left-body .chk')) c.onchange = () => stage([c.dataset.rel], c.checked);
  $('#commit-go').onclick = doCommit;
  $('#commit-msg').onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doCommit(); } };
}
function renderCommitSel() { document.querySelectorAll('#left-body .row').forEach((el) => el.classList.toggle('sel', +el.dataset.i === S.commitSel)); }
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
  if (e.key === 'ArrowDown') i = Math.min(rows.length - 1, i + 1);
  else if (e.key === 'ArrowUp') i = Math.max(0, i - 1);
  else if (e.key === 'Enter' && rows[i]) { openDiff(rows[i]); e.preventDefault(); return; }
  else if ((e.key === ' ' || e.code === 'KeyS' || e.code === 'KeyU') && rows[i] && !rows[i].dir) {
    stage([rows[i].rel], e.code === 'KeyU' ? false : e.code === 'KeyS' ? true : !S.commit.staged.includes(rows[i].rel)); e.preventDefault(); return;
  } else return;
  e.preventDefault();
  S.commitSel = i;
  renderCommitSel();
}

// ------------------------------------------------------------------------------------------- diff tabs
async function openDiff(node, commit) {
  if (!node || node.dir) return;
  const key = `diff:${commit || 'work'}:${node.rel}`;
  const existing = S.tabs.get(key);
  if (existing) return showTab(key);
  const d = await call('git_diff', { pid: S.project, rel: node.rel, commit: commit || null });
  const t = ensureTab({ path: key, name: base(node.rel), kind: 'diff' });
  t.title = `${node.rel}: ${d.left_title} ↔ ${d.right_title}`;
  t.diffPath = !commit && d.editable ? d.path : null;
  t.diff = await createMerge(t.pane, { left: d.left, right: d.right, language: d.language, editable: !!t.diffPath,
    onChange: () => { if (!t.dirty) { t.dirty = true; renderTabs(); } } });
  t.source = { path: d.path || null, rel: node.rel };
  await showTab(key);
  setTimeout(() => t.diff.next(), 50);
}

// ------------------------------------------------------------------------------------------- bottom panel
function showBottom(title, el) {
  dock.showResults(title, el);
}
// Shift+Esc: hide the panel the focus is in (or the bottom one)
function hideBottom() {
  const v = document.activeElement?.closest?.('.view');
  const a = v ? dock.views.get(v.dataset.view) : null;
  if (a && a.area !== 'left') dock.hide(a.id);
  else { const b = dock.areas.bottom; if (b.active) dock.hide(b.active); }
  S.tabs.get(S.active)?.editor?.focus();
}

// a keyboard-driven tree in the bottom panel (usages, search results)
function listTree(nodes, onOpen) {
  // nodes: [{label, html?, depth, group?, row?}]
  const el = document.createElement('div');
  el.className = 'tree';
  el.tabIndex = 0;
  let sel = nodes.findIndex((n) => n.row);
  const collapsed = new Set();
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
  };
  el.onclick = (e) => { const r = e.target.closest('.row'); if (!r) return; sel = +r.dataset.i; if (nodes[sel].group) { collapsed.has(sel) ? collapsed.delete(sel) : collapsed.add(sel); } draw(); if (nodes[sel].row && e.detail >= 1) onOpen(nodes[sel].row, false); };
  el.ondblclick = (e) => { const r = e.target.closest('.row'); if (r && nodes[+r.dataset.i].row) onOpen(nodes[+r.dataset.i].row, true); };
  el.onkeydown = (e) => {
    const vis = el._vis, k = vis.indexOf(sel);
    if (e.key === 'ArrowDown') sel = vis[Math.min(vis.length - 1, k + 1)];
    else if (e.key === 'ArrowUp') sel = vis[Math.max(0, k - 1)];
    else if (e.key === 'ArrowRight' && nodes[sel].group && collapsed.has(sel)) collapsed.delete(sel);
    else if (e.key === 'ArrowLeft' && nodes[sel].group && !collapsed.has(sel)) collapsed.add(sel);
    else if (e.key === 'ArrowLeft') { for (let j = sel - 1; j >= 0; j--) if (nodes[j].depth < nodes[sel].depth) { sel = j; break; } }
    else if (e.key === 'Enter' && nodes[sel].row) { onOpen(nodes[sel].row, true); e.preventDefault(); return; }
    else if (e.key === 'Enter' && nodes[sel].group) { collapsed.has(sel) ? collapsed.delete(sel) : collapsed.add(sel); }
    else return;
    e.preventDefault();
    draw();
    if (nodes[sel].row) onOpen(nodes[sel].row, false);
  };
  draw();
  setTimeout(() => el.focus(), 0);
  return el;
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
    ${(opts.options || []).map((o, i) => `<span class="opt ${o.on ? 'on' : ''}" data-o="${i}" title="${esc(o.key || '')}">${esc(o.label)}</span>`).join('')}</div>
    <div class="body"><div class="list"></div>${opts.preview ? '<div class="preview"></div>' : ''}</div>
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
  }, opts.delay ?? 90);
  input.oninput = () => { sel = 0; load(); };
  input.onkeydown = (e) => {
    if (e.key === 'ArrowDown') { sel = Math.min(rows.length - 1, sel + 1); draw(); }
    else if (e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); draw(); }
    else if (e.key === 'PageDown') { sel = Math.min(rows.length - 1, sel + 15); draw(); }
    else if (e.key === 'PageUp') { sel = Math.max(0, sel - 15); draw(); }
    else if (e.key === 'Enter') { if (rows[sel]) { const r = rows[sel]; closePopup(); opts.accept(r, e); } }
    else if (e.key === 'Escape') closePopup();
    else return;
    e.preventDefault();
    e.stopPropagation();
  };
  list.onclick = (e) => { const r = e.target.closest('.row'); if (r) { sel = +r.dataset.i; draw(); } };
  list.ondblclick = (e) => { const r = e.target.closest('.row'); if (r) { const row = rows[+r.dataset.i]; closePopup(); opts.accept(row, e); } };
  el.querySelectorAll('.opt').forEach((o) => { o.onclick = () => { const op = opts.options[+o.dataset.o]; op.on = !op.on; o.classList.toggle('on', op.on); load(); input.focus(); }; });
  overlay(el, () => { prevEd?.destroy(); });
  input.focus();
  input.select();
  if (input.value || opts.allowEmpty) load(); else draw();
  return { el, input, move: (d) => { sel = (sel + d + rows.length) % Math.max(1, rows.length); draw(); }, accept: () => { if (rows[sel]) { const r = rows[sel]; closePopup(); opts.accept(r, {}); } } };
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

const hl = (s, q) => {
  if (!q) return esc(s);
  const i = String(s).toLowerCase().indexOf(q.toLowerCase());
  return i < 0 ? esc(s) : esc(s.slice(0, i)) + '<mark>' + esc(s.slice(i, i + q.length)) + '</mark>' + esc(s.slice(i + q.length));
};
const rowPath = (r) => r.abs_path || r.path;
const relOf = (r) => r.path && !r.external ? r.path : (r.abs_path || r.path || r.uri || '');

// ------------------------------------------------------------------------------------------- code navigation
function here() {
  const t = S.tabs.get(S.active);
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
  if (rows.length === 1) { S.jumpPerf = j; await gotoRow(rows[0]); setTimeout(() => perfDone(j, { note: 'no tab.open' }), 5000); return; }
  perfDone(j, { found: rows.length });
  chooseLocation(`${kind[0].toUpperCase() + kind.slice(1)} of ${r.query || p.word}`, rows);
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
  const groups = r.groups || [];
  const nodes = [];
  for (const g of groups) {
    nodes.push({ group: true, depth: 0, html: `<span class="nm">${esc(g.category)}</span><span class="cnt">${g.count}</span>` });
    for (const f of g.files) {
      nodes.push({ group: true, depth: 1, html: `<span class="ic">${esc(icon(base(f.path)))}</span><span class="nm">${esc(base(f.path))}</span><span class="ex">${esc(f.path)}</span>` });
      for (const c of f.containers) {
        const d = c.container ? 3 : 2;
        if (c.container) nodes.push({ group: true, depth: 2, html: `<span class="nm">${esc(c.container)}</span>` });
        for (const row of c.rows) nodes.push({ depth: d, row, html: `<span class="ln" style="margin:0 8px 0 0">${row.line}</span><span class="nm mono">${esc(row.text || '')}</span>` });
      }
    }
  }
  const total = groups.reduce((s, g) => s + g.count, 0);
  showBottom(`Usages of ${r.query || h.word} — ${total} · ${sourceTag(r)}`, nodes.length ? listTree(nodes, (row, open) => {
    if (open) gotoRow(row);
  }) : Object.assign(document.createElement('div'), { className: 'empty mut', textContent: 'No usages', style: 'padding:10px' }));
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
    source: (q) => (kind === 'calls' ? rows : ordered).filter((x) => !q || (x.name || '').toLowerCase().includes(q.toLowerCase())),
    render: (x) => x.self ? `<span class="nm"><b>${esc(x.name)}</b></span>`
      : `<span style="width:${(x.depth || 0) * 14}px"></span><span class="ic">${x.direction === 'Parents' || x.direction === 'Incoming' ? '↑' : '↓'}</span><span class="nm">${esc(x.name || '')}</span><span class="ex">${esc(relOf(x))}:${x.line}</span>`,
    accept: (x) => { if (!x.self) gotoRow(x); },
  });
}

async function structure() {
  const h = here();
  if (!h) return;
  const r = await code({ kind: 'structure', file: h.file, project: h.project });
  const rows = (r.rows || []).filter((x) => x.kind !== 'other');
  const near = rows.reduce((best, x, i) => (x.line <= h.line ? i : best), 0);
  picker({
    title: `Structure of ${base(h.file)}`, allowEmpty: true, initial: near, placeholder: 'filter',
    source: (q) => rows.filter((x) => !q || x.name.toLowerCase().includes(q.toLowerCase())),
    render: (x, q) => `<span style="width:${(x.depth || 0) * 14}px;flex:none"></span><span class="ic">${{ type: 'C', method: 'm', field: 'f', heading: '#' }[x.kind] || '·'}</span><span class="nm">${hl(x.name, q)}</span><span class="ln">${x.line}</span>`,
    accept: (x) => openFile(h.file, { line: x.line, col: x.col }),
  });
}

async function adjacent(kind) {
  const h = here();
  if (!h) return;
  const r = await code({ kind, file: h.file, line: h.line, project: h.project });
  const x = (r.rows || [])[0];
  if (x) S.tabs.get(S.active).editor.reveal({ line: x.line, col: x.col, center: false });
}

function searchClasses(kind = 'classes', title = 'Class') {
  const h = here();
  picker({
    title, placeholder: kind === 'files' ? 'file name' : 'name (CamelCase parts work too)', value: S.lastQuery?.[kind] || '',
    preview: (r) => ({ path: rowPath(r), line: r.line || 1, col: r.col || 1 }),
    source: async (q) => {
      if (!q) return [];
      (S.lastQuery ||= {})[kind] = q;
      const r = await code({ kind, query: q, project: S.project, limit: 200 });
      return { rows: r.rows || [], info: `${(r.rows || []).length} · ${sourceTag(r)}`, limited: r.limited };
    },
    render: (r, q) => kind === 'files' || !r.name
      ? `<span class="ic">${esc(icon(base(r.path || '')))}</span><span class="nm">${hl(base(r.path || ''), q)}</span><span class="ex">${esc(r.path)}</span>`
      : `<span class="ic">${{ type: 'C', method: 'm', field: 'f' }[r.kind] || '·'}</span><span class="nm">${hl(r.name, q)}</span><span class="ex">${esc(r.container || '')} — ${esc(r.path)}</span>`,
    accept: (r) => gotoRow(r),
  });
}

function findInFiles() {
  const opts = [{ label: 'Aa', key: 'match case', on: false }];
  const sel = S.tabs.get(S.active)?.editor?.cursor().selection?.text;
  picker({
    title: 'Find in Files', placeholder: 'text', options: opts, value: (sel && !sel.includes('\n') ? sel : S.lastFind) || '',
    preview: (r) => ({ path: rowPath(r), line: r.line, col: r.col, end_col: r.end_col }), delay: 140,
    source: async (q) => {
      if (!q) return [];
      S.lastFind = q;
      const r = await code({ kind: 'text', query: q, case_sensitive: opts[0].on, project: S.project, limit: 1000 });
      return { rows: r.rows || [], info: `${(r.rows || []).length}${r.limited ? '+' : ''} matches · ${sourceTag(r)}`, limited: r.limited };
    },
    render: (r, q) => `<span class="nm mono">${hl(r.text || '', q)}</span><span class="ln">${esc(base(r.path))}:${r.line}</span>`,
    accept: (r) => openFile(rowPath(r), { line: r.line, col: r.col, end_line: r.line, end_col: r.end_col, select: true }),
    footer: 'Enter open · Alt+C match case · Esc close',
  });
}

async function recentFiles(switcher = false) {
  const rows = await call('recent');
  const cur = S.active;
  const list = rows.filter((r) => r.path !== cur);
  if (cur && S.tabs.get(cur)?.kind === 'file') list.unshift(rows.find((r) => r.path === cur) || { path: cur, name: base(cur), rel: cur });
  const p = picker({
    title: switcher ? 'Switcher' : 'Recent Files', allowEmpty: true, initial: switcher && list.length > 1 ? 1 : 0, placeholder: 'filter',
    source: (q) => list.filter((r) => !q || r.rel.toLowerCase().includes(q.toLowerCase())),
    render: (r, q) => `<span class="ic">${esc(icon(r.name))}</span><span class="nm">${hl(r.name, q)}</span><span class="ex">${esc(r.project ? `${r.project} — ${r.rel}` : r.rel)}</span>`,
    accept: (r) => openFile(r.path),
    footer: switcher ? 'Tab next · Shift+Tab previous · release Ctrl to open' : undefined,
  });
  return p;
}

function gotoLine() {
  const t = S.tabs.get(S.active);
  if (!t?.editor) return;
  const c = t.editor.cursor();
  prompt_('Go to Line[:Column]', `${c.line}:${c.col}`).then((v) => {
    const m = /^(\d+)(?::(\d+))?/.exec((v || '').trim());
    if (m) openFile(t.path, { line: +m[1], col: +(m[2] || 1) });
  });
}

// ------------------------------------------------------------------------------------------- git history
async function gitHistory(path) {
  if (!S.project) return;
  const wrap = document.createElement('div');
  wrap.style.cssText = 'display:flex;flex-direction:column;height:100%';
  wrap.innerHTML = `<div class="log-search"><input placeholder="search: message, author, e-mail, hash"></div>
    <div class="log"><div class="commits" tabindex="0"></div><div class="files" tabindex="0"></div></div>`;
  showBottom(path ? `History of ${base(path)}` : 'Git history', wrap);
  const input = $('input', wrap), list = $('.commits', wrap), files = $('.files', wrap);
  let rows = [], sel = 0, frows = [], fsel = 0, gen = 0, ftree = [], fcollapsed = new Set();
  const fmt = (t) => new Date(t * 1000).toLocaleString(undefined, { year: '2-digit', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  const draw = () => {
    list.innerHTML = rows.map((c, i) => `<div class="crow ${i === sel ? 'sel' : ''}" data-i="${i}" title="${esc(c.subject + '\n\n' + c.body)}">
      <span>${c.refs ? c.refs.split(', ').filter(Boolean).map((r) => `<span class="ref">${esc(r)}</span>`).join('') : ''}${hl(c.subject, input.value)}</span>
      <span class="mut">${hl(c.author, input.value)}</span><span class="mut">${fmt(c.time)}</span><span class="mut mono">${hl(c.short, input.value)}</span></div>`).join('') || '<div class="empty mut" style="padding:10px">No commits</div>';
    ensureVisible(list.querySelector('.sel'));
  };
  const loadFiles = debounce(async () => {
    const c = rows[sel];
    if (!c) { files.innerHTML = ''; return; }
    const list_ = await call('git_commit_files', { pid: S.project, commit: c.hash });
    if (rows[sel] !== c) return;
    ftree = compactTree(pathTree(list_)); fcollapsed = new Set(); fsel = 0;
    drawFiles();
  }, 120);
  // the files of the commit: folders as in the Commit panel; a folder row folds, a file row opens its diff
  const drawFiles = (focusSel) => {
    frows = flatTree(ftree, fcollapsed);
    fsel = Math.max(0, Math.min(fsel, frows.length - 1));
    const on = files.contains(document.activeElement) || focusSel;
    files.innerHTML = `<div class="tree">${frows.map((f, i) => `<div class="row st-${f.status} ${on && i === fsel ? 'sel' : ''}" data-i="${i}" style="padding-left:${4 + f.depth * 14}px">`
      + (f.dir ? `<span class="tw">${fcollapsed.has(f.rel) ? '▸' : '▾'}</span><span class="nm">${esc(f.name)}</span>`
        : `<span class="ic">${esc(icon(f.name))}</span><span class="nm">${esc(f.name)}</span>`) + '</div>').join('')}</div>`;
    files.querySelectorAll('.row').forEach((el) => {
      el.onclick = () => { fsel = +el.dataset.i; const f = frows[fsel]; if (f.dir) { fcollapsed.has(f.rel) ? fcollapsed.delete(f.rel) : fcollapsed.add(f.rel); } drawFiles(true); };
    });
    if (on) ensureVisible(files.querySelector('.row.sel'));
  };
  const load = debounce(async () => {
    const my = ++gen;
    const r = await call('git_log', { pid: S.project, query: input.value, path: path || null, limit: 500 });
    if (my !== gen) return;
    rows = r; sel = 0; draw(); loadFiles();
  }, 150);
  input.oninput = load;
  list.onclick = (e) => { const r = e.target.closest('.crow'); if (r) { sel = +r.dataset.i; draw(); loadFiles(); } };
  const keys = (e) => {
    if (e.key === 'ArrowDown') { sel = Math.min(rows.length - 1, sel + 1); draw(); loadFiles(); }
    else if (e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); draw(); loadFiles(); }
    else if (e.key === 'Enter' || e.key === 'ArrowRight') { files.focus(); fsel = Math.max(0, frows.findIndex((f) => !f.dir)); drawFiles(true); }
    else return;
    e.preventDefault();
  };
  input.onkeydown = keys;
  list.onkeydown = keys;
  // on the container: a click redraws the rows, so the second click of a double click lands on a new row
  files.ondblclick = (e) => { const el = e.target.closest('.row'); const f = el && frows[+el.dataset.i]; if (f && !f.dir) openDiff(f, rows[sel].hash); };
  files.onkeydown = (e) => {
    const f = frows[fsel];
    if (e.key === 'ArrowDown') fsel = Math.min(frows.length - 1, fsel + 1);
    else if (e.key === 'ArrowUp') fsel = Math.max(0, fsel - 1);
    else if (e.key === 'Enter' && f && !f.dir) { openDiff(f, rows[sel].hash); e.preventDefault(); return; }
    else if ((e.key === 'Enter' || e.key === 'ArrowRight') && f?.dir && fcollapsed.has(f.rel)) fcollapsed.delete(f.rel);
    else if ((e.key === 'Enter' || e.key === 'ArrowLeft') && f?.dir && !fcollapsed.has(f.rel)) fcollapsed.add(f.rel);
    else if (e.key === 'ArrowLeft') {
      const up = frows.slice(0, fsel).map((x, i) => [x, i]).reverse().find(([x]) => x.dir && x.depth < (f?.depth ?? 0));
      if (up) fsel = up[1]; else { input.focus(); e.preventDefault(); return; }
    } else return;
    e.preventDefault();
    drawFiles(true);
  };
  load();
  input.focus();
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
      const t = S.tabs.get(a.file) || S.tabs.get(S.active);
      await (t && loadTab(t));
      const ed = t?.editor;
      if (ed) {
        ed.reveal({ line: a.line || 1, col: a.col, end_line: a.end_line, end_col: a.end_col, select: !!a.select });
        if (a.clear) for (const x of S.tabs.values()) x.editor?.clearHighlights(a.clear);   // the previous step may be in another file
        if (a.highlight) {
          const id = a.id || `agent-${Date.now()}`;
          ed.highlight(id, { line: a.line || 1, col: a.col, end_line: a.end_line, end_col: a.end_col }, a.message || '', a.kind || 'focus');
          if (a.duration_s) setTimeout(() => ed.clearHighlights(id), a.duration_s * 1000);
        }
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));   // painted
        result = { file: t.path, line: a.line, end_line: a.end_line || a.line };
      }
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
    S.project = snap.active_project;
    host.fire('project', host.d.project());
  }
  renderProjects(); renderLeft(); updateBranch();
};
on.service = (s) => { showService(s); if (s.state === 'connected') host.loadAll().catch(fail); };
on['plugin.event'] = (ev) => host.onServiceEvent(ev).catch(fail);
on['service.event'] = (ev) => {
  if (ev.topic === 'code.index.idle') $('#st-index').textContent = '';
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
on.speech = (s) => { $('#st-voice').classList.toggle('speaking', s.state === 'speaking'); if (s.state === 'speaking' && S.voice?.state !== 'recording') $('#st-voice').textContent = '🔊'; else if (S.voice?.state !== 'recording') showVoice(S.voice || { state: 'idle' }); };
function showVoice(v) {
  S.voice = v;
  const el = $('#st-voice');
  clearInterval(S.voiceTimer);
  el.classList.toggle('rec', v.state === 'recording');
  if (v.state === 'recording') {
    const t0 = Date.now() - (v.seconds || 0) * 1000;
    const draw = () => { const s = Math.floor((Date.now() - t0) / 1000); el.textContent = `● REC ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} → ${v.session?.name || ''}`; };
    draw(); S.voiceTimer = setInterval(draw, 500);
    el.title = 'Ctrl+Alt+Space: send to the agent · Esc: cancel';
  } else if (v.state === 'sending' || v.state === 'transcribing') {
    el.textContent = '… recognizing'; el.title = '';
  } else {
    el.textContent = v.heard ? `🎤 “${v.heard.length > 40 ? v.heard.slice(0, 40) + '…' : v.heard}”` : '🎤';
    el.title = 'Ctrl+Alt+Space: talk to the agent · Alt+Shift+A: choose the session';
    if (v.heard) setTimeout(() => { if (S.voice === v) { v.heard = ''; showVoice(v); } }, 8000);
  }
}
function viewContext() {
  const t = S.tabs.get(S.active);
  if (!t?.editor) return {};
  const c = t.editor.cursor();
  return { file: t.path, line: c.line, col: c.col, selection: c.selection || null, visible: t.editor.visibleLines() };
}
async function voiceToggle() {
  try { showVoice(await call('voice_toggle', { context: viewContext() })); } catch (e) {
    if (/no agent session/.test(e.message)) { status(e.message, true); chooseSession(); } else fail(e);
  }
}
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
    };
    const st = document.documentElement.style;
    st.setProperty('--ed-font', fontStack(c.editorFont, true));
    st.setProperty('--ed-size', `${c.editorSize}px`);
    st.setProperty('--ed-lh', String(c.lineHeight));
    st.setProperty('--ui-font', fontStack(c.uiFont, false));
    st.setProperty('--ui-size', `${c.uiSize}px`);
    try { localStorage.setItem('nspace-appearance', JSON.stringify(c)); } catch (e) { /* */ }
    // CodeMirror measures lines once; a new font means a new measure
    for (const t of S.tabs.values()) { try { t.editor?.view?.requestMeasure(); } catch (e) { /* */ } }
    return c;
  },
  set(patch = {}) {
    const p = { ...patch };
    if (p.theme) { setTheme(p.theme); delete p.theme; }
    if ('reset' in p) { delete p.reset; Object.assign(p, APPEARANCE_DEFAULT); }
    if (!Object.keys(p).length) return this.get();
    const c = this.apply({ ...this.cur, ...p });
    call('settings', { appearance: c }).catch(() => {});
    host?.fire('appearance', this.get());
    return this.get();
  },
};
try { const a = JSON.parse(localStorage.getItem('nspace-appearance') || 'null'); if (a) appearance.apply(a); } catch (e) { /* */ }
function fontSize(which, d) {
  const k = which === 'ui' ? 'uiSize' : 'editorSize';
  const v = d === 0 ? APPEARANCE_DEFAULT[k] : Math.round((appearance.cur[k] + d * 0.5) * 2) / 2;
  appearance.set({ [k]: v });
  status(`${which === 'ui' ? 'Interface' : 'Editor'} font ${appearance.cur[k]}px`);
}
function settingsDialog() {
  const a = appearance.get();
  const opts = (list, cur) => [...new Set([cur, ...list])].map((f) => `<option${f === cur ? ' selected' : ''}>${esc(f)}</option>`).join('');
  const el = document.createElement('div');
  el.className = 'popup settings';
  el.innerHTML = `<div class="dialog">
    <div class="title">Appearance</div>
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
    <div class="set-prev"><div class="mut">Preview</div><pre class="set-code">public CompletableFuture&lt;Reply&gt; onPing(Ping m) {
    return CompletableFuture.supplyAsync(() -&gt; handle(m), pool); // 0O 1lI {}[]
}</pre></div>
    <div class="btns"><button class="btn" data-a="reset">Reset fonts</button><span class="grow"></span><button class="btn pri" data-a="ok">Close</button></div></div>`;
  overlay(el);
  const preview = () => { const pre = $('.set-code', el); pre.style.fontFamily = 'var(--ed-font)'; pre.style.fontSize = 'var(--ed-size)'; pre.style.lineHeight = 'var(--ed-lh)'; };
  preview();
  el.addEventListener('input', (e) => {
    const t = e.target, k = t.dataset?.k;
    if (!k) return;
    if (t.dataset.custom !== undefined && !t.value.trim()) return;
    appearance.set({ [k]: t.type === 'number' ? +t.value : t.value.trim() });
  });
  el.addEventListener('change', (e) => { if (e.target.tagName === 'SELECT') { const c = el.querySelector(`input[data-custom][data-k="${e.target.dataset.k}"]`); if (c) c.value = ''; } });
  $('[data-a=reset]', el).onclick = () => { appearance.set({ reset: true }); closePopup(); settingsDialog(); };
  $('[data-a=ok]', el).onclick = () => closePopup();
  $('select', el).focus();
}
const ACTIONS = [
  { id: 'find-action', title: 'Find Action', keys: ['Ctrl+Shift+A'], run: () => findAction() },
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
  { id: 'reveal', title: 'Select in Project View', keys: ['Alt+F1'], run: revealInTree },
  { id: 'project-view', title: 'Project View', keys: ['Alt+1'], run: () => toggleLeft('project') },
  { id: 'commit', title: 'Commit', keys: ['Ctrl+K', 'Alt+0'], run: () => toggleLeft('commit') },
  { id: 'git-log', title: 'Git History', keys: ['Ctrl+Alt+H'], run: () => gitHistory() },
  { id: 'file-history', title: 'Git History of the Current File', keys: [], run: () => gitHistory(S.tabs.get(S.active)?.path) },
  { id: 'diff-file', title: 'Compare with HEAD', keys: [], run: () => diffCurrent() },
  { id: 'show-diff', title: 'Show Diff (commit list, tree, history; Duplicate Line in the text)', keys: ['Ctrl+D'], run: () => showDiff() },
  { id: 'next-change', title: 'Next Difference', keys: ['F7'], run: () => S.tabs.get(S.active)?.diff?.next() },
  { id: 'next-error', title: 'Next Highlighted Error', keys: ['F2'], run: () => S.tabs.get(S.active)?.editor?.nextDiagnostic() },
  { id: 'prev-change', title: 'Previous Difference', keys: ['F6', 'Shift+F7'], run: () => S.tabs.get(S.active)?.diff?.prev() },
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
  { id: 'exit-stop', title: 'Exit and Stop Service', keys: [], run: async () => {
    await autosaveAll();
    const r = await call('stop_service').catch((e) => ({ stopped: false, why: e.message }));
    if (!r.stopped && r.why !== 'no service') toast(`The service was not stopped: ${r.why}`);
    const w = await call('window', { cmd: 'close' }); if (!w.native) window.close();
  } },
  { id: 'undo', title: 'Undo', keys: [], run: () => edCmd('undo') },
  { id: 'redo', title: 'Redo', keys: [], run: () => edCmd('redo') },
  { id: 'cut', title: 'Cut', keys: [], run: () => edCmd('cut') },
  { id: 'copy', title: 'Copy', keys: [], run: () => edCmd('copy') },
  { id: 'paste', title: 'Paste', keys: [], run: () => edCmd('paste') },
  { id: 'select-all', title: 'Select All', keys: [], run: () => edCmd('selectAll') },
  { id: 'find-in-file', title: 'Find…', keys: [], run: () => edCmd('find') },
  { id: 'replace-in-file', title: 'Replace…', keys: ['Ctrl+R'], run: () => edCmd('replace') },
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
  { id: 'voice', title: 'Talk to the Agent (press again to send)', keys: ['Ctrl+Alt+Space'], run: voiceToggle },
  { id: 'voice-session', title: 'Choose the Agent Session for Voice', keys: ['Alt+Shift+A'], run: chooseSession },
  { id: 'hover', title: 'Quick Documentation', keys: ['Ctrl+Q'], run: () => S.tabs.get(S.active)?.editor?.showHover() },
  { id: 'complete', title: 'Basic Completion', keys: ['Ctrl+Space'], run: () => S.tabs.get(S.active)?.editor?.complete() },
  { id: 'hide-panels', title: 'Hide Active Panel', keys: ['Shift+Escape'], run: hideBottom },
  { id: 'views', title: 'Windows…', keys: ['Alt+Shift+W'], run: () => chooseView() },
  { id: 'plugins', title: 'Plugins…', keys: [], run: () => pluginsDialog() },
  { id: 'wrap', title: 'Toggle Soft Wrap', keys: [], run: () => { const ed = S.tabs.get(S.active)?.editor; if (ed) { ed._wrap = !ed._wrap; ed.setWrap(ed._wrap); } } },
  ...THEMES.map((t) => ({ id: `theme-${t}`, title: `Color Scheme: ${t}`, keys: [], run: () => setTheme(t) })),
  { id: 'settings', title: 'Settings: Color Scheme and Fonts…', keys: ['Ctrl+Alt+S'], run: settingsDialog },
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
  { id: 'toggle-right', title: 'Collapse / Expand Right Panel', keys: ['Ctrl+Alt+Shift+Right'], run: () => dock.toggleArea('right') },
  { id: 'hide-all', title: 'Hide All Panels (again: bring them back)', keys: ['Ctrl+Shift+F12'], run: () => { dock.hideAll(); S.tabs.get(S.active)?.editor?.focus(); } },
];
const KEYMAP = new Map();
for (const a of ACTIONS) for (const k of a.keys) KEYMAP.set(k, a);

// keys by their physical position (e.code): the same shortcuts in any keyboard layout (Russian included)
function keyName(e) {
  const c = e.code;
  let k = c.startsWith('Key') ? c.slice(3) : c.startsWith('Digit') ? c.slice(5) : c.startsWith('Arrow') ? c.slice(5)
    : ({ BracketLeft: '[', BracketRight: ']', Slash: '/', Backslash: '\\', Comma: ',', Period: '.', Minus: '-', Equal: '=', Semicolon: ';', Quote: "'", Backquote: '`' }[c] || c);
  if (/^(Control|Shift|Alt|Meta)(Left|Right)?$/.test(c)) return null;
  return `${e.ctrlKey || e.metaKey ? 'Ctrl+' : ''}${e.altKey ? 'Alt+' : ''}${e.shiftKey ? 'Shift+' : ''}${k}`;
}

window.addEventListener('keydown', (e) => {
  const k = keyName(e);
  if (!k) return;
  // Ctrl+Tab: the switcher. Hold Ctrl, press Tab to move, release Ctrl to open.
  if (S.menu) { if (menuKey(e)) { e.preventDefault(); e.stopPropagation(); return; } }
  // Alt+letter opens a menu (File, Edit, View, Navigate, Git, Tools, Help) unless the letter is an action of its own
  if (/^Alt\+[A-Z]$/.test(k) && !KEYMAP.has(k) && $('#overlay').classList.contains('hidden')) {
    const i = MENUS.findIndex(([n]) => n[0] === k.slice(-1));
    if (i >= 0) { openMenu(i, true); e.preventDefault(); e.stopPropagation(); return; }
  }
  if (k === 'Ctrl+Tab' || k === 'Ctrl+Shift+Tab') {
    e.preventDefault(); e.stopPropagation();
    if (S.ctrlTab) S.ctrlTab.move(k === 'Ctrl+Tab' ? 1 : -1);
    else recentFiles(true).then((p) => { S.ctrlTab = p; });
    return;
  }
  if (k === 'Escape' && S.tabs.get(S.active)?.editor?.hideDoc()) { e.preventDefault(); return; }
  if (k === 'Escape' && S.voice?.state === 'recording') { call('voice_cancel').then(showVoice).catch(fail); status('Recording cancelled'); e.preventDefault(); return; }
  if (k === 'Escape' && !$('#overlay').classList.contains('hidden')) { closePopup(); e.preventDefault(); return; }
  if (k === 'Escape' && document.activeElement?.closest?.('#bottom .view.results')) { hideBottom(); e.preventDefault(); return; }
  if (k === 'Alt+C' && $('.popup .opt')) { $('.popup .opt').click(); e.preventDefault(); return; }
  const a = KEYMAP.get(k);
  if (!a) return;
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
    source: (q) => ACTIONS.filter((a) => a.id !== 'find-action' && (!q || a.title.toLowerCase().includes(q.toLowerCase()))),
    render: (a, q) => `<span class="nm">${hl(a.title, q)}</span><span class="ln">${esc(a.keys.join(', '))}</span>`,
    accept: (a) => { const r = a.run(); if (r && r.catch) r.catch(fail); },
  });
}
function toggleLeft(mode) {
  if (S.leftMode === mode && !app.classList.contains('no-left') && $('#left').contains(document.activeElement)) {
    dock.collapse('left', true); S.tabs.get(S.active)?.editor?.focus(); return;
  }
  if (dock.isCollapsed('left')) dock.collapse('left', false);
  S.leftMode = mode;
  renderLeft().then(() => (mode.startsWith('view:') ? $(`#left-views [data-view="${CSS.escape(mode.slice(5))}"]`) : $('#left-body'))?.focus());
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
    'save', 'save-all', 'close-tab', '-', 'settings', '-', 'exit', 'exit-stop']],
  ['Edit', ['undo', 'redo', '-', 'cut', 'copy', 'paste', 'select-all', '-', 'find-in-file', 'replace-in-file', 'find', '-',
    'duplicate', 'delete-line', 'comment', 'expand-sel', '-', 'complete']],
  ['View', ['project-view', 'commit', 'hide-panels', '-', 'hover', 'structure', 'viz', '-', 'wrap',
    { sub: 'Color Scheme', items: () => THEMES.map((t) => ({ id: `theme-${t}`, check: (document.documentElement.dataset.theme === t) })) },
    'settings', 'editor-font-bigger', 'editor-font-smaller', 'ui-font-bigger', 'ui-font-smaller', '-',
    { sub: 'Panels', items: () => ['toggle-left', 'toggle-bottom', 'toggle-right', 'hide-all'].map((id) => ({ id, check: id === 'hide-all' ? undefined : !dock.isCollapsed(id.slice(7)) && !dock.isEmpty(id.slice(7)) })) },
    'zoom-in', 'zoom-out', 'zoom-reset', 'fullscreen']],
  ['Navigate', ['class', 'file', 'symbol', '-', 'recent', 'line', 'back', 'forward', '-', 'definition', 'implementation', 'super',
    'usages', 'hierarchy', 'calls', '-', 'prev-method', 'next-method', 'next-error', '-', 'reveal', 'next-tab', 'prev-tab', 'next-project', 'prev-project']],
  ['Git', ['commit', 'git-log', 'file-history', 'show-diff', 'diff-file', '-', 'next-change', 'prev-change', 'diff-source']],
  ['Tools', ['voice', 'voice-session', '-', 'viz', 'find-action']],
  ['Help', ['find-action', 'about']],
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
    <span class="mut">Service: ${esc(S.svc?.state || 'off')}${S.svc?.url ? ` · ${esc(S.svc.url)}` : ''}</span></div>
    <div class="btns"><button class="btn pri">OK</button></div></div>`;
  overlay(el);
  const b = $('button', el);
  b.onclick = () => closePopup();
  b.focus();
}
function openPaths(paths) {
  return call('open_paths', { paths }).then((s) => { S.snap = { ...S.snap, ...s }; S.project = s.active_project; renderProjects(); renderLeft(); updateBranch(); loadRecentProjects(); }).catch(fail);
}

// ------------------------------------------------------------------------------------------- Open dialog
// The window's own (native) dialog when it has one (pywebview); in a browser window, a folder browser here.
async function openDialog(kind) {
  const start = curProject()?.root || (S.recentProjects || [])[0]?.root || '';
  try {
    const r = await call('pick_path', { kind, start });
    if (r.native) {
      if (r.paths?.length) { const s = await call('hello'); S.snap = s; S.project = s.active_project; renderProjects(); renderLeft(); updateBranch(); loadRecentProjects(); }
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
  list.onclick = (e) => { const r = e.target.closest('.row'); if (!r) return; if (r.dataset.i === '-1') { go(cur.parent); return; } sel = +r.dataset.i; draw(); input.focus(); };
  list.ondblclick = (e) => { const r = e.target.closest('.row'); if (r && r.dataset.i !== '-1') choose(list._shown[+r.dataset.i]); };
  roots.onclick = (e) => { const c = e.target.closest('.chip'); if (c) { go(c.dataset.p); input.focus(); } };
  bCancel.onclick = () => closePopup();
  bOpen.onclick = () => openCurrent();
  overlay(el);
  input.focus();
  if (start) go(start); else load('');
}

async function openPath() {
  const v = await prompt_('Open folder or file', curProject()?.root || '', 'absolute path');
  if (v) call('open_paths', { paths: [v] }).then((s) => { S.snap = { ...S.snap, ...s }; S.project = s.active_project; renderProjects(); renderLeft(); }).catch(fail);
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
  if ($('#left-body').contains(a) && S.leftMode === 'commit') return openDiff((S.commitRows || [])[S.commitSel ?? 0]);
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
function diffSource() {
  const t = S.tabs.get(S.active);
  if (!t || t.kind !== 'diff' || !t.source?.path) return;
  const pos = t.diff.view.b.state.selection.main.head;
  const line = t.diff.view.b.state.doc.lineAt(pos).number;
  openFile(t.source.path, { line });
}

// splitters
function drag(el, varName, axis, min, sign = 1) {
  el.onmousedown = (e) => {
    e.preventDefault();
    const start = axis === 'x' ? e.clientX : e.clientY;
    const cur = parseFloat(getComputedStyle(app).getPropertyValue(varName)) || (axis === 'x' ? $(varName === '--left-w' ? '#left' : '#right').offsetWidth : $('#bottom').offsetHeight);
    const move = (m) => { const d = ((axis === 'x' ? m.clientX : m.clientY) - start) * sign; app.style.setProperty(varName, `${Math.max(min, cur + d)}px`); };
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  };
}
// the panel stripes in the status bar: collapse / expand the left, bottom and right panels
function renderStripes(st) {
  const box = $('#st-areas');
  if (!box) return;
  const icon = { left: '◧', bottom: '⬓', right: '◨' };
  const key = { left: 'Ctrl+Alt+Shift+Left', bottom: 'Ctrl+Alt+Shift+Down', right: 'Ctrl+Alt+Shift+Right' };
  box.innerHTML = ['left', 'bottom', 'right'].map((a) => {
    const x = st[a], n = x.views.length;
    const what = x.empty ? 'empty: open a window there first' : x.collapsed ? 'collapsed: click to expand' : 'click to collapse';
    return `<span class="stripe ${x.collapsed || x.empty ? '' : 'on'} ${x.empty ? 'empty' : ''}" data-area="${a}" title="${a} panel${n ? ` (${n})` : ''}, ${what} · ${key[a]}">${icon[a]}</span>`;
  }).join('');
}
$('#st-areas').onclick = (e) => { const t = e.target.closest('.stripe'); if (t && !t.classList.contains('empty')) dock.toggleArea(t.dataset.area); };
renderStripes(dock.areaState());
// Ctrl+wheel over a text window: its font size (the whole window is Ctrl+= / Ctrl+-)
window.addEventListener('wheel', (e) => {
  if (!(e.ctrlKey || e.metaKey) || !e.target.closest?.('.cm-editor')) return;
  e.preventDefault();
  fontSize('editor', e.deltaY < 0 ? 1 : -1);
}, { passive: false });
drag($('#split-left'), '--left-w', 'x', 120);
drag($('#split-right'), '--right-w', 'x', 200, -1);
drag($('#split-bottom'), '--bottom-h', 'y', 80, -1);

// ------------------------------------------------------------------------------------------- start
async function start() {
  connect();
  const snap = await call('hello');
  S.snap = snap;
  S.viewer = snap.viewer;
  S.project = snap.active_project;
  if (snap.settings?.theme && snap.settings.theme !== document.documentElement.dataset.theme && THEMES.includes(snap.settings.theme)) setTheme(snap.settings.theme);
  if (snap.settings?.appearance) appearance.apply(snap.settings.appearance);
  dock.restore(snap.settings?.layout);
  showService(snap.service || { state: 'off' });
  if (snap.service?.state === 'connected') host.loadAll().catch(fail);
  $('#st-voice').onclick = () => voiceToggle();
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
  setTimeout(loadRecentProjects, 0);
  window.__ideReady = performance.now() - T0;
  performance.mark('nspace-ready');
  renderLeft().then(() => { document.body.dataset.tree = '1'; }).catch(fail);
  updateBranch();
}
start().catch(fail);
