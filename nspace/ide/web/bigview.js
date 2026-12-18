// A view of a very large file (gigabytes, millions of lines, lines of megabytes), read in parts from the core
// (nspace/ide/bigfile.py). Read-only. Only the lines on screen are in the page; the scroll bar is ours (the browser
// cannot scroll a page of a billion pixels) and shows where the search matches are, as VS Code does.
//
//   const v = new BigView(parent, { path, call, on });   // call(method, params) -> Promise; on(event, fn)
//   v.focus(); v.reveal({line}); v.find(); v.destroy();

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const PAGE = 500;              // lines per request
const KEEP = 40;               // pages kept

export class BigView {
  constructor(parent, opts) {
    this.o = opts;
    this.path = opts.path;
    this.info = { lines: 1, size: 0, indexed: false };
    this.top = 1;              // first line on screen (1-based)
    this.pages = new Map();    // page number -> {lines} | Promise
    this.cur = { line: 1 };    // the line of the caret (a match, a go-to)
    this.search = null;        // {query, count, done, hist, scanned, size}
    this.hit = null;           // the current match {line, col, byte_len, index}
    this.el = document.createElement('div');
    this.el.className = 'bigview';
    this.el.tabIndex = 0;
    this.el.innerHTML = `
      <div class="bv-find hidden"><input class="bv-q" placeholder="Find (Enter next, Shift+Enter previous)" spellcheck="false">
        <button class="tb bv-opt" data-k="case" title="Match case (Alt+C)">Aa</button>
        <button class="tb bv-opt" data-k="word" title="Words (Alt+W)">W</button>
        <button class="tb bv-opt" data-k="regex" title="Regex (Alt+R)">.*</button>
        <span class="bv-count mut"></span>
        <button class="tb" data-a="prev" title="Previous (Shift+Enter, Shift+F3)">↑</button>
        <button class="tb" data-a="next" title="Next (Enter, F3)">↓</button>
        <button class="tb" data-a="close" title="Close (Esc)">✕</button></div>
      <div class="bv-body"><div class="bv-gutter"></div><div class="bv-text"><div class="bv-lines"></div></div>
        <div class="bv-bar"><canvas class="bv-marks"></canvas><div class="bv-thumb"></div></div></div>
      <div class="bv-foot mut"></div>`;
    parent.appendChild(this.el);
    this.$ = (s) => this.el.querySelector(s);
    this.opt = { case: false, word: false, regex: false };
    this._wire();
    this._offs = [
      opts.on('big.index', (d) => { if (d.path === this.path) { this.info = d; this._layout(); this._foot(); } }),
      opts.on('big.search', (d) => { if (d.path === this.path && this.search && d.query === this.search.query) { Object.assign(this.search, d); this._marks(); this._count(); } }),
    ];
    this._ro = new ResizeObserver(() => this._layout());
    this._ro.observe(this.el);
    opts.call('big_open', { path: this.path }).then((i) => { this.info = i; this._layout(); this._foot(); });
  }

  destroy() {
    for (const f of this._offs) try { f?.(); } catch (e) { /* */ }
    this._ro.disconnect();
    this.o.call('big_close', { path: this.path }).catch(() => {});
    this.el.remove();
  }
  focus() { this.el.focus({ preventScroll: true }); }
  get lines() { return Math.max(1, this.info.lines || 1); }

  // ------------------------------------------------------------------ geometry
  _lh() {
    if (!this._lhv) {
      const probe = document.createElement('div');
      probe.className = 'bv-line'; probe.textContent = 'Xg';
      this.$('.bv-lines').appendChild(probe);
      this._lhv = probe.getBoundingClientRect().height || 20;
      probe.remove();
    }
    return this._lhv;
  }
  _rows() { return Math.max(1, Math.floor(this.$('.bv-text').clientHeight / this._lh())); }
  _layout() { this._lhv = 0; this._render(); this._marks(); }
  scrollTo(line) {
    const max = Math.max(1, this.lines - this._rows() + 1);
    this.top = Math.max(1, Math.min(max, Math.round(line)));
    this._render();
  }
  reveal({ line, col, len }) {
    this.cur = { line, col, len };
    const rows = this._rows();
    if (line < this.top || line >= this.top + rows) this.scrollTo(line - Math.floor(rows / 3));
    else this._render();
  }

  // ------------------------------------------------------------------ data
  _page(n) {
    let p = this.pages.get(n);
    if (p) { this.pages.delete(n); this.pages.set(n, p); return p; }   // LRU
    p = this.o.call('big_lines', { path: this.path, start: n * PAGE + 1, count: PAGE })
      .then((r) => { this.pages.set(n, r); this._render(); return r; })
      .catch(() => { this.pages.delete(n); });
    this.pages.set(n, p);
    while (this.pages.size > KEEP) this.pages.delete(this.pages.keys().next().value);
    return p;
  }
  _line(no) {
    const n = Math.floor((no - 1) / PAGE), p = this._page(n);
    if (p instanceof Promise || !p?.lines) return null;
    return p.lines[(no - 1) % PAGE] || (p.eof ? undefined : null);
  }

  // ------------------------------------------------------------------ drawing
  _render() {
    cancelAnimationFrame(this._raf);
    this._raf = requestAnimationFrame(() => this._draw());
  }
  _draw() {
    const rows = this._rows() + 1, lh = this._lh();
    const gut = [], txt = [];
    const q = this._rx();
    let w = 0;
    for (let i = 0; i < rows; i++) {
      const no = this.top + i;
      if (no > this.lines) break;
      const l = this._line(no);
      gut.push(`<div class="bv-line${no === this.cur.line ? ' on' : ''}">${no}</div>`);
      if (l === null) { txt.push('<div class="bv-line bv-wait">…</div>'); continue; }
      if (l === undefined) break;
      let html = this._hl(l.text, q, no);
      if (l.cut) html += `<span class="bv-cut"> … line of ${(l.len || 0).toLocaleString()} bytes, cut</span>`;
      w = Math.max(w, l.text.length);
      txt.push(`<div class="bv-line${no === this.cur.line ? ' on' : ''}">${html || ' '}</div>`);
    }
    this.$('.bv-gutter').innerHTML = gut.join('');
    this.$('.bv-gutter').style.width = `${String(this.lines).length + 2}ch`;
    this.$('.bv-lines').innerHTML = txt.join('');
    this.$('.bv-lines').style.minWidth = `${w + 2}ch`;
    // the thumb
    const bar = this.$('.bv-bar'), th = this.$('.bv-thumb');
    const H = bar.clientHeight, vis = Math.min(1, (rows - 1) / this.lines);
    const h = Math.max(24, H * vis), max = Math.max(1, this.lines - rows + 2);
    th.style.height = `${h}px`;
    th.style.top = `${(H - h) * ((this.top - 1) / Math.max(1, max - 1))}px`;
    th.style.display = vis >= 1 ? 'none' : '';
    this.$('.bv-text').style.setProperty('--lh', `${lh}px`);
    if (this._showHit) {
      const mk = this.$('.bv-m.on'), box = this.$('.bv-text');
      if (mk) {
        this._showHit = false;
        const l = mk.offsetLeft, r = l + mk.offsetWidth;
        if (l < box.scrollLeft || r > box.scrollLeft + box.clientWidth) box.scrollLeft = Math.max(0, l - box.clientWidth / 2);
      } else if (this.hit && this._line(this.hit.line)) this._showHit = false;
    } else if (!this.hit) { /* keep the horizontal scroll */ }
    for (let k = 1; k <= 3; k++) { const n = Math.floor((this.top - 1) / PAGE) + k; if ((n * PAGE) < this.lines) this._page(n); }
    this._foot();
  }
  _rx() {
    const s = this.search;
    if (!s?.query) return null;
    try {
      let src = this.opt.regex ? s.query : s.query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      if (this.opt.word) src = `\\b(?:${src})\\b`;
      return new RegExp(src, this.opt.case ? 'g' : 'gi');
    } catch (e) { return null; }
  }
  _hl(text, rx, no) {
    if (!rx || !text) return esc(text);
    let out = '', last = 0, m, n = 0;
    rx.lastIndex = 0;
    while ((m = rx.exec(text)) && n < 2000) {
      if (!m[0].length) { rx.lastIndex++; continue; }
      const on = this.hit && this.hit.line === no && this.hit.col - 1 === m.index;
      out += esc(text.slice(last, m.index)) + `<mark class="bv-m${on ? ' on' : ''}">${esc(m[0])}</mark>`;
      last = m.index + m[0].length; n++;
    }
    return out + esc(text.slice(last));
  }
  // the scroll bar's marks: where the matches are, by their share of the file
  _marks() {
    const c = this.$('.bv-marks'), bar = this.$('.bv-bar');
    const W = bar.clientWidth, H = bar.clientHeight, dpr = window.devicePixelRatio || 1;
    c.width = W * dpr; c.height = H * dpr; c.style.width = `${W}px`; c.style.height = `${H}px`;
    const g = c.getContext('2d');
    g.clearRect(0, 0, c.width, c.height);
    const h = this.search?.hist;
    if (!h?.length) return;
    const peak = Math.max(...h);
    const col = getComputedStyle(this.el).getPropertyValue('--bv-mark').trim() || '#e5c07b';
    g.fillStyle = col;
    for (let i = 0; i < h.length; i++) {
      if (!h[i]) continue;
      const y = (i / h.length) * c.height, hh = Math.max(2 * dpr, c.height / h.length);
      const wfrac = 0.35 + 0.65 * Math.log1p(h[i]) / Math.log1p(peak);        // denser: wider
      g.globalAlpha = 0.45 + 0.55 * (h[i] / peak);
      g.fillRect(c.width * (1 - wfrac), y, c.width * wfrac, hh);
    }
    g.globalAlpha = 1;
    if (this.hit) { g.fillStyle = getComputedStyle(this.el).getPropertyValue('--acc').trim() || '#3574f0'; g.fillRect(0, (this.hit.line - 1) / this.lines * c.height, c.width, 2 * dpr); }
  }
  _foot() {
    const i = this.info;
    const mb = (i.size / 1048576).toFixed(i.size > 1e9 ? 0 : 1);
    const idx = i.indexed ? `${(i.lines || 0).toLocaleString()} lines` : `indexing ${Math.round(100 * (i.scanned || 0) / Math.max(1, i.size))}% (${(i.lines || 0).toLocaleString()} lines so far)`;
    this.$('.bv-foot').textContent = `Large file, read-only · ${mb} MB · ${idx} · line ${this.cur.line.toLocaleString()} · Ctrl+F find, Ctrl+G go to line`;
  }
  _count() {
    const s = this.search, el = this.$('.bv-count');
    if (!s?.query) { el.textContent = ''; return; }
    if (s.error) { el.textContent = s.error; return; }
    const n = (s.count || 0).toLocaleString();
    const pos = this.hit ? `${(this.hit.index + 1).toLocaleString()} of ` : '';
    const prog = s.done ? (s.limited ? '+' : '') : ` · ${Math.round(100 * (s.scanned || 0) / Math.max(1, s.size || this.info.size))}%`;
    el.textContent = `${pos}${n}${prog}`;
    if (s.done && !s.count) el.textContent = 'No results';
  }

  // ------------------------------------------------------------------ search
  find(text) {
    const bar = this.$('.bv-find'), q = this.$('.bv-q');
    bar.classList.remove('hidden');
    const sel = (text ?? String(getSelection()).split('\n')[0]).slice(0, 500);
    if (sel && this.el.contains(getSelection().anchorNode)) q.value = sel;
    q.focus(); q.select();
    if (q.value && q.value !== this.search?.query) this._search();
  }
  async _search() {
    const query = this.$('.bv-q').value;
    this.hit = null;
    this.search = { query, count: 0, done: false, hist: [], scanned: 0, size: this.info.size };
    this._count(); this._marks(); this._render();
    if (!query) { this.search = null; this._count(); return; }
    const r = await this.o.call('big_search', { path: this.path, query, ...this.opt });
    if (r.error && this.search?.query === query) { this.search.error = r.error; this.search.done = true; this._count(); }
    // the first match after the caret, as soon as there is one
    const wait = async () => {
      for (let i = 0; i < 400 && this.search?.query === query; i++) {
        if (this.search.count || this.search.done) return this.next(1, true);
        await new Promise((res) => setTimeout(res, 50));
      }
    };
    wait();
  }
  async next(dir = 1, fromCaret = false) {
    if (!this.search?.query) return this.find();
    const at = this.hit && !fromCaret ? { line: this.hit.line, col: this.hit.byte_col } : { line: this.cur.line, col: fromCaret ? -1 : 0 };
    const m = await this.o.call('big_find', { path: this.path, line: at.line, col: at.col, direction: dir });
    if (!m) { this._count(); return; }
    this.hit = m;
    this.reveal({ line: m.line, col: m.col });
    this._count(); this._marks();
    this._showHit = true;            // the next drawing brings the match into view horizontally
  }
  closeFind() { this.$('.bv-find').classList.add('hidden'); this.focus(); }

  async gotoLine() {
    const v = prompt(`Go to line (1–${this.lines.toLocaleString()})`, String(this.cur.line));
    const n = parseInt(v, 10);
    if (n > 0) this.reveal({ line: Math.min(n, this.lines) });
    this.focus();
  }

  // ------------------------------------------------------------------ input
  _wire() {
    const text = this.$('.bv-text'), bar = this.$('.bv-bar'), q = this.$('.bv-q');
    this.el.addEventListener('wheel', (e) => {
      if (e.ctrlKey || e.metaKey) return;
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;   // horizontal: the native scroll of the text
      e.preventDefault();
      const n = e.deltaMode === 1 ? e.deltaY : e.deltaY / this._lh();
      this._acc = (this._acc || 0) + n;
      const whole = Math.trunc(this._acc);
      if (whole) { this._acc -= whole; this.scrollTo(this.top + whole); }
    }, { passive: false });
    // the scroll bar: drag the thumb, click to jump there
    bar.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const r = bar.getBoundingClientRect(), th = this.$('.bv-thumb');
      const onThumb = e.target === th;
      const grab = onThumb ? e.clientY - th.getBoundingClientRect().top : th.offsetHeight / 2;
      const move = (m) => {
        const H = r.height - th.offsetHeight;
        const f = Math.max(0, Math.min(1, (m.clientY - r.top - grab) / Math.max(1, H)));
        this.scrollTo(1 + f * Math.max(0, this.lines - this._rows()));
      };
      move(e);
      const up = () => { removeEventListener('mousemove', move); removeEventListener('mouseup', up); };
      addEventListener('mousemove', move); addEventListener('mouseup', up);
    });
    text.addEventListener('click', (e) => {
      const ln = e.target.closest('.bv-line');
      if (!ln || String(getSelection())) return;
      const i = [...this.$('.bv-lines').children].indexOf(ln);
      if (i >= 0) { this.cur = { line: this.top + i }; this._render(); }
    });
    this.el.addEventListener('keydown', (e) => {
      if (e.target === q) return;
      const rows = this._rows();
      const k = e.key, ctrl = e.ctrlKey || e.metaKey;
      let d = null;
      if (k === 'ArrowDown') d = 1; else if (k === 'ArrowUp') d = -1;
      else if (k === 'PageDown') d = rows - 1; else if (k === 'PageUp') d = -(rows - 1);
      else if (ctrl && k === 'Home') { this.cur = { line: 1 }; this.scrollTo(1); }
      else if (ctrl && k === 'End') { this.cur = { line: this.lines }; this.scrollTo(this.lines); }
      else if (ctrl && e.code === 'KeyF') this.find();
      else if (ctrl && e.code === 'KeyG') this.gotoLine();
      else if (k === 'F3') this.next(e.shiftKey ? -1 : 1);
      else if (k === 'Escape' && !this.$('.bv-find').classList.contains('hidden')) this.closeFind();
      else return;
      if (d !== null) {
        if (k.startsWith('Arrow')) { this.cur = { line: Math.max(1, Math.min(this.lines, this.cur.line + d)) }; this.reveal(this.cur); }
        else { this.scrollTo(this.top + d); this.cur = { line: Math.max(1, Math.min(this.lines, this.cur.line + d)) }; this._render(); }
      }
      e.preventDefault(); e.stopPropagation();
    }, true);
    let t;
    q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => this._search(), 250); });
    q.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === 'F3') { e.preventDefault(); clearTimeout(t); if (q.value !== this.search?.query) this._search(); else this.next(e.shiftKey ? -1 : 1); }
      else if (e.key === 'Escape') { e.preventDefault(); this.closeFind(); }
      else if (e.altKey && ['KeyC', 'KeyW', 'KeyR'].includes(e.code)) { e.preventDefault(); this._toggle({ KeyC: 'case', KeyW: 'word', KeyR: 'regex' }[e.code]); }
      else return;
      e.stopPropagation();
    });
    this.$('.bv-find').addEventListener('click', (e) => {
      const b = e.target.closest('button'); if (!b) return;
      if (b.dataset.k) this._toggle(b.dataset.k);
      else if (b.dataset.a === 'next') this.next(1);
      else if (b.dataset.a === 'prev') this.next(-1);
      else if (b.dataset.a === 'close') this.closeFind();
    });
  }
  _toggle(k) {
    this.opt[k] = !this.opt[k];
    this.$(`.bv-opt[data-k=${k}]`).classList.toggle('on', this.opt[k]);
    if (this.$('.bv-q').value) this._search();
  }
}
