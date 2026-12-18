/*
 * execviz happens-before view: the whole run at once as a space-time diagram. One lane per actor, time to the
 * right, one dot per event; program order along the lane, messages and synchronisation as arrows. The path that
 * proves each claim is drawn on top in green. A frame -> SVG string, no DOM (works in Node and in the browser).
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else (root.ExecViz = root.ExecViz || {}).hb = api;
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const f = (v) => (Math.round(v * 10) / 10).toString();
  const trunc = (s, n) => (String(s).length > n ? String(s).slice(0, n - 1) + '…' : String(s));
  const COL = { lane: '#3a8fd0', msg: '#4fd8ff', sync: '#ffb547', after: '#c79bff', ev: '#bfe3ff', claim: '#46e08c', bad: '#ff4d5e', dim: '#28405a', text: '#cfe6f7', bg: '#080c11' };
  const LANE_H = 46, COL_W = 64, LEFT = 250, TOP = 44, RIGHT = 40;

  /** Columns of the events: after every event they depend on, and every step right of the previous one. */
  function columns(hb) {
    const x = new Array(hb.events.length).fill(0);
    const preds = hb.events.map(() => []);
    for (const e of hb.edges) preds[e.to].push(e.from);
    const stepStart = {};
    let maxSoFar = -1, curStep = -1;
    for (const ev of hb.events) {   // events come in step order, and every edge goes to a later event
      if (ev.step !== curStep) { curStep = ev.step; stepStart[curStep] = maxSoFar + 1; }
      let c = stepStart[ev.step];
      for (const p of preds[ev.i]) c = Math.max(c, x[p] + 1);
      x[ev.i] = c;
      maxSoFar = Math.max(maxSoFar, c);
    }
    return { x, stepStart, width: maxSoFar + 1 };
  }

  function laneName(model, id) {
    const d = model.decl[id];
    const s0 = model.snaps[0].ents[id];
    const parent = s0 && s0.at ? model.decl[s0.at] : null;
    return (parent ? (parent.name || parent.id) + ' › ' : '') + ((d && d.name) || id);
  }

  /**
   * opts.step: the step in focus (0-based; events after it are dimmed, its own are bright); undefined: all.
   * opts.upto: build the graph step by step: events and edges after the step in focus are not drawn at all.
   * opts.claim: the id of the claim to stress; opts.width: width attribute.
   */
  function renderHB(model, opts = {}) {
    const hb = model.hb;
    if (!hb || !hb.events.length) return '';
    const lanes = model.order.filter((id) => hb.lanes.includes(id));
    const laneY = {};
    lanes.forEach((id, i) => (laneY[id] = TOP + 20 + i * LANE_H));
    const { x: col, stepStart, width } = columns(hb);
    const X = (i) => LEFT + 30 + col[i] * COL_W;
    const Y = (i) => laneY[hb.events[i].lane];
    const claims = hb.claims || [];
    const W = LEFT + 60 + width * COL_W + RIGHT;
    const legendH = claims.length ? 26 + claims.length * 20 : 0;
    const H = TOP + 20 + lanes.length * LANE_H + 10 + legendH;
    const focus = opts.step;
    const seen = (i) => focus === undefined || hb.events[i].step <= focus;
    const now = (i) => focus !== undefined && hb.events[i].step === focus;
    const drawn = (i) => !opts.upto || seen(i);
    const out = [];
    out.push(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${f(W)} ${f(H)}" width="${opts.width || f(W)}" font-family="ui-monospace,Menlo,Consolas,monospace" data-hb="1">`);
    out.push(`<defs>` +
      Object.entries({ m: COL.msg, s: COL.sync, a: COL.after, c: COL.claim, d: COL.dim }).map(([k, c]) => `<marker id="xv-hb${k}" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="${k === 'c' ? 12 : 9}" markerHeight="${k === 'c' ? 12 : 9}" orient="auto"><path d="M0,0L10,5L0,10z" fill="${c}"/></marker>`).join('') + '</defs>');
    out.push(`<rect width="100%" height="100%" fill="${COL.bg}"/>`);

    // step bands: the step number over its columns; the step in focus lit
    const steps = Object.keys(stepStart).map(Number);
    steps.forEach((s, j) => {
      const a = stepStart[s], b = j + 1 < steps.length ? stepStart[steps[j + 1]] : width;
      const x0 = LEFT + 30 + a * COL_W - COL_W / 2, x1 = LEFT + 30 + (b - 1) * COL_W + COL_W / 2;
      const lit = focus === s;
      out.push(`<rect data-step="${s}" x="${f(x0 + 2)}" y="${TOP - 4}" width="${f(x1 - x0 - 4)}" height="${f(lanes.length * LANE_H + 14)}" rx="6" fill="${lit ? '#12314a' : j % 2 ? '#0c141d' : '#0a1119'}"${lit ? ' stroke="#4fd8ff" stroke-width="1.2"' : ''}/>`);
      out.push(`<text x="${f((x0 + x1) / 2)}" y="${TOP - 12}" text-anchor="middle" fill="${lit ? '#7fe0ff' : '#5b7890'}" font-size="13">${s + 1}</text>`);
    });

    // lanes
    for (const id of lanes) {
      const evs = hb.events.filter((e) => e.lane === id);
      const y = laneY[id];
      out.push(`<text data-lane="${esc(id)}" x="12" y="${f(y + 4)}" fill="${COL.text}" font-size="13">${esc(trunc(laneName(model, id), 32))}</text>`);
      out.push(`<line x1="${LEFT}" y1="${f(y)}" x2="${f(W - RIGHT / 2)}" y2="${f(y)}" stroke="${COL.dim}" stroke-width="1"/>`);
      const shown = evs.filter((e) => drawn(e.i));
      if (shown.length > 1) out.push(`<line x1="${f(X(shown[0].i))}" y1="${f(y)}" x2="${f(X(shown[shown.length - 1].i))}" y2="${f(y)}" stroke="${COL.lane}" stroke-width="2" opacity="0.7"/>`);
    }

    // edges across lanes (program order is the lane itself)
    const pathOf = (e) => {
      const x1 = X(e.from), y1 = Y(e.from), x2 = X(e.to), y2 = Y(e.to);
      if (y1 === y2) { const mx = (x1 + x2) / 2; return `M${f(x1)},${f(y1 - 5)}Q${f(mx)},${f(y1 - 28)} ${f(x2)},${f(y2 - 5)}`; }
      const dy = y2 > y1 ? -6 : 6;
      return `M${f(x1)},${f(y1)}C${f(x1 + COL_W * 0.45)},${f(y1)} ${f(x2 - COL_W * 0.45)},${f(y2 + dy)} ${f(x2 - 4)},${f(y2 + dy * 0.5)}`;
    };
    for (const e of hb.edges) {
      if (e.type === 'po' || !drawn(e.to)) continue;
      const vis = seen(e.to);
      const c = e.type === 'msg' ? 'm' : e.type === 'sync' ? 's' : 'a';
      const color = vis ? (c === 'm' ? COL.msg : c === 's' ? COL.sync : COL.after) : COL.dim;
      out.push(`<path data-edge="${e.from}-${e.to}" d="${pathOf(e)}" fill="none" stroke="${color}" stroke-width="${now(e.to) ? 2.2 : 1.4}" opacity="${vis ? 0.85 : 0.5}"${e.type === 'msg' ? '' : ' stroke-dasharray="5 4"'} marker-end="url(#xv-hb${vis ? c : 'd'})"/>`);
    }

    // claim paths, green, over everything else
    const onPath = new Set();
    for (const c of claims) {
      if (!c.path || c.path.length < 2) continue;
      const stress = opts.claim === undefined || opts.claim === c.id;
      for (let k = 0; k + 1 < c.path.length; k++) {
        const a = c.path[k], b = c.path[k + 1];
        onPath.add(a); onPath.add(b);
        const vis = seen(b);
        if (!vis) continue;
        const d = Y(a) === Y(b) ? `M${f(X(a))},${f(Y(a))}L${f(X(b))},${f(Y(b))}` : pathOf({ from: a, to: b });
        out.push(`<path data-claim="${esc(c.id)}" d="${d}" fill="none" stroke="${COL.claim}" stroke-width="${stress ? 3.2 : 1.6}" opacity="${stress ? 0.9 : 0.45}" stroke-linecap="round"${Y(a) === Y(b) ? '' : ' marker-end="url(#xv-hbc)"'}/>`);
      }
    }

    // events
    for (const ev of hb.events) {
      if (!drawn(ev.i)) continue;
      const x = X(ev.i), y = Y(ev.i);
      const vis = seen(ev.i);
      const named = !!ev.name;
      const r = named ? 6.5 : 4;
      const fill = !vis ? COL.dim : onPath.has(ev.i) ? COL.claim : named ? '#ffffff' : COL.ev;
      out.push(`<g data-ev="${ev.i}"${ev.name ? ` data-name="${esc(ev.name)}"` : ''} opacity="${vis ? 1 : 0.55}"><title>${esc(ev.text || ev.kind)}</title>`);
      if (now(ev.i)) out.push(`<circle cx="${f(x)}" cy="${f(y)}" r="${r + 5}" fill="none" stroke="#7fe0ff" stroke-width="2"/>`);
      out.push(`<circle cx="${f(x)}" cy="${f(y)}" r="${r}" fill="${fill}" stroke="${COL.bg}" stroke-width="1.5"/>`);
      if (named) out.push(`<text x="${f(x)}" y="${f(y + 20)}" text-anchor="middle" fill="${vis ? COL.text : COL.dim}" font-size="11" stroke="${COL.bg}" stroke-width="3" paint-order="stroke">${esc(trunc(ev.name, 18))}</text>`);
      out.push('</g>');
    }

    // claims legend; a claim gets its ✓ once the run has reached its last event
    let ly = TOP + 20 + lanes.length * LANE_H + 14;
    if (claims.length) {
      out.push(`<text x="12" y="${f(ly + 6)}" fill="#8aa4b8" font-size="12">HAPPENS-BEFORE CLAIMS</text>`);
      ly += 24;
      for (const c of claims) {
        const done = focus === undefined || (c.path.length ? hb.events[c.path[c.path.length - 1]].step <= focus : true);
        const ok = c.holds === (c.expect !== 'fails');
        const mark = !done ? '…' : c.holds ? '✓' : '✗';
        const color = !done ? '#5b7890' : ok && c.holds ? COL.claim : COL.bad;
        const rel = c.type === 'before' ? `${c.names[0]} → ${c.names[1]}` : `${c.names[0]} ∥ ${c.names[1]}`;
        out.push(`<text data-claim-row="${esc(c.id)}" x="12" y="${f(ly)}" fill="${color}" font-size="13"><tspan font-weight="bold">${mark} ${esc(c.id)}</tspan> <tspan fill="${COL.text}">${esc(rel)}</tspan>  <tspan fill="#8aa4b8">${esc(trunc(c.text, 110))}</tspan></text>`);
        ly += 20;
      }
    }
    out.push('</svg>');
    return out.join('\n');
  }

  /** Where every step's band lies in renderHB's picture: {W, H, y, h, bands: {step: [x0, x1]}} (for overlays). */
  function geometry(model) {
    const hb = model.hb;
    const lanes = model.order.filter((id) => hb.lanes.includes(id));
    const { stepStart, width } = columns(hb);
    const steps = Object.keys(stepStart).map(Number);
    const bands = {};
    steps.forEach((s, j) => {
      const a = stepStart[s], b = j + 1 < steps.length ? stepStart[steps[j + 1]] : width;
      bands[s] = [LEFT + 30 + a * COL_W - COL_W / 2 + 2, LEFT + 30 + (b - 1) * COL_W + COL_W / 2 - 2];
    });
    const claims = hb.claims || [];
    const W = LEFT + 60 + width * COL_W + RIGHT;
    const H = TOP + 20 + lanes.length * LANE_H + 10 + (claims.length ? 26 + claims.length * 20 : 0);
    return { W, H, y: TOP - 4, h: lanes.length * LANE_H + 14, bands };
  }

  return { renderHB, columns, geometry };
});
