// The plugin host of the nspace IDE window: plugins (ui.js of a plugin folder, served by the nspace service) get an
// `ide` object: commands, keys, menus, views (windows) in a dock layout, the editor, their backend, the agent.
// Everything a plugin registers is owned by it and removed when it is reloaded or unloaded; its errors are caught,
// shown in the status line and sent to plugin_logs(name) for the agent. The reference: nspace/plugin_api.md.

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const AREAS = ['left', 'right', 'bottom', 'editor', 'float'];
// a docked area's element, splitter and size variable; 'editor' is the editor's bottom panel (under the editors, above
// the bottom panel)
const AREA_EL = { right: ['#right', '#split-right', '--right-w'], bottom: ['#bottom', '#split-bottom', '--bottom-h'],
  editor: ['#ebottom', '#split-ebottom', '--ebottom-h'] };
const DOCKED = ['right', 'bottom', 'editor'];
export const AREA_TITLES = { left: 'Left', right: 'Right', bottom: 'Bottom', editor: 'Editor Bottom', float: 'Float' };

// ------------------------------------------------------------------------------------------- dock
// Views live in areas: right and bottom are tabbed panels, left shares the side panel with Project / Commit,
// float are free windows. A tab is dragged to another area (or onto the editor to float); the layout is kept.
export class Dock {
  constructor(deps) {
    this.d = deps;                       // {app, $, saveLayout(layout), leftShow(id|null), onError(owner, e)}
    this.views = new Map();              // id -> view
    this.areas = { right: { ids: [], active: null }, bottom: { ids: [], active: null }, editor: { ids: [], active: null }, left: { ids: [], active: null } };
    this.saved = { views: {}, sizes: {} };
    this.z = 50;
    this.results = null;                 // the built-in results view of the bottom area (usages, search, history)
    this.project = null;                 // the active project: most panels belong to it (see switchProject)
    this.byProject = new Map();          // project -> {open, active, results}: what its panels were when it was left
  }

  // ----------------------------------------------------------------- panels of a project
  // A panel belongs to the active project unless its spec says `global: true`: switching the project puts away the
  // panels of the old one (which were open, which was in front, the results view's content) and brings back those of
  // the new one, also into a collapsed area (it stays collapsed). The views keep their instances: a plugin keeps
  // its own state per project with ide.events.on('project').
  _ofProject(v) { return v.id === 'results' || !v.spec?.global; }
  _snapshot() {
    const snap = { open: [], active: {}, results: null };
    for (const v of this.views.values()) if (this._ofProject(v) && v.open) snap.open.push(v.id);
    for (const a of DOCKED) snap.active[a] = this.areas[a].active;
    const r = this.views.get('results');
    if (r?.open && r.el) snap.results = { title: r.title, nodes: [...r.el.childNodes] };
    return snap;
  }
  switchProject(to) {
    const from = this.project;
    if (from === to) return;
    if (from != null) this.byProject.set(from, this._snapshot());
    this.project = to;
    for (const v of [...this.views.values()]) if (this._ofProject(v) && v.open) this._put(v);
    const snap = this.byProject.get(to) || this._savedOf(to);
    if (snap) this._bringBack(snap);
    this.save();
  }
  _put(v) {                                  // hide without the hidden() hook's side effects on the layout
    v.open = false;
    this._detach(v);
    try { v.inst?.hidden?.(); } catch (e) { this.d.onError(v.owner, e); }
  }
  _savedOf(pid) {
    const x = this.saved.projects?.[pid];
    return x ? { open: x.open || [], active: x.active || {}, results: null } : null;
  }
  _bringBack(snap) {
    const quiet = { focus: false, keepCollapsed: true };
    for (const id of snap.open) {
      if (id === 'results') {
        if (snap.results) { const c = this.showResults(snap.results.title, null, quiet); c.append(...snap.results.nodes); }
      } else if (this.views.has(id)) this.show(id, quiet);
    }
    for (const a of DOCKED) {          // the one that was in front
      const id = snap.active?.[a];
      if (id && this.views.get(id)?.open && this.views.get(id).area === a) { this.areas[a].active = id; this._render(a); }
    }
  }

  restore(layout) {
    this.saved = { views: {}, sizes: {}, collapsed: {}, ...(layout || {}) };
    for (const [k, v] of Object.entries(this.saved.sizes || {})) if (v) this.d.app.style.setProperty(k, v);
    // a docked area starts empty: its saved size is kept for when a view opens there, its row is 0 until then (else
    // an area nothing opens in keeps its height: a black empty band where the bottom panel was)
    for (const a of DOCKED) {
      const k = AREA_EL[a][2];
      const cur = this.d.app.style.getPropertyValue(k);
      if (cur && cur !== '0px') this[`_${a}Size`] = cur;
      if (!this.areas[a].ids.length) this.d.app.style.setProperty(k, '0px');
    }
    const c = this.saved.collapsed || {};
    this.d.app.classList.toggle('no-left', !!c.left);
    for (const a of DOCKED) this.areas[a].collapsed = !!c[a];
    // the areas the last session had views open in keep their place from the first paint: their views come with the
    // plugins a moment later and fill it, nothing moves under the user (settle() gives up the ones nobody came to)
    this._expect = {};
    const mine = this.project != null ? this.saved.projects?.[this.project] : null;
    for (const [id, sv] of Object.entries(this.saved.views || {})) {
      const open = mine?.open?.includes(id) || sv.open;
      if (open && !sv.float && DOCKED.includes(sv.area) && !c[sv.area]) (this._expect[sv.area] ||= new Set()).add(id);
    }
    for (const a of DOCKED) if (this._expect[a] && !this.areas[a].ids.length) this._render(a);
    this._areasChanged();
  }

  // the plugins are in: an area kept for views that did not come is given up
  settle() {
    setTimeout(() => {                 // after the views' own show (register shows them at the next tick)
      const was = this._expect || {};
      this._expect = {};
      for (const a of Object.keys(was)) this._render(a);
    }, 0);
  }

  // ----------------------------------------------------------------- collapse an area (its tabs stay), like the tool window stripes
  // An area is empty (no open views), shown, or collapsed. A collapsed area keeps its views alive (iframes keep their state);
  // showing a view in it expands it.
  isCollapsed(area) { return area === 'left' ? this.d.app.classList.contains('no-left') : !!this.areas[area]?.collapsed; }
  isEmpty(area) { return area === 'left' ? false : !this.areas[area]?.ids.length; }
  collapse(area, on = true) {
    if (!['left', ...DOCKED].includes(area)) throw new Error(`no area ${area} (left, right, bottom, editor)`);
    if (area === 'left') this.d.app.classList.toggle('no-left', !!on);
    else { this.areas[area].collapsed = !!on; this._render(area); }
    if (!on) this._hidAll = null;
    this._areasChanged();
    this.save();
    return this.areaState();
  }
  toggleArea(area) { return this.collapse(area, !this.isCollapsed(area)); }
  // hide every panel; the second press brings back the ones it hid
  hideAll() {
    const open = ['left', ...DOCKED].filter((a) => !this.isEmpty(a) && !this.isCollapsed(a));
    if (open.length) { for (const a of open) this.collapse(a, true); this._hidAll = open; }
    else for (const a of (this._hidAll || ['left', 'right', 'bottom'])) this.collapse(a, false);
    return this.areaState();
  }
  areaState() {
    const st = {};
    for (const a of ['left', ...DOCKED]) {
      st[a] = { collapsed: this.isCollapsed(a), empty: this.isEmpty(a),
                views: a === 'left' ? this.areas.left.ids.slice() : this.areas[a].ids.slice(), active: this.areas[a].active };
    }
    return st;
  }
  _areasChanged() { try { this.d.onAreas?.(this.areaState()); } catch (e) { console.error(e); } }

  layout() {
    const views = { ...this.saved.views };
    for (const v of this.views.values()) {
      if (v.transient) continue;
      views[v.id] = { area: v.area, open: v.open, float: v.float || null, ...(v.closed ? { closed: true } : {}) };
    }
    const st = this.d.app.style;
    const sizes = {};
    for (const k of ['--right-w', '--bottom-h', '--ebottom-h', '--left-w']) { const x = st.getPropertyValue(k); if (x && x !== '0px') sizes[k] = x; }
    const projects = { ...(this.saved.projects || {}) };
    const keep = (snap) => ({ open: snap.open.filter((id) => id !== 'results' && !this.views.get(id)?.transient), active: snap.active });
    for (const [pid, snap] of this.byProject) projects[pid] = keep(snap);
    if (this.project != null) projects[this.project] = keep(this._snapshot());
    return { views, sizes, projects,
             collapsed: { left: this.isCollapsed('left'), right: !!this.areas.right.collapsed, bottom: !!this.areas.bottom.collapsed,
                          editor: !!this.areas.editor.collapsed } };
  }
  save() { clearTimeout(this._t); this._t = setTimeout(() => this.d.saveLayout(this.layout()), 400); }

  register(id, spec, owner) {
    if (this.views.has(id)) this.unregister(id);
    const saved = this.saved.views[id] || {};
    const area = AREAS.includes(saved.area) ? saved.area : (AREAS.includes(spec.area) ? spec.area : 'right');
    const v = { id, owner, spec, title: spec.title || id, area, open: false, el: null, inst: null,
                float: saved.float || null, transient: !!spec.transient, closed: !!saved.closed };
    this.views.set(id, v);
    const mine = !spec.global && this.project != null ? this.saved.projects?.[this.project] : null;
    const was = mine ? mine.open.includes(id) : saved.open;
    const open = was || !!spec.keep;   // closed before it was kept: open again
    // spec.always: a tab of its area from the start (Agents next to Project), there in the background - not in front,
    // its content loads at once; the user closing it is kept
    const always = !open && spec.always && !saved.closed;
    if ((open || always) && !spec.transient) {
      setTimeout(() => this.views.get(id) === v && this.show(id, { focus: false, keepCollapsed: true, quiet: always }), 0);
    }
    return v;
  }

  unregister(id) {
    const v = this.views.get(id);
    if (!v) return;
    if (v.open) this._detach(v);
    this._dispose(v);
    this.views.delete(id);
  }

  _dispose(v) {
    try { v.inst?.dispose?.(); } catch (e) { this.d.onError(v.owner, e); }
    v.inst = null;
    v.el?.remove();
    v.el = null;
  }

  _container(v) {
    if (!v.el) {
      v.el = document.createElement('div');
      v.el.className = 'view';
      v.el.dataset.view = v.id;
      v.el.tabIndex = -1;
    }
    if (v.spec?.keys) v.el._keys = v.spec.keys;          // the view's own keys while the focus is in it (app.js panelKeys)
    return v.el;
  }

  _create(v) {
    if (v.inst) return;
    const el = this._container(v);
    try {
      const r = v.spec.create ? v.spec.create(el, this._handle(v)) : null;
      v.inst = r && typeof r === 'object' ? r : (typeof r === 'function' ? { dispose: r } : {});
    } catch (e) {
      v.inst = {};
      el.innerHTML = `<div class="view-error">${esc(v.title)} failed: ${esc(e.message || e)}</div>`;
      this.d.onError(v.owner, e);
    }
  }

  _handle(v) {
    return {
      id: v.id,
      setTitle: (t) => { v.title = t; this._render(v.area); if (v.fw) v.fw.querySelector('.fw-title').textContent = t; },
      show: () => this.show(v.id), hide: () => this.hide(v.id), area: () => v.area,
    };
  }

  isOpen(id) { return !!this.views.get(id)?.open; }

  show(id, opts = {}) {
    const v = this.views.get(id);
    if (!v) throw new Error(`no view ${id}`);
    if (opts.area && opts.area !== v.area) { this.move(id, opts.area); return v; }
    // a view brought back quietly (the start, a plugin loaded later) does not take the left panel from what the
    // user chose in it since (Ctrl+K: the Commit view stays)
    const quiet = opts.quiet || (v.area === 'left' && this.leftChosen && opts.focus === false && opts.keepCollapsed);
    this._create(v);
    v.closed = false;
    if (!v.open) { v.open = true; this._attach(v, quiet); }
    if (v.area === 'float') { v.fw.style.zIndex = String(++this.z); }
    else {
      // background: a tab of its own in the area, the one in front stays in front
      if (!quiet && (!opts.background || !this.areas[v.area].active || this.areas[v.area].active === id)) this.areas[v.area].active = id;
      if (this.isCollapsed(v.area) && !opts.keepCollapsed) {
        if (v.area === 'left') this.d.app.classList.remove('no-left'); else this.areas[v.area].collapsed = false;
        this._areasChanged();
      }
      this._render(v.area);
    }
    if (opts.focus !== false) {
      try { v.inst?.focus ? v.inst.focus() : v.el.focus({ preventScroll: true }); } catch (e) { /* */ }
    }
    try { v.inst?.shown?.(); } catch (e) { this.d.onError(v.owner, e); }
    if (!v.transient) this.save();
    return v;
  }

  hide(id) {
    const v = this.views.get(id);
    if (!v || !v.open) return;
    v.open = false;
    this._detach(v);
    try { v.inst?.hidden?.(); } catch (e) { this.d.onError(v.owner, e); }
    if (!v.transient) this.save();
    if (v.spec.disposeOnHide) this._dispose(v);
  }

  // what the user closes (a tab's ✕, the panel's ✕, middle click, Shift+Esc, the menu): a view that is always there
  // (spec.keep: the agents' Chat and Files - nothing would open them again) is not closed; its panel is collapsed
  close(id) {
    const v = this.views.get(id);
    if (!v) return;
    if (v.spec.keep) { if (v.area !== 'float' && v.area !== 'editor') this.collapse(v.area, true); return; }
    if (v.spec.always) v.closed = true;          // closed by the user: not opened at the start any more (show: again)
    this.hide(id);
  }

  toggle(id) { this.isOpen(id) && this._visible(this.views.get(id)) ? this.hide(id) : this.show(id); }
  _visible(v) { return v.area === 'float' || (this.areas[v.area].active === v.id && !this.isCollapsed(v.area)); }

  move(id, area) {
    const v = this.views.get(id);
    if (!v || !AREAS.includes(area)) throw new Error(`no view ${id} or area ${area}`);
    const was = v.open;
    if (was) { v.open = false; this._detach(v); }
    v.area = area;
    this.show(id);
    this.save();
  }

  _attach(v, quiet = false) {
    if (v.area === 'float') return this._float(v);
    const a = this.areas[v.area];
    if (!a.ids.includes(v.id)) {
      a.ids.push(v.id);
      // a view's spec may say where its tab stands (order: smaller first; no order: after, in the order opened)
      const ord = (id) => this.views.get(id)?.spec?.order ?? 1000;
      a.ids = a.ids.map((id, i) => [id, i]).sort((x, y) => ord(x[0]) - ord(y[0]) || x[1] - y[1]).map((x) => x[0]);
    }
    if (!quiet) a.active = v.id;
    this._render(v.area);
  }

  _detach(v) {
    if (v.fw) { v.fw.remove(); v.fw = null; }
    for (const [name, a] of Object.entries(this.areas)) {
      const i = a.ids.indexOf(v.id);
      if (i < 0) continue;
      a.ids.splice(i, 1);
      if (a.active === v.id) a.active = a.ids[Math.min(i, a.ids.length - 1)] || null;
      this._render(name);
    }
    v.el?.remove();
  }

  // ----------------------------------------------------------------- the right and bottom panels, the left one
  _render(area) {
    const { $, app } = this.d;
    if (area === 'left') return this._renderLeft();
    const a = this.areas[area];
    const [rootSel, splitSel, k] = AREA_EL[area];
    const root = $(rootSel), split = $(splitSel);
    this._areasChanged();
    if (a.ids.length && a.collapsed) {          // collapsed: hidden, but the views stay in the DOM
      const cur = app.style.getPropertyValue(k);
      if (cur && cur !== '0px') this[`_${area}Size`] = cur;
      app.style.setProperty(k, '0px');
      root.classList.add('hidden'); split.classList.add('hidden');
      return;
    }
    if (!a.ids.length && this._expect?.[area]?.size && !a.collapsed) {    // its views are coming: the place is kept
      root.innerHTML = '<div class="panel-head dock-wait"></div>';
      root.classList.remove('hidden'); split.classList.remove('hidden');
      const cur = app.style.getPropertyValue(k);
      if (!cur || cur === '0px') app.style.setProperty(k, this[`_${area}Size`] || this.saved.sizes?.[k] || ({ right: '42vw', bottom: '34vh', editor: '45%' })[area]);
      return;
    }
    if (!a.ids.length) {
      root.classList.add('hidden'); split.classList.add('hidden');
      const cur = app.style.getPropertyValue(k);
      if (cur && cur !== '0px') this[`_${area}Size`] = cur;
      app.style.setProperty(k, '0px');
      root.innerHTML = '';
      return;
    }
    if (!root.querySelector(':scope > .dock-head')) {
      root.innerHTML = `<div class="panel-head dock-head"><div class="dock-tabs"></div><span class="grow"></span>`
        + `<button class="tb" data-a="menu" title="Move, close">⋯</button><button class="tb" data-a="min" title="Collapse the panel (its tabs stay)">▁</button>`
        + `<button class="tb" data-a="close" title="Close the view (Shift+Esc)">✕</button></div>`
        + `<div class="dock-body"></div>`;
      root.querySelector('[data-a=close]').onclick = () => a.active && this.close(a.active);
      root.querySelector('[data-a=min]').onclick = () => this.collapse(area, true);
      root.querySelector('[data-a=menu]').onclick = (e) => a.active && this.viewMenu(a.active, e.currentTarget);
      this._dropTarget(root, area);
    }
    const wasHidden = root.classList.contains('hidden') || root.style.display === 'none';
    root.classList.remove('hidden'); split.classList.remove('hidden');
    const cur = app.style.getPropertyValue(k);
    if (wasHidden || !cur || cur === '0px') app.style.setProperty(k, this[`_${area}Size`] || this.saved.sizes?.[k] || ({ right: '42vw', bottom: '34vh', editor: '45%' })[area]);
    const tabs = root.querySelector('.dock-tabs');
    tabs.innerHTML = a.ids.map((id) => {
      const v = this.views.get(id);
      return `<span class="dock-tab ${id === a.active ? 'on' : ''}" draggable="true" data-id="${esc(id)}" title="${esc(v.spec.description || v.title)}">${esc(v.title)}${v.spec.keep ? '' : '<i data-x>✕</i>'}</span>`;
    }).join('');
    tabs.onclick = (e) => {
      const t = e.target.closest('.dock-tab'); if (!t) return;
      if (e.target.closest('[data-x]')) this.close(t.dataset.id); else this.show(t.dataset.id);
    };
    tabs.oncontextmenu = (e) => { const t = e.target.closest('.dock-tab'); if (t) { e.preventDefault(); this.viewMenu(t.dataset.id, t); } };
    tabs.onauxclick = (e) => { const t = e.target.closest('.dock-tab'); if (t && e.button === 1) this.close(t.dataset.id); };
    for (const t of tabs.querySelectorAll('.dock-tab')) this._dragSource(t, t.dataset.id);
    const body = root.querySelector('.dock-body');
    for (const id of a.ids) {
      const el = this._container(this.views.get(id));
      if (el.parentElement !== body) body.appendChild(el);
      el.classList.toggle('hidden', id !== a.active);
    }
  }

  _renderLeft() {
    const a = this.areas.left;
    this.d.leftViews(a.ids.map((id) => this.views.get(id)), a.active, (id) => { a.active = id; this._render('left'); });
  }

  // the user's choice in the left panel (a view, or null: the project or the Commit tree of the window itself)
  leftActivate(id) { this.leftChosen = true; if (this.areas.left.active !== id) { this.areas.left.active = id; this.save(); } }

  // ----------------------------------------------------------------- floating windows
  _float(v) {
    const fw = document.createElement('div');
    fw.className = 'float-win';
    const f = v.float || { x: Math.round(innerWidth * 0.3), y: Math.round(innerHeight * 0.15), w: Math.round(innerWidth * 0.4), h: Math.round(innerHeight * 0.55) };
    f.x = Math.max(0, Math.min(f.x, innerWidth - 120)); f.y = Math.max(0, Math.min(f.y, innerHeight - 60));
    Object.assign(fw.style, { left: `${f.x}px`, top: `${f.y}px`, width: `${f.w}px`, height: `${f.h}px`, zIndex: String(++this.z) });
    fw.innerHTML = `<div class="panel-head fw-head"><span class="fw-title">${esc(v.title)}</span><span class="grow"></span>`
      + `<button class="tb" data-a="menu" title="Dock, close">⋯</button><button class="tb" data-a="close" title="Close">✕</button></div><div class="dock-body"></div>`;
    fw.querySelector('.dock-body').appendChild(this._container(v));
    v.el.classList.remove('hidden');
    fw.querySelector('[data-a=close]').onclick = () => this.close(v.id);
    fw.querySelector('[data-a=menu]').onclick = (e) => this.viewMenu(v.id, e.currentTarget);
    fw.addEventListener('mousedown', () => { fw.style.zIndex = String(++this.z); }, true);
    const head = fw.querySelector('.fw-head');
    head.draggable = false;
    head.onmousedown = (e) => {
      if (e.target.closest('button')) return;
      e.preventDefault();
      const sx = e.clientX - fw.offsetLeft, sy = e.clientY - fw.offsetTop;
      document.body.classList.add('dragging');
      const move = (m) => { fw.style.left = `${Math.max(0, m.clientX - sx)}px`; fw.style.top = `${Math.max(0, m.clientY - sy)}px`; this._dockHint(m); };
      const up = (m) => {
        removeEventListener('mousemove', move); removeEventListener('mouseup', up);
        document.body.classList.remove('dragging');
        const target = this._dockHint(m, true);
        if (target) return this.move(v.id, target);
        this._keepFloat(v, fw);
      };
      addEventListener('mousemove', move); addEventListener('mouseup', up);
    };
    new ResizeObserver(() => { if (v.fw === fw) this._keepFloat(v, fw); }).observe(fw);
    document.body.appendChild(fw);
    v.fw = fw;
  }

  _keepFloat(v, fw) {
    v.float = { x: fw.offsetLeft, y: fw.offsetTop, w: fw.offsetWidth, h: fw.offsetHeight };
    this.save();
  }

  // a floating window dragged to an edge of the window docks there
  _dockHint(m, done) {
    const edge = 40;
    const t = m.clientX > innerWidth - edge ? 'right' : m.clientY > innerHeight - edge ? 'bottom' : m.clientX < edge ? 'left' : null;
    let hint = document.getElementById('dock-hint');
    if (done || !t) { hint?.remove(); return done ? t : null; }
    if (!hint) { hint = document.createElement('div'); hint.id = 'dock-hint'; document.body.appendChild(hint); }
    hint.className = `dock-hint-${t}`;
    return t;
  }

  // ----------------------------------------------------------------- drag a tab to another area
  _dragSource(el, id) {
    el.ondragstart = (e) => {
      e.dataTransfer.setData('application/x-nspace-view', id);
      e.dataTransfer.effectAllowed = 'move';
      this._dragging = id;
      setTimeout(() => this._zones(true), 0);
    };
    el.ondragend = () => { this._dragging = null; this._zones(false); };
  }

  _zones(on) {
    document.getElementById('dock-zones')?.remove();
    if (!on) return;
    const z = document.createElement('div');
    z.id = 'dock-zones';
    z.innerHTML = ['left', 'right', 'bottom', 'editor', 'float'].map((a) => `<div class="dz dz-${a}" data-area="${a}">${a === 'editor' ? 'editor bottom' : a}</div>`).join('');
    for (const el of z.querySelectorAll('.dz')) {
      el.ondragover = (e) => { e.preventDefault(); el.classList.add('on'); };
      el.ondragleave = () => el.classList.remove('on');
      el.ondrop = (e) => {
        e.preventDefault();
        const id = e.dataTransfer.getData('application/x-nspace-view') || this._dragging;
        const area = el.dataset.area;
        this._zones(false);
        if (!id) return;
        const v = this.views.get(id);
        if (area === 'float') v.float = { x: Math.max(0, e.clientX - 200), y: Math.max(0, e.clientY - 20), w: Math.round(innerWidth * 0.4), h: Math.round(innerHeight * 0.5) };
        this.move(id, area);
      };
    }
    document.body.appendChild(z);
  }

  _dropTarget() { /* the zones overlay takes the drops */ }

  viewMenu(id, anchor) {
    const v = this.views.get(id);
    if (!v) return;
    const items = [
      ...['left', 'right', 'bottom', 'editor', 'float'].filter((a) => a !== v.area).map((a) => ({ title: a === 'float' ? 'Float' : `Move to ${AREA_TITLES[a]}`, run: () => this.move(id, a) })),
      ...(v.spec.keep ? [] : [{ title: 'Close', run: () => this.hide(id) }]),
    ];
    this.d.contextMenu(items, anchor);
  }

  // ----------------------------------------------------------------- the built-in results view (bottom)
  showResults(title, el, opts = { focus: false }) {
    if (!this.views.has('results')) {
      this.register('results', { title, area: 'bottom', transient: true, create: () => ({}) }, 'ide');
    }
    const v = this.views.get('results');
    v.title = title;
    const c = this._container(v);
    c.innerHTML = '';
    c.classList.add('results');
    if (el) c.appendChild(el);
    v.inst = v.inst || {};
    this.show('results', opts);
    this._render(v.area === 'float' ? 'bottom' : v.area);
    return c;
  }

  list() {
    return [...this.views.values()].map((v) => ({ id: v.id, title: v.title, owner: v.owner, area: v.area, open: v.open,
                                                  visible: v.open && this._visible(v) }));
  }
}

// ------------------------------------------------------------------------------------------- screens
// A screen is another view of the whole window: it takes the place of the panels and the editors (the menu bar and the
// status line stay; the status line has a button per screen, the IDE's own first). One screen at a time; the IDE comes back with screens.hide() (or Esc on an empty spot, or
// opening a file). Its DOM is made once and kept while hidden (state stays, like a view's).
// Its font: spec.fontSize (px, the plugin's own setting) or the interface's; the user's size for it (Settings ->
// Appearance, Ctrl+wheel over it: appearance.views['screen:<id>']) wins. Sizes in a screen go in em.
export class Screens {
  constructor(deps) {
    this.d = deps;                // {app, el (the screen's container), onError(owner, e), onChange(id|null)}
    this.map = new Map();         // id -> {id, title, owner, spec, el, inst}
    this.cur = null;
  }
  register(id, spec, owner) {
    if (this.map.has(id)) this.unregister(id);
    this.map.set(id, { id, title: spec.title || id, owner, spec, el: null, inst: null });
    this.d.onList?.();
  }
  unregister(id) {
    const s = this.map.get(id);
    if (!s) return;
    if (this.cur === id) this.hide();
    try { s.inst?.dispose?.(); } catch (e) { this.d.onError(s.owner, e); }
    s.el?.remove();
    this.map.delete(id);
    this.d.onList?.();
  }
  show(id) {
    const s = this.map.get(id);
    if (!s) throw new Error(`no screen ${id}`);
    if (this.cur && this.cur !== id) this._put(this.map.get(this.cur));
    if (!s.el) {
      s.el = document.createElement('div');
      s.el.className = 'screen';
      s.el.dataset.screen = id;
      this._font(s);
      this.d.el.appendChild(s.el);
      try { s.inst = s.spec.create(s.el, { id, close: () => this.hide(), setTitle: (t) => { s.title = t; } }) || {}; }
      catch (e) { this.d.onError(s.owner, e); s.inst = {}; }
    }
    this.cur = id;
    for (const x of this.map.values()) x.el?.classList.toggle('on', x === s);
    this.d.el.classList.remove('hidden');
    this.d.app.classList.add('screen-on');
    try { s.inst.shown?.(); s.inst.focus?.(); } catch (e) { this.d.onError(s.owner, e); }
    this.d.onChange?.(id);
    this.d.onList?.();
  }
  _put(s) {
    if (!s) return;
    s.el?.classList.remove('on');
    try { s.inst?.hidden?.(); } catch (e) { this.d.onError(s.owner, e); }
  }
  hide() {
    if (!this.cur) return;
    this._put(this.map.get(this.cur));
    this.cur = null;
    this.d.el.classList.add('hidden');
    this.d.app.classList.remove('screen-on');
    this.d.onChange?.(null);
    this.d.onList?.();
  }
  // the plugin changes its screen: {fontSize, title, icon, keys}
  update(id, patch = {}) {
    const s = this.map.get(id);
    if (!s) return;
    Object.assign(s.spec, patch);
    if (patch.title) s.title = patch.title;
    this._font(s);
    this.d.onList?.();
  }
  _font(s) {
    const px = +s.spec.fontSize;
    if (s.el) s.el.style.setProperty('--screen-size', px >= 8 && px <= 40 ? `${px}px` : 'var(--ui-size)');
  }
  toggle(id) { this.cur === id ? this.hide() : this.show(id); }
  // keys the shown screen adds to Ctrl+Q: its instance's leader, [[key, title, run], ...] (or a function giving them)
  leader() {
    const s = this.cur && this.map.get(this.cur);
    try { const l = s?.inst?.leader; return (typeof l === 'function' ? l() : l) || []; }
    catch (e) { this.d.onError(s.owner, e); return []; }
  }
  current() { return this.cur; }
  list() {
    return [...this.map.values()].map((s) => ({ id: s.id, title: s.title, owner: s.owner, icon: s.spec.icon || '',
                                                 keys: s.spec.keys || '', fontSize: +s.spec.fontSize || null,
                                                 open: this.cur === s.id }));
  }
}

// ------------------------------------------------------------------------------------------- the plugin host
export class PluginHost {
  constructor(deps) {
    this.d = deps;   // {call, actions, menus, dock, ui:{toast,status,pick,input,confirm,contextMenu}, editor, project, fire}
    this.plugins = new Map();        // name -> {name, version, mod, owned: [dispose fns], error, registered}
    this.listeners = new Map();      // event -> Set(fn) (IDE events: tab, cursor, save, project)
    this.backendOn = new Map();      // "plugin\0topic" -> Set(fn)
    this.loading = null;
    addEventListener('error', (e) => this._stray(e.error || e.message, e.filename));
    addEventListener('unhandledrejection', (e) => this._stray(e.reason));
  }

  // errors thrown from a plugin's own code outside of the host's wrappers (timers, its event listeners)
  _stray(err, file) {
    const stack = `${file || ''}\n${err?.stack || ''}`;
    const m = /\/plugins\/([a-z0-9_]+)@/i.exec(stack);
    if (m) this.report(m[1], err);
  }

  report(name, err, where = 'window') {
    const msg = err?.message || String(err);
    console.error(`[plugin ${name}]`, err);
    this.d.ui.status(`Plugin ${name}: ${msg}`);
    const p = this.plugins.get(name);
    if (p) p.errors = [...(p.errors || []).slice(-19), msg];
    this.d.call('plugin_log', { plugin: name, message: msg, stack: err?.stack || '', level: 'error', where }).catch(() => {});
  }

  guard(name, fn) {
    return (...a) => {
      try {
        const r = fn(...a);
        if (r && typeof r.then === 'function') return r.catch((e) => { this.report(name, e); throw e; });
        return r;
      } catch (e) { this.report(name, e); throw e; }
    };
  }

  // one at a time: the start's load (the plugins kept from the last start) and the service's coming do not overlap
  loadAll() {
    this._loading = (this._loading || Promise.resolve()).catch(() => {}).then(() => this._loadAll());
    return this._loading;
  }

  async _loadAll() {
    let list = [];
    try { list = await this.d.call('plugin_ui'); } catch (e) { return; }
    const names = new Set(list.map((p) => p.name));
    for (const name of [...this.plugins.keys()]) if (!names.has(name)) this.unload(name);
    for (const p of list) {
      const cur = this.plugins.get(p.name);
      if (!cur || cur.version !== p.version) await this.load(p.name, p.version, p);
    }
  }

  async load(name, version, info = {}) {
    this.unload(name);
    const p = { name, version, info, mod: null, owned: [], error: null, errors: [], registered: { commands: [], views: [], menus: [], keys: [] } };
    this.plugins.set(name, p);
    const ide = this.api(p);
    try {
      p.mod = await import(`/plugins/${encodeURIComponent(name)}@${version}/ui.js`);
      if (typeof p.mod.activate !== 'function') throw new Error('ui.js has no exported activate(ide)');
      await p.mod.activate(ide);
    } catch (e) {
      p.error = e?.message || String(e);
      this.report(name, e, 'activate');
      this._disposeOwned(p);
    }
    return { loaded: !p.error, error: p.error, version, registered: p.registered };
  }

  unload(name) {
    const p = this.plugins.get(name);
    if (!p) return;
    try { p.mod?.deactivate?.(); } catch (e) { this.report(name, e); }
    this._disposeOwned(p);
    this.plugins.delete(name);
  }

  _disposeOwned(p) {
    for (const f of p.owned.splice(0).reverse()) { try { f(); } catch (e) { console.error(e); } }
  }

  // events from the service: plugin.reloaded, ui.<plugin>.<topic>
  async onServiceEvent(ev) {
    if (ev.topic === 'plugin.reloaded') {
      const d = ev.data || {};
      if (!d.loaded || !d.ui) { this.unload(d.name); return; }
      const r = await this.load(d.name, d.version);
      this.d.ui.status(r.loaded ? `Plugin ${d.name} reloaded` : `Plugin ${d.name}: ${r.error}`);
      return;
    }
    if (ev.topic.startsWith('ui.')) {
      const { plugin, topic, data } = ev.data || {};
      for (const fn of this.backendOn.get(`${plugin}\0${topic}`) || []) fn(data);
      for (const fn of this.backendOn.get(`${plugin}\0*`) || []) fn(data, topic);
    }
  }

  fire(event, data) {
    for (const fn of this.listeners.get(event) || []) fn(data);
  }

  // ----------------------------------------------------------------- the `ide` object of one plugin
  api(p) {
    const name = p.name, d = this.d, host = this;
    const own = (f) => { p.owned.push(f); return f; };
    const g = (fn) => this.guard(name, fn);
    const on = (map, key, fn) => {
      const set = map.get(key) || new Set(); map.set(key, set);
      const w = g(fn); set.add(w);
      return own(() => set.delete(w));
    };
    const store = (prefix) => ({
      get(k, dflt = null) { try { const v = localStorage.getItem(`${prefix}${k}`); return v == null ? dflt : JSON.parse(v); } catch (e) { return dflt; } },
      set(k, v) { localStorage.setItem(`${prefix}${k}`, JSON.stringify(v)); },
      remove(k) { localStorage.removeItem(`${prefix}${k}`); },
    });
    return {
      name, version: p.version,
      asset: (path) => `/plugins/${encodeURIComponent(name)}@${p.version}/${String(path).replace(/^\/+/, '')}`,
      onDispose: (fn) => own(g(fn)),
      log: (...a) => console.log(`[${name}]`, ...a),
      error: (e) => host.report(name, e instanceof Error ? e : new Error(String(e))),

      commands: {
        register(spec) {
          if (!spec?.id || typeof spec.run !== 'function') throw new Error('commands.register needs {id, run}');
          const a = { id: spec.id, title: spec.title || spec.id, keys: spec.keys || [], owner: name,
                      description: spec.description || '', run: g(spec.run) };
          d.actions.add(a);
          p.registered.commands.push(a.id);
          if (spec.menu) { d.menus.add(spec.menu, a.id); own(() => d.menus.remove(spec.menu, a.id)); }
          return own(() => d.actions.remove(a.id, name));
        },
        run: (id, args) => d.actions.run(id, args),
        list: () => d.actions.list(),
      },
      keymap: {
        bind(keys, commandId) { d.actions.bind(keys, commandId); p.registered.keys.push(keys); return own(() => d.actions.unbind(keys, commandId)); },
      },
      menus: {
        add(menu, commandId) { d.menus.add(menu, commandId); p.registered.menus.push(`${menu}/${commandId}`); return own(() => d.menus.remove(menu, commandId)); },
      },
      views: {
        register(id, spec) {
          const s = { ...spec, create: spec.create ? g(spec.create) : null };
          d.dock.register(id, s, name);
          p.registered.views.push(id);
          return own(() => d.dock.unregister(id));
        },
        show: (id, opts) => d.dock.show(id, opts),
        hide: (id) => d.dock.hide(id),
        toggle: (id) => d.dock.toggle(id),
        move: (id, area) => d.dock.move(id, area),
        isOpen: (id) => d.dock.isOpen(id),
        list: () => d.dock.list(),
        // panels: 'left' | 'right' | 'bottom'
        collapse: (area, on = true) => d.dock.collapse(area, on),
        toggleArea: (area) => d.dock.toggleArea(area),
        hideAll: () => d.dock.hideAll(),
        areas: () => d.dock.areaState(),
      },
      // another view of the whole window (in place of the panels and editors): register, show, hide (back to the IDE)
      screens: {
        register(id, spec) {
          if (!spec?.create) throw new Error('screens.register needs {create(el, screen)}');
          d.screens.register(id, { ...spec, create: g(spec.create) }, name);
          p.registered.views.push(`screen:${id}`);
          return own(() => d.screens.unregister(id));
        },
        show: (id) => d.screens.show(id),
        update: (id, patch) => d.screens.update(id, patch),     // {fontSize (px: its default), title, icon}
        hide: () => d.screens.hide(),
        toggle: (id) => d.screens.toggle(id),
        current: () => d.screens.current(),
      },
      // fonts and the color scheme; the page also has them as CSS variables: --ed-font --ed-size --ed-lh (text windows),
      // --ui-font --ui-size (everything else) and the scheme's colors (--bg --fg --acc ...)
      appearance: {
        get: () => d.appearance.get(),
        set: (patch) => d.appearance.set(patch),
        themes: () => d.appearance.themes(),
        on: (fn) => on(host.listeners, 'appearance', fn),
      },
      ui: {
        toast: (m) => d.ui.toast(m),
        status: (m, sticky) => d.ui.status(m, sticky),
        pick: (opts) => d.ui.pick(opts),
        input: (title, value, placeholder) => d.ui.input(title, value, placeholder),
        confirm: (text, yes, no) => d.ui.confirm(text, yes, no),
        menu: (items, anchor) => d.ui.contextMenu(items, anchor),
        open: (url) => d.call('open_url', { url }),          // an http(s) link in the user's browser
      },
      editor: {
        open: (path, at) => d.editor.open(path, at),
        active: () => d.editor.active(),
        highlight: (id, range, message, kind) => d.editor.highlight(id, range, message, kind),
        clear: (id) => d.editor.clear(id),
        diff: (o) => d.editor.diff(o),
        diffMark: (key, side, id, range, kind) => d.editor.diffMark(key, side, id, range, kind),
        diffUnmark: (key, id) => d.editor.diffUnmark(key, id),
        diffShow: (key, side, line) => d.editor.diffShow(key, side, line),
        hasDiff: (key) => d.editor.hasDiff(key),
        blinkTab: (key, ms) => d.editor.blinkTab(key, ms),
        ringTab: (key, ms) => d.editor.ringTab(key, ms),
        openBackground: (path) => d.editor.openBackground(path),
        blinkCall: (id, path, line, text) => d.editor.blinkCall(id, path, line, text),
        selectText: (path, range, ms) => d.editor.selectText(path, range, ms),
        // one step of a walk through the code: {file, line, end_line?, text?, select?, message?, viz?: {ids, step?}}
        show: (step) => d.editor.show(step),
      },
      project: () => d.project(),
      projects: () => d.projects(),
      backend: {
        call: (method, args) => d.call('plugin_rpc', { plugin: name, method, args: args || {} }),
        callOf: (plugin, method, args) => d.call('plugin_rpc', { plugin, method, args: args || {} }),
        on: (topic, fn) => on(host.backendOn, `${name}\0${topic}`, fn),
        onOf: (plugin, topic, fn) => on(host.backendOn, `${plugin}\0${topic}`, fn),
        tool: (tool, args) => d.call('tool_call', { name: tool, args: args || {} }),
      },
      agent: {
        send: (text, meta) => d.call('agent_send', { text, meta: { plugin: name, ...(meta || {}) } }),
        // the project's session (voice and ide.agent.send go to it): set it, read it
        use: (sessionId) => d.call('set_agent_session', { session_id: sessionId || null }),
        current: () => d.call('voice_session').catch(() => null),
        // what the user points at in this plugin's view while they speak ({clicked, ...}): sent with their words
        point: (what) => !!(d.point && d.point(what)),
        // the message cannot reach the session now: no waiting beeps, the reason in the status line
        undeliverable: (why) => d.undeliverable && d.undeliverable(why),
        skill: (skill, args, text) => d.call('agent_send', {
          text: `/${skill}${args && Object.keys(args).length ? ` ${JSON.stringify(args)}` : ''}${text ? `\n\n${text}` : ''}`,
          meta: { plugin: name, skill } }),
      },
      events: {
        on: (event, fn) => on(host.listeners, event, fn),
        emit: (event, data) => host.fire(`${name}.${event}`, data),
      },
      storage: Object.assign(store(`nspace.pl.${name}.`), {
        project: () => store(`nspace.pl.${name}.${d.project()?.root || '-'}.`),
      }),
    };
  }

  // ----------------------------------------------------------------- the agent drives the window (ide_* tools)
  async agentCommand(command, args = {}) {
    const d = this.d;
    if (command === 'ide.commands') return d.actions.list();
    if (command === 'ide.command') {
      if (!d.actions.has(args.id)) throw new Error(`no command ${args.id} (ide_commands lists them)`);
      const r = await d.actions.run(args.id, args.args || {});
      return r === undefined ? { done: true } : r;
    }
    if (command === 'ide.views') return [...d.dock.list(), ...d.screens.list().map((x) => ({ ...x, id: `screen:${x.id}`, area: 'screen' }))];
    if (command === 'ide.layout') {
      const a = args.action || 'state';
      if (a === 'collapse' || a === 'expand') d.dock.collapse(args.area, a === 'collapse');
      else if (a === 'toggle') d.dock.toggleArea(args.area);
      else if (a === 'hide_all') d.dock.hideAll();
      return d.dock.areaState();
    }
    if (command === 'ide.appearance') {
      if (args.set && Object.keys(args.set).length) d.appearance.set(args.set);
      return { ...d.appearance.get(), themes: d.appearance.themes() };
    }
    if (command === 'ide.view' && String(args.id).startsWith('screen:')) {
      const id = args.id.slice(7), a = args.action || 'show';
      if (a === 'hide') d.screens.hide(); else if (a === 'toggle') d.screens.toggle(id); else d.screens.show(id);
      return { id: args.id, open: d.screens.current() === id };
    }
    if (command === 'ide.view') {
      const a = args.action || 'show';
      if (a === 'move') d.dock.move(args.id, args.area);
      else if (a === 'hide') d.dock.hide(args.id);
      else if (a === 'toggle') d.dock.toggle(args.id);
      else d.dock.show(args.id, { area: args.area });
      const v = d.dock.list().find((x) => x.id === args.id);
      return v || { id: args.id, open: false };
    }
    if (command === 'ide.plugin.load') {
      return this.load(args.name, args.version || Date.now().toString(16));
    }
    if (command === 'ide.state') {
      return { project: d.project(), editor: d.editor.active(), views: d.dock.list().filter((v) => v.open),
               screen: d.screens.current(),
               plugins: [...this.plugins.values()].map((p) => ({ name: p.name, version: p.version, error: p.error,
                                                                 errors: p.errors.slice(-5), registered: p.registered })) };
    }
    throw new Error(`unknown command ${command}`);
  }
}
