/*
 * The code of a change, side by side like an IDE's diff (dark theme): the file before the change on the left, after
 * it on the right, rows aligned; added lines green, changed lines blue with the changed words brighter, removed
 * lines grey; line numbers and syntax colours on both sides. The lines the current step runs are lit and scrolled
 * into view; F7 / F6 go to the next / previous change, on to the next / previous file at the end of one.
 * Data: window.EXECVIZ_SRC[id] (scenarios/<ID>.src.js, written by tools/srcfile.js from the scenario's "source").
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./diffcore.js'));
  else (root.ExecViz = root.ExecViz || {}).diffview = factory(root.ExecViz.diffcore);
})(typeof self !== 'undefined' ? self : this, function (dc) {
  'use strict';
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const base = (p) => String(p).split('/').pop();
  // the code font: 11..22 px (Ctrl + wheel over the code, or A− / A+), remembered; rows are 1.4 times as tall
  const FONT_MIN = 11, FONT_MAX = 22, FONT_DEF = 14;
  const fontKey = 'execviz.codeFont';
  const savedFont = () => { try { const v = +localStorage.getItem(fontKey); return v >= FONT_MIN && v <= FONT_MAX ? v : FONT_DEF; } catch (e) { return FONT_DEF; } };

  /** Rows, blocks and per-line HTML of one file (computed once). */
  function prepare(f) {
    if (f._prep) return f._prep;
    const patch = dc.parsePatch(f.patch || '')[0] || { hunks: [] };
    const R = dc.rowsOf(f.before, f.after, patch);
    const lang = dc.langOf(f.path);
    const synL = dc.highlight(R.left, lang), synR = dc.highlight(R.right, lang);
    const words = {};   // row -> {a, b}
    R.rows.forEach((r, i) => { if (r.k === 'mod' && r.l && r.r) words[i] = dc.wordDiff(R.left[r.l - 1], R.right[r.r - 1]); });
    const side = (which) => R.rows.map((r, i) => {
      const n = which === 'l' ? r.l : r.r;
      const k = r.k === 'eq' ? '' : ' k-' + r.k;
      if (!n) return `<div class="r${k} fill" data-r="${i}"><i></i><code></code></div>`;
      const text = which === 'l' ? R.left[n - 1] : R.right[n - 1];
      const syn = which === 'l' ? synL[n - 1] : synR[n - 1];
      const w = words[i] ? (which === 'l' ? words[i].a : words[i].b) : null;
      return `<div class="r${k}" data-r="${i}"><i>${n}</i><code>${dc.lineHTML(text, syn, w) || ' '}</code></div>`;
    }).join('');
    const rowOfL = {}, rowOfR = {};
    R.rows.forEach((r, i) => { if (r.l) rowOfL[r.l] = i; if (r.r) rowOfR[r.r] = i; });
    const plus = R.rows.filter((r) => r.r && r.k !== 'eq').length, minus = R.rows.filter((r) => r.l && r.k !== 'eq').length;
    f._prep = { R, left: side('l'), right: side('r'), rowOfL, rowOfR, plus, minus };
    return f._prep;
  }

  function create(el, opts) {
    opts = opts || {};
    let src = null, cur = -1, block = -1, hits = [], hitKey = '', run = 'after';
    el.innerHTML = '<div class="dv-head"><button class="dv-nav" data-d="-1" title="Previous change (F6)">▲</button><button class="dv-nav" data-d="1" title="Next change (F7)">▼</button>' +
      '<div class="dv-tabs"></div><div class="dv-title"></div>' +
      '<button class="dv-nav dv-font" data-f="-1" title="Smaller code font (Ctrl + wheel)">A−</button><button class="dv-nav dv-font" data-f="1" title="Larger code font (Ctrl + wheel)">A+</button></div>' +
      '<div class="dv-cols"><span>now (before the change)</span><span>after the change</span></div>' +
      '<div class="dv-body"><div class="dv-side l"></div><div class="dv-gut"></div><div class="dv-side r"></div><div class="dv-msg" hidden></div></div>';
    const tabs = el.querySelector('.dv-tabs'), title = el.querySelector('.dv-title');
    const L = el.querySelector('.dv-side.l'), Rr = el.querySelector('.dv-side.r'), msg = el.querySelector('.dv-msg');
    // one position for both sides, down and across (as in an IDE's side-by-side diff); the line numbers stay put
    let syncing = false;
    const sync = (from, to) => () => {
      if (syncing) { syncing = false; return; }
      if (to.scrollTop !== from.scrollTop || to.scrollLeft !== from.scrollLeft) { syncing = true; to.scrollTop = from.scrollTop; to.scrollLeft = from.scrollLeft; }
    };
    L.addEventListener('scroll', sync(L, Rr));
    Rr.addEventListener('scroll', sync(Rr, L));
    el.querySelectorAll('.dv-nav[data-d]').forEach((b) => (b.onclick = () => nav(+b.dataset.d)));
    let font = 0, rowPx = 17;
    function rowH() { return rowPx; }
    function setFont(px) {
      px = Math.max(FONT_MIN, Math.min(FONT_MAX, Math.round(px)));
      if (px === font) return;
      const top = rowPx ? L.scrollTop / rowPx : 0;   // keep the same line at the top
      font = px; rowPx = Math.round(px * 1.4); charW = 0;
      el.style.setProperty('--dvfs', px + 'px'); el.style.setProperty('--dvrow', rowPx + 'px');
      L.scrollTop = Rr.scrollTop = top * rowPx;
      try { localStorage.setItem(fontKey, String(px)); } catch (e) { /* private mode */ }
    }
    el.querySelectorAll('.dv-font').forEach((b) => (b.onclick = () => setFont(font + +b.dataset.f)));
    el.querySelector('.dv-body').addEventListener('wheel', (e) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      setFont(font + (e.deltaY < 0 ? 1 : -1));
    }, { passive: false });

    function message(text) { msg.hidden = !text; msg.textContent = text || ''; }

    function setSource(s) {
      src = s && Array.isArray(s.files) && s.files.length ? s : null;
      cur = -1; block = -1; hitKey = '';
      L.innerHTML = Rr.innerHTML = '';
      if (!src) { tabs.innerHTML = ''; title.textContent = ''; return; }
      tabs.innerHTML = src.files.map((f, i) => {
        const p = prepare(f);
        return `<button class="dv-tab" data-i="${i}" title="${esc(f.path)}">${esc(base(f.path))}<small><b class="p">+${p.plus}</b> <b class="m">−${p.minus}</b></small></button>`;
      }).join('');
      tabs.querySelectorAll('.dv-tab').forEach((b) => (b.onclick = () => { open(+b.dataset.i); block = -1; }));
      title.textContent = [src.pr ? 'PR ' + src.pr : '', src.title].filter(Boolean).join(' · ');
      message('');
      open(0);
    }

    function open(i) {
      if (!src || i === cur || i < 0 || i >= src.files.length) return;
      cur = i;
      const p = prepare(src.files[i]);
      L.innerHTML = p.left; Rr.innerHTML = p.right;
      tabs.querySelectorAll('.dv-tab').forEach((b) => b.classList.toggle('on', +b.dataset.i === i));
      hits = [];
      applyHits(lastRefs);
    }

    const rowEls = (r) => [L.children[r], Rr.children[r]].filter(Boolean);
    function scrollToRow(r, center) {
      const top = Math.max(0, r * rowH() - (center ? L.clientHeight / 2 - rowH() * 2 : rowH() * 3));
      L.scrollTop = top; Rr.scrollTop = top;
    }

    // ---- the lines of the step in play
    let lastRefs = [];
    function fileIndex(name) {
      if (!src) return -1;
      const n = String(name).replace(/\\/g, '/');
      return src.files.findIndex((f) => f.path === n || f.path.endsWith('/' + n));
    }
    function applyHits(refs) {
      for (const e of hits) e.classList.remove('hit', 'hit-o', 'hit-top');
      hits = [];
      if (!src || cur < 0) return null;
      const p = prepare(src.files[cur]);
      let first = null;
      for (const c of refs) {
        if (fileIndex(c.file) !== cur) continue;
        const map = c.side === 'after' ? p.rowOfR : p.rowOfL;
        const from = c.from || 1, to = c.to || from;
        let top = true;
        for (let n = from; n <= to; n++) {
          const r = map[n];
          if (r == null) continue;
          if (first == null || r < first) first = r;
          // the side of the version in play is bright (now: left, after: right), where the row has a line there;
          // else the ref's own side; the other side gets a faint mark
          const bright = brightEl(r, c.side);
          for (const e of rowEls(r)) {
            e.classList.add(e === bright ? 'hit' : 'hit-o');
            if (top) e.classList.add('hit-top');
            hits.push(e);
          }
          top = false;
        }
      }
      return first;
    }
    function brightEl(r, refSide) {
      const mine = run === 'after' ? Rr.children[r] : L.children[r];
      if (mine && !mine.classList.contains('fill')) return mine;
      return refSide === 'after' ? Rr.children[r] : L.children[r];
    }
    /** Show the code of a step: refs [{file, side, from, to}]; key changes when the step does. */
    function show(refs, key) {
      if (!src) return;
      refs = refs || [];
      if (key === hitKey) return;
      cancel();
      hitKey = key;
      lastRefs = refs;
      L.scrollLeft = Rr.scrollLeft = 0;   // a new step: from the start of its lines
      block = -1;
      const target = refs.length ? fileIndex(refs[0].file) : -1;
      if (target >= 0 && target !== cur) open(target);
      const first = applyHits(refs);
      if (first != null) scrollToRow(first, true);
    }

    // ---- F7 / F6: the next / previous change, across files
    function nav(d) {
      if (!src) return;
      if (cur < 0) open(0);
      let i = cur, b = block;
      const blocksOf = (k) => prepare(src.files[k]).R.blocks;
      if (b < 0) {   // from where the view is: the first block below / above the top
        const top = Math.floor(L.scrollTop / rowH()) + 3;
        const bl = blocksOf(i);
        b = d > 0 ? bl.findIndex((x) => x.start > top) : (() => { let k = -1; bl.forEach((x, j) => { if (x.start < top) k = j; }); return k; })();
        if (b < 0) { b = d > 0 ? bl.length : -1; }
        else { block = b; open(i); scrollToRow(bl[b].start); flash(bl[b]); return; }
      }
      b += d;
      while (b < 0 || b >= blocksOf(i).length) {
        i += d;
        if (i < 0 || i >= src.files.length) return;   // no more changes that way
        b = d > 0 ? 0 : blocksOf(i).length - 1;
      }
      open(i);
      block = b;
      const x = blocksOf(i)[b];
      scrollToRow(x.start);
      flash(x);
    }
    function flash(x) {
      for (let r = x.start; r < x.end; r++) for (const e of rowEls(r)) { e.classList.remove('flash'); void e.offsetWidth; e.classList.add('flash'); }
    }

    function setRun(r) { run = r; el.dataset.run = r; applyHits(lastRefs); }

    // ---- the move to the next step: the call on this step's line blinks (BLINK_MS); then, if the next step's code
    // is in another file, a frame shrinks onto its tab (RING_MS), the tab blinks (TAB_MS) and the view switches to
    // it; in the same file the view scrolls there over SCROLL_MS. Anything else shown in between (a seek) cancels it.
    let token = 0, timers = [], raf = 0, blinkEl = null, ringEl = null;
    function cancel() {
      token++;
      timers.forEach(clearTimeout); timers = [];
      if (raf) cancelAnimationFrame(raf); raf = 0;
      if (blinkEl) { blinkEl.remove(); blinkEl = null; }
      if (ringEl) { ringEl.remove(); ringEl = null; }
      tabs.querySelectorAll('.dv-tab.next').forEach((b) => b.classList.remove('next'));
    }
    const later = (ms, f) => { const my = token; timers.push(setTimeout(() => { if (my === token) f(); }, ms)); };
    let charW = 0;
    function charWidth() {
      if (charW) return charW;
      const s = document.createElement('span');
      s.textContent = 'M'.repeat(40); s.style.cssText = 'position:absolute;visibility:hidden;white-space:pre;font:inherit';
      L.appendChild(s); charW = s.getBoundingClientRect().width / 40 || 7.2; s.remove();
      return charW;
    }
    /** Characters [from, from + len) of an element's text: their left and right edge in the scrolled content of box. */
    function spanOf(el, from, len, box) {
      if (typeof document.createRange !== 'function') return null;
      const walk = document.createTreeWalker(el, 4 /* text */), nodes = [];
      for (let n; (n = walk.nextNode());) nodes.push(n);
      const at = locate(nodes.map((n) => n.nodeValue.length), from, len);
      if (!at) return null;
      const r = document.createRange();
      r.setStart(nodes[at[0]], at[1]); r.setEnd(nodes[at[2]], at[3]);
      const a = r.getBoundingClientRect(), o = box.getBoundingClientRect();
      if (!a.width) return null;
      return { x0: a.left - o.left + box.scrollLeft, x1: a.right - o.left + box.scrollLeft };
    }
    /** Light the call: the text on line tr.line (its side), drawn over the code of that row. Returns the row. */
    function blink(tr, ms) {
      const i = fileIndex(tr.file);
      if (i < 0) return null;
      open(i);
      const p = prepare(src.files[i]);
      const r = (tr.side === 'after' ? p.rowOfR : p.rowOfL)[tr.line];
      if (r == null) return null;
      // on the side of the version in play when the row has the same text there, else on the line's own side
      let sideEl = run === 'after' ? Rr : L, row = sideEl.children[r];
      const textOf = (e) => (e && !e.classList.contains('fill') ? e.querySelector('code').textContent : '');
      if (textOf(row).indexOf(tr.text) < 0) { sideEl = tr.side === 'after' ? Rr : L; row = sideEl.children[r]; }
      const col = textOf(row).indexOf(tr.text);
      const view = L.clientHeight, y = r * rowH();
      if (y < L.scrollTop + rowH() || y > L.scrollTop + view - rowH() * 2) scrollToRow(r, true);
      if (col < 0) return r;
      const code = row.querySelector('code');
      const b = document.createElement('div');
      b.className = 'dv-blink';
      if (ms) b.style.animationDuration = ms + 'ms';
      // where the text is drawn, as the browser lays it out (tabs, syntax spans, any font size), not counted in chars
      const span = spanOf(code, col, tr.text.length, sideEl);
      const x0 = span ? span.x0 : code.offsetLeft + col * charWidth(), x1 = span ? span.x1 : x0 + tr.text.length * charWidth();
      b.style.left = (x0 - 2) + 'px';
      b.style.top = (row.offsetTop) + 'px';
      b.style.width = (x1 - x0 + 4) + 'px';
      sideEl.appendChild(b);
      // across, too: the call must be in view (past the line numbers), both sides follow
      const gutter = code.offsetLeft;
      // (as little as needed: the start of the line stays in view when the call fits)
      const room = sideEl.clientWidth - gutter - 24;
      if (x0 - gutter < sideEl.scrollLeft || x1 > sideEl.scrollLeft + sideEl.clientWidth - 24) sideEl.scrollLeft = x1 - x0 <= room ? Math.max(0, x1 - sideEl.clientWidth + 24) : Math.max(0, x0 - gutter - 8);
      blinkEl = b;
      return r;
    }
    /** Draw the eye to an element: a bright frame, much larger than it, shrinks onto it (ease-out) over ms. */
    function ring(target, ms) {
      if (ringEl) ringEl.remove();
      const box = el.getBoundingClientRect(), r = target.getBoundingClientRect();
      if (!r.width || !box.width) return;
      const x = r.left - box.left, y = r.top - box.top;
      // the start: three times the target's width (at least 160 px), four times its height, centred on it
      const w0 = Math.max(r.width * 3, 160), h0 = Math.max(r.height * 4, 64);
      // centred on it, kept inside the panel (a tab is at its top edge: the frame then comes from below)
      const x0 = Math.max(2, Math.min(box.width - w0 - 2, x + r.width / 2 - w0 / 2)), y0 = Math.max(2, Math.min(box.height - h0 - 2, y + r.height / 2 - h0 / 2));
      const d = document.createElement('div');
      d.className = 'dv-ring';
      d.style.left = x + 'px'; d.style.top = y + 'px'; d.style.width = r.width + 'px'; d.style.height = r.height + 'px';
      el.appendChild(d);
      ringEl = d;
      const from = `translate(${x0 - x}px, ${y0 - y}px) scale(${w0 / r.width}, ${h0 / r.height})`;
      if (d.animate) {
        // the frame's border is scaled with it; a thin one stays readable at the start, thick at the end
        d.animate([{ transform: from, opacity: 0.7, borderWidth: '1px' }, { transform: 'none', opacity: 1, borderWidth: '2px' }],
          { duration: ms, easing: 'cubic-bezier(.2,.7,.3,1)', fill: 'forwards' });
      }
      later(ms, () => { if (ringEl === d) { d.remove(); ringEl = null; } });
    }
    /** The tab blinks (as the call does) over ms. */
    function blinkTab(tab, ms) {
      tab.classList.add('next');
      if (tab.animate) tab.animate([{ opacity: 0.35 }, { opacity: 1 }, { opacity: 0.35 }, { opacity: 1 }], { duration: ms, easing: 'ease-in-out' });
    }
    function smoothTo(row, ms, done) {
      const from = L.scrollTop, to = Math.max(0, row * rowH() - (L.clientHeight / 2 - rowH() * 2)), t0 = performance.now(), my = token;
      const stepF = (now) => {
        if (my !== token) return;
        const k = Math.min(1, (now - t0) / ms), e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
        L.scrollTop = Rr.scrollTop = from + (to - from) * e;
        if (k < 1) raf = requestAnimationFrame(stepF); else { raf = 0; done(); }
      };
      raf = requestAnimationFrame(stepF);
    }
    /** The transition of a step (tr: {file, side, line, text}) to the next one (refs, key). */
    function transition(tr, refs, key, opts) {
      if (!src) return;
      opts = opts || {};
      const BLINK_MS = opts.blink || 350, RING_MS = opts.ring || 500, TAB_MS = opts.tab || 350, SCROLL_MS = opts.scroll || 350;
      cancel();
      hitKey = key;
      refs = refs || [];
      const finish = () => { if (blinkEl) { blinkEl.remove(); blinkEl = null; } lastRefs = refs; block = -1; const first = applyHits(refs); return first; };
      if (tr) blink(tr, BLINK_MS);
      later(tr ? BLINK_MS : 0, () => {
        const target = refs.length ? fileIndex(refs[0].file) : -1;
        if (target < 0) { finish(); return; }
        if (target !== cur) {
          const tab = tabs.querySelector('.dv-tab[data-i="' + target + '"]');
          if (tab) { tab.scrollIntoView({ block: 'nearest', inline: 'nearest' }); ring(tab, RING_MS); }
          later(tab ? RING_MS : 0, () => {
            if (tab) blinkTab(tab, TAB_MS);
            later(tab ? TAB_MS : 0, () => {
              if (tab) tab.classList.remove('next');
              if (blinkEl) { blinkEl.remove(); blinkEl = null; }
              lastRefs = []; open(target);
              const first = finish();
              if (first != null) scrollToRow(first, true);
            });
          });
        } else {
          if (blinkEl) { blinkEl.remove(); blinkEl = null; }
          const first = finish();
          if (first != null) smoothTo(first, SCROLL_MS, () => {});
        }
      });
    }

    setFont(savedFont());
    return { setSource, show, nav, setFont, get font() { return font; }, setRun, message, open, transition, cancel, get busy() { return timers.length > 0 && !!(blinkEl || ringEl || raf || tabs.querySelector('.dv-tab.next')); }, get file() { return src && cur >= 0 ? src.files[cur].path : null; } };
  }

  /** Characters [from, from + len) of a text split in pieces (the text nodes of a line: syntax and word-diff spans)
   * of these lengths: [start piece, offset in it, end piece, offset in it], or null when it runs past the end. */
  function locate(lengths, from, len) {
    let at = 0, s = -1, so = 0;
    for (let i = 0; i < lengths.length; i++) {
      const L = lengths[i];
      if (s < 0 && from < at + L) { s = i; so = from - at; }
      if (s >= 0 && from + len <= at + L) return [s, so, i, from + len - at];
      at += L;
    }
    return null;
  }

  return { create, prepare, locate };
});
