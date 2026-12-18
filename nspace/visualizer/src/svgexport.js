/*
 * execviz SVG export: the whole 2D animation of a scenario as ONE self-contained animated SVG
 * (no script, no audio), for people who do not have the tool: open it in any browser or attach it
 * to a ticket.
 *
 * Every shape is drawn once. The animation is CSS keyframes on one shared clock:
 *  - an entity, block or link that looks different at different moments gets one copy per look,
 *    cross-faded by opacity at the moment it changes;
 *  - a message is one dot + label that moves along its curve (transform keyframes);
 *  - flashes (crash, timeout, ...) blink once; captions switch per step; a thin bar shows progress.
 * Timing is the player's: an intro item, then every step (longer when it has a voice-over, so the
 * caption stays as long as the narration would). Works in node (tools/export-svg.js) and in the page.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  else (root.ExecViz = root.ExecViz || {}).svgexport = api;
})(typeof self !== 'undefined' ? self : this, function (root) {
  'use strict';
  const engine = typeof module === 'object' && module.exports ? require('./engine.js') : root.ExecViz.engine;
  const R = typeof module === 'object' && module.exports ? require('./render2d.js') : root.ExecViz.render2d;
  const HB = typeof module === 'object' && module.exports ? require('./hb.js') : root.ExecViz.hb;
  const { esc, trunc, curve, onCurve, COLORS, S, PAD } = R;

  const FADE = 0.35;          // seconds of a cross-fade
  const INITIAL_HOLD = 2.5;   // seconds on the initial state before the intro
  const FINAL_HOLD = 3;       // extra seconds on the result before the loop starts again
  const TOP = 52;             // title bar height
  const r1 = (v) => (Math.round(v * 10) / 10).toString();
  const r2 = (v) => (Math.round(v * 100) / 100).toString();

  // the length of every part of the timeline, as the player plays it at 1x
  function timeline(model, voice) {
    const T = engine.TIMING;
    const anim = T.step * engine.TRANSITION;
    const vd = (list, k, text) => {
      const s = voice && voice[list] && voice[list][k];
      return s && s.dur && (s.src == null || s.src === text) ? s.dur + T.voicePause : 0;
    };
    const items = [{ kind: 'initial', t: 0, len: INITIAL_HOLD }];
    let t = INITIAL_HOLD;
    model.intro.forEach((it, k) => { const len = Math.max(T.intro, vd('intro', k, it.text)); items.push({ kind: 'intro', k, t, len }); t += len; });
    model.steps.forEach((s, k) => {
      const K = engine.phaseK(s);   // an exchange (a request, then its response) takes longer
      const len = Math.max(T.step * K, vd('steps', k, s.text)) + (k === model.steps.length - 1 ? FINAL_HOLD : 0);
      items.push({ kind: 'step', k, t, len, anim: Math.min(anim * K, len) }); t += len;
    });
    return { items, total: t };
  }

  // a frame without anything that moves: messages and flashes are animated separately
  function still(model, L, pos, highlight) {
    const fr = engine.frameAt(model, L, pos);
    fr.msgs = []; fr.flashes = [];
    fr.ents = fr.ents.filter((e) => e.alpha > 0.5).map((e) => Object.assign({}, e, { alpha: 1, pulse: 0 }));
    fr.links = fr.links.filter((l) => l.alpha > 0.5).map((l) => Object.assign({}, l, { alpha: 1 }));
    if (highlight) fr.highlight = highlight;
    return fr;
  }

  // the SVG of a still -> {defs, parts: [[key, markup]]}; key: data-id / data-link of a group
  function partsOf(svg) {
    const defs = (svg.match(/<defs>[\s\S]*?<\/defs>/) || [''])[0];
    const body = svg.replace(/^<svg[^>]*>\n?/, '').replace(/<\/svg>\s*$/, '').replace(defs, '');
    const parts = [];
    const lines = body.split('\n').filter((l) => l.trim());
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (/^<rect [^>]*data-bg=/.test(line)) continue;               // background: drawn by the export
      if (line.startsWith('<g ')) {
        const m = line.match(/data-(id|link)="([^"]*)"/);
        const buf = [line];
        while (i + 1 < lines.length && lines[i] !== '</g>') { i++; buf.push(lines[i]); if (lines[i] === '</g>') break; }
        parts.push([(m ? m[1] + ':' + m[2] : 'g:' + parts.length), buf.join('')]);
      } else parts.push(['x:' + line, line]);
    }
    return { defs, parts };
  }

  // opacity keyframes for a set of visible intervals [a, b] on a loop of `total` seconds
  function fadeKeys(intervals, total) {
    const pts = [];
    for (const [a, b] of intervals) {
      if (a <= 0) pts.push([0, 1]); else { pts.push([Math.max(0, a - FADE / 2), 0]); pts.push([Math.min(total, a + FADE / 2), 1]); }
      if (b >= total) pts.push([total, 1]); else { pts.push([Math.max(0, b - FADE / 2), 1]); pts.push([Math.min(total, b + FADE / 2), 0]); }
    }
    if (!pts.length || pts[0][0] > 0) pts.unshift([0, 0]);
    if (pts[pts.length - 1][0] < total) pts.push([total, 0]);
    return pts;
  }
  const pct = (t, total) => r2((t / total) * 100) + '%';
  // A viewer without CSS animation (file previews, some trackers' thumbnails) draws every element as it is
  // written. So each animated element also carries the opacity it has at the very end: such a viewer shows
  // the final state (the result step) as one clean picture instead of every moment on top of each other.
  const atEnd = (intervals, total) => intervals.some(([, b]) => b >= total - 1e-6);
  const still0 = (visible) => (visible ? '' : ' opacity="0"');

  function wrap(text, width) {
    const words = String(text).split(/\s+/).filter(Boolean);
    const lines = [];
    let cur = '';
    for (const w of words) {
      if (cur && (cur + ' ' + w).length > width) { lines.push(cur); cur = w; } else cur = cur ? cur + ' ' + w : w;
    }
    if (cur) lines.push(cur);
    return lines;
  }

  /**
   * model, L: compiled scenario and its layout; opts.voice: the scenario's voice meta (timings only).
   * Returns the SVG text.
   */
  function exportSVG(model, L, opts = {}) {
    const { items, total } = timeline(model, opts.voice || null);
    const n = model.steps.length;
    const W = L.bounds.w * S + PAD * 2, H = L.bounds.h * S + PAD * 2;
    const X = (v) => PAD + v * S;
    const css = [];
    const anim = (cls, frames) => { css.push(`@keyframes ${cls}{${frames.map(([t, v]) => `${pct(t, total)}{${v}}`).join('')}}.${cls}{animation-name:${cls}}`); };
    let uid = 0;
    const next = (p) => p + (uid++).toString(36);

    // the closest the camera comes: text inside nested frames is kept when it becomes readable there
    const textZoom = Math.max(1, ...(L.focus || []).map((v) => (v ? R.viewBoxOf(L, v, W, H, PAD).Z : 1)));
    // ---- stills: one per timeline item; a step's look takes over half-way through its animation
    const stills = items.map((it) => {
      const fr = it.kind === 'step' ? still(model, L, it.k + engine.TRANSITION) : still(model, L, 0, it.kind === 'intro' ? model.intro[it.k].id : null);
      return { from: it.kind === 'step' ? it.t + it.anim / 2 : it.t, svg: R.renderSVG(model, L, fr, { zoom: false, textZoom }) };
    });
    let defs = '';
    const seq = stills.map((s, i) => {
      const p = partsOf(s.svg); defs = defs || p.defs;
      return { from: s.from, to: i + 1 < stills.length ? stills[i + 1].from : total, parts: p.parts };
    });
    // every element in drawing order (blocks, links, inner entities); each look with its intervals
    const looks = new Map();   // key -> Map(markup -> [[a, b]])
    const order = [];
    const rank = (key) => (key.startsWith('id:') && L.tops.includes(key.slice(3)) ? 0 : key.startsWith('link:') ? 2 : key.startsWith('x:') ? 3 : 1);   // blocks, inner boxes, links on top, labels
    seq.forEach((s, si) => s.parts.forEach(([key, markup], pi) => {
      if (!looks.has(key)) { looks.set(key, new Map()); order.push({ key, si, pi }); }
      const m = looks.get(key);
      if (!m.has(markup)) m.set(markup, []);
      const iv = m.get(markup);
      const last = iv[iv.length - 1];
      if (last && Math.abs(last[1] - s.from) < 1e-6) last[1] = s.to; else iv.push([s.from, s.to]);
    }));
    order.sort((a, b) => rank(a.key) - rank(b.key) || a.si - b.si || a.pi - b.pi);
    const scene = [];
    for (const { key } of order) {
      for (const [markup, iv] of looks.get(key)) {
        if (iv.length === 1 && iv[0][0] <= 0 && iv[0][1] >= total) { scene.push(markup); continue; }   // never changes
        const cls = next('v');
        anim(cls, fadeKeys(iv, total).map(([t, v]) => [t, 'opacity:' + v]));
        scene.push(`<g class="a ${cls}"${still0(atEnd(iv, total))}>${markup}</g>`);
      }
    }

    // ---- messages: one dot per message and step, moving along its curve
    const stepItems = items.filter((it) => it.kind === 'step');
    const us = [];
    for (let j = 0; j <= 24; j++) us.push((engine.TRANSITION * j) / 24);
    for (let j = 1; j <= 4; j++) us.push(engine.TRANSITION + ((1 - engine.TRANSITION) * j) / 4 - (j === 4 ? 1e-6 : 0));
    for (const it of stepItems) {
      const tracks = new Map();
      for (const u of us) {
        const fr = engine.frameAt(model, L, it.k + u);
        const t = it.t + engine.stepT(u, it.len, it.anim);
        for (const m of fr.msgs) {
          const x1 = X(m.x1), y1 = X(m.y1), x2 = X(m.x2), y2 = X(m.y2);
          const c = curve(x1, y1, x2, y2);
          const p = onCurve(x1, y1, c, x2, y2, m.t);
          if (!tracks.has(m.id)) tracks.set(m.id, { m, d: `M${r1(x1)},${r1(y1)}Q${r1(c.cx)},${r1(c.cy)} ${r1(x2)},${r1(y2)}`, pts: [] });
          const tr = tracks.get(m.id); tr.m = m;
          tr.pts.push([t, p.x, p.y, m.alpha]);
        }
      }
      for (const { m, d, pts } of tracks.values()) {
        const col = m.status === 'dropped' ? COLORS.bad : m.diff ? COLORS[m.diff] : m.status === 'inflight' ? COLORS.warn : '#bff3ff';
        const a = next('m'), b = next('p');
        const op = [];
        if (pts[0][0] > 0) op.push([Math.max(0, pts[0][0] - 0.01), 'opacity:0']);
        for (const [t, , , al] of pts) op.push([t, 'opacity:' + r2(al)]);
        const end = pts[pts.length - 1][0];
        if (end < total) op.push([Math.min(total, end + 0.01), 'opacity:0']);
        if (op[0][0] > 0) op.unshift([0, 'opacity:0']);
        if (op[op.length - 1][0] < total) op.push([total, 'opacity:0']);
        anim(a, op);
        const mv = pts.map(([t, x, y]) => [t, `transform:translate(${r1(x)}px,${r1(y)}px)`]);
        mv.unshift([0, mv[0][1]]); mv.push([total, mv[mv.length - 1][1]]);
        anim(b, mv);
        const ms = m.s || 1, sc = ms < 0.999 ? ` transform="scale(${r2(ms)})"` : '';
        scene.push(`<g class="a ${a}" opacity="0"><path d="${d}" fill="none" stroke="${col}" stroke-width="${r2(Math.max(0.5, ms))}" stroke-dasharray="${r1(2 * ms)} ${r1(4 * ms)}" opacity="0.6"/>` +
          `<g class="a ${b}"><g${sc}>${m.rr === 'response' ? `<circle r="6" fill="#0a1018" stroke="${col}" stroke-width="3" filter="url(#xv-glow)"/>` : `<circle r="7" fill="${col}" filter="url(#xv-glow)"/>`}${m.status === 'dropped' ? '<text y="4" text-anchor="middle" font-size="11" fill="#000">✕</text>' : ''}` +
          `<text x="10" y="-9" fill="${col}" font-size="14" font-weight="bold" stroke="#080c11" stroke-width="4" paint-order="stroke">${m.rr === 'response' ? '↩ ' : ''}${esc(trunc(m.label, 34))}</text></g></g></g>`);
      }
      // flashes: one blink at the middle of the step's animation
      const fr = engine.frameAt(model, L, it.k + engine.TRANSITION / 2);
      for (const fl of fr.flashes) {
        const col = fl.kind === 'complete' ? COLORS.good : fl.kind === 'clock' || fl.kind === 'pause' ? COLORS.warn : COLORS.bad;
        const cls = next('f');
        const t0 = it.t, t1 = it.t + it.anim;
        anim(cls, [[0, 'opacity:0'], [t0, 'opacity:0'], [(t0 + t1) / 2, 'opacity:1'], [t1, 'opacity:0'], [total, 'opacity:0']]);
        const fs = fl.s || 1;
        scene.push(`<g class="a ${cls}" opacity="0"><circle cx="${r1(X(fl.x))}" cy="${r1(X(fl.y))}" r="${r1(40 * fs)}" fill="none" stroke="${col}" stroke-width="${r1(3 * fs)}"/>` +
          `<text x="${r1(X(fl.x))}" y="${r1(X(fl.y) - 46 * fs)}" text-anchor="middle" fill="${col}" font-size="${r1(15 * fs)}">${esc(fl.kind)}${fl.text ? ': ' + esc(trunc(fl.text, 30)) : ''}</text></g>`);
      }
    }

    // ---- the camera: a step whose action is inside one frame zooms onto it (the same views as the player),
    // as transform keyframes on the whole scene; clipped to the scene area
    const camAt = (view) => {
      const vb = R.viewBoxOf(L, view, W, H, PAD);
      const k = W / vb.w;
      return { k, x: -vb.x * k, y: -vb.y * k };
    };
    const camKeys = [];
    const pushCam = (t, view) => {
      const c = camAt(view), last = camKeys[camKeys.length - 1];
      if (last && Math.abs(last[1].k - c.k) < 1e-3 && Math.abs(last[1].x - c.x) < 0.5 && Math.abs(last[1].y - c.y) < 0.5) { last[2] = t; return; }
      if (last && last[2] != null && last[2] < t - 1e-6) camKeys.push([last[2], last[1]]);   // held until now
      camKeys.push([t, c, null]);
    };
    pushCam(0, null);
    for (const it of items) {
      if (it.kind !== 'step') { pushCam(it.t, null); continue; }
      for (const u of us.filter((u) => u <= engine.TRANSITION + 1e-9)) pushCam(it.t + engine.stepT(u, it.len, it.anim), engine.frameAt(model, L, it.k + u).view);
    }
    { const last = camKeys[camKeys.length - 1]; if (last[0] < total) camKeys.push([total, last[1]]); }
    const zooms = camKeys.some(([, c]) => c.k > 1.001);
    const camCss = (c) => `transform:translate(${r1(c.x)}px,${r1(c.y)}px) scale(${+c.k.toFixed(4)})`;
    if (zooms) {
      anim('zcam', camKeys.map(([t, c]) => [t, camCss(c)]));
      css.push('.zcam{transform-origin:0 0}');
    }
    const endCam = camKeys[camKeys.length - 1][1];
    const camOpen = zooms ? `<clipPath id="xv-sceneclip"><rect width="${r1(W)}" height="${r1(H)}"/></clipPath><g clip-path="url(#xv-sceneclip)"><g class="a zcam"${endCam.k > 1.001 ? ` transform="translate(${r1(endCam.x)},${r1(endCam.y)}) scale(${+endCam.k.toFixed(4)})"` : ''}>` : '';
    const camClose = zooms ? '</g></g>' : '';

    // ---- captions under the scene: the step text (what the voice says), its label, ⚠ / ✓,
    // "what happens in this step" and the counter
    const CAP_FS = 18, CAP_LH = 25, DESC_FS = 14, DESC_LH = 19;
    const perLine = Math.max(40, Math.floor((W - 120) / (CAP_FS * 0.55)));
    const perDesc = Math.max(40, Math.floor((W - 80) / (DESC_FS * 0.55)));
    const caps = items.map((it) => {
      if (it.kind === 'initial') return { tag: '', lines: wrap(model.meta.initial || 'initial state', perLine), marks: [], desc: [], count: `0 / ${n}` };
      if (it.kind === 'intro') return { tag: `0.${it.k + 1}`, lines: wrap(model.intro[it.k].text, perLine), marks: [], desc: [], count: `0.${it.k + 1} / ${n}` };
      const s = model.steps[it.k];
      const marks = s.events.filter((e) => e.kind === 'violation' || e.kind === 'success')
        .map((e) => ({ line: (e.kind === 'violation' ? '⚠ ' : '✓ ') + e.text, col: e.kind === 'violation' ? COLORS.bad : COLORS.good }));
      const desc = [];
      for (const d of s.desc || []) wrap('• ' + d, perDesc).forEach((l, j) => desc.push(j ? '   ' + l : l));
      // a change, at its last step: what both runs have, but in a different state
      if (model.alt && model.changed && it.k === model.steps.length - 1) {
        for (const [id, c] of Object.entries(model.changed.ents)) {
          const name = (model.decl[id] && model.decl[id].name) || id;
          marks.push({ line: `≠ ${name}: ${c.before} → ${c.after}`, col: COLORS.added || '#b46cff' });
        }
      }
      return { tag: `${it.k + 1}${s.at ? ' · ' + s.at : ''}`, lines: wrap(s.text, perLine), marks, desc, count: `${it.k + 1} / ${n}`, result: s.result };
    });
    const capHOf = (c) => 22 + (c.lines.length + c.marks.length) * CAP_LH + (c.desc.length ? 8 + c.desc.length * DESC_LH : 0) + 6;
    const capH = Math.max(...caps.map(capHOf)) + 12;

    // ---- the step list on the right, like the player's: every intro item and step, the current one lit
    const SW = 400, SX = W, LFS = 14, LLH = 19, lineChars = Math.floor((SW - 70) / (LFS * 0.55));
    const listItems = [];
    let ly = TOP + 8;
    const initLines = model.meta.initial ? wrap(model.meta.initial, lineChars + 4) : [];
    const initOut = initLines.map((l, j) => `<tspan x="${SX + 18}" dy="${j ? 17 : 0}">${esc(l)}</tspan>`).join('');
    if (initLines.length) ly += 14 + initLines.length * 17 + 10;
    const initY = TOP + 22;
    items.forEach((it, i) => {
      if (it.kind === 'initial') return;
      const isIntro = it.kind === 'intro';
      const s = isIntro ? null : model.steps[it.k];
      const num = isIntro ? `0.${it.k + 1}` : String(it.k + 1);
      const text = (s && s.at ? '[' + s.at + '] ' : '') + (isIntro ? model.intro[it.k].text : s.text);
      const lines = wrap(text, lineChars);
      const h = 10 + lines.length * LLH;
      const vio = s && s.events.some((e) => e.kind === 'violation'), ok = s && s.events.some((e) => e.kind === 'success');
      listItems.push({ i, y: ly, h, num, lines, isIntro, edge: vio ? COLORS.bad : ok ? COLORS.good : null });
      ly += h + 4;
    });
    const listH = ly - TOP + 8;
    const sceneH = H + capH;
    const HT0 = TOP + Math.max(sceneH, listH) + 6;
    // ---- a proof (or opts.hb) also carries its happens-before view under everything, the step in play lit
    let hbOut = '', hbH = 0;
    const withHB = model.hb && model.hb.edges.some((e) => e.type !== 'po') && (model.meta.kind === 'proof' || opts.hb);
    if (withHB) {
      const g = HB.geometry(model);
      const inner = HB.renderHB(model).replace(/^<svg[^>]*>/, '').replace(/<\/svg>\s*$/, '');
      const WT0 = W + SW;
      hbH = g.H * WT0 / g.W;
      const lit = [];
      for (const it of items) {
        if (it.kind !== 'step' || !g.bands[it.k]) continue;
        const [x0, x1] = g.bands[it.k];
        const cls = next('h');
        anim(cls, fadeKeys([[it.t, it.t + it.len]], total).map(([t, v]) => [t, 'opacity:' + v]));
        lit.push(`<rect class="a ${cls}" opacity="0" x="${r1(x0)}" y="${r1(g.y)}" width="${r1(x1 - x0)}" height="${r1(g.h)}" rx="6" fill="#4fd8ff" fill-opacity="0.14" stroke="#4fd8ff" stroke-width="1.2"/>`);
      }
      hbOut = `<svg x="0" y="${r1(HT0)}" width="${r1(WT0)}" height="${r1(hbH)}" viewBox="0 0 ${r1(g.W)} ${r1(g.H)}" font-family="ui-monospace,Menlo,Consolas,monospace">${inner}${lit.join('')}</svg>`;
    }
    const HT = HT0 + (withHB ? hbH + 6 : 0);
    const capY = TOP + H;
    const WT = W + SW;
    const kind = model.meta.kind;
    const capsOut = caps.map((c, i) => {
      const it = items[i];
      const cls = next('c');
      anim(cls, fadeKeys([[it.t, it.t + it.len]], total).map(([t, v]) => [t, 'opacity:' + v]));
      const border = c.result ? (kind === 'normal' ? COLORS.good : COLORS.bad) : '#1f5f8a';
      let y = capY + 8 + 30;
      const tagW = c.tag ? c.tag.length * 8.2 + 16 : 0;
      const tag = c.tag ? `<rect x="24" y="${y - 15}" width="${r1(tagW)}" height="20" rx="4" fill="none" stroke="#5a3a12"/><text x="${r1(24 + tagW / 2)}" y="${y}" text-anchor="middle" fill="#ffa33a" font-family="ui-monospace,Menlo,Consolas,monospace" font-size="13">${esc(c.tag)}</text>` : '';
      const tx = 24 + (tagW ? tagW + 10 : 0);
      const text = c.lines.map((l, j) => `<tspan x="${r1(j ? 24 : tx)}" dy="${j ? CAP_LH : 0}">${esc(l)}</tspan>`).join('') +
        c.marks.map((mk) => `<tspan x="24" dy="${CAP_LH}" fill="${mk.col}">${esc(trunc(mk.line, perLine))}</tspan>`).join('');
      const textOut = `<text x="${r1(tx)}" y="${y}" fill="#f0f8ff" font-size="${CAP_FS}">${text}</text>`;
      y += (c.lines.length + c.marks.length - 1) * CAP_LH + 8 + DESC_LH;
      const desc = c.desc.length ? `<text x="24" y="${y}" fill="#a9c3d6" font-size="${DESC_FS}">${c.desc.map((l, j) => `<tspan x="24" dy="${j ? DESC_LH : 0}" xml:space="preserve">${esc(l)}</tspan>`).join('')}</text>` : '';
      return `<g class="a ${cls}"${still0(i === caps.length - 1)}><rect x="12" y="${capY + 8}" width="${r1(W - 24)}" height="${capH - 12}" rx="8" fill="#0a141e" stroke="${border}" stroke-width="1.5"/>` +
        `${tag}${textOut}${desc}` +
        `<text x="${r1(W - 24)}" y="${capY + 8 + 22}" text-anchor="end" fill="#7d97ab" font-size="13">${esc(c.count)}</text></g>`;
    });
    const listOut = [`<rect x="${SX}" y="${TOP - 6}" width="${SW}" height="${r1(HT - TOP + 6)}" fill="#0a1018"/>`,
      `<line x1="${SX}" y1="${TOP - 6}" x2="${SX}" y2="${r1(HT)}" stroke="#16324a"/>`];
    if (initLines.length) listOut.push(`<rect x="${SX + 12}" y="${initY - 13}" width="2" height="${initLines.length * 17}" fill="#16324a"/><text x="${SX + 18}" y="${initY}" fill="#7d97ab" font-size="12">${initOut}</text>`);
    for (const li of listItems) {
      const it = items[li.i];
      const cls = next('s');
      anim(cls, fadeKeys([[it.t, it.t + it.len]], total).map(([t, v]) => [t, 'opacity:' + v]));
      listOut.push(`<rect class="a ${cls}"${still0(li.i === items.length - 1)} x="${SX + 8}" y="${li.y}" width="${SW - 16}" height="${li.h}" rx="6" fill="#0f2436" stroke="#1f5f8a"/>`);
      if (li.edge) listOut.push(`<rect x="${SX + 8}" y="${li.y}" width="3" height="${li.h}" fill="${li.edge}"/>`);
      const col = li.isIntro ? '#9fd4ea' : '#c3d8e6';
      listOut.push(`<text x="${SX + 18}" y="${li.y + 19}" fill="${li.isIntro ? '#7fe0ff' : COLORS.ok}" font-weight="bold" font-size="${LFS}">${esc(li.num)}</text>` +
        `<text x="${SX + 56}" y="${li.y + 19}" fill="${col}" font-size="${LFS}">${li.lines.map((l, j) => `<tspan x="${SX + 56}" dy="${j ? LLH : 0}">${esc(l)}</tspan>`).join('')}</text>`);
    }

    const m = model.meta;
    const title = `<text x="16" y="22" fill="#52d9ff" font-family="ui-monospace,Menlo,Consolas,monospace" font-size="13">${esc(m.id || '')}${m.kind ? ' · ' + esc(m.kind) : ''}${model.alt ? `<tspan fill="${model.alt.tags[model.branch] ? COLORS[model.alt.tags[model.branch]] : '#8fb8d8'}"> · ${esc(model.alt.names[model.branch])}${model.alt.isDiff ? (model.branch === 'baseline' ? ', before the change' : ', after the change') + (m.change && m.change.pr ? ' ' + esc(m.change.pr) : '') : ''}</tspan>` : ''}</text>` +
      `<text x="16" y="42" fill="#e8f6ff" font-size="17" font-weight="bold">${esc(trunc(m.title || '', Math.floor((WT - 32) / 9.4)))}</text>`;
    const bar = `<rect x="0" y="${r1(HT - 3)}" width="${r1(WT)}" height="3" fill="#52d9ff" class="a pb"/>`;
    css.push(`@keyframes pb{0%{transform:scaleX(0)}100%{transform:scaleX(1)}}.pb{animation-name:pb;transform-origin:0 0}`);
    return [
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${r1(WT)} ${r1(HT)}" width="${r1(WT)}" height="${r1(HT)}" font-family="system-ui,-apple-system,Segoe UI,Roboto,sans-serif">`,
      `<title>${esc((m.id ? m.id + ': ' : '') + (m.title || ''))}</title>`,
      `<style>.a{animation-duration:${r2(total)}s;animation-iteration-count:infinite;animation-timing-function:linear;animation-fill-mode:both}${css.join('')}</style>`,
      defs,
      `<rect width="100%" height="100%" fill="${COLORS.bg}"/>`,
      title,
      `<g transform="translate(0,${TOP})" font-family="ui-monospace,Menlo,Consolas,monospace">`,
      camOpen + `<rect x="${r1(-W)}" y="${r1(-H)}" width="${r1(3 * W)}" height="${r1(3 * H)}" fill="${COLORS.bg}"/>`,
      scene.join('\n'),
      camClose + '</g>',
      capsOut.join('\n'),
      listOut.join('\n'),
      hbOut,
      bar,
      '</svg>'
    ].join('\n');
  }

  return { exportSVG, timeline };
});
