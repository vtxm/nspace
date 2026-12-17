// The execution graph drawn as SVG: layered left to right (by the distance from the root), edges colored by kind,
// pan and zoom; nodes and edges know their place in the code (the view opens it on click).

const NS = 'http://www.w3.org/2000/svg';
export const KIND = {
  call: { color: '#8b949e', dash: '', title: 'call' },
  async: { color: '#4aa3ff', dash: '6 4', title: 'async' },
  continuation: { color: '#c38bff', dash: '2 3', title: 'continuation' },
  message: { color: '#ffa657', dash: '', title: 'message' },
  register: { color: '#56d364', dash: '1 3', title: 'register' },
  callback: { color: '#6e7681', dash: '4 3', title: 'callback' },
};
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const el = (tag, attrs = {}, parent) => {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
};

// ranks: the longest path along the edges (what runs after what), cycles broken by a depth-first walk from the root
function rankNodes(g, byId) {
  const out = new Map([...byId.keys()].map((k) => [k, []]));
  for (const e of g.edges) if (byId.has(e.src) && byId.has(e.dst) && e.src !== e.dst) out.get(e.src).push(e.dst);
  const state = new Map(), back = new Set();
  const dfs = (v) => {
    const stack = [[v, 0]];
    state.set(v, 1);
    while (stack.length) {
      const top = stack[stack.length - 1];
      const [u, i] = top;
      const next = out.get(u)[i];
      if (next === undefined) { state.set(u, 2); stack.pop(); continue; }
      top[1]++;
      const s = state.get(next);
      if (s === 1) back.add(`${u}\0${next}`);
      else if (!s) { state.set(next, 1); stack.push([next, 0]); }
    }
  };
  if (byId.has(g.root)) dfs(g.root);
  for (const k of byId.keys()) if (!state.get(k)) dfs(k);
  const indeg = new Map([...byId.keys()].map((k) => [k, 0]));
  for (const [u, vs] of out) for (const v of vs) if (!back.has(`${u}\0${v}`)) indeg.set(v, indeg.get(v) + 1);
  const q = [...byId.keys()].filter((k) => !indeg.get(k));
  for (const k of byId.keys()) byId.get(k).rank = 0;
  while (q.length) {
    const u = q.shift();
    for (const v of out.get(u)) {
      if (back.has(`${u}\0${v}`)) continue;
      byId.get(v).rank = Math.max(byId.get(v).rank, byId.get(u).rank + 1);
      indeg.set(v, indeg.get(v) - 1);
      if (!indeg.get(v)) q.push(v);
    }
  }
}

export function layout(g) {
  const byId = new Map(g.nodes.map((n) => [n.id, { ...n }]));
  rankNodes(g, byId);
  const ranks = [];
  for (const n of byId.values()) (ranks[n.rank] ||= []).push(n);
  for (let r = 0; r < ranks.length; r++) ranks[r] ||= [];
  // order within ranks: barycenter of the neighbors in the previous rank, a few sweeps
  const nb = new Map([...byId.keys()].map((k) => [k, []]));
  for (const e of g.edges) { if (byId.has(e.src) && byId.has(e.dst)) { nb.get(e.dst).push(e.src); nb.get(e.src).push(e.dst); } }
  ranks.forEach((rk) => rk.forEach((n, i) => { n.pos = i; }));
  for (let sweep = 0; sweep < 6; sweep++) {
    const order = sweep % 2 ? [...ranks.keys()].reverse() : [...ranks.keys()];
    for (const r of order) {
      const rk = ranks[r];
      for (const n of rk) {
        const ps = nb.get(n.id).map((id) => byId.get(id)).filter((m) => m.rank !== n.rank);
        n.bc = ps.length ? ps.reduce((a, m) => a + m.pos, 0) / ps.length : n.pos;
      }
      rk.sort((a, b) => a.bc - b.bc || a.label.localeCompare(b.label));
      rk.forEach((n, i) => { n.pos = i; });
    }
  }
  const W = (n) => Math.min(280, Math.max(96, n.label.length * 6.6 + 26));
  const colW = ranks.map((rk) => Math.max(96, ...rk.map(W)));
  const H = 26, VGAP = 18, HGAP = 90;
  const tallest = Math.max(...ranks.map((rk) => rk.length), 1);
  let x = 0;
  const xs = colW.map((w) => { const v = x; x += w + HGAP; return v; });
  for (const [r, rk] of ranks.entries()) {
    const off = ((tallest - rk.length) * (H + VGAP)) / 2;
    rk.forEach((n, i) => {
      n.w = W(n); n.h = H;
      n.x = xs[r] + (colW[r] - n.w) / 2;
      n.y = off + i * (H + VGAP);
    });
  }
  return { nodes: byId, width: x - HGAP, height: tallest * (H + VGAP) };
}

export class GraphView {
  constructor(host, handlers) {
    this.h = handlers;   // {onNode(n, e), onEdge(e, ev), onNodeDbl(n), onNodeMenu(n, ev)}
    this.svg = el('svg', { class: 'xg-svg', width: '100%', height: '100%' }, host);
    const defs = el('defs', {}, this.svg);
    for (const [k, v] of Object.entries(KIND)) {
      const m = el('marker', { id: `xg-arrow-${k}`, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' }, defs);
      el('path', { d: 'M0,0 L10,5 L0,10 z', fill: v.color }, m);
    }
    this.root = el('g', {}, this.svg);
    this.t = { x: 20, y: 20, k: 1 };
    this.hidden = new Set();
    this.sel = null;
    this._pan();
  }

  _apply() { this.root.setAttribute('transform', `translate(${this.t.x},${this.t.y}) scale(${this.t.k})`); }

  _pan() {
    let drag = null;
    this.svg.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || e.target.closest('.xg-node, .xg-edge')) return;
      drag = { x: e.clientX, y: e.clientY, tx: this.t.x, ty: this.t.y };
      this.svg.classList.add('panning');
    });
    addEventListener('mousemove', this._mm = (e) => { if (!drag) return; this.t.x = drag.tx + e.clientX - drag.x; this.t.y = drag.ty + e.clientY - drag.y; this._apply(); });
    addEventListener('mouseup', this._mu = () => { drag = null; this.svg.classList.remove('panning'); });
    this.svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const r = this.svg.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      const k = Math.min(3, Math.max(0.15, this.t.k * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
      this.t.x = px - ((px - this.t.x) * k) / this.t.k;
      this.t.y = py - ((py - this.t.y) * k) / this.t.k;
      this.t.k = k;
      this._apply();
    }, { passive: false });
  }

  dispose() { removeEventListener('mousemove', this._mm); removeEventListener('mouseup', this._mu); }

  render(g) {
    this.g = g;
    this.L = layout(g);
    this.root.innerHTML = '';
    const ge = el('g', {}, this.root), gn = el('g', {}, this.root);
    this.edgeEls = [];
    for (const e of g.edges) {
      if (this.hidden.has(e.kind)) continue;
      const a = this.L.nodes.get(e.src), b = this.L.nodes.get(e.dst);
      if (!a || !b) continue;
      const k = KIND[e.kind] || KIND.call;
      const [L, R] = [a, b];
      let d;
      if (L === R) {
        d = `M${L.x + L.w},${L.y + 8} C${L.x + L.w + 40},${L.y - 30} ${L.x + L.w - 30},${L.y - 30} ${L.x + L.w - 12},${L.y}`;
      } else if (R.x > L.x + L.w / 2) {
        const x1 = L.x + L.w, y1 = L.y + L.h / 2, x2 = R.x, y2 = R.y + R.h / 2, mx = (x1 + x2) / 2;
        d = `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
      } else {      // backwards (a loop in the execution): around below
        const x1 = L.x + L.w / 2, y1 = L.y + L.h, x2 = R.x + R.w / 2, y2 = R.y + R.h;
        const dy = 40 + Math.abs(x1 - x2) * 0.15;
        d = `M${x1},${y1} C${x1},${Math.max(y1, y2) + dy} ${x2},${Math.max(y1, y2) + dy} ${x2},${y2}`;
      }
      const grp = el('g', { class: `xg-edge xg-${e.kind}` }, ge);
      el('path', { d, class: 'xg-hit' }, grp);
      el('path', { d, stroke: k.color, 'stroke-dasharray': k.dash || null, fill: 'none', 'stroke-width': 1.6,
                   'marker-end': `url(#xg-arrow-${e.kind})` }, grp);
      el('title', {}, grp).textContent = `${k.title}${e.label ? `: ${e.label}` : ''}${e.rule ? ` [${e.rule}]` : ''}\n${e.path || ''}:${e.line}`;
      if (e.kind !== 'call' && e.label) {
        const p = grp.lastElementChild.previousElementSibling;
        const len = p.getTotalLength ? p.getTotalLength() : 0;
        const mid = len ? p.getPointAtLength(len / 2) : { x: (L.x + R.x) / 2, y: (L.y + R.y) / 2 };
        const t = el('text', { x: mid.x, y: mid.y - 4, class: 'xg-elabel', fill: k.color }, grp);
        t.textContent = e.label.length > 28 ? `${e.label.slice(0, 27)}…` : e.label;
      }
      grp.addEventListener('click', (ev) => this.h.onEdge?.(e, ev));
      this.edgeEls.push([e, grp]);
    }
    this.nodeEls = new Map();
    for (const n of this.L.nodes.values()) {
      const grp = el('g', { class: `xg-node xg-n-${n.kind}${n.id === g.root ? ' xg-root' : ''}${n.abstract ? ' xg-abstract' : ''}`, transform: `translate(${n.x},${n.y})` }, gn);
      el('rect', { width: n.w, height: n.h, rx: 6 }, grp);
      const t = el('text', { x: n.w / 2, y: n.h / 2 + 4, 'text-anchor': 'middle' }, grp);
      t.textContent = n.label;
      el('title', {}, grp).textContent = `${n.id}\n${n.path || '(no source)'}${n.line ? `:${n.line}` : ''}`;
      grp.addEventListener('click', (ev) => { this.select(n.id); this.h.onNode?.(n, ev); });
      grp.addEventListener('dblclick', (ev) => { ev.preventDefault(); this.h.onNodeDbl?.(n, ev); });
      grp.addEventListener('contextmenu', (ev) => { ev.preventDefault(); this.select(n.id); this.h.onNodeMenu?.(n, ev); });
      this.nodeEls.set(n.id, grp);
    }
    if (this.sel && this.nodeEls.has(this.sel)) this.select(this.sel);
  }

  fit() {
    const r = this.svg.getBoundingClientRect();
    if (!this.L || !r.width) return;
    const k = Math.min(1.4, Math.max(0.2, Math.min((r.width - 40) / Math.max(1, this.L.width), (r.height - 40) / Math.max(1, this.L.height))));
    this.t = { k, x: (r.width - this.L.width * k) / 2, y: Math.max(20, (r.height - this.L.height * k) / 2) };
    this._apply();
  }

  center(id) {
    const n = this.L?.nodes.get(id);
    const r = this.svg.getBoundingClientRect();
    if (!n || !r.width) return;
    this.t.x = r.width / 2 - (n.x + n.w / 2) * this.t.k;
    this.t.y = r.height / 2 - (n.y + n.h / 2) * this.t.k;
    this._apply();
  }

  select(id) {
    this.sel = id;
    for (const [k, g] of this.nodeEls || []) g.classList.toggle('xg-sel', k === id);
    for (const [e, g] of this.edgeEls || []) g.classList.toggle('xg-near', e.src === id || e.dst === id);
  }

  mark(ids) { for (const [k, g] of this.nodeEls || []) g.classList.toggle('xg-here', ids.has(k)); }

  setHidden(kinds) { this.hidden = new Set(kinds); if (this.g) this.render(this.g); }
}
