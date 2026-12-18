/*
 * execviz terminal view: the 3D scene the way a text terminal shows it, in two styles.
 * A small software rasterizer (no WebGL, no DOM) draws the same scene as the 3D view (lit blocks on a board, arcs of
 * links and messages, flashes) into a picture; then
 *   pixel    the picture itself: real pixels in the terminal (sixel: Windows Terminal, foot, WezTerm, mlterm …;
 *            kitty graphics: Ghostty, kitty, WezTerm, Konsole), the names written as text over it
 *   braille  every character cell takes 2×4 of its pixels and becomes a braille glyph ⣿ with an ink and a background
 *            colour (truecolor)
 * The same code runs in the browser (a canvas that draws like a terminal) and in Node (tools/term.js writes escape
 * codes to a real terminal).
 */
(function (root, factory) {
  const isNode = typeof module === 'object' && module.exports;
  const api = factory(() => (isNode ? require('./engine.js') : (root.ExecViz || {}).engine));
  if (isNode) module.exports = api;
  else (root.ExecViz = root.ExecViz || {}).renderterm = api;
})(typeof self !== 'undefined' ? self : this, function (getEngine) {
  'use strict';

  // ---- glyph tables: ch[mask], mask bit (y * gx + x) set = that pixel is in the foreground colour ---------------
  const fromCp = (cp) => String.fromCodePoint(cp);
  function brailleTable() {
    // pixel (x, y) of the 2×4 cell -> the braille dot's bit
    const DOT = [[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]];
    const t = [];
    for (let m = 0; m < 256; m++) {
      let b = 0;
      for (let i = 0; i < 8; i++) if (m & (1 << i)) b |= DOT[i >> 1][i & 1];
      t.push(fromCp(0x2800 + b));
    }
    return t;
  }
  const GLYPHS = {
    pixel: { id: 'pixel', gx: 4, gy: 8, pixel: true, title: 'пиксели (sixel / kitty)' },
    braille: { id: 'braille', gx: 2, gy: 4, ch: brailleTable(), dots: true, title: 'символы: Брайль 2×4' },
  };
  const GLYPH_ORDER = ['pixel', 'braille'];

  // ---- colours (the same tables as the 3D view) --------------------------------------------------------------------
  const hex = (h) => [((h >> 16) & 255) / 255, ((h >> 8) & 255) / 255, (h & 255) / 255];
  const TONE = { neutral: 0x3a8fd0, ok: 0x52d9ff, good: 0x3ee88a, progress: 0xffd83a, warn: 0xffa33a, bad: 0xff3048, added: 0xb46cff, added2: 0x2fd6a0, removed: 0x7a8794 };
  const LINK_COL = { waits: 0xffa33a, holds: 0x3ee0ff, depends: 0xffd83a, replicates: 0x6f8cff, member: 0x8fd0ff, subscribes: 0x3ee8b0, refers: 0x5cb0ff };
  const C = {}; for (const k in TONE) C[k] = hex(TONE[k]);
  const LC = {}; for (const k in LINK_COL) LC[k] = hex(LINK_COL[k]);
  const BG_TOP = [0.035, 0.05, 0.075], BG_BOT = [0.012, 0.018, 0.028];
  const BOARD = [0.035, 0.065, 0.1], GRID = [0.07, 0.14, 0.22], FRAME = hex(0x4cc4ff), SUBFRAME = hex(0x3aa8e6), GROUP = hex(0x5fb6e0);

  // block sizes [w, h, d], as in the 3D view
  const ACTOR_NESTED = { thread: [0.72, 1.0, 0.72], service: [0.95, 0.95, 0.95], timer: [0.85, 0.8, 0.85], clock: [0.85, 0.8, 0.85] };
  const ACTOR_SIZE = { node: [1.35, 1.35, 1.35], service: [1.7, 0.9, 1.5], client: [1.0, 1.0, 1.0], harness: [1.0, 1.0, 1.0], clock: [1.0, 0.5, 1.0] };
  const sizeOf = (e) => (e.kind === 'actor' ? (e.top ? ACTOR_SIZE[e.type] || [1.2, 1.2, 1.2] : ACTOR_NESTED[e.type] || [0.8, 0.8, 0.8]) : [0.9, 0.38, 0.9]);

  // ---- vectors -------------------------------------------------------------------------------------------------------
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const norm = (a) => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  const mul = (a, k) => [a[0] * k, a[1] * k, a[2] * k];
  const LIGHT = norm([-6, 14, 8]), RIM = norm([10, 6, -10]), SUN = norm([-0.75, 0.6, 0.28]);

  // ---- solids: the kinds' faceted shapes (engine.shapes), as convex polygon faces with the base at y = 0 ------------
  const solidCache = {};
  function solid(shape, w, h, d) {
    const key = shape + ':' + w + ':' + h + ':' + d;
    if (solidCache[key]) return solidCache[key];
    const V = [], F = [];
    if (shape === 'octa') {
      V.push([0, h, 0], [0, 0, 0], [w / 2, h / 2, 0], [0, h / 2, d / 2], [-w / 2, h / 2, 0], [0, h / 2, -d / 2]);
      for (let i = 0; i < 4; i++) { const a = 2 + i, b = 2 + ((i + 1) % 4); F.push([0, a, b], [1, b, a]); }
    } else {
      const sp = getEngine().shapes.spec(shape) || getEngine().shapes.spec('box');
      const r = Math.min(w, d) / 2, sx = w / 2 / r, sz = d / 2 / r;
      const ring = (R, y) => {
        const start = V.length;
        for (let i = 0; i < sp.n; i++) {
          const th = (i * 2 * Math.PI) / sp.n, x = R * Math.sin(th), z = R * Math.cos(th);
          V.push([(x * Math.cos(sp.rot) + z * Math.sin(sp.rot)) * sx, y, (-x * Math.sin(sp.rot) + z * Math.cos(sp.rot)) * sz]);
        }
        return start;
      };
      const b0 = ring(sp.R * r, 0);
      if (sp.top > 0) {
        const t0 = ring(sp.R * r * sp.top, h);
        for (let i = 0; i < sp.n; i++) { const j = (i + 1) % sp.n; F.push([b0 + i, b0 + j, t0 + j, t0 + i]); }
        F.push([...Array(sp.n).keys()].map((i) => t0 + i));
      } else {
        const apex = V.length; V.push([0, h, 0]);
        for (let i = 0; i < sp.n; i++) F.push([b0 + i, b0 + ((i + 1) % sp.n), apex]);
      }
      F.push([...Array(sp.n).keys()].map((i) => b0 + i).reverse());
    }
    // outward normals (the solids are convex: away from the centre)
    const c = [0, h / 2, 0];
    const faces = F.map((f) => {
      const p = f.map((i) => V[i]);
      let n = norm(cross(sub(p[1], p[0]), sub(p[2], p[0])));
      const fc = p.reduce((a, q) => [a[0] + q[0] / p.length, a[1] + q[1] / p.length, a[2] + q[2] / p.length], [0, 0, 0]);
      if (dot(n, sub(fc, c)) < 0) n = mul(n, -1);
      return { idx: f, n, c: fc };
    });
    const ek = new Set(), edges = [];
    for (const f of F) for (let i = 0; i < f.length; i++) {
      const a = f[i], b = f[(i + 1) % f.length], k = a < b ? a + ',' + b : b + ',' + a;
      if (!ek.has(k)) { ek.add(k); edges.push([a, b]); }
    }
    return (solidCache[key] = { V, faces, edges });
  }

  // ---- the camera: orbits a target; the automatic one frames the step's view like the 3D view ---------------------
  const VIEW_DIR = norm([-0.42, 0.62, 0.66]);
  function createCamera() {
    return {
      fov: 32, yaw: Math.atan2(VIEW_DIR[0], VIEW_DIR[2]), pitch: Math.asin(VIEW_DIR[1]), dist: 20, target: [0, 0, 0],
      user: { yaw: 0, pitch: 0, zoom: 1, pan: [0, 0, 0] }, init: false,
    };
  }
  function goalFor(cam, L, view, aspect) {
    const rect = view || L.bounds;
    const big = Math.max(rect.w, rect.h);
    const r = Math.hypot(rect.w, rect.h) / 2 + Math.min(1.5, 0.12 * big + 0.25);
    const vfov = (cam.fov * Math.PI) / 180, hfov = 2 * Math.atan(Math.tan(vfov / 2) * aspect);
    return { dist: (r / Math.sin(Math.min(vfov, hfov) / 2)) * 0.66, target: [rect.x + rect.w / 2, 0, rect.y + rect.h / 2 + 0.4 * Math.min(1, big / 6)] };
  }
  /** Moves the automatic camera towards the frame's view (dt seconds; dt <= 0 jumps there). */
  function follow(cam, L, view, aspect, dt) {
    const g = goalFor(cam, L, view, aspect);
    const k = !cam.init || dt <= 0 ? 1 : 1 - Math.exp(-dt * 3.2);
    cam.dist += (g.dist - cam.dist) * k;
    cam.target = mix(cam.target, g.target, k);
    cam.init = true;
    return Math.abs(g.dist - cam.dist) > 0.01 || Math.hypot(...sub(g.target, cam.target)) > 0.01;
  }
  function basis(cam) {
    const yaw = cam.yaw + cam.user.yaw;
    const pitch = Math.max(0.08, Math.min(1.45, cam.pitch + cam.user.pitch));
    const dir = [Math.cos(pitch) * Math.sin(yaw), Math.sin(pitch), Math.cos(pitch) * Math.cos(yaw)];
    const dist = cam.dist * cam.user.zoom;
    const p = cam.user.pan || [0, 0, 0], tg = [cam.target[0] + p[0], cam.target[1] + p[1], cam.target[2] + p[2]];
    const eye = [tg[0] + dir[0] * dist, tg[1] + dir[1] * dist, tg[2] + dir[2] * dist];
    const f = mul(dir, -1), r = norm(cross(f, [0, 1, 0])), u = cross(r, f);
    return { eye, f, r, u };
  }

  // ---- the rasterizer ----------------------------------------------------------------------------------------------
  const NEAR = 0.15;
  function createRaster() { return { W: 0, H: 0, col: null, iz: null, glow: null, tmp: null }; }
  function resizeRaster(R, W, H) {
    if (R.W === W && R.H === H) return;
    R.W = W; R.H = H;
    R.col = new Float32Array(W * H * 3); R.iz = new Float32Array(W * H);
    R.glow = new Float32Array(W * H * 3); R.tmp = new Float32Array(W * H * 3);
  }

  /**
   * Draws one frame (engine.frameAt) into R (W × H pixels, each pa times as wide as it is high).
   * Returns the labels to write as text: [{x, y (pixels), text, col, prio, dy (cells)}].
   */
  function rasterize(R, model, L, fr, cam, opts) {
    const { W, H } = R, pa = opts.pa || 1, shade = opts.shade !== false;
    const B = basis(cam);
    const F = H / 2 / Math.tan((cam.fov * Math.PI) / 360);
    const fogK = 0.018;
    const LW = opts.lineW || 1;   // lines grow with the resolution (pixels: a few pixels wide)
    const col = R.col, iz = R.iz;
    // background
    const bgT = opts.bg ? mix(BG_TOP, opts.bg, 0.8) : BG_TOP, bgB = opts.bg ? mix(BG_BOT, mul(opts.bg, 0.5), 0.8) : BG_BOT;
    for (let y = 0; y < H; y++) {
      const c = mix(bgT, bgB, y / Math.max(1, H - 1));
      for (let x = 0, i = y * W; x < W; x++, i++) { col[i * 3] = c[0]; col[i * 3 + 1] = c[1]; col[i * 3 + 2] = c[2]; iz[i] = 0; }
    }
    const fogC = mix(bgT, bgB, 0.5);
    const cam3 = (p) => { const d = sub(p, B.eye); return [dot(d, B.r), dot(d, B.u), dot(d, B.f)]; };
    const scr = (c) => ({ x: W / 2 + (c[0] / c[2]) * F / pa, y: H / 2 - (c[1] / c[2]) * F, iz: 1 / c[2], z: c[2] });
    const fogged = (c, z) => mix(c, fogC, 1 - Math.exp(-fogK * z));

    // a convex polygon (already in camera space, all in front of the near plane), flat colour, alpha-blended
    // vc: a colour per vertex (smooth shading across the face), else c for all of it
    function poly(cs, c, a, vc) {
      const P = cs.map(scr);
      if (vc) P.forEach((p, i) => { p.c = vc[i]; });
      for (let k = 1; k + 1 < P.length; k++) tri(P[0], P[k], P[k + 1], c, a);
    }
    function tri(p0, p1, p2, c0, a) {
      const area = (p1.x - p0.x) * (p2.y - p0.y) - (p1.y - p0.y) * (p2.x - p0.x);
      if (Math.abs(area) < 1e-9) return;
      const x0 = Math.max(0, Math.floor(Math.min(p0.x, p1.x, p2.x))), x1 = Math.min(W - 1, Math.ceil(Math.max(p0.x, p1.x, p2.x)));
      const y0 = Math.max(0, Math.floor(Math.min(p0.y, p1.y, p2.y))), y1 = Math.min(H - 1, Math.ceil(Math.max(p0.y, p1.y, p2.y)));
      const inv = 1 / area;
      for (let y = y0; y <= y1; y++) {
        const py = y + 0.5;
        for (let x = x0; x <= x1; x++) {
          const px = x + 0.5;
          const w0 = ((p1.x - px) * (p2.y - py) - (p1.y - py) * (p2.x - px)) * inv;
          const w1 = ((p2.x - px) * (p0.y - py) - (p2.y - py) * (p0.x - px)) * inv;
          const w2 = 1 - w0 - w1;
          if (w0 < 0 || w1 < 0 || w2 < 0) continue;
          const z = w0 * p0.iz + w1 * p1.iz + w2 * p2.iz, i = y * W + x;
          if (z <= iz[i]) continue;
          iz[i] = z;
          const j = i * 3;
          let r = c0[0], g = c0[1], b = c0[2];
          if (p0.c) {   // perspective-correct mix of the vertex colours
            const q0 = w0 * p0.iz / z, q1 = w1 * p1.iz / z, q2 = w2 * p2.iz / z;
            r = q0 * p0.c[0] + q1 * p1.c[0] + q2 * p2.c[0]; g = q0 * p0.c[1] + q1 * p1.c[1] + q2 * p2.c[1]; b = q0 * p0.c[2] + q1 * p1.c[2] + q2 * p2.c[2];
          }
          if (a >= 1) { col[j] = r; col[j + 1] = g; col[j + 2] = b; }
          else { col[j] += (r - col[j]) * a; col[j + 1] += (g - col[j + 1]) * a; col[j + 2] += (b - col[j + 2]) * a; }
        }
      }
    }
    // a 3D segment: clipped at the near plane, w pixels wide, depth-tested with a small bias (so an edge wins over its
    // own face); add: light added (glow) instead of painted
    function seg(a, b, c, w, o = {}) {
      let A = cam3(a), Bc = cam3(b);
      if (A[2] < NEAR && Bc[2] < NEAR) return;
      if (A[2] < NEAR) A = mix(A, Bc, (NEAR - A[2]) / (Bc[2] - A[2]));
      else if (Bc[2] < NEAR) Bc = mix(Bc, A, (NEAR - Bc[2]) / (A[2] - Bc[2]));
      const p = scr(A), q = scr(Bc);
      const n = Math.max(1, Math.ceil(Math.max(Math.abs(q.x - p.x), Math.abs(q.y - p.y)) * 1.5));
      const fc = fogged(c, (A[2] + Bc[2]) / 2), al = o.alpha == null ? 1 : o.alpha, bias = o.noDepth ? Infinity : 1.004;
      const r = Math.max(0, (w * LW - 1) / 2);
      for (let s = 0; s <= n; s++) {
        if (o.dash && Math.floor((s / n) * o.dash) % 2) continue;
        const t = s / n, x = p.x + (q.x - p.x) * t, y = p.y + (q.y - p.y) * t, z = (p.iz + (q.iz - p.iz) * t) * bias;
        dotAt(x, y, z, r, fc, al, o.add, o.noDepth);
      }
    }
    function dotAt(x, y, z, r, c, al, add, noDepth) {
      const xa = Math.round(x - 0.5 - r), xb = Math.round(x - 0.5 + r), ya = Math.round(y - 0.5 - r), yb = Math.round(y - 0.5 + r);
      for (let yy = ya; yy <= yb; yy++) {
        if (yy < 0 || yy >= H) continue;
        for (let xx = xa; xx <= xb; xx++) {
          if (xx < 0 || xx >= W) continue;
          const i = yy * W + xx;
          if (!noDepth && z < iz[i]) continue;
          const j = i * 3;
          if (add) { col[j] += c[0] * al; col[j + 1] += c[1] * al; col[j + 2] += c[2] * al; }
          else { col[j] += (c[0] - col[j]) * al; col[j + 1] += (c[1] - col[j + 1]) * al; col[j + 2] += (c[2] - col[j + 2]) * al; if (!noDepth) iz[i] = Math.max(iz[i], z); }
        }
      }
    }
    // a lit ball (messages): a disc in screen space with a fake sphere normal
    function ball(p, rad, c, o = {}) {
      const A = cam3(p);
      if (A[2] < NEAR) return;
      const s = scr(A), rp = (rad * F) / A[2], rx = rp / pa;
      const xa = Math.floor(s.x - rx), xb = Math.ceil(s.x + rx), ya = Math.floor(s.y - rp), yb = Math.ceil(s.y + rp);
      for (let y = ya; y <= yb; y++) {
        if (y < 0 || y >= H) continue;
        for (let x = xa; x <= xb; x++) {
          if (x < 0 || x >= W) continue;
          const dx = (x + 0.5 - s.x) / Math.max(0.5, rx), dy = (y + 0.5 - s.y) / Math.max(0.5, rp), d2 = dx * dx + dy * dy;
          if (d2 > 1) continue;
          const i = y * W + x;
          if (s.iz * 1.01 < iz[i]) continue;
          if (o.ring && d2 < 0.35) continue;
          const nz = Math.sqrt(1 - d2), lit = 0.55 + 0.45 * Math.max(0, -dx * 0.4 - dy * 0.6 + nz * 0.7);
          const j = i * 3;
          col[j] = c[0] * lit + 0.25 * nz; col[j + 1] = c[1] * lit + 0.25 * nz; col[j + 2] = c[2] * lit + 0.25 * nz;
          iz[i] = s.iz;
        }
      }
    }
    // a circle on the board
    function ring(x, z, rad, c, w, o = {}) {
      const N = 40;
      for (let k = 0; k < N; k++) {
        const a0 = (k / N) * Math.PI * 2, a1 = ((k + 1) / N) * Math.PI * 2;
        seg([x + rad * Math.cos(a0), o.y || 0.02, z + rad * Math.sin(a0)], [x + rad * Math.cos(a1), o.y || 0.02, z + rad * Math.sin(a1)], c, w, o);
      }
    }
    const labels = [];
    const proj = (p) => { const A = cam3(p); return A[2] < NEAR ? null : scr(A); };
    const label = (p, text, c, prio, dy = 0) => {
      const s = proj(p);
      if (s && text) labels.push({ x: s.x, y: s.y, text: String(text), col: c, prio: prio + s.z * 0.01, dy });
    };

    // the board and its grid
    const bx0 = -1.5, bz0 = -1.5, bx1 = L.bounds.w + 1.5, bz1 = L.bounds.h + 1.5;
    const boardPoly = [[bx0, 0, bz0], [bx1, 0, bz0], [bx1, 0, bz1], [bx0, 0, bz1]];
    drawPoly3(boardPoly, shade ? mul(BOARD, 1.6) : BOARD, 1);
    for (let x = Math.ceil(bx0); x <= bx1; x++) seg([x, 0, bz0], [x, 0, bz1], GRID, 1, { alpha: shade ? 0.45 : 0.7 });
    for (let z = Math.ceil(bz0); z <= bz1; z++) seg([bx0, 0, z], [bx1, 0, z], GRID, 1, { alpha: shade ? 0.45 : 0.7 });
    // a 3D polygon: clipped at the near plane
    function drawPoly3(pts, c, a, vcol) {
      const cs = pts.map(cam3);
      const out = [], oc = [];
      for (let i = 0; i < cs.length; i++) {
        const j = (i + 1) % cs.length, p = cs[i], q = cs[j];
        if (p[2] >= NEAR) { out.push(p); if (vcol) oc.push(vcol[i]); }
        if ((p[2] >= NEAR) !== (q[2] >= NEAR)) {
          const t = (NEAR - p[2]) / (q[2] - p[2]);
          out.push(mix(p, q, t)); if (vcol) oc.push(mix(vcol[i], vcol[j], t));
        }
      }
      if (out.length < 3) return;
      const zm = out.reduce((s, p) => s + p[2], 0) / out.length;
      poly(out, fogged(c, zm), a, vcol ? oc.map((v) => fogged(v, zm)) : null);
    }
    // the frames of the nodes (and nested containers, groups): glowing outlines with pads at the corners
    const rect = (b, c, w, y, alpha) => {
      const P = [[b.x, y, b.y], [b.x + b.w, y, b.y], [b.x + b.w, y, b.y + b.h], [b.x, y, b.y + b.h]];
      for (let i = 0; i < 4; i++) seg(P[i], P[(i + 1) % 4], c, w, { alpha });
      return P;
    };
    for (const t of L.tops) {
      const b = L.blocks[t];
      if (!b) continue;
      for (const p of rect(b, FRAME, 1, 0.01, 0.95)) ball(p, 0.07, [0.6, 0.9, 1]);
    }
    for (const b of Object.values(L.subs || {})) rect(b, SUBFRAME, 1, 0.012, 0.8);
    for (const b of Object.values(L.groups || {})) rect(b, GROUP, 1, 0.009, 0.45);

    // the blocks, far ones first (their glass blends over what is behind)
    const entById = {};
    for (const e of fr.ents) entById[e.id] = e;
    const shapes = getEngine().shapes;
    const blocks = fr.ents.filter((e) => e.alpha > 0.02).map((e) => {
      const [w, h, d] = sizeOf(e), s = e.s || 1;
      return { e, w: w * s, h: h * s, d: d * s, z: cam3([e.x, h * s / 2, e.y])[2] };
    }).sort((a, b) => b.z - a.z);
    const topOf = {};
    // a lamp above the scene, to the upper left of what the camera looks at: faces get a gradient, not one flat shade
    const span = Math.max(L.bounds.w, L.bounds.h);
    const LAMP = [cam.target[0] - span * 0.35, span * 0.55 + 3, cam.target[2] - span * 0.1], lampR = span * 0.75 + 4;
    for (const bk of blocks) {
      const { e } = bk;
      const stateful = e.violated || e.lost || e.succeeded || ['bad', 'warn', 'progress'].includes(e.tone);
      const dt = e.diff && !stateful ? e.diff : null;
      const base = dt ? C[e.diff] : e.violated || e.lost ? C.bad : e.succeeded ? C.good : e.state === 'up' ? C.ok : C[e.tone] || C.neutral;
      const dim = (['down', 'stopped'].includes(e.state) ? 0.45 : 1) * Math.min(1, e.alpha);
      const shape = shapes.of(e.kind, e.type);
      const S = solid(shape, bk.w, bk.h, bk.d);
      const wp = S.V.map((v) => [v[0] + e.x, v[1], v[2] + e.y]);
      const glow = (e.hot ? 0.18 : 0) + e.pulse * 0.3 + (e.violated ? 0.25 : 0) + (e.succeeded ? 0.15 : 0);
      for (const f of S.faces) {
        if (dot(f.n, sub(B.eye, [f.c[0] + e.x, f.c[1], f.c[2] + e.y])) <= 0) continue;   // back face
        if (shade) {
          // a solid lit by one sun: every face its own shade of the block's colour, the edges come from the contrast
          const sun = 0.1 + 0.7 * Math.max(0, dot(f.n, SUN)) + 0.1 * Math.max(0, dot(f.n, RIM));
          const vc = f.idx.map((i) => {
            const v = wp[i], toL = sub(LAMP, v), dl = Math.hypot(toL[0], toL[1], toL[2]);
            const lamp = Math.max(0, dot(f.n, mul(toL, 1 / dl))) * Math.min(1, (lampR * lampR) / (dl * dl)) * 0.55;
            const ao = 0.55 + 0.45 * Math.min(1, v[1] / Math.max(0.05, bk.h));   // darker towards the floor
            return mul(base, Math.min(1.2, (sun + lamp) * ao * (1 + glow * 0.7)) * dim);
          });
          drawPoly3(f.idx.map((i) => wp[i]), base, e.alpha < 0.98 ? Math.max(0.2, e.alpha) : 1, vc);
          continue;
        }
        const lam = 0.32 + 0.5 * Math.max(0, dot(f.n, LIGHT)) + 0.18 * Math.max(0, dot(f.n, RIM));
        const fres = 1 - Math.abs(dot(f.n, norm(sub(B.eye, [f.c[0] + e.x, f.c[1], f.c[2] + e.y]))));
        const top = f.n[1] > 0.7;
        const c = mul(mix(mul(base, 0.16 + (top ? 0.1 : 0)), base, glow + fres * fres * 0.35), lam * dim);
        drawPoly3(f.idx.map((i) => wp[i]), [c[0] + 0.02 * dim, c[1] + 0.03 * dim, c[2] + 0.05 * dim], e.alpha < 0.98 ? 0.55 * e.alpha : 0.88);
      }
      // the chip inside: a glowing square on the top face (actors) or a slab (objects)
      const tile = Math.max(0.12, shapes.square(shapes.top(shape, Math.min(bk.w, bk.d) / 2) || [[1, 1], [-1, 1], [-1, -1], [1, -1]]) * 0.62);
      if (!shade && shape !== 'octa' && shape !== 'pyr') {
        const y = bk.h + 0.004, cx = e.x, cz = e.y;
        const tc = mul(mix(base, [1, 1, 1], 0.25), (0.55 + glow) * dim);
        rect({ x: cx - tile, y: cz - tile, w: tile * 2, h: tile * 2 }, tc, 1, y, 0.9);
      }
      const ec = mul(mix(base, [1, 1, 1], e.hot ? 0.35 : 0.15), (e.hot || dt ? 1.25 : 0.95) * dim);
      if (!shade) for (const [a, b] of S.edges) seg(wp[a], wp[b], ec, e.hot && opts.thick ? 2 : 1, { alpha: Math.min(1, e.alpha * 1.1) });
      // a violation (red) or a success (green), and the block in focus: a ring around it on the board
      const rr = Math.max(bk.w, bk.d) * 0.78;
      if (e.violated || e.lost) ring(e.x, e.y, rr, mul(C.bad, 1.2), 2, { add: false, alpha: e.alpha });
      else if (e.succeeded) ring(e.x, e.y, rr, mul(C.good, 1.1), 1, { alpha: e.alpha });
      if (fr.highlight === e.id) ring(e.x, e.y, rr + 0.15, [0.5, 0.88, 1], 1, { alpha: 0.9 });
      if (['down', 'stopped'].includes(e.state)) { seg(wp[0], wp[Math.floor(S.V.length / 2)] || wp[0], C.bad, 1, { noDepth: false, alpha: 0.7 }); }
      topOf[e.id] = bk.h;
      // its name above it; an inner block also its state
      const nameCol = mix(base, [1, 1, 1], 0.35);
      const prio = (e.hot ? 0 : 20) + (e.violated || e.lost || e.succeeded ? 0 : 10) + (e.top ? 0 : 5);
      if (e.alpha > 0.35) {
        label([e.x, bk.h + 0.18 * (e.s || 1), e.y], e.name, nameCol, prio, -1);
        if (!e.top) label([e.x, bk.h + 0.18 * (e.s || 1), e.y], e.state, mul(C[e.tone] || C.neutral, 0.95), prio + 2, 0);
      }
    }

    // links: arcs over the board, in the colour of their kind (a wait dashed)
    const QB = (a, m, b, t) => [0, 1, 2].map((i) => (1 - t) * (1 - t) * a[i] + 2 * (1 - t) * t * m[i] + t * t * b[i]);
    for (const l of fr.links) {
      if (l.alpha < 0.03) continue;
      const ea = entById[l.from], eb = entById[l.to];
      const ha = (topOf[l.from] || 0.4) * 0.6, hb = (topOf[l.to] || 0.4) * 0.6;
      const a = [l.x1, ha, l.y1], b = [l.x2, hb, l.y2];
      const d = Math.hypot(l.x2 - l.x1, l.y2 - l.y1);
      const m = [(a[0] + b[0]) / 2, Math.max(ha, hb) + Math.min(1.4, 0.3 + d * 0.14), (a[2] + b[2]) / 2];
      const c = mul(l.diff ? mix(LC[l.type] || LC.refers, C[l.diff], 0.4) : LC[l.type] || LC.refers, l.hot ? 1.15 : 0.85);
      const N = 28;
      for (let k = 0; k < N; k++) {
        if ((l.type === 'waits' || l.diff === 'removed') && k % 2) continue;
        seg(QB(a, m, b, k / N), QB(a, m, b, (k + 1) / N), c, l.hot && opts.thick ? 2 : 1, { alpha: l.alpha });
      }
      ball(b, 0.06 * Math.min(ea ? ea.s || 1 : 1, eb ? eb.s || 1 : 1), c);
      if (l.hot || l.type === 'waits') label(QB(a, m, b, 0.5), l.type + (l.label ? ': ' + l.label : ''), c, 30, -1);
    }

    // messages: a ball flying along a high arc, its path glowing behind it
    const runCol = opts.runCol || hex(0x4fb8ff);
    for (const mg of fr.msgs) {
      if (mg.alpha < 0.03) continue;
      const s = mg.s || 1;
      const ha = (topOf[mg.from] || 0.6) * 0.8, hb = (topOf[mg.to] || 0.6) * 0.8;
      const a = [mg.x1, ha, mg.y1], b = [mg.x2, hb, mg.y2];
      const d = Math.hypot(mg.x2 - mg.x1, mg.y2 - mg.y1);
      const m = [(a[0] + b[0]) / 2, Math.max(ha, hb) + Math.min(3.2, 0.5 + d * 0.28) * Math.max(0.5, s), (a[2] + b[2]) / 2];
      const c = mg.status === 'dropped' ? C.bad : mg.ghost && mg.diff ? C[mg.diff] : mg.status === 'inflight' ? C.warn : runCol;
      const N = 36;
      for (let k = 0; k < N; k++) {
        const t0 = k / N, t1 = (k + 1) / N, done = t1 <= mg.t;
        seg(QB(a, m, b, t0), QB(a, m, b, t1), c, 1, { alpha: mg.alpha * (done ? 0.95 : 0.3), add: done });
      }
      const p = QB(a, m, b, mg.t);
      ball(p, 0.17 * s, mul(mix(c, [1, 1, 1], 0.3), 1.3), { ring: mg.rr === 'response' });
      label([p[0], p[1] + 0.32 * s, p[2]], (mg.rr === 'response' ? '↩ ' : '') + mg.label + (mg.status === 'dropped' ? ' ×' : ''), mix(c, [1, 1, 1], 0.35), 1, -1);
    }

    // flashes: a ring that grows on the board
    for (const fl of fr.flashes) {
      if (fl.amount <= 0.01) continue;
      const s = fl.s || 1;
      const c = fl.kind === 'complete' ? C.good : fl.kind === 'clock' || fl.kind === 'pause' ? C.warn : C.bad;
      ring(fl.x, fl.y, (0.5 + 0.9 * fl.amount) * s, mul(c, 1.4), 2, { add: true, alpha: fl.amount, y: 0.05 });
      label([fl.x, 1.4 * s, fl.y], fl.kind + (fl.text ? ': ' + fl.text : ''), c, 2, -1);
    }

    bloom(R, opts.bloom == null ? 0.9 : opts.bloom);
    return labels;
  }

  // bright parts bleed light around them (a cheap bloom: threshold at a quarter of the size, box blurs, added back)
  function bloom(R, k) {
    if (!(k > 0)) return;
    const { W, H, col } = R;
    const th = 0.55, D = W * H > 120000 ? 4 : W * H > 30000 ? 2 : 1;   // big pictures blur a smaller copy
    const w = Math.ceil(W / D), h = Math.ceil(H / D);
    if (!R.gl || R.gl.length < w * h * 3) { R.gl = new Float32Array(w * h * 3); R.gt = new Float32Array(w * h * 3); }
    const g = R.gl, t = R.gt;
    g.fill(0, 0, w * h * 3);
    for (let y = 0; y < H; y++) {
      const ro = ((y / D) | 0) * w;
      for (let x = 0, i = y * W * 3; x < W; x++, i += 3) {
        const a = col[i] - th, b = col[i + 1] - th, c = col[i + 2] - th;
        if (a <= 0 && b <= 0 && c <= 0) continue;
        const o = (ro + ((x / D) | 0)) * 3;
        if (a > 0) g[o] += a; if (b > 0) g[o + 1] += b; if (c > 0) g[o + 2] += c;
      }
    }
    const dd = 1 / (D * D);
    for (let i = 0; i < w * h * 3; i++) g[i] *= dd;
    const rad = Math.max(2, Math.round(Math.min(w, h) / 60 * (D > 1 ? 1.5 : 1)));
    const blur = (src, dst, n, m, step, stride) => {   // n samples along a line, m lines; step between samples, stride between lines
      const inv = 1 / (2 * rad + 1);
      for (let a = 0; a < m; a++) for (let c = 0; c < 3; c++) {
        const base = a * stride + c, at = (b) => base + (b < 0 ? 0 : b >= n ? n - 1 : b) * step;
        let acc = 0;
        for (let b = -rad; b <= rad; b++) acc += src[at(b)];
        for (let b = 0; b < n; b++) { dst[base + b * step] = acc * inv; acc += src[at(b + rad + 1)] - src[at(b - rad)]; }
      }
    };
    for (let r = 0; r < 2; r++) { blur(g, t, w, h, 3, w * 3); blur(t, g, h, w, w * 3, 3); }
    // back to full size (bilinear), added
    const kk = k * 1.6;
    if (D === 1) { for (let i = 0; i < W * H * 3; i++) col[i] += g[i] * kk; return; }
    if (!R.bx || R.bx.length !== W) { R.bx = new Int32Array(W); R.btx = new Float32Array(W); }
    const bx = R.bx, btx = R.btx;
    for (let x = 0; x < W; x++) { const fx = Math.max(0, Math.min(w - 1.001, (x + 0.5) / D - 0.5)); bx[x] = (fx | 0) * 3; btx[x] = fx - (fx | 0); }
    for (let y = 0; y < H; y++) {
      const fy = Math.max(0, Math.min(h - 1.001, (y + 0.5) / D - 0.5)), y0 = fy | 0, ty = (fy - y0) * kk, uy = kk - ty;
      const r0 = y0 * w * 3, r1 = r0 + w * 3;
      for (let x = 0, j = y * W * 3; x < W; x++, j += 3) {
        const a = r0 + bx[x], b = r1 + bx[x], tx = btx[x], ux = 1 - tx;
        col[j] += (g[a] * ux + g[a + 3] * tx) * uy + (g[b] * ux + g[b + 3] * tx) * ty;
        col[j + 1] += (g[a + 1] * ux + g[a + 4] * tx) * uy + (g[b + 1] * ux + g[b + 4] * tx) * ty;
        col[j + 2] += (g[a + 2] * ux + g[a + 5] * tx) * uy + (g[b + 2] * ux + g[b + 5] * tx) * ty;
      }
    }
  }

  // ---- pixels -> character cells ---------------------------------------------------------------------------------
  function createCells(cols, rows) {
    const n = cols * rows;
    return { cols, rows, ch: new Array(n).fill(' '), mask: new Uint8Array(n), fg: new Uint8Array(n * 3), bg: new Uint8Array(n * 3), text: new Uint8Array(n) };
  }
  const to8 = (v) => (v <= 0 ? 0 : v >= 1 ? 255 : Math.round(Math.pow(v, 0.92) * 255));
  /** Each cell: its gx × gy pixels split into two colours (two rounds of 2-means from a split on the widest channel). */
  function encode(R, G, cells) {
    const { gx, gy } = G, n = gx * gy, W = R.W, col = R.col;
    const pr = new Float32Array(n), pg = new Float32Array(n), pb = new Float32Array(n), on = new Uint8Array(n);
    if (G.pixel) return encodePixel(R, G, cells);
    for (let cy = 0; cy < cells.rows; cy++) for (let cx = 0; cx < cells.cols; cx++) {
      let k = 0;
      for (let y = 0; y < gy; y++) for (let x = 0; x < gx; x++) {
        const j = ((cy * gy + y) * W + cx * gx + x) * 3;
        pr[k] = Math.min(1.2, col[j]); pg[k] = Math.min(1.2, col[j + 1]); pb[k] = Math.min(1.2, col[j + 2]); k++;
      }
      // the channel that differs the most
      let best = -1, ch = pr;
      for (const c of [pr, pg, pb]) {
        let lo = 9, hi = -9;
        for (let i = 0; i < n; i++) { if (c[i] < lo) lo = c[i]; if (c[i] > hi) hi = c[i]; }
        if (hi - lo > best) { best = hi - lo; ch = c; }
      }
      let f = [0, 0, 0], b = [0, 0, 0], nf = 0, nb = 0;
      if (best >= 0.03) {
        let lo = 9, hi = -9;
        for (let i = 0; i < n; i++) { if (ch[i] < lo) lo = ch[i]; if (ch[i] > hi) hi = ch[i]; }
        const thr = (lo + hi) / 2;
        for (let i = 0; i < n; i++) on[i] = ch[i] > thr ? 1 : 0;
        for (let round = 0; round < 2; round++) {
          f = [0, 0, 0]; b = [0, 0, 0]; nf = 0; nb = 0;
          for (let i = 0; i < n; i++) {
            if (on[i]) { f[0] += pr[i]; f[1] += pg[i]; f[2] += pb[i]; nf++; } else { b[0] += pr[i]; b[1] += pg[i]; b[2] += pb[i]; nb++; }
          }
          if (!nf || !nb) break;
          f = mul(f, 1 / nf); b = mul(b, 1 / nb);
          if (round === 1) break;
          for (let i = 0; i < n; i++) {
            const df = (pr[i] - f[0]) ** 2 + (pg[i] - f[1]) ** 2 + (pb[i] - f[2]) ** 2;
            const db = (pr[i] - b[0]) ** 2 + (pg[i] - b[1]) ** 2 + (pb[i] - b[2]) ** 2;
            on[i] = df < db ? 1 : 0;
          }
        }
      }
      if (!nf || !nb) {   // one colour: a plain cell
        b = [0, 0, 0];
        for (let i = 0; i < n; i++) { on[i] = 0; b[0] += pr[i]; b[1] += pg[i]; b[2] += pb[i]; }
        b = mul(b, 1 / n); f = b;
      }
      let mask = 0;
      for (let i = 0; i < n; i++) if (on[i]) mask |= 1 << i;
      // braille dots are ink on paper: the ink is the brighter colour
      if (G.dots) {
        if (mask && (f[0] + f[1] + f[2] < b[0] + b[1] + b[2])) { const t = f; f = b; b = t; mask = ~mask & ((1 << n) - 1); }
        // a bright plain cell is all ink; the paper under the dots stays dark, as in a terminal
        if (!mask && b[0] + b[1] + b[2] > 0.6) { f = b; mask = (1 << n) - 1; }
        if (mask) b = mul(b, 0.4);
      }
      const c = cy * cells.cols + cx;
      cells.mask[c] = mask; cells.text[c] = 0;
      cells.ch[c] = G.ch[mask];
      if (!mask) f = b;
      for (let i = 0; i < 3; i++) { cells.fg[c * 3 + i] = to8(f[i]); cells.bg[c * 3 + i] = to8(b[i]); }
    }
    return cells;
  }

  /** Pixels: the picture is shown as it is; a cell only keeps its average colour (the text over it is darkened). */
  function encodePixel(R, G, cells) {
    const { gx, gy } = G, n = gx * gy, W = R.W, col = R.col;
    for (let cy = 0; cy < cells.rows; cy++) for (let cx = 0; cx < cells.cols; cx++) {
      let r = 0, g = 0, b = 0;
      for (let y = 0; y < gy; y++) for (let x = 0, j = ((cy * gy + y) * W + cx * gx) * 3; x < gx; x++, j += 3) { r += col[j]; g += col[j + 1]; b += col[j + 2]; }
      const c = cy * cells.cols + cx;
      cells.ch[c] = ' '; cells.mask[c] = 0; cells.text[c] = 0;
      cells.bg[c * 3] = cells.fg[c * 3] = to8(r / n); cells.bg[c * 3 + 1] = cells.fg[c * 3 + 1] = to8(g / n); cells.bg[c * 3 + 2] = cells.fg[c * 3 + 2] = to8(b / n);
    }
    cells.px = R;
    return cells;
  }

  // characters a terminal draws two cells wide (CJK, most emoji) are not written into a cell
  const narrow = (cp) => !(cp >= 0x1100 && (cp <= 0x115f || (cp >= 0x2300 && cp <= 0x23ff) || (cp >= 0x2600 && cp <= 0x27bf) || (cp >= 0x2e80 && cp <= 0xa4cf) || (cp >= 0xac00 && cp <= 0xd7a3) || (cp >= 0xf900 && cp <= 0xfaff) || (cp >= 0xfe30 && cp <= 0xfe4f) || (cp >= 0xff00 && cp <= 0xff60) || (cp >= 0xffe0 && cp <= 0xffe6) || cp >= 0x1f000));
  const clean = (s) => Array.from(String(s)).map((ch) => (narrow(ch.codePointAt(0)) ? ch : '·'));
  /** Writes a text into the cells at (col, row): its own colour over the cell's background, darkened to read. */
  function putText(cells, col, row, text, c, opts = {}) {
    const chars = Array.isArray(text) ? text : clean(text);
    if (row < 0 || row >= cells.rows) return;
    for (let i = 0; i < chars.length; i++) {
      const x = col + i;
      if (x < 0 || x >= cells.cols) continue;
      const k = row * cells.cols + x;
      cells.ch[k] = chars[i]; cells.text[k] = 1; cells.mask[k] = 0;
      for (let j = 0; j < 3; j++) {
        cells.fg[k * 3 + j] = to8(c[j]);
        cells.bg[k * 3 + j] = opts.bg ? to8(opts.bg[j]) : Math.round(cells.bg[k * 3 + j] * 0.35);
      }
    }
  }
  /** The labels of rasterize, as text: the most important first, none over another one. */
  function placeLabels(cells, G, labels, opts = {}) {
    const taken = new Uint8Array(cells.cols * cells.rows);
    const maxLen = opts.maxLen || 24;
    labels.sort((a, b) => a.prio - b.prio);
    for (const lb of labels) {
      let chars = clean(lb.text);
      if (chars.length > maxLen) chars = chars.slice(0, maxLen - 1).concat('…');
      const row = Math.floor(lb.y / G.gy) + lb.dy, col = Math.round(lb.x / G.gx - chars.length / 2);
      if (row < (opts.top || 0) || row >= cells.rows - (opts.bottom || 0) || col + chars.length < 1 || col >= cells.cols) continue;
      let free = true;
      for (let i = -1; i <= chars.length && free; i++) { const x = col + i; if (x >= 0 && x < cells.cols && taken[row * cells.cols + x]) free = false; }
      if (!free) continue;
      for (let i = 0; i < chars.length; i++) { const x = col + i; if (x >= 0 && x < cells.cols) taken[row * cells.cols + x] = 1; }
      putText(cells, col, row, chars, lb.col);
    }
  }

  /** One frame as character cells: the whole pipeline (camera, pixels, glyphs, labels). */
  function renderCells(st, model, L, fr, opts = {}) {
    let G = GLYPHS[opts.glyphs] || GLYPHS.pixel;
    // pixels: as many per cell as asked (tools/term.js: the terminal's own cell size), else the default 4 × 8
    if (G.pixel && opts.px) G = Object.assign({}, G, { gx: Math.max(1, opts.px.gx | 0), gy: Math.max(1, opts.px.gy | 0) });
    const cols = Math.max(8, opts.cols | 0), rows = Math.max(4, opts.rows | 0);
    const cellAspect = opts.cellAspect || 2;   // a terminal cell is about twice as high as it is wide
    const pa = (1 / G.gx) / (cellAspect / G.gy);
    resizeRaster(st.R, cols * G.gx, rows * G.gy);
    if (!st.cells || st.cells.cols !== cols || st.cells.rows !== rows) st.cells = createCells(cols, rows);
    const moving = follow(st.cam, L, opts.autoZoom === false ? null : fr.view, (st.R.W * pa) / st.R.H, opts.dt == null ? 0 : opts.dt);
    const labels = rasterize(st.R, model, L, fr, st.cam, { pa, bg: opts.bg, runCol: opts.runCol, bloom: opts.bloom != null ? opts.bloom : 0.5, shade: opts.shade, thick: !G.pixel, lineW: G.pixel ? Math.max(1, Math.round(G.gy / 9)) : 1 });
    encode(st.R, G, st.cells);
    if (opts.labels !== false) placeLabels(st.cells, G, labels, opts);
    st.moving = moving;
    st.cells.G = G;
    return st.cells;
  }
  function createState() { return { R: createRaster(), cam: createCamera(), cells: null, moving: false }; }

  // ---- output: ANSI (a real terminal) --------------------------------------------------------------------------------
  /**
   * The cells as ANSI escape codes (24-bit colour). opts.home: each row starts with a cursor move (row0: rows above);
   * opts.prev: the previous frame (from snapshot()), only the cells that changed are written.
   */
  function toANSI(cells, opts = {}) {
    const out = [], prev = opts.prev && opts.prev.cols === cells.cols && opts.prev.rows === cells.rows ? opts.prev : null;
    const same = (k) => prev && prev.ch[k] === cells.ch[k] && (cells.ch[k] === ' ' || (prev.fg[k * 3] === cells.fg[k * 3] && prev.fg[k * 3 + 1] === cells.fg[k * 3 + 1] && prev.fg[k * 3 + 2] === cells.fg[k * 3 + 2])) &&
      prev.bg[k * 3] === cells.bg[k * 3] && prev.bg[k * 3 + 1] === cells.bg[k * 3 + 1] && prev.bg[k * 3 + 2] === cells.bg[k * 3 + 2];
    let pf = '', pb = '';
    for (let y = 0; y < cells.rows; y++) {
      let at = -1;   // where the cursor is in this row (-1: not placed)
      if (!prev && opts.home) { out.push(`\x1b[${(opts.row0 || 0) + y + 1};1H`); at = 0; }
      for (let x = 0; x < cells.cols; x++) {
        const k = y * cells.cols + x;
        if (prev && same(k)) continue;
        if (prev && at !== x) { out.push(`\x1b[${(opts.row0 || 0) + y + 1};${x + 1}H`); }
        const f = `${cells.fg[k * 3]};${cells.fg[k * 3 + 1]};${cells.fg[k * 3 + 2]}`, b = `${cells.bg[k * 3]};${cells.bg[k * 3 + 1]};${cells.bg[k * 3 + 2]}`;
        if (b !== pb) { out.push(`\x1b[48;2;${b}m`); pb = b; }
        const ch = cells.ch[k];
        if (ch !== ' ' && f !== pf) { out.push(`\x1b[38;2;${f}m`); pf = f; }
        out.push(ch);
        at = x + 1;
      }
      if (!prev) { out.push('\x1b[0m'); pf = pb = ''; if (!opts.home && y < cells.rows - 1) out.push('\n'); }
    }
    if (prev) out.push('\x1b[0m');
    return out.join('');
  }
  /** A copy of the cells, to compare the next frame with (toANSI opts.prev). */
  function snapshot(cells) {
    return { cols: cells.cols, rows: cells.rows, ch: cells.ch.slice(), fg: cells.fg.slice(), bg: cells.bg.slice() };
  }

  // ---- output: a canvas that draws the cells like a terminal (the browser) -----------------------------------------
  /** Draws cells on a 2D canvas context; cw × chh: a cell in device pixels (whole numbers keep the blocks crisp). */
  function drawCanvas(ctx, cells, G, cw, chh, cache) {
    const { cols, rows } = cells;
    G = cells.G || G;
    const W = cols * G.gx, H = rows * G.gy;
    cache = cache || {};
    const mk = (w, h) => { const c = typeof OffscreenCanvas === 'function' ? new OffscreenCanvas(w, h) : Object.assign(document.createElement('canvas'), { width: w, height: h }); return c; };
    if (!cache.px || cache.px.width !== W || cache.px.height !== H) { cache.px = mk(W, H); cache.pxImg = null; }
    const pctx = cache.px.getContext('2d');
    if (!cache.pxImg) cache.pxImg = pctx.createImageData(W, H);
    const d = cache.pxImg.data;
    ctx.imageSmoothingEnabled = false;
    if (G.pixel && cells.px) {
      // pixels: the picture itself, scaled smoothly to the canvas
      const col = cells.px.col;
      for (let i = 0, n = W * H; i < n; i++) { d[i * 4] = to8(col[i * 3]); d[i * 4 + 1] = to8(col[i * 3 + 1]); d[i * 4 + 2] = to8(col[i * 3 + 2]); d[i * 4 + 3] = 255; }
      pctx.putImageData(cache.pxImg, 0, 0);
      ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(cache.px, 0, 0, cols * cw, rows * chh);
      ctx.imageSmoothingEnabled = false;
    } else if (!G.dots) {
      // every glyph pixel takes its cell's foreground or background colour: one picture, scaled up without smoothing
      for (let cy = 0; cy < rows; cy++) for (let cx = 0; cx < cols; cx++) {
        const k = cy * cols + cx, m = cells.mask[k];
        for (let y = 0; y < G.gy; y++) for (let x = 0; x < G.gx; x++) {
          const src = m & (1 << (y * G.gx + x)) ? cells.fg : cells.bg;
          const j = ((cy * G.gy + y) * W + cx * G.gx + x) * 4;
          d[j] = src[k * 3]; d[j + 1] = src[k * 3 + 1]; d[j + 2] = src[k * 3 + 2]; d[j + 3] = 255;
        }
      }
      pctx.putImageData(cache.pxImg, 0, 0);
      ctx.drawImage(cache.px, 0, 0, cols * cw, rows * chh);
    } else {
      // braille: the backgrounds, then the ink through a mask of round dots
      if (!cache.bgc || cache.bgc.width !== cols || cache.bgc.height !== rows) { cache.bgc = mk(cols, rows); cache.bgImg = null; }
      const bctx = cache.bgc.getContext('2d');
      if (!cache.bgImg) cache.bgImg = bctx.createImageData(cols, rows);
      const bd = cache.bgImg.data;
      for (let k = 0; k < cols * rows; k++) { bd[k * 4] = cells.bg[k * 3]; bd[k * 4 + 1] = cells.bg[k * 3 + 1]; bd[k * 4 + 2] = cells.bg[k * 3 + 2]; bd[k * 4 + 3] = 255; }
      bctx.putImageData(cache.bgImg, 0, 0);
      ctx.drawImage(cache.bgc, 0, 0, cols * cw, rows * chh);
      for (let cy = 0; cy < rows; cy++) for (let cx = 0; cx < cols; cx++) {
        const k = cy * cols + cx, m = cells.text[k] ? 0 : cells.mask[k];
        for (let y = 0; y < G.gy; y++) for (let x = 0; x < G.gx; x++) {
          const j = ((cy * G.gy + y) * W + cx * G.gx + x) * 4;
          d[j] = cells.fg[k * 3]; d[j + 1] = cells.fg[k * 3 + 1]; d[j + 2] = cells.fg[k * 3 + 2]; d[j + 3] = m & (1 << (y * G.gx + x)) ? 255 : 0;
        }
      }
      pctx.putImageData(cache.pxImg, 0, 0);
      const fw = cols * cw, fh = rows * chh;
      if (!cache.ink || cache.ink.width !== fw || cache.ink.height !== fh) cache.ink = mk(fw, fh);
      const ictx = cache.ink.getContext('2d');
      ictx.globalCompositeOperation = 'copy'; ictx.imageSmoothingEnabled = false;
      ictx.drawImage(cache.px, 0, 0, fw, fh);
      if (!cache.dotTile || cache.dotKey !== cw + 'x' + chh) {
        cache.dotTile = mk(cw, chh); cache.dotKey = cw + 'x' + chh;
        const t = cache.dotTile.getContext('2d');
        t.fillStyle = '#fff';
        const r = Math.max(0.6, Math.min(cw / 2, chh / 4) * 0.36);
        for (let y = 0; y < 4; y++) for (let x = 0; x < 2; x++) { t.beginPath(); t.arc((x + 0.5) * cw / 2, (y + 0.5) * chh / 4, r, 0, Math.PI * 2); t.fill(); }
      }
      ictx.globalCompositeOperation = 'destination-in';
      ictx.fillStyle = ictx.createPattern(cache.dotTile, 'repeat');
      ictx.fillRect(0, 0, fw, fh);
      ictx.globalCompositeOperation = 'source-over';
      ctx.drawImage(cache.ink, 0, 0);
    }
    // the text cells: a real font, as a terminal would
    ctx.textBaseline = 'middle'; ctx.textAlign = 'center';
    let lastFill = '';
    ctx.font = `${Math.round(chh * 0.86)}px ui-monospace, "Cascadia Mono", Consolas, Menlo, monospace`;
    for (let k = 0; k < cols * rows; k++) {
      if (!cells.text[k]) continue;
      const x = (k % cols) * cw, y = Math.floor(k / cols) * chh;
      const bgc = `rgb(${cells.bg[k * 3]},${cells.bg[k * 3 + 1]},${cells.bg[k * 3 + 2]})`;
      ctx.fillStyle = bgc; ctx.fillRect(x, y, cw, chh); lastFill = '';
      if (cells.ch[k] === ' ') continue;
      const fgc = `rgb(${cells.fg[k * 3]},${cells.fg[k * 3 + 1]},${cells.fg[k * 3 + 2]})`;
      if (fgc !== lastFill) { ctx.fillStyle = fgc; lastFill = fgc; }
      ctx.fillText(cells.ch[k], x + cw / 2, y + chh / 2 + 0.5);
    }
    return cache;
  }

  /**
   * The terminal view in the player: the same interface as the 3D view (setModel, render, resize, setVisible …).
   * As in the 3D view: left drag moves the scene, right drag turns it, the wheel zooms, a double click goes back to
   * the automatic camera; touch: one finger moves.
   */
  function create(container) {
    const doc = container.ownerDocument;
    const canvas = doc.createElement('canvas');
    canvas.className = 'ev-termcanvas';
    container.appendChild(canvas);
    const bar = doc.createElement('div');
    bar.className = 'ev-termbar';
    const sel = doc.createElement('select');
    sel.title = 'Как рисовать: пикселями или символами';
    for (const id of GLYPH_ORDER) { const o = doc.createElement('option'); o.value = id; o.textContent = GLYPHS[id].title; sel.appendChild(o); }
    const size = doc.createElement('select');
    size.title = 'Ширина в символах (как окно терминала)';
    for (const v of [80, 100, 140, 200, 280]) { const o = doc.createElement('option'); o.value = String(v); o.textContent = v + ' колонок'; size.appendChild(o); }
    const info = doc.createElement('span');
    info.className = 'ev-terminfo';
    bar.append(sel, size, info);
    container.appendChild(bar);
    const store = { get: (k, d) => { try { return localStorage.getItem('execviz.term.' + k) || d; } catch (e) { return d; } }, set: (k, v) => { try { localStorage.setItem('execviz.term.' + k, v); } catch (e) { /* file:// */ } } };
    let glyphs = GLYPHS[store.get('glyphs', 'pixel')] ? store.get('glyphs', 'pixel') : 'pixel';
    let colsWanted = +store.get('cols', '140') || 140;   // a terminal of about 140 × 50 characters
    sel.value = glyphs; size.value = String(colsWanted);
    const st = createState();
    let model = null, L = null, lastFr = null, onChange = null, userMoved = false, bg = null, cache = {}, dims = { cols: 80, rows: 24, cw: 5, ch: 10 };
    const changed = () => { if (onChange) onChange(); };
    sel.onchange = () => { glyphs = sel.value; store.set('glyphs', glyphs); changed(); };
    size.onchange = () => { colsWanted = +size.value; store.set('cols', String(colsWanted)); resize(); changed(); };

    function resize() {
      const dpr = Math.max(1, Math.min(2, (doc.defaultView && doc.defaultView.devicePixelRatio) || 1));
      const w = container.clientWidth, h = container.clientHeight;
      const cw = Math.max(2, Math.floor((w * dpr) / colsWanted)), ch = cw * 2;   // a cell twice as high as wide
      dims = { cols: Math.max(8, Math.floor((w * dpr) / cw)), rows: Math.max(4, Math.floor((h * dpr) / ch)), cw, ch };
      canvas.width = dims.cols * cw; canvas.height = dims.rows * ch;
      canvas.style.width = canvas.width / dpr + 'px'; canvas.style.height = canvas.height / dpr + 'px';
    }
    // as in the 3D view: left drag moves the scene, right drag turns it, the wheel zooms
    let drag = null;
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    canvas.addEventListener('pointerdown', (e) => {
      const turn = e.pointerType === 'mouse' && (e.button === 2 || (e.button === 0 && (e.ctrlKey || e.metaKey || e.shiftKey)));
      if (e.pointerType === 'mouse' && e.button !== 0 && e.button !== 2) return;
      drag = { x: e.clientX, y: e.clientY, turn, id: e.pointerId }; canvas.setPointerCapture(e.pointerId); e.preventDefault();
    });
    canvas.addEventListener('pointermove', (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      const u = st.cam.user;
      if (drag.turn) { u.yaw -= dx * 0.008; u.pitch += dy * 0.006; } else {
        // the point under the cursor stays under it (on the plane through the target, like OrbitControls)
        const b = basis(st.cam), dist = st.cam.dist * u.zoom;
        const k = (2 * dist * Math.tan((st.cam.fov * Math.PI) / 360)) / Math.max(1, canvas.clientHeight || 1);
        // forward along the board: a screen pixel up covers more board the flatter the camera looks
        const fl = Math.hypot(b.f[0], b.f[2]) || 1, sp = Math.max(0.35, Math.sin(Math.max(0.08, Math.min(1.45, st.cam.pitch + u.pitch))));
        const kx = dx * k, kz = (dy * k) / sp, p = u.pan || [0, 0, 0];
        u.pan = [p[0] - b.r[0] * kx + (b.f[0] / fl) * kz, 0, p[2] - b.r[2] * kx + (b.f[2] / fl) * kz];
      }
      drag.x = e.clientX; drag.y = e.clientY; userMoved = true; changed();
    });
    const endDrag = (e) => { if (drag && e.pointerId === drag.id) drag = null; };
    canvas.addEventListener('pointerup', endDrag);
    canvas.addEventListener('pointercancel', endDrag);
    canvas.addEventListener('wheel', (e) => { e.preventDefault(); st.cam.user.zoom = Math.max(0.25, Math.min(4, st.cam.user.zoom * Math.exp(e.deltaY * 0.001))); userMoved = true; changed(); }, { passive: false });
    canvas.addEventListener('dblclick', () => resetView());
    // the stage changes size with the panels around it (the code, the happens-before graph): the cells follow
    const win = doc.defaultView || {};
    const ro = typeof win.ResizeObserver === 'function' ? new win.ResizeObserver(() => { const c = dims.cols, r = dims.rows; resize(); if (c !== dims.cols || r !== dims.rows) changed(); }) : null;
    if (ro) ro.observe(container);
    function resetView() { st.cam.user = { yaw: 0, pitch: 0, zoom: 1, pan: [0, 0, 0] }; userMoved = false; changed(); }

    function render(fr, dt = 0.016) {
      if (!model || !fr) return;
      lastFr = fr;
      if (!dims.cols || canvas.width === 0) resize();
      const G = GLYPHS[glyphs];
      const runTag = model.alt && model.alt.tags ? model.alt.tags[model.branch] : null;
      const t0 = (doc.defaultView && doc.defaultView.performance ? doc.defaultView.performance.now() : Date.now());
      const cells = renderCells(st, model, L, fr, { glyphs, cols: dims.cols, rows: dims.rows, px: { gx: Math.max(2, Math.round(dims.cw / 2)), gy: Math.max(4, Math.round(dims.ch / 2)) }, dt, bg, runCol: runTag && C[runTag] ? C[runTag] : null, top: 0, bottom: 0 });
      const ctx = canvas.getContext('2d');
      cache = drawCanvas(ctx, cells, G, dims.cw, dims.ch, cache);
      const ms = (doc.defaultView && doc.defaultView.performance ? doc.defaultView.performance.now() : Date.now()) - t0;
      info.textContent = `${dims.cols}×${dims.rows} симв. · ${st.R.W}×${st.R.H} пикс. · ${ms.toFixed(0)} мс`;
    }
    return {
      setModel(m, layout, o) { const keep = o && o.keep && model && L; model = m; L = layout; if (!keep) { st.cam.init = false; } changed(); },
      setHB() {}, setBackground(b) { bg = b ? b.map((v) => v / 255) : null; },
      render, resize,
      onChange: (f) => { onChange = f; },
      busy: () => st.moving,
      isMoved: () => userMoved,
      setVisible(v) { container.style.display = v ? '' : 'none'; if (v) resize(); },
      setLabelScale() { return 1; }, getLabelScale: () => 1,
      resetView,
      glyphs: () => glyphs, setGlyphs(g) { if (GLYPHS[g]) { glyphs = g; sel.value = g; store.set('glyphs', g); changed(); } },
      lastFrame: () => lastFr,
      dispose() { if (ro) ro.disconnect(); canvas.remove(); bar.remove(); },
    };
  }

  // ---- output: real pixels in a terminal -----------------------------------------------------------------------------
  /**
   * The picture (rows y0 … y1 of R) as a sixel image, every pixel scale × scale. Up to 255 colours: the ones the
   * picture uses most (5 bits a channel), the rest mapped to the nearest of them; no dithering, so runs stay long.
   */
  function toSixel(R, o = {}) {
    const W = R.W, col = R.col, y0 = o.y0 || 0, y1 = o.y1 == null ? R.H : o.y1, H = y1 - y0, S = Math.max(1, o.scale | 0 || 1);
    const q5 = new Uint16Array(W * H), hist = new Uint32Array(32768);
    const lut = new Uint8Array(1024);   // a channel 0 … 1 (in 1024 steps) -> 5 bits, with the gamma of to8
    for (let i = 0; i < 1024; i++) lut[i] = Math.min(31, Math.round((to8(i / 1023) / 255) * 31));
    const ch = (v) => lut[v <= 0 ? 0 : v >= 1 ? 1023 : (v * 1023) | 0];
    for (let y = 0; y < H; y++) for (let x = 0, i = (y0 + y) * W; x < W; x++, i++) {
      const k = (ch(col[i * 3]) << 10) | (ch(col[i * 3 + 1]) << 5) | ch(col[i * 3 + 2]);
      q5[y * W + x] = k; hist[k]++;
    }
    const used = [];
    for (let k = 0; k < 32768; k++) if (hist[k]) used.push(k);
    used.sort((a, b) => hist[b] - hist[a]);
    const pal = used.slice(0, 255), map = new Int16Array(32768).fill(-1);
    pal.forEach((k, i) => { map[k] = i; });
    const rgb = (k) => [(k >> 10) & 31, (k >> 5) & 31, k & 31];
    const P = pal.map(rgb);
    for (let u = 255; u < used.length; u++) {
      const [r, g, b] = rgb(used[u]);
      let best = 0, bd = 1e9;
      for (let i = 0; i < P.length; i++) { const d = 2 * (P[i][0] - r) ** 2 + 3 * (P[i][1] - g) ** 2 + (P[i][2] - b) ** 2; if (d < bd) { bd = d; best = i; } }
      map[used[u]] = best;
    }
    const idx = new Uint8Array(W * H);
    for (let i = 0; i < W * H; i++) idx[i] = map[q5[i]];
    const out = [`\x1bP0;1;0q"1;1;${W * S};${H * S}`];
    P.forEach(([r, g, b], i) => out.push(`#${i};2;${Math.round((r * 100) / 31)};${Math.round((g * 100) / 31)};${Math.round((b * 100) / 31)}`));
    const OH = H * S, bits = new Uint8Array(256 * W), here = new Uint8Array(256);
    const run = (c, n) => (n > 3 ? '!' + n + c : c.repeat(n));
    for (let by = 0; by < OH; by += 6) {
      const list = [];
      for (let k = 0; k < 6 && by + k < OH; k++) {
        const row = ((by + k) / S) | 0;
        for (let x = 0; x < W; x++) {
          const c = idx[row * W + x];
          if (!here[c]) { here[c] = 1; list.push(c); }
          bits[c * W + x] |= 1 << k;
        }
      }
      const band = [];
      for (const c of list) {
        let line = '#' + c, cur = -1, n = 0, end = W;
        while (end > 0 && !bits[c * W + end - 1]) end--;
        for (let x = 0; x < end; x++) {
          const v = bits[c * W + x];
          if (v === cur) n += S; else { if (n) line += run(String.fromCharCode(63 + cur), n); cur = v; n = S; }
        }
        if (n) line += run(String.fromCharCode(63 + cur), n);
        band.push(line);
        bits.fill(0, c * W, c * W + W); here[c] = 0;
      }
      out.push(band.join('$') + (by + 6 < OH ? '$-' : '$'));
    }
    out.push('\x1b\\');
    return out.join('');
  }
  /** Rows y0 … y1 of the picture as 8-bit RGB (for the kitty graphics protocol). */
  function toRGB(R, y0 = 0, y1 = R.H) {
    const W = R.W, col = R.col, out = new Uint8Array(W * (y1 - y0) * 3);
    for (let i = y0 * W * 3, j = 0; j < out.length; i++, j++) out[j] = to8(col[i]);
    return out;
  }

  return { GLYPHS, GLYPH_ORDER, toSixel, toRGB, createState, renderCells, rasterize, encode, putText, placeLabels, toANSI, snapshot, drawCanvas, create, createCamera, follow, clean };
});
